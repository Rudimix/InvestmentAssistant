"""Telegram-бот инвестиционного ассистента (aiogram 3).

Каждый пользователь подключает свой токен T-Invest API командой /connect и
работает только со своими счетами. Бот отвечает только в личных чатах.
"""

from contextlib import nullcontext
from datetime import datetime, timezone
import json

from aiogram import F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command, CommandObject, CommandStart, ExceptionTypeFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import ErrorEvent, InlineKeyboardMarkup, KeyboardButton, Message, ReplyKeyboardMarkup, ReplyKeyboardRemove

from .analytics import candle_stats
from .analysis_ui import register_analysis_handlers, start_period
from .investor_profile import register_profile_handlers
from .advice_ui import advice_links, register_advice_handlers
from .stock_ui import register_stock_handlers
from .forecast_observation import refresh_forecast, observation_lines
from .forecast_ui import register_forecast_handlers
from .connections import Connections, NotConnected, looks_like_token
from .formatting import (format_accounts, format_journal, format_portfolio, format_review, format_reviews,
                         format_stats)
from .message_formatting import answer_formatted, message_parts
from .journal import JournalError, JournalService
from .llm import InvestmentAgent, LlmError
from .market import INTERVALS
from .mcp_client import ToolError
from .models import DECISION_KINDS, DecisionDraft
from .portfolio_reports import PortfolioReportService
from .schedule_ui import cmd_schedule, register_schedule_handlers
from .report_scheduling import rule_from_dict, schedule_preview

HELP = (
    "Я веду журнал инвестиционных гипотез и беру данные из ваших Т-Инвестиций через MCP.\n\n"
    "/connect — подключить свой токен T-Invest API\n"
    "/accounts — счета; /account НОМЕР — выбрать счёт для /portfolio\n"
    "/disconnect — удалить токен из бота\n\n"
    "/price ТИКЕР — последняя цена\n"
    "/stats ТИКЕР [интервал] [свечей] — статистика по свечам (интервалы: 1m 5m 15m 1h 4h 1d 1w)\n"
    "/forecast [ТИКЕР] [месяцы] [модель] — прогноз цены с графиком на 1–12 месяцев\n"
    "/portfolio — портфель выбранного счёта\n"
    "/analysis — аналитический отчёт по выбранному счёту\n"
    "/analysis период — выбрать даты и часовой пояс\n"
    "/analysis 30 Europe/Moscow — анализ за 30 завершённых дней\n"
    "/profile — цели и ограничения портфеля\n"
    "/advice — история предложений и их основания\n"
    "/stocks — подбор акций российского бизнеса\n"
    "/schedule — частота, период анализа и разделы автоматического отчёта\n"
    "/idea — записать гипотезу (buy/sell/hold) с текущей ценой\n"
    "/journal — все записи журнала\n"
    "/review — проверить открытые гипотезы по текущим ценам\n"
    "/close НОМЕР — закрыть гипотезу по текущей цене\n"
    "/reset — забыть историю диалога\n\n"
    "Любой другой текст — вопрос ассистенту в свободной форме (если подключена LLM)."
)

NOT_CONNECTED = "Сначала подключите свой токен T-Invest API: /connect"

CONNECT_HELP = (
    "Пришлите токен T-Invest API следующим сообщением.\n\n"
    "Где взять: приложение или сайт Т-Инвестиций → Настройки → Токены T-Invest API → Создать токен.\n"
    "Выберите доступ «Только чтение»: бот не торгует, и такой токен безопаснее.\n\n"
    "Сообщение с токеном я сразу удалю, а сам токен сохраню в зашифрованном виде. "
    "Отозвать его можно в тех же настройках или командой /disconnect. Отмена — /cancel."
)

TOKEN_IN_CHAT = ("Похоже, вы прислали токен T-Invest API. Сообщение я удалил и никуда его не передавал. "
                 "Чтобы подключить токен, отправьте /connect и затем токен.")


#: Меню команд в Telegram (кнопка «/» в поле ввода).
COMMANDS = (
    ("connect", "Подключить токен T-Invest API"),
    ("forecast", "Прогноз цены по тикеру на 1–12 месяцев"),
    ("portfolio", "Портфель выбранного счёта"),
    ("analysis", "Аналитический отчёт по портфелю"),
    ("profile", "Цели и ограничения портфеля"),
    ("advice", "Предложения и их основания"),
    ("stocks", "Подбор акций российского бизнеса"),
    ("schedule", "Настроить автоматические отчёты"),
    ("price", "Последняя цена: /price SBER"),
    ("stats", "Статистика по свечам: /stats SBER 1d 30"),
    ("idea", "Записать гипотезу"),
    ("review", "Проверить открытые гипотезы"),
    ("journal", "Журнал гипотез"),
    ("close", "Закрыть гипотезу: /close 3"),
    ("accounts", "Счета и выбор счёта"),
    ("reset", "Забыть историю диалога"),
    ("disconnect", "Удалить токен из бота"),
    ("help", "Справка"),
)

#: Значения по умолчанию для «/stats ТИКЕР [интервал] [свечей]».
STATS_DEFAULTS = ["", "1d", "30"]


class IdeaForm(StatesGroup):
    kind = State()
    ticker = State()
    hypothesis = State()


class ConnectForm(StatesGroup):
    token = State()


KIND_KEYBOARD = ReplyKeyboardMarkup(
    keyboard=[[KeyboardButton(text=k) for k in DECISION_KINDS]],
    resize_keyboard=True,
    one_time_keyboard=True,
)


async def delete_quietly(message: Message) -> None:
    """Удалить сообщение пользователя; если Telegram не дал — не страшно."""
    try:
        await message.delete()
    except TelegramAPIError:
        pass


async def cmd_start(message: Message, connections: Connections) -> None:
    text = HELP if connections.is_connected(message.chat.id) else f"{HELP}\n\n{NOT_CONNECTED}"
    await message.answer(text)


async def cmd_connect(message: Message, state: FSMContext) -> None:
    await state.set_state(ConnectForm.token)
    await message.answer(CONNECT_HELP)


async def connect_token(message: Message, state: FSMContext, connections: Connections,
                        agent: InvestmentAgent | None = None, reports: PortfolioReportService | None = None) -> None:
    await delete_quietly(message)
    await state.clear()
    try:
        user = connections.user(message.chat.id)
        async with reports.settings_lock(user.id) if reports else nullcontext():
            accounts = await connections.connect(message.chat.id, message.text)
    except ToolError as exc:
        await message.answer(f"Не удалось подключить токен: {exc}.\nПопробуйте ещё раз: /connect")
        return
    if agent is not None:
        agent.reset(message.chat.id)
    lines = ["Токен подключён.", "", format_accounts(accounts, accounts[0].id)]
    if not all(a.read_only for a in accounts):
        lines += ["", "У токена есть право на сделки. Бот им не пользуется, но надёжнее выпустить "
                      "токен «Только чтение» и подключить его заново."]
    await message.answer("\n".join(lines))


async def cmd_disconnect(message: Message, connections: Connections,
                         agent: InvestmentAgent | None = None, reports: PortfolioReportService | None = None,
                         state: FSMContext | None = None) -> None:
    user = connections.user(message.chat.id)
    async with reports.settings_lock(user.id) if reports else nullcontext():
        removed = connections.disconnect(message.chat.id)
        if state is not None:
            await state.clear()
    if agent is not None:
        agent.reset(message.chat.id)
    if not removed:
        await message.answer("Токен и так не подключён.")
        return
    await message.answer("Токен удалён из бота. Журнал гипотез сохранён. "
                         "Сам токен можно отозвать в настройках Т-Инвестиций.")


async def cmd_accounts(message: Message, connections: Connections) -> None:
    try:
        async with connections.market(message.chat.id) as market:
            accounts = await market.accounts()
    except ToolError as exc:
        await message.answer(f"Не удалось получить счета: {exc}")
        return
    await answer_formatted(message, format_accounts(accounts, connections.selected_account(message.chat.id)))


async def cmd_account(message: Message, command: CommandObject, connections: Connections,
                      reports: PortfolioReportService | None = None) -> None:
    arg = (command.args or "").strip()
    if not arg.isdigit():
        await message.answer("Укажите номер счёта из /accounts: /account 2")
        return
    user = connections.user(message.chat.id)
    credentials_before = connections.repo.get_credentials(user.id)
    try:
        async with connections.market(message.chat.id) as market:
            accounts = await market.accounts()
    except ToolError as exc:
        await message.answer(f"Не удалось получить счета: {exc}")
        return
    if not 1 <= int(arg) <= len(accounts):
        await message.answer(f"Нет счёта №{arg}. Список: /accounts")
        return
    account = accounts[int(arg) - 1]
    async with reports.settings_lock(user.id) if reports else nullcontext():
        credentials_now = connections.repo.get_credentials(user.id)
        if credentials_now is None or credentials_before is None or credentials_now[0] != credentials_before[0]:
            await message.answer("Подключение изменилось. Получите список счетов заново через /accounts.")
            return
        connections.select_account(message.chat.id, account.id)
        schedule = connections.repo.get_schedule(user.id)
    text = f"Для /portfolio выбран счёт «{account.name or account.id}»."
    if schedule is not None and schedule["enabled"]:
        rule = rule_from_dict(schedule["rule"])
        now = reports.clock() if reports else datetime.now(timezone.utc)
        text += "\nАвтоматические отчёты переключены на этот счёт.\n" + schedule_preview(
            account.id, rule, now, schedule["next_run_at"], json.loads(schedule["analysis_policy"]), json.loads(schedule["sections"]))
    await message.answer(text)


async def cmd_price(message: Message, command: CommandObject, connections: Connections) -> None:
    if not command.args:
        await message.answer("Укажите тикер: /price SBER")
        return
    ticker = command.args.split()[0].upper()
    try:
        async with connections.market(message.chat.id) as market:
            price = await market.last_price(ticker)
    except ToolError as exc:
        await message.answer(f"Не удалось получить цену {ticker}: {exc}")
        return
    await message.answer(f"{ticker}: {price:g}")


def parse_stats_args(args: str | None) -> tuple[str, str, int]:
    """``"SiZ6 1h 50"`` → ``("SIZ6", "1h", 50)``; интервал и число свечей необязательны."""
    parts = (args or "").split()
    ticker, interval, bars = (parts + STATS_DEFAULTS[len(parts):])[:3]
    if not ticker:
        raise ValueError("Укажите тикер: /stats SBER 1d 30")
    if interval not in INTERVALS:
        raise ValueError(f"Интервал должен быть одним из: {', '.join(INTERVALS)}")
    if not bars.isdigit() or not 2 <= int(bars) <= 500:
        raise ValueError("Число свечей — от 2 до 500")
    return ticker.upper(), interval, int(bars)


async def cmd_stats(message: Message, command: CommandObject, connections: Connections) -> None:
    try:
        ticker, interval, bars = parse_stats_args(command.args)
    except ValueError as exc:
        await message.answer(str(exc))
        return
    try:
        async with connections.market(message.chat.id) as market:
            candles = await market.candles(ticker, interval, bars)
    except ToolError as exc:
        await message.answer(f"Не удалось получить свечи {ticker}: {exc}")
        return
    if len(candles) < 2:
        await message.answer(f"Недостаточно свечей по {ticker}")
        return
    await answer_formatted(message, format_stats(ticker, interval, candle_stats(candles), len(candles)))


async def cmd_portfolio(message: Message, connections: Connections) -> None:
    try:
        async with connections.market(message.chat.id) as market:
            portfolio = await market.portfolio()
    except ToolError as exc:
        await message.answer(f"Не удалось получить портфель: {exc}")
        return
    await answer_formatted(message, "Портфель\n\n" + format_portfolio(portfolio))


async def cmd_analysis(message: Message, connections: Connections, reports: PortfolioReportService,
                       state: FSMContext, command: CommandObject) -> None:
    """Сформировать сохраняемый отчёт с текущими данными, событиями и доступным объяснением AI."""
    if not connections.is_connected(message.chat.id):
        raise NotConnected
    if command.args:
        await start_period(message, state, connections, reports, command.args)
        return
    await state.clear()
    await message.answer("Готовлю анализ выбранного счёта. Это может занять некоторое время.\n"
                         "Для выбора исторического периода используйте /analysis период.")
    try:
        run = await reports.request(message.chat.id, str(message.message_id), message.bot.send_message)
    except ToolError:
        await message.answer("Анализ временно недоступен. Повторите /analysis позже.")
        return
    states = {
        "retry": "Источник или доставка временно недоступны. Повтор запланирован автоматически.",
        "failed": "Не удалось подготовить или доставить отчёт. Повторите /analysis позже.",
        "cancelled": "Счёт, подключение или профиль изменились во время анализа. Повторите /analysis.",
        "delivery_unknown": "Исход доставки отчёта неизвестен. Новый отчёт можно запросить через /analysis.",
        "queued": "Запрос сохранён и ожидает завершения предыдущего отчёта.",
    }
    if run["state"] in states:
        await message.answer(states[run["state"]])


async def cmd_idea(message: Message, state: FSMContext, connections: Connections) -> None:
    if not connections.is_connected(message.chat.id):
        raise NotConnected
    await state.clear()
    await state.set_state(IdeaForm.kind)
    await message.answer("Какое решение? buy, sell или hold", reply_markup=KIND_KEYBOARD)


async def cmd_cancel(message: Message, state: FSMContext) -> None:
    await state.clear()
    await message.answer("Отменено.", reply_markup=ReplyKeyboardRemove())


async def idea_kind(message: Message, state: FSMContext) -> None:
    kind = message.text.strip().lower()
    if kind not in DECISION_KINDS:
        await message.answer("Выберите buy, sell или hold", reply_markup=KIND_KEYBOARD)
        return
    await state.update_data(kind=kind)
    source = (await state.get_data()).get("advice_source", {})
    if source.get("source_kind") == "screening":
        await state.update_data(ticker=source["ticker"])
        await state.set_state(IdeaForm.hypothesis)
        await message.answer(f"Опишите собственную гипотезу по {source['ticker']}.", reply_markup=ReplyKeyboardRemove())
        return
    await state.set_state(IdeaForm.ticker)
    await message.answer("Тикер инструмента?", reply_markup=ReplyKeyboardRemove())


async def idea_ticker(message: Message, state: FSMContext) -> None:
    ticker = message.text.strip().upper()
    if not ticker.isalnum():
        await message.answer("Тикер должен состоять из букв и цифр")
        return
    await state.update_data(ticker=ticker)
    await state.set_state(IdeaForm.hypothesis)
    await message.answer("Опишите гипотезу: почему вы ожидаете такое движение?")


async def idea_hypothesis(message: Message, state: FSMContext, connections: Connections) -> None:
    data = await state.get_data()
    user = connections.user(message.chat.id)
    draft = DecisionDraft(user.id, data["kind"], data["ticker"], message.text.strip())
    try:
        JournalService.validate(draft)
    except JournalError as exc:
        await message.answer(str(exc))
        return
    source = data.get("advice_source")
    if not source:
        await state.clear()
    try:
        async with connections.journal(message.chat.id) as journal:
            decision = await journal.record(draft, source)
    except (ToolError, JournalError) as exc:
        await message.answer(f"Не удалось получить цену {draft.ticker}: {exc}. Гипотеза не сохранена.")
        return
    await state.clear()
    await message.answer(f"Записано #{decision.id}: {decision.kind} {decision.ticker} по {decision.entry_price:g}")


async def cmd_journal(message: Message, connections: Connections) -> None:
    user = connections.user(message.chat.id)
    decisions = connections.repo.list_decisions(user.id)
    entries = []
    if connections.is_connected(message.chat.id):
        account = connections.selected_account(message.chat.id)
        entries = [(f"Основания гипотезы #{decision.id}", source["id"]) for decision in decisions
                   for source in connections.repo.hypothesis_sources(user.id, account, decision.id) if source["kind"] == "advice"]
    parts = message_parts("Журнал гипотез\n\n" + format_journal(decisions))
    markup = advice_links(message.chat.id, entries)
    rows = list(markup.inline_keyboard) if markup else []
    if connections.is_connected(message.chat.id):
        for decision in decisions:
            for source in connections.repo.hypothesis_sources(user.id, account, decision.id):
                if source["kind"] == "screening":
                    from .stock_navigation import stock_button
                    run = connections.repo.screening_run(user.id, account, source["id"])
                    if run:
                        screening = json.loads(run["payload"])["screening"]
                        ticker = source["proof"]["candidate"]["entry"]["ticker"]
                        candidate_index = next(index for index, candidate in enumerate(screening["candidates"])
                                               if candidate["entry"]["ticker"] == ticker)
                        rows.append([stock_button(message.chat.id, run["id"], "c", candidate_index,
                                                  f"Основания гипотезы #{decision.id} · {ticker}")])
    for index, text in enumerate(parts):
        await message.answer(text, parse_mode="HTML", reply_markup=InlineKeyboardMarkup(inline_keyboard=rows)
                             if rows and index == len(parts)-1 else None)


async def cmd_review(message: Message, connections: Connections, reports: PortfolioReportService | None = None) -> None:
    user = connections.user(message.chat.id)
    try:
        async with connections.journal(message.chat.id) as journal:
            reviews = await journal.review(user)
    except ToolError as exc:
        await message.answer(f"Не удалось получить цены: {exc}")
        return
    await answer_formatted(message, "Проверка гипотез\n\n" + format_reviews(reviews))
    if reports:
        account = connections.selected_account(message.chat.id)
        forecast_ids = set()
        for review in reviews:
            for source in connections.repo.hypothesis_sources(user.id, account, review.decision.id):
                forecast = source["proof"].get("candidate", {}).get("forecast", {})
                if forecast.get("available"):
                    forecast_ids.add(forecast["forecast"]["id"])
        if forecast_ids:
            async with connections.market(message.chat.id) as market:
                for forecast_id in sorted(forecast_ids):
                    try:
                        observation = await refresh_forecast(connections.repo, market, reports.screening.forecasts,
                            user.id, account, forecast_id, reports.clock())
                        await message.answer("\n".join(observation_lines(observation)))
                    except (ToolError, ValueError):
                        await message.answer("Наблюдение связанного прогноза временно недоступно.")


async def cmd_close(message: Message, command: CommandObject, connections: Connections) -> None:
    arg = (command.args or "").strip().lstrip("#")
    if not arg.isdigit():
        await message.answer("Укажите номер записи: /close 3")
        return
    user = connections.user(message.chat.id)
    try:
        async with connections.journal(message.chat.id) as journal:
            review = await journal.close(user, int(arg))
    except (JournalError, ToolError) as exc:
        await message.answer(str(exc))
        return
    await message.answer("Закрыто.\n" + format_review(review))


async def cmd_reset(message: Message, agent: InvestmentAgent | None = None) -> None:
    if agent is not None:
        agent.reset(message.chat.id)
    await message.answer("История диалога очищена.")


async def free_text(message: Message, connections: Connections, agent: InvestmentAgent | None = None) -> None:
    if looks_like_token(message.text):
        # токен не должен уйти ни в историю диалога, ни к LLM-провайдеру
        await delete_quietly(message)
        await message.answer(TOKEN_IN_CHAT)
        return
    if agent is None:
        await message.answer("Свободный диалог не настроен (нет LLM_API_KEY / LLM_BASE_URL).\n\n" + HELP)
        return
    try:
        async with connections.journal(message.chat.id) as journal:
            answer = await agent.ask(message.chat.id, message.text, journal)
    except (LlmError, ToolError) as exc:
        await message.answer(f"Ассистент недоступен: {exc}")
        return
    await message.answer(answer[:4000])


async def on_not_connected(event: ErrorEvent) -> None:
    """Команде нужен токен, а пользователь его ещё не подключил."""
    message = event.update.message
    if message is not None:
        detail = str(event.exception)
        await message.answer(f"{detail}.\n{NOT_CONNECTED}" if detail else NOT_CONNECTED)


#: Порядок важен: команды раньше шагов диалогов /connect и /idea, свободный текст — последним.
HANDLERS = (
    (cmd_start, (CommandStart(),)),
    (cmd_start, (Command("help"),)),
    (cmd_connect, (Command("connect"),)),
    (cmd_disconnect, (Command("disconnect"),)),
    (cmd_accounts, (Command("accounts"),)),
    (cmd_account, (Command("account"),)),
    (cmd_price, (Command("price"),)),
    (cmd_stats, (Command("stats"),)),
    (cmd_portfolio, (Command("portfolio"),)),
    (cmd_analysis, (Command("analysis"),)),
    (cmd_schedule, (Command("schedule"),)),
    (cmd_idea, (Command("idea"),)),
    (cmd_cancel, (Command("cancel"),)),
    (cmd_journal, (Command("journal"),)),
    (cmd_review, (Command("review"),)),
    (cmd_close, (Command("close"),)),
    (cmd_reset, (Command("reset"),)),
    (connect_token, (ConnectForm.token, F.text)),
    (idea_kind, (IdeaForm.kind, F.text)),
    (idea_ticker, (IdeaForm.ticker, F.text)),
    (idea_hypothesis, (IdeaForm.hypothesis, F.text)),
    (free_text, (F.text,)),
)


def create_router() -> Router:
    """Новый Router со всеми обработчиками (Router можно подключить только к одному Dispatcher)."""
    router = Router(name="assistant")
    # у каждого пользователя свой токен и журнал: в группах бот молчит
    router.message.filter(F.chat.type == "private")
    register_advice_handlers(router)
    register_profile_handlers(router)
    register_stock_handlers(router)
    for handler, filters in HANDLERS[:-1]:
        router.message.register(handler, *filters)
    register_schedule_handlers(router)
    register_analysis_handlers(router)
    register_forecast_handlers(router)
    fallback, filters = HANDLERS[-1]
    router.message.register(fallback, *filters)
    router.errors.register(on_not_connected, ExceptionTypeFilter(NotConnected))
    return router
