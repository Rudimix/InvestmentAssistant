"""Выбор тикера и горизонта для прогноза в Telegram."""

import re
from datetime import datetime, timezone

from aiogram import F, Router
from aiogram.filters import Command, CommandObject
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import BufferedInputFile, CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from .connections import Connections, NotConnected, looks_like_token
from .forecast_chart import forecast_chart
from .forecast_engines import MODEL_NAMES, ForecastEngines, ForecastModelError
from .forecast_interactive import interactive_forecast
from .mcp_client import ToolError
from .price_forecast import MAX_FORECAST_MONTHS, METHODOLOGY, PriceForecastUnavailable, PriceScenarios, load_price_scenarios


TICKER = r"[A-Z0-9][A-Z0-9.]{0,23}(?:_[A-Z0-9]{1,12})?"
HORIZON = r"[1-9]|1[0-2]"
FORECAST_USAGE = "Пример: /forecast SBER 6 или /forecast SBER 6 chronos2."


class ForecastForm(StatesGroup):
    ticker = State()


async def _pick_horizon(message: Message, ticker: str) -> None:
    buttons = [
        InlineKeyboardButton(text=f"{month} мес.", callback_data=f"forecast:{ticker}:{month}")
        for month in range(1, MAX_FORECAST_MONTHS + 1)
    ]
    await message.answer(
        f"{ticker}. Выберите горизонт прогноза.",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[buttons[index:index + 4] for index in range(0, len(buttons), 4)],
        ),
    )


def _models_keyboard(ticker: str, months: int, engines: ForecastEngines) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=name, callback_data=f"forecast:{ticker}:{months}:{model}")]
        for model, name in engines.names.items()
    ])


async def _send_forecast(
    message: Message, ticker: str, months: int, model: str, connections: Connections, engines: ForecastEngines,
) -> None:
    try:
        if model not in engines.names:
            raise ForecastModelError("Модель сейчас недоступна")
        async with connections.market(message.chat.id) as market:
            result = await load_price_scenarios(market, ticker, months, datetime.now(timezone.utc), model, engines)
    except NotConnected:
        await message.answer("Подключите Т-Инвестиции через /connect, затем повторите /forecast.")
        return
    except ToolError as error:
        detail = f"Инструмент {ticker} не найден." if str(error) == f"Инструмент {ticker} не найден" else (
            "Не удалось получить котировки Т-Инвестиций. Проверьте тикер или повторите запрос позже."
        )
        await message.answer(f"{detail}\n{FORECAST_USAGE}")
        return
    except (ForecastModelError, PriceForecastUnavailable) as error:
        await message.answer(f"{ticker}. {error}.", reply_markup=_models_keyboard(ticker, months, engines))
        return

    html = interactive_forecast(result, MODEL_NAMES[model])
    await message.answer_photo(
        BufferedInputFile(forecast_chart(result), filename=f"forecast-{result.instrument}.png"),
        caption=_caption(result, months, model),
    )
    await message.answer_document(
        BufferedInputFile(html, filename=f"forecast-{result.instrument}-{months}m-{model}.html"),
        caption="Интерактивный график. Скачайте вложение и откройте его в браузере.",
    )


def _caption(result: PriceScenarios, months: int, model: str) -> str:
    last_day = result.history[-1][0]
    target = result.scenarios[-1]
    currency = result.currency.upper()
    if model == "historical":
        method = (
            f"{result.samples} пар месячных закрытий. База сохраняет последнюю цену. "
            f"Границы отражают P10–P90 исторических изменений, центрированных по медиане.\nМетодика · {METHODOLOGY}"
        )
    else:
        method = f"Вход модели · {result.samples} завершённых месячных закрытия."
    interval = (
        f"Сценарный диапазон · {target.low:.2f} – {target.high:.2f} {currency}\nПокрытие P10–P90 не калибровано."
        if target.low is not None else "Модель рассчитала точечный прогноз."
    )
    return (
        f"{result.instrument} · прогноз на {months} мес. до {target.day:%d.%m.%Y}\n\n"
        f"Модель · {MODEL_NAMES[model]}\n"
        f"Закрытие {last_day:%d.%m.%Y} · {result.base:.2f} {currency}\n"
        f"Прогнозная цена · {target.central:.2f} {currency}\n{interval}\n\n"
        f"Котировки Т-Инвестиций. {method}\n"
        "Оценка без дивидендов, влияние корпоративных событий в исходных свечах может сохраняться."
    )


async def cmd_forecast(
    message: Message, command: CommandObject, state: FSMContext, connections: Connections,
    forecast_engines: ForecastEngines,
) -> None:
    args = (command.args or "").upper().split()
    if not args:
        await state.set_state(ForecastForm.ticker)
        await message.answer("Введите тикер, например SBER. Отмена — /cancel.")
        return
    if (len(args) > 3 or not re.fullmatch(TICKER, args[0])
            or len(args) >= 2 and not re.fullmatch(HORIZON, args[1])):
        await message.answer(f"Укажите тикер и горизонт от 1 до 12 месяцев. {FORECAST_USAGE}")
        return
    await state.clear()
    if len(args) == 1:
        await _pick_horizon(message, args[0])
    else:
        model = args[2].lower() if len(args) == 3 else "historical"
        await _send_forecast(message, args[0], int(args[1]), model, connections, forecast_engines)


async def forecast_ticker(message: Message, state: FSMContext) -> None:
    ticker = message.text.strip().upper()
    if not re.fullmatch(TICKER, ticker):
        await message.answer("Введите тикер, например SBER или SBER_TQBR.")
        return
    await state.clear()
    await _pick_horizon(message, ticker)


async def forecast_choice(query: CallbackQuery, connections: Connections, forecast_engines: ForecastEngines) -> None:
    matched = re.fullmatch(rf"forecast:({TICKER}):({HORIZON})(?::([a-z0-9]+))?", query.data or "")
    if not matched or not isinstance(query.message, Message):
        await query.answer("Откройте /forecast заново.")
        return
    await query.answer()
    ticker, horizon, model = matched.groups()
    if model is None:
        await query.message.answer(
            f"{ticker} · {horizon} мес. Выберите модель.",
            reply_markup=_models_keyboard(ticker, int(horizon), forecast_engines),
        )
        return
    await _send_forecast(query.message, ticker, int(horizon), model, connections, forecast_engines)


def register_forecast_handlers(router: Router) -> None:
    router.message.register(cmd_forecast, Command("forecast"))
    router.message.register(forecast_ticker, ForecastForm.ticker, F.text,
                            lambda message: not looks_like_token(message.text))
    router.callback_query.register(forecast_choice, F.message.chat.type == "private", F.data.startswith("forecast:"))
