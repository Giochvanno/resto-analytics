"""Где бот держит последний загруженный отчёт каждого чата.

Сейчас — в памяти процесса: после перезапуска бота файл (и список блюд NEON Alisa)
нужно прислать заново.
Когда появится история в PostgreSQL, сюда встанет реализация на базе,
а обработчики не изменятся — они работают через протокол ReportStore.
"""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from itertools import count
from typing import Protocol, TypeVar

from resto_analytics.bot.folder import Folder, FolderReport
from resto_analytics.config import MarginBase
from resto_analytics.domain.cashbox import CashboxDetails
from resto_analytics.domain.menu import Menu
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
    ) -> StoredReport:
        """Сохраняет новую загрузку и выдаёт ей номер."""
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

    def update(self, chat_id: int, stored: StoredReport) -> None:
        """Меняет настройки уже сохранённой загрузки (номер тот же)."""
        ...

    def get_menu(self, chat_id: int) -> Menu | None:
        """Список блюд NEON Alisa, присланный в этот чат."""
        ...

    def save_menu(self, chat_id: int, menu: Menu) -> None: ...

    def get_details(self, chat_id: int) -> CashboxDetails | None:
        """Последняя выгрузка «Расходы» NEON Alisa в этом чате."""
        ...

    def save_details(self, chat_id: int, details: CashboxDetails) -> None: ...

    def remember_period(self, chat_id: int, sales: Decimal, period: tuple[date, date]) -> None:
        """Период отчёта по кассе и его продажи по отделам: по ним «Отчет по блюдам»
        (в нём дат нет) узнаёт свой период."""
        ...

    def period_for(self, chat_id: int, sales: Decimal) -> tuple[date, date] | None: ...


class InMemoryReportStore:
    """Последний отчёт на чат; самые давние чаты вытесняются после max_chats."""

    def __init__(self, max_chats: int = DEFAULT_MAX_CHATS) -> None:
        if max_chats < 1:
            raise ValueError("max_chats должен быть больше нуля")
        self._items: OrderedDict[int, StoredReport] = OrderedDict()
        self._menus: OrderedDict[int, Menu] = OrderedDict()
        self._details: OrderedDict[int, CashboxDetails] = OrderedDict()
        self._periods: OrderedDict[int, dict[Decimal, tuple[date, date]]] = OrderedDict()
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
    ) -> StoredReport:
        stored = StoredReport(next(self._ids), report, filename, margin_base)
        self._items[chat_id] = stored
        self._items.move_to_end(chat_id)
        while len(self._items) > self._max:
            self._items.popitem(last=False)
        return stored

    def update(self, chat_id: int, stored: StoredReport) -> None:
        if chat_id in self._items:
            self._items[chat_id] = stored

    def forget(self, chat_id: int) -> None:
        self._items.pop(chat_id, None)

    def next_id(self) -> int:
        return next(self._ids)

    def get_folder(self, chat_id: int) -> Folder | None:
        return self._folders.get(chat_id)

    def save_folder(self, chat_id: int, folder: Folder) -> None:
        _put_limited(self._folders, chat_id, folder, self._max)

    def get_menu(self, chat_id: int) -> Menu | None:
        return self._menus.get(chat_id)

    def save_menu(self, chat_id: int, menu: Menu) -> None:
        self._menus[chat_id] = menu
        self._menus.move_to_end(chat_id)
        while len(self._menus) > self._max:
            self._menus.popitem(last=False)

    def get_details(self, chat_id: int) -> CashboxDetails | None:
        return self._details.get(chat_id)

    def save_details(self, chat_id: int, details: CashboxDetails) -> None:
        _put_limited(self._details, chat_id, details, self._max)

    def remember_period(self, chat_id: int, sales: Decimal, period: tuple[date, date]) -> None:
        known = dict(self._periods.get(chat_id, {}))
        known[sales] = period
        while len(known) > MAX_PERIODS:
            known.pop(next(iter(known)))
        _put_limited(self._periods, chat_id, known, self._max)

    def period_for(self, chat_id: int, sales: Decimal) -> tuple[date, date] | None:
        for known, period in self._periods.get(chat_id, {}).items():
            if abs(known - sales) <= 1:
                return period
        return None

    def __len__(self) -> int:
        return len(self._items)


MAX_PERIODS = 12
"""Сколько периодов кассы помнить на чат."""


def _put_limited(items: OrderedDict[int, _V], key: int, value: _V, limit: int) -> None:
    items[key] = value
    items.move_to_end(key)
    while len(items) > limit:
        items.popitem(last=False)
