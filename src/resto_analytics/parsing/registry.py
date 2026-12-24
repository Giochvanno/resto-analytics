"""Диспетчер форматов: какой парсер узнаёт этот файл.

Каждый парсер смотрит на лист и либо возвращает отчёт, либо None («не мой формат»).
Порядок важен: сводный OLAP проверяем раньше плоского отчёта.
Новый формат = новый модуль в parsing/ + одна строка в KNOWN_FORMATS.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

from resto_analytics.domain.cashbox import CashboxDetails, CashboxReport
from resto_analytics.domain.cashflow import CashFlowReport
from resto_analytics.domain.menu import Menu
from resto_analytics.domain.models import SalesReport
from resto_analytics.parsing import alisa, alisa_cash, iiko_cashflow, iiko_olap, iiko_sales
from resto_analytics.parsing.common import iter_sheets
from resto_analytics.parsing.errors import ParseError

AnyReport = SalesReport | CashFlowReport | CashboxReport
"""Отчёт, по которому строится сводка: продажи, движение денег iiko или касса NEON Alisa."""
AnyDocument = AnyReport | Menu | CashboxDetails
"""Всё, что умеем читать: отчёты и дополнения к ним (список блюд, расшифровка расходов)."""
RowsParser = Callable[[Sequence[Sequence[object]], str], AnyDocument | None]


IIKO = "iiko"
ALISA = "NEON Alisa"


@dataclass(frozen=True, slots=True)
class Format:
    id: str
    system: str
    name: str
    parse: RowsParser

    @property
    def title(self) -> str:
        return f"{self.system}: {self.name}"


KNOWN_FORMATS: tuple[Format, ...] = (
    Format(
        iiko_cashflow.FORMAT_ID,
        IIKO,
        "«Отчет о движении денежных средств»",
        iiko_cashflow.parse_rows,
    ),
    Format(alisa.SALES_FORMAT_ID, ALISA, "«Отчет по блюдам»", alisa.parse_sales_rows),
    Format(alisa.MENU_FORMAT_ID, ALISA, "«Блюда» (список блюд)", alisa.parse_menu_rows),
    Format(alisa_cash.REPORT_FORMAT_ID, ALISA, "«Отчет по кассе»", alisa_cash.parse_report_rows),
    Format(
        alisa_cash.DETAILS_FORMAT_ID,
        ALISA,
        "«Расходы» со страницы отчёта по кассе",
        alisa_cash.parse_details_rows,
    ),
    Format(iiko_olap.FORMAT_ID, IIKO, "OLAP-отчёт по продажам по складам", iiko_olap.parse_rows),
    Format(iiko_sales.FORMAT_ID, IIKO, "«Отчет о продажах»", iiko_sales.parse_rows),
)

OWN_EXCEL_SHEETS: tuple[frozenset[str], ...] = (
    frozenset({"Сводка", "Позиции"}),  # сводка продаж
    frozenset({"Касса", "Расходы"}),  # касса NEON Alisa
    frozenset({"Деньги", "Статьи"}),  # движение денег iiko
)
"""Листы Excel, который делает сам бот (export/). Такой файл — не выгрузка, а наша сводка."""
OWN_EXCEL = (
    "Это Excel, который сделал я сам. Для сводки нужна исходная выгрузка из iiko или NEON Alisa."
)


class UnknownFormatError(ParseError):
    """Excel открылся, но ни один формат его не узнал."""


class OwnExcelError(ParseError):
    """Прислали Excel, который сделал сам бот."""


def _unknown_format_text() -> str:
    def names(system: str) -> str:
        return ", ".join(f.name for f in KNOWN_FORMATS if f.system == system)

    return (
        f"Не узнал этот файл. Я понимаю выгрузки {IIKO}: {names(IIKO)} — и {ALISA}: {names(ALISA)}."
    )


def parse_report(source: bytes | BinaryIO | Path) -> AnyDocument:
    """Определяет формат выгрузки iiko и читает её. Бросает ParseError с понятным текстом."""
    titles: set[str] = set()
    for sheet in iter_sheets(source):
        titles.add(sheet.title)
        for fmt in KNOWN_FORMATS:
            report = fmt.parse(sheet.rows, sheet.title)
            if report is not None:
                return report
    if any(own <= titles for own in OWN_EXCEL_SHEETS):
        raise OwnExcelError(OWN_EXCEL)
    raise UnknownFormatError(_unknown_format_text())
