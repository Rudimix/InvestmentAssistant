"""Безопасная разметка читаемых сообщений Telegram."""

from html import escape


SECTION_HEADINGS = frozenset({
    "Фундаментальный анализ", "Технический анализ", "Соответствие профилю", "Прогноз роста",
    "Риски", "Условия пересмотра", "Ограничения данных", "Причины исключений из выборки",
    "Начало периода", "Конец периода", "Подтверждённые вклады позиций",
    "Структура по типам активов", "Валюты инструментов, стоимость в валюте портфеля", "Позиции и доли",
    "Источники",
})


def message_parts(text: str, limit: int = 3500, headings=(), title: bool = True) -> list[str]:
    """Размечать после разбиения текста, сохраняя целые теги и UTF-16 лимит."""
    from .portfolio_formatting import plain_chunks, text_units

    heading_names = SECTION_HEADINGS | set(headings)
    parts, lines, size = [], [], 0
    for index, line in enumerate(text.split("\n")):
        heading = bool(line) and (line in heading_names or title and index == 0)
        chunks = list(plain_chunks(line, limit)) if line else [""]
        for chunk in chunks:
            units = text_units(chunk)
            if lines and size + units + 1 > limit:
                parts.append("\n".join(lines))
                lines, size = [], 0
            rendered = escape(chunk)
            if heading:
                rendered = f"<b>{rendered}</b>"
            elif " · /" in chunk:
                label, command = chunk.split(" · /", 1)
                rendered = escape(label) + "\n<code>/" + escape(command) + "</code>"
            elif " — " in chunk:
                label, value = chunk.split(" — ", 1)
                rendered = escape(label) + " — <b>" + escape(value) + "</b>"
            elif ": " in chunk:
                label, value = chunk.split(": ", 1)
                rendered = escape(label) + ": <b>" + escape(value) + "</b>"
            size += units + bool(lines)
            lines.append(rendered)
    if lines:
        parts.append("\n".join(lines))
    return parts


async def answer_formatted(message, text: str) -> None:
    """Отправить части сообщения с явным режимом HTML."""
    for part in message_parts(text):
        await message.answer(part, parse_mode="HTML")
