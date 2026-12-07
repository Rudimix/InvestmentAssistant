import io
import json
import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from aiogram import Bot
from aiogram.methods import AnswerCallbackQuery, SendDocument, SendMessage, SendPhoto
from aiogram.types import CallbackQuery, Chat, Message, Update, User
from PIL import Image

from _support import FakeToolClient, make_connections
from investment_journal.__main__ import build_dispatcher
from investment_journal.bot import COMMANDS
from investment_journal.config import load_settings
from investment_journal.forecast_chart import forecast_chart
from investment_journal.forecast_engines import MODEL_NAMES, ForecastModelError, _validate
from investment_journal.forecast_interactive import interactive_forecast
from investment_journal.forecast_training import months_later
from investment_journal.models import DailyObservation
from investment_journal.price_forecast import PriceForecastUnavailable, calculate_price_scenarios


AT = datetime(2026, 12, 4, tzinfo=timezone.utc)


def embedded_data(html):
    return json.loads(html.decode("utf-8").split('id="forecast-data" type="application/json">', 1)[1]
                      .split("</script>", 1)[0])


def observations(as_of):
    month = as_of.replace(day=1)
    closes = {
        (months_later(month, -offset) - timedelta(days=1)).date(): 100 + (offset % 11) * 2
        for offset in range(56)
    }
    closes[(as_of - timedelta(days=2)).date()] = 123
    return [
        DailyObservation(day.isoformat(), datetime.combine(day, datetime.min.time(), timezone.utc)
                         + timedelta(days=2), close, 10, "rub")
        for day, close in sorted(closes.items())
    ]


class PriceForecastTests(unittest.TestCase):
    def test_calendar_horizon_scenario_bounds_and_rendering(self):
        result = calculate_price_scenarios("SBER_TQBR", observations(AT), 6, AT)
        self.assertEqual(len(result.scenarios), 7)
        self.assertEqual(result.scenarios[-1].day.isoformat(), "2027-06-02")
        self.assertEqual(result.base, 123)
        self.assertGreaterEqual(result.samples, 24)
        for point in result.scenarios:
            self.assertLessEqual(point.low, result.base)
            self.assertGreaterEqual(point.high, result.base)
        with Image.open(io.BytesIO(forecast_chart(result))) as image:
            self.assertEqual(image.format, "PNG")
            image.verify()

    def test_stale_short_and_discontinuous_history(self):
        series = observations(AT)
        for sample in (series[-10:], series[:-1][:35], series[:37] + series[38:]):
            with self.assertRaises(PriceForecastUnavailable):
                calculate_price_scenarios("SBER_TQBR", sample, 12, AT)

    def test_worker_result_checks_bounds_shape_and_finite_values(self):
        self.assertEqual(_validate([[None, .1, None]], 1, False), [[None, .1, None]])
        for output in ([[.4, .1, .3]], [[0, float("inf"), .5]], [[None, .1, None]], []):
            with self.assertRaises((ValueError, TypeError)):
                _validate(output, 1, True)

    def test_interactive_document_uses_the_same_series_and_escapes_markup(self):
        result = calculate_price_scenarios("SBER_TQBR", observations(AT), 6, AT)
        document = interactive_forecast(result, "Исторический диапазон")
        payload = embedded_data(document)
        self.assertEqual(payload["history"], [[day.isoformat(), price] for day, price in result.history])
        self.assertEqual(payload["scenarios"], [
            [point.day.isoformat(), point.central, point.low, point.high] for point in result.scenarios
        ])
        self.assertEqual(payload["currency"], "RUB")
        injected = "</script><script>unexpected()</script>"
        escaped = interactive_forecast(replace(result, instrument=injected), "Исторический диапазон")
        self.assertNotIn(injected.encode(), escaped)
        self.assertEqual(embedded_data(escaped)["instrument"], injected)


class ForecastTool(FakeToolClient):
    async def list_tools(self):
        return [
            {"name": "invest_get_candles", "input_schema": {
                "properties": dict.fromkeys(("instrumentId", "interval", "from", "to", "limit"), {}),
            }},
        ]

    def _invest_get_candles(self, args):
        return {"priceCurrency": "rub", "candles": [
            {"isComplete": True, "time": row.day, "close": str(row.close), "volume": str(row.volume)}
            for row in observations(datetime.now(timezone.utc))
        ]}


class ForecastDispatcherTests(unittest.IsolatedAsyncioTestCase):
    async def test_menu_ticker_callback_and_validation(self):
        self.assertIn("forecast", dict(COMMANDS))
        connections = make_connections(ForecastTool())
        self.addCleanup(connections.repo.close)
        settings = load_settings({"TELEGRAM_BOT_TOKEN": "42:TEST"}, dotenv=None)
        dispatcher = build_dispatcher(settings, connections)
        infer = AsyncMock(side_effect=[
            [[-.2, .03, .4]] * 6,
            [[None, .07, None]] * 3,
            ForecastModelError("Расчёт недоступен"),
        ])
        dispatcher["forecast_engines"] = SimpleNamespace(
            names={key: MODEL_NAMES[key] for key in ("historical", "chronos2", "ttm")},
            predict=infer,
        )
        bot = Bot("42:TEST")
        self.addAsyncCleanup(bot.session.close)
        chat = Chat(id=7, type="private")
        user = User(id=chat.id, is_bot=False, first_name="User")
        sent = []

        async def record(method, **kwargs):
            sent.append(method)
            return True

        async def send(text):
            message = Message(message_id=1, date=AT, chat=chat, from_user=user, text=text)
            await dispatcher.feed_update(bot, Update(update_id=1, message=message))
            return sent[-1]

        async def click(button):
            stored = Message(message_id=2, date=AT, chat=chat, text="Параметры прогноза")
            callback = CallbackQuery(id="callback", from_user=user, chat_instance="test", message=stored,
                                     data=button.callback_data)
            await dispatcher.feed_update(bot, Update(update_id=2, callback_query=callback))

        with patch.object(Bot, "__call__", AsyncMock(side_effect=record)):
            self.assertIn("/forecast", (await send("/start")).text)
            self.assertIn("Введите тикер", (await send("/forecast")).text)
            choices = (await send("sber")).reply_markup.inline_keyboard
            self.assertEqual(sum(map(len, choices)), 12)
            button = choices[1][1]
            self.assertEqual(button.text, "6 мес.")
            await click(button)
            self.assertIsInstance(sent[-2], AnswerCallbackQuery)
            self.assertIn("Выберите модель", sent[-1].text)
            models = [row[0] for row in sent[-1].reply_markup.inline_keyboard]
            self.assertEqual([item.text for item in models], [MODEL_NAMES[key] for key in ("historical", "chronos2", "ttm")])
            await click(models[1])
            self.assertIsInstance(sent[-3], AnswerCallbackQuery)
            self.assertIsInstance(sent[-2], SendPhoto)
            self.assertIsInstance(sent[-1], SendDocument)
            self.assertIn("прогноз на 6 мес.", sent[-2].caption)
            self.assertIn("Сценарный диапазон", sent[-2].caption)
            self.assertIn("Chronos-2", sent[-2].caption)
            self.assertEqual(sent[-1].document.filename, "forecast-SBER_TQBR-6m-chronos2.html")
            model_data = embedded_data(sent[-1].document.data)
            self.assertEqual(model_data["model"], "Chronos-2")
            self.assertIsNotNone(model_data["scenarios"][-1][2])
            self.assertEqual(infer.await_args.args[0], "chronos2")
            self.assertEqual(len(infer.await_args.args[1]), 52)
            self.assertEqual(infer.await_args.args[2], 6)
            await send("/forecast SBER 3 ttm")
            self.assertIn("TinyTimeMixer R2.1", sent[-2].caption)
            self.assertNotIn("Сценарный диапазон", sent[-2].caption)
            self.assertEqual(embedded_data(sent[-1].document.data)["scenarios"][-1][2:], [None, None])
            failure = await send("/forecast SBER 6 chronos2")
            self.assertIn("Расчёт недоступен", failure.text)
            self.assertEqual(failure.reply_markup.inline_keyboard[0][0].callback_data, models[0].callback_data)
            self.assertIn("Модель сейчас недоступна", (await send("/forecast SBER 6 timesfm25")).text)
            await send("/forecast SBER 12")
            self.assertIsInstance(sent[-2], SendPhoto)
            self.assertIsInstance(sent[-1], SendDocument)
            self.assertIn("Исторический диапазон", sent[-2].caption)
            self.assertEqual(infer.await_count, 3)
            self.assertIn("от 1 до 12", (await send("/forecast SBER 13")).text)
            self.assertIn("не найден", (await send("/forecast MISSING 6")).text)
            await send("/forecast")
            self.assertIn("Отменено", (await send("/cancel")).text)
            self.assertIsInstance(await send("новый запрос"), SendMessage)
            connections.disconnect(chat.id)
            self.assertIn("/connect", (await send("/forecast SBER 6")).text)
