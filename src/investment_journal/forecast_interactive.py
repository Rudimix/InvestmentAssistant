"""Автономный HTML для просмотра уже рассчитанного прогноза по датам."""

import json
from functools import cache
from importlib.resources import files

from .price_forecast import PriceScenarios


@cache
def _template() -> str:
    return files("investment_journal").joinpath("templates", "forecast.html").read_text(encoding="utf-8")


def interactive_forecast(result: PriceScenarios, model_name: str) -> bytes:
    payload = {
        "instrument": result.instrument,
        "currency": result.currency.upper(),
        "model": model_name,
        "history": [[day.isoformat(), price] for day, price in result.history],
        "scenarios": [
            [point.day.isoformat(), point.central, point.low, point.high]
            for point in result.scenarios
        ],
    }
    data = json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    return _template().replace("__FORECAST_PAYLOAD__", data.replace("<", r"\u003c"), 1).encode("utf-8")
