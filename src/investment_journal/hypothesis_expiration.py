"""Закрытие просроченных гипотез по исторической цене."""

import asyncio
from contextlib import suppress
from datetime import datetime, timedelta, timezone
import logging

from aiogram.exceptions import TelegramAPIError

from .analytics import review_decision
from .connections import Connections, NotConnected
from .formatting import format_review, hypothesis_time
from .mcp_client import ToolError
from .models import Decision

logger = logging.getLogger(__name__)


class HypothesisExpiryWorker:
    def __init__(self, connections: Connections, send, clock=None):
        self.connections = connections
        self.repo = connections.repo
        self.send = send
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self._task: asyncio.Task | None = None

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    async def _loop(self) -> None:
        while True:
            try:
                await self.tick()
            except Exception as exc:
                logger.warning("Hypothesis expiry tick failed (%s)", type(exc).__name__)
            await asyncio.sleep(5)

    async def tick(self) -> None:
        due = self.repo.due_decisions(self.clock(), limit=4)
        async with asyncio.TaskGroup() as jobs:
            for decision in due:
                jobs.create_task(self._expire(decision))

    async def _expire(self, decision: Decision) -> None:
        user = self.repo.get_user(decision.user_id)
        if user is None:
            return
        try:
            async with self.connections.market(user.chat_id) as market:
                price, price_at = await market.price_at_deadline(decision.ticker, decision.expires_at)
        except (ToolError, NotConnected):
            self.repo.defer_expiration(decision, self.clock() + timedelta(minutes=5))
            return
        closed = self.repo.close_decision(decision, price, self.clock(), exit_price_at=price_at)
        if closed is None:
            return
        text = ("Срок гипотезы истёк\n" + format_review(review_decision(closed, price))
                + f"\nСрок окончания · {hypothesis_time(closed.expires_at)}"
                + f"\nЦена по свече на {hypothesis_time(price_at)}")
        try:
            await self.send(chat_id=user.chat_id, text=text)
        except TelegramAPIError as exc:
            logger.warning("Hypothesis %s notice failed (%s)", decision.id, type(exc).__name__)
