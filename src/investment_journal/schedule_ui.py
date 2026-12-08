"""Ответ на команду и старые кнопки отключённого расписания."""

from aiogram import F, Router
from aiogram.types import CallbackQuery, Message

SCHEDULE_DISABLED = "Автоматические отчёты отключены. Запросить отчёт можно через /analysis."


async def cmd_schedule(message: Message) -> None:
    await message.answer(SCHEDULE_DISABLED)


async def schedule_callback(query: CallbackQuery) -> None:
    message = query.message
    owner = query.data.split(":", 2)[1]
    await query.answer()
    if isinstance(message, Message) and message.chat.type == "private" and owner == str(message.chat.id) == str(query.from_user.id):
        await cmd_schedule(message)


def register_schedule_handlers(router: Router) -> None:
    router.callback_query.register(schedule_callback, F.data.startswith("schedule:"))
