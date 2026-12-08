"""Сквозная проверка: апдейты Telegram проходят через Dispatcher aiogram (без сети)."""

import itertools
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

from aiogram import Bot
from aiogram.methods import DeleteMessage, SendMessage
from aiogram.types import Chat, Message, Update, User

from _support import TEST_TOKEN, FakeToolClient, future_expiration, make_connections
from investment_journal.__main__ import build_dispatcher
from investment_journal.bot import COMMANDS
from investment_journal.config import load_settings
from investment_journal.formatting import hypothesis_time
from investment_journal.llm import ChatCompletionsClient, InvestmentAgent
from investment_journal.models import DecisionDraft

_ids = itertools.count(1)


def update(text: str, chat: Chat = Chat(id=7, type="private")) -> Update:
    n = next(_ids)
    return Update(
        update_id=n,
        message=Message(
            message_id=n,
            date=datetime.now(),
            chat=chat,
            from_user=User(id=7, is_bot=False, first_name="Test"),
            text=text,
        ),
    )


class DispatcherTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tools = FakeToolClient()
        settings = load_settings({"TELEGRAM_BOT_TOKEN": "42:TEST"}, dotenv=None)
        self.connections = make_connections(self.tools, connected=())
        self.dp = build_dispatcher(settings, self.connections)
        self.bot = Bot("42:TEST")
        self.sent: list[str] = []
        self.deleted: list[int] = []

        async def fake_call(method, request_timeout=None):
            if isinstance(method, SendMessage):
                self.sent.append(method.text)
            if isinstance(method, DeleteMessage):
                self.deleted.append(method.message_id)
            return True

        self.patch = patch.object(Bot, "__call__", AsyncMock(side_effect=fake_call))
        self.patch.start()

    async def asyncTearDown(self):
        self.patch.stop()
        await self.bot.session.close()
        self.connections.repo.close()

    async def send(self, text: str) -> str:
        await self.dp.feed_update(self.bot, update(text))
        return self.sent[-1]

    async def test_full_idea_flow(self):
        self.assertIn("/connect", await self.send("/start"))
        self.assertIn("подключите", await self.send("/stats SiZ6"))
        self.assertIn("Только чтение", await self.send("/connect"))
        self.assertIn("Токен подключён", await self.send(TEST_TOKEN))
        self.assertEqual(len(self.deleted), 1)
        self.assertIn("SIZ6", await self.send("/stats SiZ6"))
        await self.send("/idea")
        await self.send("buy")
        await self.send("SiZ6")
        self.assertIn("по Москве", await self.send("Рубль ослабнет после снижения ставки"))
        self.assertIn("в будущем", await self.send("01.01.2000 12:00"))
        self.assertIn("Записано #1: buy SIZ6 по 90000", await self.send(future_expiration()))
        self.tools.prices["SIZ6"] = 93000.0
        self.assertIn("подтверждается 1", await self.send("/review"))
        self.assertIn("не настроен", await self.send("какой у меня портфель?"))

    async def test_price_is_absent_from_menu_and_help(self):
        self.assertNotIn("price", dict(COMMANDS))
        self.assertNotIn("/price", await self.send("/help"))
        self.assertIn("Неизвестная команда", await self.send("/price SBER"))

    async def test_open_hypotheses_summary_without_broker_connection(self):
        repo = self.connections.repo
        owner = self.connections.user(7)
        other = self.connections.user(8)
        now = datetime.now(timezone.utc)
        created = now - timedelta(days=3)
        next_deadline = now + timedelta(days=1)
        overdue = now - timedelta(days=1)
        repo.add_decision(DecisionDraft(owner.id, "hold", "LEGACY", "Гипотеза без срока"), 100, created)
        repo.add_decision(DecisionDraft(owner.id, "buy", "NEXT", "Проверяем <событие>", next_deadline), 120, created)
        repo.add_decision(DecisionDraft(owner.id, "sell", "WAIT", "Ожидаем итог", overdue), 90, created)
        closed = repo.add_decision(DecisionDraft(owner.id, "buy", "CLOSED", "Запись уже закрыта"), 100, created)
        repo.close_decision(closed, 110, now)
        repo.add_decision(DecisionDraft(other.id, "hold", "OTHER", "Гипотеза другого владельца"), 100, created)

        self.assertIn("ideas", dict(COMMANDS))
        self.assertIn("/ideas", await self.send("/help"))
        summary = await self.send("/ideas")
        self.assertIn("Всего 3 · Ожидают итоговую цену 1", summary)
        self.assertIn("Продажа WAIT по 90", summary)
        self.assertIn("⏳ ждёт итоговую цену", summary)
        self.assertIn(hypothesis_time(next_deadline), summary)
        self.assertIn("⚪ текущая цена недоступна", summary)
        self.assertIn("Срок не задан", summary)
        self.assertIn("&lt;событие&gt;", summary)
        self.assertLess(summary.index("WAIT"), summary.index("NEXT"))
        self.assertLess(summary.index("NEXT"), summary.index("LEGACY"))
        self.assertNotIn("CLOSED", summary)
        self.assertNotIn("OTHER", summary)
        self.assertEqual(self.tools.calls, [])

    async def test_open_hypotheses_colors_follow_current_price(self):
        await self.connections.connect(7, TEST_TOKEN)
        self.tools.prices = {"SIZ6": 100}
        owner = self.connections.user(7)
        repo = self.connections.repo
        now = datetime.now(timezone.utc)
        cases = (
            ("buy", 99, "🟢 пока оправдывается"),
            ("buy", 100, "🟡 пока не оправдывается"),
            ("sell", 101, "🟢 пока оправдывается"),
            ("sell", 99, "🟡 пока не оправдывается"),
            ("hold", 102, "🟢 пока оправдывается"),
            ("hold", 90, "🟡 пока не оправдывается"),
        )
        saved = [(repo.add_decision(DecisionDraft(owner.id, kind, "SIZ6", "Проверяем направление цены"), entry), verdict)
                 for kind, entry, verdict in cases]
        missing = repo.add_decision(DecisionDraft(owner.id, "buy", "SBER", "Временно нет котировки"), 100)
        expired = repo.add_decision(DecisionDraft(owner.id, "sell", "BRZ6", "Ждём цену на срок", now-timedelta(days=1)),
                                    90, now-timedelta(days=2))

        summary = await self.send("/ideas")
        rows = {line.split(maxsplit=1)[0]: line for line in summary.splitlines() if line.startswith("#")}
        for decision, verdict in saved:
            with self.subTest(decision=decision.id):
                self.assertIn(verdict, rows[f"#{decision.id}"])
                self.assertTrue(repo.get_decision(owner.id, decision.id).is_open)
        self.assertIn("⚪ текущая цена недоступна", rows[f"#{missing.id}"])
        self.assertIn("⏳ ждёт итоговую цену", rows[f"#{expired.id}"])
        self.assertIn("Текущая цена · 100 (+1.01%)", summary)
        quoted = [args["instrumentId"] for name, args in self.tools.calls if name == "invest_get_market_values"]
        self.assertEqual(quoted, [["SiZ6_SPBFUT"], ["SBER_TQBR"]])

    async def test_empty_open_hypotheses_summary(self):
        summary = await self.send("/ideas")
        self.assertIn("Открытых гипотез нет", summary)
        self.assertIn("/idea.", summary)

    async def test_group_chats_are_ignored(self):
        await self.dp.feed_update(self.bot, update("/start", Chat(id=-100, type="group")))
        self.assertEqual(self.sent, [])


class BuildDispatcherTests(unittest.IsolatedAsyncioTestCase):
    async def test_agent_created_only_with_llm(self):
        env = {"TELEGRAM_BOT_TOKEN": "42:TEST", "LLM_BASE_URL": "http://localhost:11434/v1"}
        settings = load_settings(env, dotenv=None)
        llm = ChatCompletionsClient(settings.llm)
        dp = build_dispatcher(settings, make_connections(FakeToolClient()), llm)
        self.assertIsInstance(dp["agent"], InvestmentAgent)
        self.assertIsNone(build_dispatcher(settings, make_connections(FakeToolClient()))["agent"])
        await llm.aclose()


if __name__ == "__main__":
    unittest.main()
