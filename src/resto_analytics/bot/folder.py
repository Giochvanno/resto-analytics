"""Папка NEON Alisa: файлы одного ресторана за один период.

Отчёты и дополнения складываются в папку в любом порядке, а считается всё один раз —
по кнопке «Сводка». Поэтому результат не зависит от того, какой файл пришёл первым:
«Отчет по блюдам» берёт период у кассы из той же папки, когда бы она ни пришла.

Папка неизменяема: каждое действие возвращает новую. Так её проще хранить и сравнивать,
а позже — класть в базу (для этого рядом с разобранным документом лежит исходный файл).
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import date
from decimal import Decimal
from enum import StrEnum

from resto_analytics.bot import format as fmt
from resto_analytics.config import SummaryConfig
from resto_analytics.domain.cashbox import CashboxDetails, CashboxReport
from resto_analytics.domain.cashflow import Direction
from resto_analytics.domain.menu import Menu, fold_name
from resto_analytics.domain.models import ReportMeta, SalesReport
from resto_analytics.parsing.registry import ALISA
from resto_analytics.reports.cashbox import build_cashbox_summary, usable_details
from resto_analytics.reports.menu_join import apply_menu, needs_menu

MAX_SKIPPED = 5
"""Сколько ненужных файлов («Приходы» и т. п.) показывать в карточке."""


class FileRole(StrEnum):
    CASHBOX = "cashbox"
    DISHES = "dishes"
    MENU = "menu"
    EXPENSES = "expenses"


@dataclass(frozen=True, slots=True)
class RoleInfo:
    title: str
    """Как файл называется в NEON Alisa."""
    purpose: str
    """Что он даёт сводке."""
    report: bool
    """Отчёт (основа сводки) или дополнение к отчёту."""


ROLES: dict[FileRole, RoleInfo] = {
    FileRole.CASHBOX: RoleInfo("Отчет по кассе", "деньги и период", report=True),
    FileRole.DISHES: RoleInfo("Отчет по блюдам", "продажи и коэффициент", report=True),
    FileRole.MENU: RoleInfo("Блюда", "категории, бар и кухня", report=False),
    FileRole.EXPENSES: RoleInfo("Расходы", "точные статьи расходов", report=False),
}

FolderDocument = CashboxReport | SalesReport | Menu | CashboxDetails


@dataclass(frozen=True, slots=True)
class FolderFile:
    role: FileRole
    filename: str
    document: FolderDocument
    data: bytes = field(default=b"", repr=False)
    """Исходный файл: по нему папку можно будет восстановить из базы."""


@dataclass(frozen=True, slots=True)
class SkippedFile:
    """Файл, который бот узнал, но для сводки он не нужен."""

    filename: str
    title: str
    reason: str


@dataclass(frozen=True, slots=True)
class Folder:
    folder_id: int
    restaurant: str = ""
    files: tuple[FolderFile, ...] = ()
    skipped: tuple[SkippedFile, ...] = ()
    card_message_id: int | None = None
    """Сообщение с карточкой папки: при обновлении его удаляем, а новое шлём вниз."""
    summary_message_id: int | None = None
    """Последняя «Сводка»: когда папка меняется, у неё снимаем кнопки — она устарела."""

    def file(self, role: FileRole) -> FolderFile | None:
        return next((f for f in self.files if f.role is role), None)

    def document(self, role: FileRole) -> FolderDocument | None:
        found = self.file(role)
        return found.document if found is not None else None

    @property
    def period(self) -> tuple[date, date] | None:
        """Период папки — из «Отчета по кассе», а без него — из «Расходов»."""
        for role in (FileRole.CASHBOX, FileRole.EXPENSES):
            document = self.document(role)
            if document is not None:
                return period_of(document)
        return None

    def fits(self, period: tuple[date, date] | None) -> bool:
        """Файл с таким периодом — в эту папку? Без периода (блюда, список блюд) — всегда."""
        return period is None or self.period is None or self.period == period

    @property
    def missing(self) -> tuple[FileRole, ...]:
        return tuple(role for role in FileRole if self.file(role) is None)

    @property
    def has_report(self) -> bool:
        return any(ROLES[f.role].report for f in self.files)

    def with_file(self, new: FolderFile) -> Folder:
        """Кладёт файл; файл той же роли заменяется новым."""
        files = [f for f in self.files if f.role is not new.role]
        return replace(self, files=tuple(sorted([*files, new], key=_role_order)))

    def with_skipped(self, skipped: SkippedFile) -> Folder:
        kept = tuple(s for s in self.skipped if s.filename != skipped.filename)
        return replace(self, skipped=(*kept, skipped)[-MAX_SKIPPED:])

    def successor(self, folder_id: int) -> Folder:
        """Папка следующего периода. «Блюда» переезжают: меню от месяца к месяцу то же."""
        menu = self.file(FileRole.MENU)
        return Folder(folder_id, self.restaurant, files=(menu,) if menu else ())


def _role_order(file: FolderFile) -> int:
    return list(FileRole).index(file.role)


def role_of(document: object) -> FileRole | None:
    """Чем файл служит папке. None — файл не для папки (отчёты iiko, «Приходы»)."""
    if isinstance(document, CashboxReport):
        return FileRole.CASHBOX
    if isinstance(document, CashboxDetails):
        return FileRole.EXPENSES if document.direction is Direction.OUT else None
    if isinstance(document, Menu):
        return FileRole.MENU
    if isinstance(document, SalesReport) and document.meta.system == ALISA:
        return FileRole.DISHES
    return None


def period_of(document: object) -> tuple[date, date] | None:
    meta = getattr(document, "meta", None)
    if isinstance(meta, ReportMeta) and meta.date_from and meta.date_to:
        return meta.date_from, meta.date_to
    return None


@dataclass(frozen=True, slots=True)
class FolderReport:
    """Снимок папки на момент «Сводки»: из него строятся все экраны под ней."""

    folder_id: int
    restaurant: str
    sales: SalesReport | None
    """«Отчет по блюдам» — уже с категориями из «Блюд» и периодом из кассы."""
    cash: CashboxReport | None
    details: CashboxDetails | None
    """«Расходы» того же периода, что и касса."""
    notes: tuple[str, ...] = ()
    """Что сказать о папке в целом: отчёты за разные периоды, блюда не из меню."""
    mismatch: str = ""
    """Отчёты в папке не сходятся друг с другом — похоже, один из них не отсюда.
    Это стоит показать сразу в карточке, а не ждать «Сводки»."""

    @property
    def meta(self) -> ReportMeta | None:
        """Период и название — по кассе, а без неё — по отчёту по блюдам."""
        if self.cash is not None:
            return self.cash.meta
        return self.sales.meta if self.sales is not None else None


def build_folder_report(folder: Folder, config: SummaryConfig) -> FolderReport:
    cash = folder.document(FileRole.CASHBOX)
    details = folder.document(FileRole.EXPENSES)
    sales = folder.document(FileRole.DISHES)
    menu = folder.document(FileRole.MENU)
    assert cash is None or isinstance(cash, CashboxReport)
    assert details is None or isinstance(details, CashboxDetails)
    assert sales is None or isinstance(sales, SalesReport)
    assert menu is None or isinstance(menu, Menu)
    if cash is None or not usable_details(cash, details):
        details = None

    notes: list[str] = []
    mismatch = ""
    if sales is not None:
        if menu is not None and needs_menu(sales):
            sold = {fold_name(line.item) for line in sales.lines}
            doubtful = tuple(name for name in menu.ambiguous if name in sold)
            if doubtful:
                notes.append(
                    f"В «Блюдах» одно название в разных категориях: {_names(doubtful)} — "
                    "беру первую категорию."
                )
            joined = apply_menu(sales, menu, point=folder.restaurant)
            sales = joined.report
            if joined.missing:
                notes.append(
                    f"В «Блюдах» нет: {_names(joined.missing)}. Их продажи — в группе "
                    "«Нет в меню»; если блюда новые, пришлите свежую выгрузку «Блюда»."
                )
        if cash is not None:
            sales, mismatch = _with_cash_period(sales, cash, config)
            if mismatch:
                notes.append(mismatch)
    return FolderReport(
        folder.folder_id, folder.restaurant, sales, cash, details, tuple(notes), mismatch
    )


MAX_NAMES = 3


def _names(names: tuple[str, ...]) -> str:
    shown = ", ".join(names[:MAX_NAMES])
    rest = len(names) - MAX_NAMES
    return f"{shown} и ещё {rest}" if rest > 0 else shown


def _with_cash_period(
    sales: SalesReport, cash: CashboxReport, config: SummaryConfig
) -> tuple[SalesReport, str]:
    """В «Отчете по блюдам» дат нет: берём период кассы, если продажи сходятся."""
    if sales.meta.date_from is not None:
        return sales, ""
    box_sales = build_cashbox_summary(cash, config).sales
    if box_sales is None or cash.meta.date_from is None:
        return sales, ""
    dish_sales = (
        sales.file_totals.revenue
        if sales.file_totals is not None
        else sum((line.revenue for line in sales.lines), Decimal(0))
    )
    if abs(dish_sales - box_sales) > 1:
        return sales, (
            f"Продажи в «Отчете по блюдам» ({fmt.money(dish_sales)}) и в «Отчете по кассе» "
            f"({fmt.money(box_sales)}) не сходятся — похоже, отчёты за разные периоды "
            "или из разных заведений."
        )
    meta = replace(sales.meta, date_from=cash.meta.date_from, date_to=cash.meta.date_to)
    return replace(sales, meta=meta), ""
