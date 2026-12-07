"""Локальные предобученные модели и запуск расчёта отдельно от бота."""

import asyncio
import json
import logging
import os
import sys
from dataclasses import dataclass
from math import isfinite
from pathlib import Path


MODEL_NAMES = {
    "historical": "Исторический диапазон",
    "chronos2": "Chronos-2",
    "timesfm25": "TimesFM 2.5",
    "ttm": "TinyTimeMixer R2.1",
}
CONTEXT_MONTHS = 52
WORKER = Path(__file__).with_name("forecast_worker.py")
WORKER_ENV = {"PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "TMPDIR", "PATHEXT", "USERPROFILE", "APPDATA",
              "LOCALAPPDATA", "HOME", "LANG", "LD_LIBRARY_PATH", "USERNAME", "USER", "LOGNAME", "LNAME"}
LOG = logging.getLogger(__name__)


class ForecastModelError(ValueError):
    """Модель не настроена или не смогла выполнить прогноз."""


@dataclass(frozen=True)
class Checkpoint:
    python: Path
    weights: Path
    pythonpath: tuple[Path, ...]


class ForecastEngines:
    def __init__(self, config: Path | None = None):
        self._checkpoints = self._load(config) if config else {}
        self._slot = asyncio.Lock()

    @staticmethod
    def _load(config: Path) -> dict[str, Checkpoint]:
        try:
            rows = json.loads(config.read_text(encoding="utf-8"))
            if not isinstance(rows, dict):
                raise ValueError("Expected object")
        except (OSError, ValueError):
            LOG.warning("Не удалось прочитать конфигурацию предобученных прогнозов")
            return {}

        base = config.resolve().parent
        checkpoints = {}
        for model in MODEL_NAMES:
            if model == "historical" or model not in rows:
                continue
            try:
                row = rows[model]
                weights = (base / row["weights"]).resolve()
                python = (base / row.get("python", sys.executable)).resolve()
                extra_paths = row.get("pythonpath", [])
                if not isinstance(extra_paths, list):
                    raise ValueError("Expected pythonpath list")
                pythonpath = tuple((base / path).resolve() for path in extra_paths)
                if (not python.is_file() or not all(path.is_dir() for path in pythonpath)
                        or not all((weights / name).is_file() for name in ("config.json", "model.safetensors"))):
                    raise ValueError("Missing files")
            except (KeyError, OSError, TypeError, AttributeError, ValueError):
                LOG.warning("Локальная модель %s недоступна по конфигурации", model)
                continue
            checkpoints[model] = Checkpoint(python, weights, pythonpath)
        return checkpoints

    @property
    def names(self) -> dict[str, str]:
        return {key: title for key, title in MODEL_NAMES.items() if key == "historical" or key in self._checkpoints}

    async def predict(self, model: str, history: list[float], months: int) -> list:
        if model not in self._checkpoints:
            raise ForecastModelError("Модель сейчас недоступна")
        if self._slot.locked():
            raise ForecastModelError("Предобученные модели заняты. Повторите запрос через несколько секунд")
        checkpoint = self._checkpoints[model]
        async with self._slot:
            return await self._predict(model, checkpoint, history, months)

    @staticmethod
    async def _predict(model: str, checkpoint: Checkpoint, history: list[float], months: int) -> list:
        request = json.dumps({"history": history, "months": months}, allow_nan=False).encode()
        env = {key: value for key, value in os.environ.items() if key.upper() in WORKER_ENV}
        env.update({
            "PYTHONPATH": os.pathsep.join(map(str, checkpoint.pythonpath)),
            "HF_HUB_OFFLINE": "1",
            "TRANSFORMERS_OFFLINE": "1",
            "HF_HUB_DISABLE_PROGRESS_BARS": "1",
            "OPENBLAS_NUM_THREADS": "1",
            "PYTHONUTF8": "1",
        })
        try:
            process = await asyncio.create_subprocess_exec(
                str(checkpoint.python), str(WORKER), model, str(checkpoint.weights),
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
                env=env,
            )
        except OSError as error:
            raise ForecastModelError("Не удалось запустить локальную модель") from error
        try:
            output, _ = await asyncio.wait_for(process.communicate(request), timeout=90)
        except (TimeoutError, asyncio.CancelledError) as error:
            try:
                process.kill()
            except ProcessLookupError:
                pass
            await process.wait()
            if isinstance(error, asyncio.CancelledError):
                raise
            raise ForecastModelError("Модель не успела завершить расчёт") from error
        if process.returncode != 0:
            LOG.warning("Расчёт модели %s завершился с кодом %s", model, process.returncode)
            raise ForecastModelError("Локальная модель не смогла рассчитать прогноз")
        try:
            return _validate(json.loads(output), months, with_bounds=model != "ttm")
        except (ValueError, TypeError, OverflowError) as error:
            raise ForecastModelError("Модель вернула непригодный прогноз") from error


def _validate(output: list, months: int, with_bounds: bool) -> list:
    if not isinstance(output, list) or len(output) != months:
        raise ValueError("Unexpected horizon")
    for row in output:
        low, center, high = row
        if not isfinite(center):
            raise ValueError("Non-finite point estimate")
        if with_bounds:
            if not (isfinite(low) and isfinite(high) and low <= center <= high):
                raise ValueError("Invalid bounds")
        elif low is not None or high is not None:
            raise ValueError("Unexpected bounds")
    return output
