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


@dataclass(frozen=True, slots=True)
class Format:
    id: str
    title: str
    parse: RowsParser


KNOWN_FORMATS: tuple[Format, ...] = (
    Format(
        iiko_cashflow.FORMAT_ID,
        "iiko: «Отчет о движении денежных средств»",
        iiko_cashflow.parse_rows,
    ),
    Format(alisa.SALES_FORMAT_ID, "NEON Alisa: «Отчет по блюдам»", alisa.parse_sales_rows),
    Format(alisa.MENU_FORMAT_ID, "NEON Alisa: «Блюда» (список блюд)", alisa.parse_menu_rows),
    Format(
        alisa_cash.REPORT_FORMAT_ID, "NEON Alisa: «Отчет по кассе»", alisa_cash.parse_report_rows
    ),
    Format(
        alisa_cash.DETAILS_FORMAT_ID,
        "NEON Alisa: «Расходы» или «Приходы» со страницы отчёта по кассе",
        alisa_cash.parse_details_rows,
    ),
    Format(iiko_olap.FORMAT_ID, "iiko: OLAP-отчёт по продажам по складам", iiko_olap.parse_rows),
    Format(iiko_sales.FORMAT_ID, "iiko: «Отчет о продажах»", iiko_sales.parse_rows),
)


def parse_report(source: bytes | BinaryIO | Path) -> AnyDocument:
    """Определяет формат выгрузки iiko и читает её. Бросает ParseError с понятным текстом."""
    for sheet in iter_sheets(source):
        for fmt in KNOWN_FORMATS:
            report = fmt.parse(sheet.rows, sheet.title)
            if report is not None:
                return report
    known = "; ".join(f.title for f in KNOWN_FORMATS)
    raise ParseError(
        f"Не узнал формат отчёта. Сейчас понимаю: {known}. "
        "Для продаж нужны столбцы «Категория» или «Группа», «Выручка» (или «Сумма со скидкой») "
        "и «Себестоимость»; для движения денег — «Статья ДДС 1-ого уровня» и «Приход/Расход»; "
        "для NEON Alisa — «Отчет по блюдам», «Блюда» или «Отчет по кассе» в Excel."
    )
