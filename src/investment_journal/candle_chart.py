"""Свечи OHLC и торговый объём с общей шкалой дат."""

from datetime import datetime, timezone
from io import BytesIO
from math import ceil, floor, isfinite, log10

from PIL import Image, ImageDraw, ImageFont

from .models import Candle


def _time_label(candle: Candle, interval: str, index: int) -> str:
    try:
        at = datetime.fromisoformat(candle.time)
    except ValueError:
        return f"#{index + 1}"
    if at.tzinfo is not None:
        at = at.astimezone(timezone.utc)
    return at.strftime("%d.%m.%Y" if interval in {"1d", "1w"} else "%d.%m %H:%M")


def candle_chart(ticker: str, interval: str, candles: list[Candle], sma: float) -> bytes:
    """Построить PNG по всем свечам, использованным в статистике."""
    for candle in candles:
        prices = (candle.open, candle.high, candle.low, candle.close)
        if (not all(map(isfinite, prices)) or not candle.low <= min(candle.open, candle.close)
                <= max(candle.open, candle.close) <= candle.high or candle.volume < 0):
            raise ValueError("Непригодные OHLC или объём")

    lowest = min(candle.low for candle in candles)
    highest = max(candle.high for candle in candles)
    span = max(highest - lowest, abs(highest) * 0.0001, 0.000001)
    raw_step = span / 4
    order = 10 ** floor(log10(raw_step))
    step = next(order * multiplier for multiplier in (1, 2, 2.5, 5, 10) if order * multiplier >= raw_step)
    bottom = floor((lowest - span * .07) / step) * step
    top = ceil((highest + span * .07) / step) * step

    chart = Image.new("RGB", (1180, 680), "#ffffff")
    draw = ImageDraw.Draw(chart)
    title = ImageFont.load_default(size=40)
    label = ImageFont.load_default(size=21)
    ink, muted, grid = "#172941", "#516175", "#e1e7ef"
    up, down, mean = "#14746b", "#ad4937", "#4356a3"
    left, right, price_top, price_bottom = 132, 1128, 151, 429
    volume_top, volume_bottom = 480, 586
    spacing = (right - left) / len(candles)
    half_body = min(12, max(0, floor(spacing * .27)))

    def x(index: int) -> int:
        return round(left + (index + .5) * spacing)

    def price_y(price: float) -> int:
        return round(price_bottom - (price - bottom) / (top - bottom) * (price_bottom - price_top))

    draw.text((40, 29), ticker[:38], font=title, fill=ink)
    draw.text((42, 87), f"{len(candles)} candles  |  {interval}", font=label, fill=muted)
    draw.text((right, 87), f"SMA  {sma:.8g}", font=label, fill=mean, anchor="rt")
    draw.text((left, 119), "Price", font=label, fill=muted)
    draw.text((left, 445), "Volume (lots)", font=label, fill=muted)

    for index in range(round((top - bottom) / step) + 1):
        price = bottom + step * index
        yy = price_y(price)
        draw.line((left, yy, right, yy), fill=grid, width=1)
        draw.text((left - 12, yy), f"{price:.8g}", font=label, fill=muted, anchor="rm")
    sma_y = price_y(sma)
    for start in range(left, right, 14):
        draw.line((start, sma_y, min(start + 7, right), sma_y), fill=mean, width=2)

    max_volume = max(candle.volume for candle in candles)
    for fraction in (0, 0.5, 1) if max_volume else (0,):
        yy = round(volume_bottom - fraction * (volume_bottom - volume_top))
        draw.line((left, yy, right, yy), fill=grid, width=1)
        draw.text((left - 12, yy), f"{max_volume * fraction:,.0f}", font=label, fill=muted, anchor="rm")

    for index, candle in enumerate(candles):
        xx = x(index)
        rising = candle.close >= candle.open
        color = up if rising else down
        draw.line((xx, price_y(candle.high), xx, price_y(candle.low)), fill=color, width=1)
        body_top = price_y(max(candle.open, candle.close))
        body_bottom = price_y(min(candle.open, candle.close))
        draw.rectangle((xx - half_body, body_top, xx + half_body, max(body_top + 1, body_bottom)),
                       fill="#e1f3ef" if rising else color, outline=color)
        if candle.volume:
            height = max(1, round(candle.volume / max_volume * (volume_bottom - volume_top)))
            draw.rectangle((xx - half_body, volume_bottom - height, xx + half_body, volume_bottom - 1), fill=color)

    last = len(candles) - 1
    ticks = sorted({round(last * slot / 4) for slot in range(5)})
    for index in ticks:
        at = _time_label(candles[index], interval, index)
        anchor = "lt" if index == 0 else "rt" if index == last else "mt"
        draw.text((x(index), 602), at, font=label, fill=muted, anchor=anchor)
    if interval not in {"1d", "1w"}:
        draw.text((right, 638), "UTC", font=label, fill=muted, anchor="rt")
    content = BytesIO()
    chart.save(content, format="PNG")
    return content.getvalue()
