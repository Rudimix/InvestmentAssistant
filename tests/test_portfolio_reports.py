"""Подготовка, форматирование и восстановление доставки отчёта."""

import asyncio
from dataclasses import replace
from datetime import timedelta
from html.parser import HTMLParser
import json
from types import SimpleNamespace
import unittest

from aiogram.exceptions import TelegramRetryAfter
from aiogram.methods import SendMessage

from _support import TEST_TOKEN, make_connections
from investment_journal.analytics import portfolio_structure
from investment_journal.models import EventBatch, InstrumentEvent
from investment_journal.portfolio_events import report_context
from investment_journal.portfolio_formatting import portfolio_report_parts, text_units
from investment_journal.portfolio_reports import PortfolioReportService, failure_details
from investment_journal.market import snapshot_from
from investment_journal.profile_metrics import analysis_profile_assessment
from test_portfolio_market import NOW, portfolio_response
from test_portfolio_sources import SourceTools
from test_analysis_models import profile
from unittest.mock import patch


def report_tools(count=2, long_news=False):
    raw = portfolio_response() | {"accountId": "2000000001"}
    news = []
    if long_news:
        news = [{"id": "long", "title": "N"*5000, "source": "test", "ts": (NOW-timedelta(hours=1)).isoformat(),
                 "instrumentId": [{"instrument": {"instrumentUid": "share", "ticker": "SHARE"}}]}]
    return SourceTools({
        "invest_get_portfolio": [raw for _ in range(count)],
        "invest_get_operations": [{"items": [], "hasNext": False} for _ in range(count)],
        "invest_get_news": [{"items": news, "hasNext": False} for _ in range(count*2)],
    })


class VisibleHtml(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.text = ""
        self.links = []

    def handle_data(self, data):
        self.text += data

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self.links.append(dict(attrs)["href"])


class ReportFormattingTests(unittest.TestCase):
    def test_limit_uses_snapshot_ticker_for_position_uuid(self):
        uid = "894f331a-910b-4c80-9abf-7c3288587d07"
        raw = portfolio_response()
        raw["positions"][0]["positionUid"] = uid
        analysis = portfolio_structure(snapshot_from(raw, 1, "account", NOW))
        context = {"profile_assessment": analysis_profile_assessment(analysis, profile())}
        report = "\n".join(portfolio_report_parts(analysis, EventBatch(), {"available": False}, context, "report-id"))
        self.assertIn("Доля позиции · SHARE · фактически 83,33 % · ограничение 25 %", report)
        self.assertNotIn(uid, report)

    def test_failure_diagnostics_stop_at_cyclic_causes(self):
        error = ValueError("private")
        error.__cause__ = error
        self.assertIn("cycle", failure_details(error))
        other = TypeError("private")
        error.__cause__ = other
        other.__cause__ = error
        self.assertIn("cycle", failure_details(error))

    def test_nested_failure_diagnostics_show_location_without_secret_messages(self):
        try:
            raise ValueError(TEST_TOKEN)
        except ValueError as error:
            details = failure_details(ExceptionGroup("private group", [ExceptionGroup("nested", [error])]))
        self.assertIn("ValueError", details)
        self.assertIn("test_portfolio_reports.py:", details)
        self.assertNotIn(TEST_TOKEN, details)
        self.assertNotIn("private group", details)

    def test_unicode_safe_split_escaped_text_and_complete_source_link(self):
        analysis = portfolio_structure(snapshot_from(portfolio_response(), 1, "account", NOW))
        title = "<b>Source</b> & " + "😀"*2000
        link = "https://example.com/source?long=" + "x"*5000 + "&name=test"
        event = InstrumentEvent("news", "news", ["share"], title, "source", url=link, published_at=NOW)
        events = EventBatch([event], found=1)
        parts = portfolio_report_parts(analysis, events, {"available": False}, report_context(analysis, events), "report-id")
        visible = []
        links = []
        for part in parts:
            parser = VisibleHtml()
            parser.feed(part)
            self.assertLessEqual(text_units(parser.text), 4096)
            visible.append(parser.text)
            links.extend(parser.links)
        self.assertGreater(len(parts), 1)
        self.assertEqual("".join(visible).count("😀"), 2000)
        self.assertIn("<b>Source</b>", "".join(visible))
        self.assertEqual(links, [link])


class ReportServiceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tools = report_tools()
        self.connections = make_connections(self.tools)
        self.now = NOW
        self.service = PortfolioReportService(self.connections, clock=lambda: self.now)
        self.sent = []

    async def asyncTearDown(self):
        self.connections.repo.close()

    async def send(self, **kwargs):
        self.sent.append(kwargs)
        return SimpleNamespace(message_id=len(self.sent))

    async def test_report_without_llm_is_complete_and_same_request_is_idempotent(self):
        run = await self.service.request(7, "message-1", self.send)
        self.assertEqual(run["state"], "delivered")
        saved = json.loads(run["payload"])
        self.assertEqual(saved["analysis"]["metrics"]["total"], "240")
        self.assertFalse(saved["explanation"]["available"])
        sent_count = len(self.sent)
        repeated = await self.service.request(7, "message-1", self.send)
        self.assertEqual(repeated["id"], run["id"])
        self.assertEqual(len(self.sent), sent_count)
        self.assertNotIn(TEST_TOKEN, json.dumps(saved))
        self.assertIn("240.00", "".join(part["text"] for part in self.sent))

    async def test_profile_and_same_account_reconnection_cancel_pending_preparation(self):
        for change in ("profile", "connection"):
            with self.subTest(change=change):
                connections = make_connections(report_tools())
                try:
                    repo = connections.repo
                    user = connections.user(7)
                    first = replace(profile(), user_id=user.id)
                    repo.save_profile(user.id, first)
                    service = PortfolioReportService(connections, clock=lambda: self.now)
                    original = service.analysis.analyze
                    started, release = asyncio.Event(), asyncio.Event()

                    async def delayed(*args, **kwargs):
                        started.set()
                        await release.wait()
                        return await original(*args, **kwargs)

                    service.analysis.analyze = delayed
                    task = asyncio.create_task(service.request(7, change, self.send))
                    await asyncio.wait_for(started.wait(), 2)
                    if change == "profile":
                        repo.save_profile(user.id, replace(first, revision=2, goal="Изменённая цель"))
                    else:
                        token, account = repo.get_credentials(user.id)
                        repo.save_credentials(user.id, token, account)
                    release.set()
                    run = await task
                    self.assertEqual(run["state"], "cancelled")
                    self.assertEqual(repo.get_parts(user.id, run["id"]), [])
                finally:
                    connections.repo.close()

    async def test_profile_change_interrupts_blocked_preparation_on_heartbeat(self):
        user = self.connections.user(7)
        first = replace(profile(), user_id=user.id)
        self.connections.repo.save_profile(user.id, first)
        started, stopped = asyncio.Event(), asyncio.Event()

        async def blocked(*args, **kwargs):
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                stopped.set()

        self.service.analysis.analyze = blocked
        original_sleep = asyncio.sleep

        async def fast_sleep(seconds):
            await original_sleep(min(seconds, 0.01))

        with patch("investment_journal.portfolio_reports.asyncio.sleep", fast_sleep):
            task = asyncio.create_task(self.service.request(7, "interrupt-profile", self.send))
            await asyncio.wait_for(started.wait(), 2)
            self.connections.repo.save_profile(user.id, replace(first, revision=2, goal="Новая цель"))
            result = await asyncio.wait_for(task, 2)
        self.assertEqual(result["state"], "cancelled")
        self.assertTrue(stopped.is_set())

    async def test_profile_revision_frozen_and_changed_before_preparation(self):
        user = self.connections.user(7)
        repo = self.connections.repo
        first = replace(profile(), user_id=user.id)
        repo.save_profile(user.id, first)
        run = repo.create_run(user.id, "2000000001", "manual", "frozen", self.now)
        self.assertEqual(run["profile_revision"], 1)
        repo.save_profile(user.id, replace(first, revision=2, goal="Новая цель"))
        result = await self.service.execute_run(run, self.send)
        self.assertEqual(result["state"], "cancelled")
        self.assertEqual(result["profile_revision"], 1)
        self.assertFalse(self.sent)

    async def test_public_source_original_link_and_freshness_in_delivered_report(self):
        from unittest.mock import AsyncMock
        event = InstrumentEvent("open", "news", ["share"], "Публикация эмитента", "Открытый источник",
                                url="https://example.org/report?section=2", published_at=self.now-timedelta(hours=1), content="Подтверждённые данные")
        events = EventBatch([event], {"issuer": "complete"}, found=1,
                             freshness={"issuer": {"name": "Эмитент", "last_success_at": self.now.isoformat(), "status": "complete"}})
        self.service.evidence = AsyncMock()
        self.service.evidence.collect.return_value = events
        run = await self.service.request(7, "public-source", self.send)
        self.assertEqual(run["state"], "delivered")
        text = "".join(part["text"] for part in self.sent)
        self.assertIn('href="https://example.org/report?section=2"', text)
        self.assertIn("последнее получение", text)
        self.service.evidence.collect.assert_awaited_once()

    async def test_profile_change_during_delivery_preserves_original_payload(self):
        user = self.connections.user(7)
        repo = self.connections.repo
        first = replace(profile(), user_id=user.id)
        repo.save_profile(user.id, first)

        async def changing_sender(**kwargs):
            result = await self.send(**kwargs)
            if len(self.sent) == 1:
                repo.save_profile(user.id, replace(first, revision=2, goal="Другая цель"))
            return result

        with patch("investment_journal.portfolio_reports.portfolio_report_parts", return_value=["first", "second"]):
            run = await self.service.request(7, "change-during-send", changing_sender)
        self.assertEqual(run["state"], "cancelled")
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(json.loads(run["payload"])["profile_revision"], 1)
        self.assertEqual(repo.get_profile(user.id, 1).goal, first.goal)
        self.assertIsNone(repo.get_profile(user.id+1, 1))

    async def test_requests_of_one_user_are_serialized(self):
        original = self.tools.call
        active = 0
        peak = 0

        async def slow_call(name, arguments=None):
            nonlocal active, peak
            if name != "invest_get_portfolio":
                return await original(name, arguments)
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(0.01)
            try:
                return await original(name, arguments)
            finally:
                active -= 1

        self.tools.call = slow_call
        results = await asyncio.gather(self.service.request(7, "first", self.send), self.service.request(7, "second", self.send))
        self.assertTrue(all(run["state"] == "delivered" for run in results))
        self.assertEqual(peak, 1)

    async def test_retry_resumes_saved_parts_without_generating_again(self):
        self.tools.responses = report_tools(long_news=True).responses
        calls = 0

        async def interrupted(**kwargs):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise TelegramRetryAfter(method=SendMessage(chat_id=7, text="part"), message="limited", retry_after=45)
            return await self.send(**kwargs)

        run = await self.service.request(7, "retry", interrupted)
        self.assertEqual(run["state"], "retry")
        parts = self.connections.repo.get_parts(run["user_id"], run["id"])
        self.assertEqual(parts[0]["state"], "sent")
        self.assertEqual(parts[1]["state"], "queued")
        self.now += timedelta(seconds=46)
        resumed = await self.service.execute_run(run, self.send)
        self.assertEqual(resumed["state"], "delivered")
        self.assertEqual(sum(name == "invest_get_portfolio" for name, _ in self.tools.calls), 1)

    async def test_unknown_send_and_cancellation_preserve_delivery_state(self):
        async def uncertain(**kwargs):
            raise TimeoutError("unconfirmed")

        run = await self.service.request(7, "unknown", uncertain)
        self.assertEqual(run["state"], "delivery_unknown")
        self.assertTrue(all(part["state"] != "sent" for part in self.connections.repo.get_parts(run["user_id"], run["id"])))
        self.assertEqual(self.connections.repo.ready_runs(self.now+timedelta(days=1)), [])

    async def test_cancelled_transport_is_unknown_and_does_not_advance_existing_baseline(self):
        first = await self.service.request(7, "first", self.send)
        self.now += timedelta(days=1)
        started = asyncio.Event()

        async def interrupted(**kwargs):
            started.set()
            await asyncio.Event().wait()

        task = asyncio.create_task(self.service.request(7, "cancelled", interrupted))
        await asyncio.wait_for(started.wait(), 2)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        last = self.connections.repo.last_run(first["user_id"])
        self.assertEqual(last["state"], "delivery_unknown")
        baseline = self.connections.repo.baseline_snapshot(first["user_id"], first["account_id"], "manual", self.now+timedelta(days=1))
        self.assertEqual(baseline.id, first["snapshot_id"])
