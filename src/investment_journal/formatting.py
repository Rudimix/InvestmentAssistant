"""Тексты сообщений бота."""

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from .analytics import CandleStats, DecisionReview, review_decision
from .models import Account, Decision, Portfolio, Position

KIND_LABELS = {"buy": "Покупка", "sell": "Продажа", "hold": "Удержание"}
VERDICT_LABELS = {
    "confirmed": "✅ подтверждается",
    "refuted": "❌ не подтверждается",
    "pending": "⏳ пока рано судить",
}
PROVISIONAL_VERDICT_LABELS = {"confirmed": "🟢 пока оправдывается", "refuted": "🟡 пока не оправдывается"}
FINAL_VERDICT_LABELS = {"confirmed": "✅ Гипотеза подтвердилась", "refuted": "❌ Гипотеза не подтвердилась"}
MOSCOW = ZoneInfo("Europe/Moscow")
TREND_LABELS = {"up": "восходящий", "down": "нисходящий", "flat": "боковой"}
ACCOUNT_TYPES = {
    "ACCOUNT_TYPE_TINKOFF": "брокерский",
    "ACCOUNT_TYPE_TINKOFF_IIS": "ИИС",
    "ACCOUNT_TYPE_INVEST_BOX": "инвесткопилка",
    "ACCOUNT_TYPE_INVEST_FUND": "фонд",
}


def money(value: float, currency: str = "rub") -> str:
    symbol = {"rub": "₽", "usd": "$", "eur": "€"}.get(currency.lower(), currency.upper())
    return f"{value:,.2f}".replace(",", " ") + f" {symbol}"


def signed_pct(value: float) -> str:
    return f"{value:+.2f}%"


def hypothesis_time(value: datetime) -> str:
    return f"{value.astimezone(MOSCOW):%d.%m.%Y %H:%M} МСК"


def format_decision(d: Decision, *, status: str | None = None) -> str:
    if status is None:
        if not d.is_open:
            status = f"закрыто по {d.exit_price:g}"
        elif d.is_overdue(datetime.now(timezone.utc)):
            status = "срок истёк, ожидаем итоговую цену"
        else:
            status = "открыто"
    text = (
        f"#{d.id} {KIND_LABELS.get(d.kind, d.kind)} {d.ticker} по {d.entry_price:g} "
        f"({d.created_at:%d.%m.%Y}, {status})\n«{d.hypothesis}»"
    )
    if d.expires_at is not None:
        text += f"\nСрок окончания · {hypothesis_time(d.expires_at)}"
    if not d.is_open:
        text += f"\n{FINAL_VERDICT_LABELS[review_decision(d, d.exit_price).verdict]}"
    if d.exit_price_at is not None:
        text += f"\nЦена по свече на {hypothesis_time(d.exit_price_at)}"
    return text


def format_journal(decisions: list[Decision]) -> str:
    if not decisions:
        return "Журнал пуст. Добавьте гипотезу командой /idea."
    return "\n\n".join(format_decision(d) for d in decisions)


def format_open_hypotheses(decisions: list[Decision], reviews: dict[int, DecisionReview]) -> str:
    if not decisions:
        return "Открытых гипотез нет\n\nДобавьте гипотезу через /idea."

    now = datetime.now(timezone.utc)
    waiting = 0
    entries = []
    for decision in sorted(decisions, key=lambda d: (d.expires_at is None, d.expires_at, d.id)):
        review = reviews.get(decision.id)
        if decision.is_overdue(now):
            status = "⏳ ждёт итоговую цену"
            waiting += 1
            review = None
        elif review is None:
            status = "⚪ текущая цена недоступна"
        else:
            status = PROVISIONAL_VERDICT_LABELS[review.verdict]
        entry = format_decision(decision, status=status)
        if review is not None:
            entry += f"\nТекущая цена · {review.price:g} ({signed_pct(review.change_pct)})"
        if decision.expires_at is None:
            entry += "\nСрок не задан"
        entries.append(entry)
    totals = f"Всего {len(decisions)} · Ожидают итоговую цену {waiting}"
    return "\n\n".join(("Открытые гипотезы", totals, *entries))


def format_review(r: DecisionReview) -> str:
    d = r.decision
    labels = VERDICT_LABELS if d.is_open else FINAL_VERDICT_LABELS
    return (
        f"#{d.id} {KIND_LABELS.get(d.kind, d.kind)} {d.ticker}: {d.entry_price:g} → {r.price:g} "
        f"({signed_pct(r.change_pct)})\n{labels[r.verdict]}"
    )


def format_reviews(reviews: list[DecisionReview]) -> str:
    if not reviews:
        return "Открытых гипотез нет."
    confirmed = sum(1 for r in reviews if r.verdict == "confirmed")
    refuted = sum(1 for r in reviews if r.verdict == "refuted")
    body = "\n\n".join(format_review(r) for r in reviews)
    return f"{body}\n\nИтого: подтверждается {confirmed}, не подтверждается {refuted}, всего {len(reviews)}."


def format_portfolio(p: Portfolio) -> str:
    lines = [
        f"Стоимость портфеля: {money(p.total)}",
        f"Свободные деньги: {money(p.cash)}",
        f"Нереализованный результат: {money(p.unrealized_pnl)}",
    ]
    if p.positions:
        lines.append("")
        lines.extend(format_position(pos) for pos in p.positions)
    return "\n".join(lines)


def format_position(pos: Position) -> str:
    """Строка позиции; поля, которых нет в ответе сервера, не выводятся."""
    kind = f" ({pos.instrument_type})" if pos.instrument_type else ""
    parts = [f"{pos.quantity:g} шт.", f"средняя {pos.average_price:g}"]
    if pos.current_price:
        parts += [f"текущая {pos.current_price:g}", f"результат {money(pos.expected_yield, pos.currency)}"]
    return f"• {pos.ticker}{kind}: " + ", ".join(parts)


def format_accounts(accounts: list[Account], selected_id: str = "") -> str:
    """Нумерованный список счетов; выбранный для /portfolio помечен."""
    if not accounts:
        return "Открытых брокерских счетов нет."
    lines = ["Счета:"]
    lines += [f"{n}. {format_account(a)}" + (" ← выбран" if a.id == selected_id else "")
              for n, a in enumerate(accounts, 1)]
    if len(accounts) > 1:
        lines += ["", "Выбрать другой счёт: /account НОМЕР"]
    return "\n".join(lines)


def format_account(account: Account) -> str:
    """«ИИС (только чтение)», «Брокерский счёт (брокерский)»; без названия — тип или номер."""
    kind = ACCOUNT_TYPES.get(account.type, "")
    title = account.name or kind or account.id
    details = [x for x in (kind if kind != title else "", "только чтение" if account.read_only else "") if x]
    return f"{title} ({', '.join(details)})" if details else title


def format_stats(ticker: str, interval: str, s: CandleStats, bars: int) -> str:
    return (
        f"{ticker.upper()}, {bars} свечей {interval}\n"
        f"Цена: {s.first:g} → {s.last:g} ({signed_pct(s.change_pct)})\n"
        f"Максимум / минимум: {s.high:g} / {s.low:g}\n"
        f"Средняя (SMA): {s.sma:.2f}\n"
        f"Волатильность: {s.volatility_pct:.2f}% за свечу\n"
        f"Макс. просадка: {s.max_drawdown_pct:.2f}%\n"
        f"Тренд: {TREND_LABELS[s.trend]}"
    )
