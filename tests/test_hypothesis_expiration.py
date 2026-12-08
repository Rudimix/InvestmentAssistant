"""Срок гипотезы, цена закрытия, перезапуск и повтор при недоступности источника."""

import asyncio
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock

from aiogram.exceptions import TelegramForbiddenError
from aiogram.methods import SendMessage

from _support import FakeOpener, TEST_KEY, TEST_TOKEN, value
from investment_journal.config import McpSettings
from investment_journal.connections import Connections, TokenCipher
from investment_journal.formatting import format_journal
from investment_journal.hypothesis_expiration import HypothesisExpiryWorker
from investment_journal.models import DecisionDraft
from investment_journal.storage import JournalRepository
from test_portfolio_sources import SourceTools

DEADLINE = datetime(2026, 11, 16, 11, tzinfo=timezone.utc)
MINUTE = timedelta(minutes=1)


def candle(close_at, price, complete=True):
    return {"time": (close_at - MINUTE).isoformat(), "close": value(price), "isComplete": complete}


class HypothesisExpirationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "journal.db"
        self.repo = JournalRepository(self.path)
        self.addCleanup(lambda: self.repo.close())
        self.user = self.repo.get_or_create_user(7)
        self.cipher = TokenCipher(TEST_KEY)
        self.repo.save_credentials(self.user.id, self.cipher.encrypt(TEST_TOKEN), "test-account")
        self.now = DEADLINE
        self.send = AsyncMock()

    def decision(self, kind="buy", deadline=DEADLINE):
        return self.repo.add_decision(DecisionDraft(self.user.id, kind, "SIZ6", "Тестовая гипотеза", deadline),
                                      100, DEADLINE - timedelta(hours=4))

    def worker(self, responses):
        tools = SourceTools({"invest_get_candles": responses})
        connections = Connections(self.repo, self.cipher, McpSettings(), FakeOpener(tools))
        return HypothesisExpiryWorker(connections, self.send, clock=lambda: self.now), tools

    async def test_reopened_database_uses_historical_price_and_notifies_only_its_owner_once(self):
        target = self.decision()
        future = self.decision(deadline=DEADLINE + timedelta(days=1))
        legacy = self.decision(deadline=None)
        self.repo.close()
        self.repo = JournalRepository(self.path)
        worker, tools = self.worker([{"candles": [candle(DEADLINE + MINUTE, 50), candle(DEADLINE, 102),
                                                   candle(DEADLINE - MINUTE, 99)]}])
        self.now = DEADLINE - timedelta(seconds=1)
        await worker.tick()
        self.assertEqual(tools.calls, [])
        self.now = DEADLINE + timedelta(hours=2)
        await worker.tick()
        await worker.tick()
        closed = self.repo.get_decision(self.user.id, target.id)
        self.assertEqual((closed.closed_at, closed.exit_price, closed.exit_price_at), (self.now, 102, DEADLINE))
        self.assertTrue(self.repo.get_decision(self.user.id, future.id).is_open)
        self.assertTrue(self.repo.get_decision(self.user.id, legacy.id).is_open)
        self.assertEqual(tools.calls[-1][1]["to"], DEADLINE.isoformat())
        self.assertFalse(any(name == "invest_get_market_values" for name, _ in tools.calls))
        self.send.assert_awaited_once()
        self.assertEqual(self.send.await_args.kwargs["chat_id"], 7)
        self.assertIn("Гипотеза подтвердилась", self.send.await_args.kwargs["text"])
        self.assertIn("16.11.2026 14:00 МСК", format_journal([closed]))

    async def test_retry_respects_deadline_and_can_use_an_earlier_trading_day(self):
        target = self.decision("sell")
        previous_day = DEADLINE - timedelta(days=1, hours=2)
        worker, tools = self.worker([{"candles": [candle(DEADLINE, 105, complete=False)]}, {"candles": []},
                                     {"candles": [candle(previous_day, 105)]}])
        await worker.tick()
        self.assertTrue(self.repo.get_decision(self.user.id, target.id).is_open)
        self.assertIn("ожидаем итоговую цену", format_journal([target]))
        self.now += timedelta(minutes=4)
        await worker.tick()
        self.assertEqual(sum(name == "invest_get_candles" for name, _ in tools.calls), 1)
        self.now += MINUTE
        await worker.tick()
        closed = self.repo.get_decision(self.user.id, target.id)
        self.assertEqual(closed.exit_price_at, previous_day)
        self.assertIn("Гипотеза не подтвердилась", self.send.await_args.kwargs["text"])

    async def test_concurrent_checks_persist_one_result_even_if_telegram_fails(self):
        target = self.decision("hold")
        response = {"candles": [candle(DEADLINE, 101)]}
        left, _ = self.worker([response])
        right, _ = self.worker([response])
        self.send.side_effect = TelegramForbiddenError(SendMessage(chat_id=7, text="test"), "blocked")
        with self.assertLogs("investment_journal.hypothesis_expiration", level="WARNING"):
            await asyncio.gather(left.tick(), right.tick())
        self.send.assert_awaited_once()
        saved = self.repo.get_decision(self.user.id, target.id)
        self.assertFalse(saved.is_open)
        self.assertIn("Гипотеза подтвердилась", format_journal([saved]))

    def test_manual_close_must_win_before_deadline(self):
        early = self.decision()
        overdue = self.decision()
        self.assertIsNotNone(self.repo.close_decision(early, 99, DEADLINE - MINUTE))
        self.assertIsNone(self.repo.close_decision(early, 101, DEADLINE, exit_price_at=DEADLINE))
        self.assertIsNone(self.repo.close_decision(overdue, 102, DEADLINE))
        with closing(JournalRepository(self.path)) as second:
            self.assertEqual([d.id for d in second.due_decisions(DEADLINE)], [overdue.id])
