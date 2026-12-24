"""Выгрузки NEON Alisa.

«Отчет по блюдам» — продажи по блюдам, шапка в две строки:

    Отчет по блюдам
    № | Наименование  | Кол-во | Отпускные    | Закупочные   | Наценка …
      |               |        | Цена | Сумма | Цена | Сумма | …
    1 | Лимонад       | 12     | 1500 | 18000 | 500  | 6000  | …
    …
      | Итого         | 163    |      | 345500|      | 91500 | …

Категории и периода в этом отчёте нет. Категорию подставляем из раздела «Блюда»
(см. reports/menu_join.py), период Алиса не пишет вовсе.

«Блюда» — справочник меню: название, цена, себестоимость, категория, склад списания.

Обе выгрузки Алиса пишет с ошибкой в стилях; это чинит parsing.common.open_workbook.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal

from resto_analytics.domain.menu import Menu, MenuItem
from resto_analytics.domain.models import FileTotals, ReportMeta, SaleLine, SalesReport
from resto_analytics.domain.money import ZERO, NumberFormatError, parse_decimal
from resto_analytics.parsing.common import HEADER_SEARCH_ROWS, clean, is_total_label
from resto_analytics.parsing.errors import ParseError

SALES_FORMAT_ID = "alisa_courses_report"
MENU_FORMAT_ID = "alisa_menu"
NO_CATEGORY = "Без категории"
EMPTY_SALES = "В «Отчете по блюдам» нет ни одной продажи — проверьте период отчёта в NEON Alisa."
_EXPORTED_AT = re.compile(r"\s*\d{4}-\d{2}-\d{2}[\d: ]*$")
"""Алиса дописывает к заголовку «Блюда» время выгрузки — это не период."""

_LOOKALIKES = str.maketrans("aceopxkmtbh", "асеорхкмтвн")
"""В шапке Алисы бывает латинская буква вместо русской: «Cебестоимость»."""


def _head(value: object) -> str:
    return clean(value).lower().translate(_LOOKALIKES)


def _num(value: object, row_number: int, column: str) -> Decimal:
    try:
        return parse_decimal(value)
    except NumberFormatError as exc:
        raise ParseError(f"Строка {row_number}, столбец «{column}»: {exc}.") from exc


def _title_above(rows: Sequence[Sequence[object]], header_row: int) -> str:
    for row in rows[:header_row]:
        for value in row:
            if clean(value):
                return clean(value)
    return ""


# ---------- «Отчет по блюдам» ----------


@dataclass(frozen=True, slots=True)
class _SalesLayout:
    header_row: int
    name_col: int
    qty_col: int
    sales_col: int
    cost_col: int


def _sum_under(group_col: int, next_col: int, sub: Sequence[object]) -> int | None:
    """Столбец «Сумма» под заголовком группы (Отпускные / Закупочные)."""
    for col in range(group_col, min(next_col, len(sub))):
        if _head(sub[col]) == "сумма":
            return col
    return None


def _next_filled(filled: Sequence[int], col: int, default: int) -> int:
    """Где начинается следующий заголовок группы — до него идут её подстолбцы."""
    return next((c for c in filled if c > col), default)


def _sales_layout(rows: Sequence[Sequence[object]]) -> _SalesLayout | None:
    for idx in range(min(HEADER_SEARCH_ROWS, len(rows) - 1)):
        texts = [_head(v) for v in rows[idx]]
        if "отпускные" not in texts or "закупочные" not in texts or "наименование" not in texts:
            continue
        filled = [c for c, t in enumerate(texts) if t]
        sold, bought = texts.index("отпускные"), texts.index("закупочные")
        sub = rows[idx + 1]
        width = max(len(texts), len(sub))  # пустые ячейки в конце шапки openpyxl может обрезать
        sales_col = _sum_under(sold, _next_filled(filled, sold, width), sub)
        cost_col = _sum_under(bought, _next_filled(filled, bought, width), sub)
        qty_col = next((c for c, t in enumerate(texts) if t.startswith("кол")), None)
        if sales_col is None or cost_col is None or qty_col is None:
            return None
        return _SalesLayout(idx, texts.index("наименование"), qty_col, sales_col, cost_col)
    return None


def parse_sales_rows(rows: Sequence[Sequence[object]], sheet_name: str = "") -> SalesReport | None:
    """«Отчет по блюдам» NEON Alisa. None — если это не он."""
    layout = _sales_layout(rows)
    if layout is None:
        return None

    lines: list[SaleLine] = []
    totals: FileTotals | None = None
    for idx in range(layout.header_row + 2, len(rows)):
        row, row_number = rows[idx], idx + 1

        def cell(col: int, current: Sequence[object] = row) -> object:
            return current[col] if col < len(current) else None

        name = clean(cell(layout.name_col))
        if not name:
            continue
        sales = _num(cell(layout.sales_col), row_number, "Отпускные: Сумма")
        cost = _num(cell(layout.cost_col), row_number, "Закупочные: Сумма")
        if is_total_label(name):
            totals = FileTotals(revenue=sales, cost=cost)
            break  # ниже — ничего нашего
        quantity = _num(cell(layout.qty_col), row_number, "Кол-во")
        if sales == ZERO and cost == ZERO and quantity == ZERO:
            continue
        lines.append(
            SaleLine(
                group=NO_CATEGORY,
                category=NO_CATEGORY,
                item=name,
                quantity=quantity,
                revenue_gross=sales,
                discount=ZERO,
                revenue=sales,
                cost=cost,
                row_number=row_number,
            )
        )
    if not lines:  # шапка «Отчета по блюдам» на месте — значит, он, только пустой
        raise ParseError(EMPTY_SALES)
    meta = ReportMeta(
        title=_title_above(rows, layout.header_row) or "Отчет по блюдам",
        sheet_name=sheet_name,
        source_format=SALES_FORMAT_ID,
    )
    return SalesReport(meta=meta, lines=tuple(lines), file_totals=totals)


# ---------- «Блюда» ----------


@dataclass(frozen=True, slots=True)
class _MenuLayout:
    header_row: int
    name_col: int
    category_col: int
    warehouse_col: int
    price_col: int | None
    cost_col: int | None


def _menu_layout(rows: Sequence[Sequence[object]]) -> _MenuLayout | None:
    for idx, row in enumerate(rows[:HEADER_SEARCH_ROWS]):
        texts = [_head(v) for v in row]
        if "наименование" not in texts or "категория" not in texts:
            continue
        warehouse = next((c for c, t in enumerate(texts) if t.startswith("склад")), None)
        if warehouse is None:
            continue
        price = next((c for c, t in enumerate(texts) if t == "цена"), None)
        cost = next((c for c, t in enumerate(texts) if t.startswith("себестоимость")), None)
        return _MenuLayout(
            idx, texts.index("наименование"), texts.index("категория"), warehouse, price, cost
        )
    return None


def parse_menu_rows(rows: Sequence[Sequence[object]], sheet_name: str = "") -> Menu | None:
    """Список блюд из раздела «Блюда» NEON Alisa. None — если это не он."""
    layout = _menu_layout(rows)
    if layout is None:
        return None
    items: list[MenuItem] = []
    for idx in range(layout.header_row + 1, len(rows)):
        row, row_number = rows[idx], idx + 1

        def cell(col: int | None, current: Sequence[object] = row) -> object:
            return current[col] if col is not None and col < len(current) else None

        name = clean(cell(layout.name_col))
        if not name:
            continue
        if is_total_label(name):
            break
        items.append(
            MenuItem(
                name=name,
                category=clean(cell(layout.category_col)),
                warehouse=clean(cell(layout.warehouse_col)),
                price=_num(cell(layout.price_col), row_number, "Цена"),
                cost=_num(cell(layout.cost_col), row_number, "Себестоимость"),
            )
        )
    if not items:
        return None
    title = _EXPORTED_AT.sub("", _title_above(rows, layout.header_row))
    meta = ReportMeta(
        title=title or "Блюда",
        sheet_name=sheet_name,
        source_format=MENU_FORMAT_ID,
    )
    return Menu(meta=meta, items=tuple(items))
