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
from .mcp_client import ToolError
from .price_forecast import MAX_FORECAST_MONTHS, METHODOLOGY, PriceForecastUnavailable, load_price_scenarios


TICKER = r"[A-Z0-9][A-Z0-9.]{0,23}(?:_[A-Z0-9]{1,12})?"
HORIZON = r"[1-9]|1[0-2]"
FORECAST_USAGE = "Укажите тикер и горизонт от 1 до 12 месяцев, например /forecast SBER 6."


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


async def _send_forecast(message: Message, ticker: str, months: int, connections: Connections) -> None:
    try:
        async with connections.market(message.chat.id) as market:
            result = await load_price_scenarios(market, ticker, months, datetime.now(timezone.utc))
    except NotConnected:
        await message.answer("Подключите Т-Инвестиции через /connect, затем повторите /forecast.")
        return
    except ToolError as error:
        detail = f"Инструмент {ticker} не найден." if str(error) == f"Инструмент {ticker} не найден" else (
            "Не удалось получить котировки Т-Инвестиций. Проверьте тикер или повторите запрос позже."
        )
        await message.answer(f"{detail}\n{FORECAST_USAGE}")
        return
    except PriceForecastUnavailable as error:
        await message.answer(f"{ticker}. {error}.\nПовторить запрос можно через /forecast.")
        return

    last_day = result.history[-1][0]
    target = result.scenarios[-1]
    currency = result.currency.upper()
    caption = (
        f"{result.instrument} · прогноз на {months} мес. до {target.day:%d.%m.%Y}\n\n"
        f"Закрытие {last_day:%d.%m.%Y} · {result.base:.2f} {currency}\n"
        f"Базовый сценарий · {result.base:.2f} {currency}\n"
        f"Сценарный диапазон · {target.low:.2f} – {target.high:.2f} {currency}\n\n"
        f"Т-Инвестиции · {result.samples} пар месячных закрытий. "
        "База сохраняет последнюю цену. Границы отражают P10–P90 исторических изменений, "
        "центрированных по медиане. Покрытие не калибровано. "
        "Оценка без дивидендов, влияние корпоративных событий в исходных свечах может сохраняться.\n"
        f"Методика · {METHODOLOGY}"
    )
    await message.answer_photo(
        BufferedInputFile(forecast_chart(result), filename=f"forecast-{result.instrument}.png"),
        caption=caption,
    )


async def cmd_forecast(message: Message, command: CommandObject, state: FSMContext, connections: Connections) -> None:
    args = (command.args or "").upper().split()
    if not args:
        await state.set_state(ForecastForm.ticker)
        await message.answer("Введите тикер, например SBER. Отмена — /cancel.")
        return
    if len(args) > 2 or not re.fullmatch(TICKER, args[0]) or len(args) == 2 and not re.fullmatch(HORIZON, args[1]):
        await message.answer(FORECAST_USAGE)
        return
    await state.clear()
    if len(args) == 1:
        await _pick_horizon(message, args[0])
    else:
        await _send_forecast(message, args[0], int(args[1]), connections)


async def forecast_ticker(message: Message, state: FSMContext) -> None:
    ticker = message.text.strip().upper()
    if not re.fullmatch(TICKER, ticker):
        await message.answer("Введите тикер, например SBER или SBER_TQBR.")
        return
    await state.clear()
    await _pick_horizon(message, ticker)


async def forecast_horizon(query: CallbackQuery, connections: Connections) -> None:
    matched = re.fullmatch(rf"forecast:({TICKER}):({HORIZON})", query.data or "")
    if not matched or not isinstance(query.message, Message):
        await query.answer("Откройте /forecast заново.")
        return
    await query.answer()
    ticker, horizon = matched.groups()
    await _send_forecast(query.message, ticker, int(horizon), connections)


def register_forecast_handlers(router: Router) -> None:
    router.message.register(cmd_forecast, Command("forecast"))
    router.message.register(forecast_ticker, ForecastForm.ticker, F.text,
                            lambda message: not looks_like_token(message.text))
    router.callback_query.register(forecast_horizon, F.message.chat.type == "private", F.data.startswith("forecast:"))
