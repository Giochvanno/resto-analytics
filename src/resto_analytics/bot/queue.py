"""Файлы одного чата — строго по очереди, в порядке прихода.

Пачку файлов Telegram присылает отдельными сообщениями, а aiogram обрабатывает их
одновременно. Без очереди «Расходы» из той же пачки могли разобраться раньше кассы,
и бот просил прислать кассу, которую ему только что прислали.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any

from aiogram import BaseMiddleware
from aiogram.types import Message, TelegramObject


@dataclass
class _Slot:
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    users: int = 0


class ChatQueue:
    """Очередь на чат. asyncio.Lock отдаёт себя ждущим в порядке очереди."""

    def __init__(self) -> None:
        self._slots: dict[int, _Slot] = {}

    @asynccontextmanager
    async def turn(self, chat_id: int) -> AsyncIterator[None]:
        slot = self._slots.setdefault(chat_id, _Slot())
        slot.users += 1
        try:
            async with slot.lock:
                yield
        finally:
            slot.users -= 1
            if slot.users == 0:  # никто не ждёт — не копим замки по чатам
                del self._slots[chat_id]

    def __len__(self) -> int:
        return len(self._slots)


Handler = Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]]


class FileQueueMiddleware(BaseMiddleware):
    """Ставит файл в очередь чата до фильтров и обработчика.

    Место в очереди надо занять как можно раньше: синхронные фильтры вроде F.document
    aiogram проверяет в пуле потоков, и после них порядок сообщений уже случайный.
    """

    def __init__(self, queue: ChatQueue | None = None) -> None:
        self._queue = queue if queue is not None else ChatQueue()

    async def __call__(self, handler: Handler, event: TelegramObject, data: dict[str, Any]) -> Any:
        if not isinstance(event, Message) or event.document is None:
            return await handler(event, data)
        async with self._queue.turn(event.chat.id):
            return await handler(event, data)
