"""PNG с ценовой историей и сценарными границами."""

from datetime import date
from io import BytesIO
from math import ceil, floor, log10

from PIL import Image, ImageDraw, ImageFont

from .price_forecast import PriceScenarios


def forecast_chart(result: PriceScenarios) -> bytes:
    chart = Image.new("RGB", (880, 452), "#ffffff")
    draw = ImageDraw.Draw(chart)
    title = ImageFont.load_default(size=35)
    label = ImageFont.load_default(size=20)
    ink, muted = "#172941", "#516175"
    blue, amber = "#215d9c", "#a34d1c"
    first, origin, target = result.history[0][0], result.history[-1][0], result.scenarios[-1].day
    prices = [price for _, price in result.history] + [
        price for point in result.scenarios for price in (point.low, point.central, point.high)
        if price is not None
    ]
    minimum, maximum = min(prices), max(prices)
    with_bounds = result.scenarios[-1].low is not None
    span = max(maximum - minimum, maximum * 0.04)
    unit = 10 ** floor(log10(span / 4))
    step = next(unit * factor for factor in (1, 2, 2.5, 5, 10) if unit * factor >= span / 4)
    bottom = max(0, floor((minimum - span * 0.05) / step) * step)
    top = ceil((maximum + span * 0.05) / step) * step

    def x(day: date) -> float:
        return 110 + (day - first).days / (target - first).days * 700

    def y(price: float) -> float:
        return 345 - (price - bottom) / (top - bottom) * 239

    draw.text((40, 25), result.instrument, font=title, fill=ink)
    draw.text((40, 74), result.currency.upper(), font=label, fill=muted)
    for index in range(round((top - bottom) / step) + 1):
        level = bottom + step * index
        yy = y(level)
        draw.line((110, yy, 810, yy), fill="#e1e7ef", width=1)
        draw.text((99, yy), f"{level:.6g}", font=label, fill=muted, anchor="rm")
    draw.line((x(origin), 106, x(origin), 345), fill="#d2dbe5", width=2)
    if with_bounds:
        upper = [(x(point.day), y(point.high)) for point in result.scenarios]
        lower = [(x(point.day), y(point.low)) for point in result.scenarios]
        draw.polygon(upper + lower[::-1], fill="#fbe8d6")
        draw.line(upper, fill=amber, width=2, joint="curve")
        draw.line(lower, fill=amber, width=2, joint="curve")
    draw.line([(x(day), y(price)) for day, price in result.history], fill=blue, width=4, joint="curve")
    draw.line([(x(point.day), y(point.central)) for point in result.scenarios], fill=amber, width=3, joint="curve")
    yy = y(result.base)
    draw.ellipse((x(origin) - 5, yy - 5, x(origin) + 5, yy + 5), fill=blue)
    for day, anchor in ((first, "lt"), (origin, "mt"), (target, "rt")):
        draw.text((x(day), 360), day.strftime("%d.%m.%Y"), font=label, fill=muted, anchor=anchor)
    draw.line((110, 413, 138, 413), fill=blue, width=4)
    draw.text((150, 413), "Close", font=label, fill=ink, anchor="lm")
    draw.line((292, 413, 320, 413), fill=amber, width=3)
    draw.text((332, 413), "Forecast", font=label, fill=ink, anchor="lm")
    if with_bounds:
        draw.rectangle((488, 405, 516, 421), fill="#fbe8d6")
        draw.text((528, 413), "P10-P90", font=label, fill=ink, anchor="lm")
    content = BytesIO()
    chart.save(content, format="PNG")
    return content.getvalue()
