"""Кнопки навигации по сохранённым подборкам без ID в видимом тексте."""

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup


def stock_button(chat_id, run_id, action, index, text):
    data = f"stk:{chat_id}:{run_id}:{action}:{index}"
    if len(data.encode("utf-8")) > 64:
        raise ValueError("Слишком длинные данные кнопки подборки")
    return InlineKeyboardButton(text=text, callback_data=data)


def stock_buttons(chat_id, run_id, screening, page=1, candidate_index=None):
    rows = []
    candidates = screening["candidates"]
    if candidate_index is not None:
        candidate = candidates[candidate_index]
        rows.append([stock_button(chat_id, run_id, "i", candidate_index, "Записать гипотезу")])
        if candidate.get("forecast", {}).get("available"):
            rows.append([stock_button(chat_id, run_id, "o", candidate_index, "Проверить прогноз")])
    else:
        for index in range((page-1)*10, min(page*10, len(candidates))):
            rows.append([stock_button(chat_id, run_id, "c", index, "Подробнее · " + candidates[index]["entry"]["ticker"])])
    navigation = []
    if page > 1:
        navigation.append(stock_button(chat_id, run_id, "p", page-1, "Назад"))
    if page*10 < len(candidates):
        navigation.append(stock_button(chat_id, run_id, "p", page+1, "Далее"))
    if navigation:
        rows.append(navigation)
    rows.append([stock_button(chat_id, "-", "h", 0, "История")])
    return InlineKeyboardMarkup(inline_keyboard=rows)
