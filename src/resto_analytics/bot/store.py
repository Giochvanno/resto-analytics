"""Где бот держит последний загруженный отчёт и папку NEON Alisa каждого чата.

Две реализации одного протокола ReportStore: здесь — в памяти процесса (после перезапуска
всё нужно прислать заново), в sqlite_store — в базе. Обработчики работают через протокол
и не знают, какая из них стоит.
"""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
from itertools import count
from typing import Protocol, TypeVar

from resto_analytics.bot.folder import Folder, FolderReport
from resto_analytics.config import MarginBase
from resto_analytics.parsing.registry import AnyReport

_V = TypeVar("_V")
DEFAULT_MAX_CHATS = 100


@dataclass(frozen=True, slots=True)
class StoredReport:
    report_id: int
    """Номер загрузки: по нему кнопки под старыми сообщениями понимают, что отчёт уже другой."""
    report: AnyReport | FolderReport
    """Продажи, деньги или снимок папки NEON Alisa — экран бот выбирает по виду отчёта."""
    filename: str
    margin_base: MarginBase


class ReportStore(Protocol):
    def get(self, chat_id: int) -> StoredReport | None: ...

    def save(
        self,
        chat_id: int,
        report: AnyReport | FolderReport,
        filename: str,
        margin_base: MarginBase,
        data: bytes = b"",
    ) -> StoredReport:
        """Сохраняет новую загрузку и выдаёт ей номер. data — исходный файл: по нему
        хранилище в базе восстановит отчёт после перезапуска."""
        ...

    def forget(self, chat_id: int) -> None:
        """Забывает загрузку чата — например, «Сводку», когда папка изменилась."""
        ...

    def next_id(self) -> int:
        """Номер для новой папки — из того же счётчика, что и загрузки: не путаются."""
        ...

    def get_folder(self, chat_id: int) -> Folder | None:
        """Текущая папка NEON Alisa этого чата."""
        ...

    def save_folder(self, chat_id: int, folder: Folder) -> None: ...

    def discard_folder(self, chat_id: int, folder_id: int) -> None:
        """Стирает очищенную папку («Начать заново»): её файлы больше не нужны.
        Текущую папку чата не трогает. Папки прошлых месяцев так не стираются."""
        ...

    def update(self, chat_id: int, stored: StoredReport) -> None:
        """Меняет настройки уже сохранённой загрузки (номер тот же)."""
        ...


class InMemoryReportStore:
    """Последний отчёт на чат; самые давние чаты вытесняются после max_chats."""

    def __init__(self, max_chats: int = DEFAULT_MAX_CHATS) -> None:
        if max_chats < 1:
            raise ValueError("max_chats должен быть больше нуля")
        self._items: OrderedDict[int, StoredReport] = OrderedDict()
        self._folders: OrderedDict[int, Folder] = OrderedDict()
        self._max = max_chats
        self._ids = count(1)

    def get(self, chat_id: int) -> StoredReport | None:
        stored = self._items.get(chat_id)
        if stored is not None:
            self._items.move_to_end(chat_id)
        return stored

    def save(
        self,
        chat_id: int,
        report: AnyReport | FolderReport,
        filename: str,
        margin_base: MarginBase,
        data: bytes = b"",  # noqa: ARG002 — в памяти исходник не нужен
    ) -> StoredReport:
        stored = StoredReport(next(self._ids), report, filename, margin_base)
        self._items[chat_id] = stored
        self._items.move_to_end(chat_id)
        while len(self._items) > self._max:
            self._items.popitem(last=False)
        return stored

    def update(self, chat_id: int, stored: StoredReport) -> None:
        current = self._items.get(chat_id)
        if current is not None and current.report_id == stored.report_id:
            self._items[chat_id] = stored

    def forget(self, chat_id: int) -> None:
        self._items.pop(chat_id, None)

    def next_id(self) -> int:
        return next(self._ids)

    def get_folder(self, chat_id: int) -> Folder | None:
        return self._folders.get(chat_id)

    def save_folder(self, chat_id: int, folder: Folder) -> None:
        _put_limited(self._folders, chat_id, folder, self._max)

    def discard_folder(self, chat_id: int, folder_id: int) -> None:
        """В памяти лежит только текущая папка — стирать нечего."""

    def __len__(self) -> int:
        return len(self._items)


def _put_limited(items: OrderedDict[int, _V], key: int, value: _V, limit: int) -> None:
    items[key] = value
    items.move_to_end(key)
    while len(items) > limit:
        items.popitem(last=False)
