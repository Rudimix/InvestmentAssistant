"""Сценарии цены по историческим изменениям выбранной бумаги."""

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from math import exp, isfinite, log

import numpy as np

from .daily_prices import daily_prices
from .forecast_engines import CONTEXT_MONTHS, ForecastEngines
from .forecast_training import months_later
from .models import DailyObservation


MAX_FORECAST_MONTHS = 12
METHODOLOGY = "historical-price-scenarios-v1"


class PriceForecastUnavailable(ValueError):
    """История не позволяет рассчитать сценарии."""


@dataclass(frozen=True)
class ScenarioPoint:
    day: date
    low: float | None
    central: float
    high: float | None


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


def _price_history(series: list[DailyObservation], months: int, as_of: datetime):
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
    if any(not isfinite(float(row.close)) or float(row.close) <= 0 for row in series):
        raise PriceForecastUnavailable("В истории есть непригодная цена")
    return origin, _monthly_closes(series, as_of)


def calculate_price_scenarios(
    instrument: str, series: list[DailyObservation], months: int, as_of: datetime,
) -> PriceScenarios:
    origin, history = _price_history(series, months, as_of)
    samples = len(history) - months
    if samples < 24:
        raise PriceForecastUnavailable("Для выбранного горизонта нужно минимум 24 пары месячных закрытий без разрывов")
    log_prices = np.array([log(price) for _, price in history])
    changes_by_month = []
    for step in range(1, months + 1):
        changes = log_prices[step:] - log_prices[:-step]
        low, center, high = np.quantile(changes, [0.1, 0.5, 0.9])
        changes_by_month.append((low - center, 0, high - center))
    return _result(instrument, series[-1], origin, history, changes_by_month, samples)


def _result(instrument, last, origin, history, changes_by_month, samples) -> PriceScenarios:
    base = float(last.close)
    with_bounds = changes_by_month[0][0] is not None
    scenarios = [ScenarioPoint(origin.date(), base if with_bounds else None, base, base if with_bounds else None)]
    for step, changes in enumerate(changes_by_month, 1):
        try:
            low, central, high = (base * exp(value) if value is not None else None for value in changes)
        except OverflowError as error:
            raise PriceForecastUnavailable("Прогнозная цена выходит за допустимые числовые границы") from error
        if any(not isfinite(price) or price <= 0 for price in (low, central, high) if price is not None):
            raise PriceForecastUnavailable("Прогнозная цена непригодна")
        scenarios.append(ScenarioPoint(months_later(origin, step).date(), low, central, high))
    recent = [(day, price) for day, price in history[-12:] if day < origin.date()]
    return PriceScenarios(instrument, last.currency, recent + [(origin.date(), base)], scenarios, samples)


async def load_price_scenarios(
    market, ticker: str, months: int, as_of: datetime, model: str, engines: ForecastEngines,
) -> PriceScenarios:
    instrument = await market.instrument_id(ticker)
    series, _, quality = await daily_prices(market, instrument, as_of - timedelta(days=1823), as_of)
    if quality:
        raise PriceForecastUnavailable("Т-Инвестиции вернули неполную или противоречивую историю")
    if model == "historical":
        return calculate_price_scenarios(instrument, series, months, as_of)
    origin, history = _price_history(series, months, as_of)
    if len(history) < CONTEXT_MONTHS:
        raise PriceForecastUnavailable(f"Модели нужно {CONTEXT_MONTHS} последовательных месячных закрытия")
    anchor = log(history[-1][1])
    log_prices = [log(price) - anchor for _, price in history[-CONTEXT_MONTHS:]]
    changes = await engines.predict(model, log_prices, months)
    return _result(instrument, series[-1], origin, history, changes, CONTEXT_MONTHS)
