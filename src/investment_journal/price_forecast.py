"""Сценарии цены по историческим изменениям выбранной бумаги."""

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from math import exp, log

import numpy as np

from .daily_prices import daily_prices
from .forecast_training import months_later
from .models import DailyObservation


MAX_FORECAST_MONTHS = 12
METHODOLOGY = "historical-price-scenarios-v1"


class PriceForecastUnavailable(ValueError):
    """История не позволяет рассчитать сценарии."""


@dataclass(frozen=True)
class ScenarioPoint:
    day: date
    low: float
    high: float


@dataclass(frozen=True)
class PriceScenarios:
    instrument: str
    currency: str
    history: list[tuple[date, float]]
    scenarios: list[ScenarioPoint]
    samples: int

    @property
    def base(self) -> float:
        return self.history[-1][1]


def _month(day: date) -> int:
    return day.year * 12 + day.month


def _monthly_closes(series: list[DailyObservation], as_of: datetime) -> list[tuple[date, float]]:
    months = []
    previous_price = None
    previous_month = None
    cutoff_month = _month(as_of.date() - timedelta(days=1))
    for row in series:
        day, price = date.fromisoformat(row.day), float(row.close)
        month = _month(day)
        if previous_price is not None and (price / previous_price >= 2 or price / previous_price <= 0.5):
            months.clear()
        if previous_month is not None and month > previous_month + 1:
            months.clear()
        if month < cutoff_month:
            if months and month == previous_month:
                months[-1] = (day, price)
            else:
                months.append((day, price))
        previous_month, previous_price = month, price
    return months


def calculate_price_scenarios(
    instrument: str, series: list[DailyObservation], months: int, as_of: datetime,
) -> PriceScenarios:
    if not 1 <= months <= MAX_FORECAST_MONTHS:
        raise ValueError("Горизонт должен быть от 1 до 12 месяцев")
    if not series:
        raise PriceForecastUnavailable("Нет завершённых свечей по инструменту")
    last = series[-1]
    origin = datetime.fromisoformat(last.day).replace(tzinfo=timezone.utc)
    if not timedelta(0) <= as_of - origin <= timedelta(days=7):
        raise PriceForecastUnavailable("Последняя завершённая свеча старше семи дней")
    currencies = {row.currency for row in series}
    if len(currencies) != 1 or not last.currency:
        raise PriceForecastUnavailable("В истории менялась валюта котировок")

    history = _monthly_closes(series, as_of)
    samples = len(history) - months
    if samples < 24:
        raise PriceForecastUnavailable("Для выбранного горизонта нужно минимум 24 пары месячных закрытий без разрывов")
    log_prices = np.array([log(price) for _, price in history])
    base = float(last.close)
    scenarios = [ScenarioPoint(origin.date(), base, base)]
    for step in range(1, months + 1):
        changes = log_prices[step:] - log_prices[:-step]
        low, center, high = np.quantile(changes, [0.1, 0.5, 0.9])
        target = months_later(origin, step).date()
        scenarios.append(ScenarioPoint(target, base * exp(low - center), base * exp(high - center)))
    recent = [(day, price) for day, price in history[-12:] if day < origin.date()]
    return PriceScenarios(instrument, last.currency, recent + [(origin.date(), base)], scenarios, samples)


async def load_price_scenarios(market, ticker: str, months: int, as_of: datetime) -> PriceScenarios:
    instrument = await market.instrument_id(ticker)
    series, _, quality = await daily_prices(market, instrument, as_of - timedelta(days=1823), as_of)
    if quality:
        raise PriceForecastUnavailable("Т-Инвестиции вернули неполную или противоречивую историю")
    return calculate_price_scenarios(instrument, series, months, as_of)
