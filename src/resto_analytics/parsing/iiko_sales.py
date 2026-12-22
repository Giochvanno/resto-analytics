"""Парсер выгрузки iiko «Отчет о продажах» (.xlsx).

Структура файла, которую мы ожидаем:

    строки 1..N   — заголовок: «Отчет о продажах с 01.11.26 по 30.11.26», период, склады
    строка N+1    — шапка таблицы: Группа | Категория | Элемент номенклатуры | Количество | …
    далее         — по строке на позицию меню
    последняя     — «Итого:»

Столбцы ищем по названию, а не по номеру: если в iiko поменяют порядок
или добавят столбец, парсер не сломается. Одно и то же в разных отчётах iiko
называется по-разному («Выручка» / «Сумма со скидкой»), поэтому у полей есть синонимы.

Сводные (OLAP) таблицы, где «Выручка» повторяется по каждому складу, этот парсер
не берёт — для них есть parsing/iiko_olap.py.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from enum import StrEnum
from pathlib import Path
from typing import BinaryIO

from resto_analytics.domain.models import FileTotals, ReportMeta, SaleLine, SalesReport
from resto_analytics.domain.money import NumberFormatError, parse_decimal
from resto_analytics.parsing.common import (
    HEADER_SEARCH_ROWS,
    clean,
    find_period,
    is_blank,
    is_total_row,
    iter_sheets,
)
from resto_analytics.parsing.errors import ParseError

FORMAT_ID = "iiko_sales"
NO_GROUP = "Без группы"

_WAREHOUSES = re.compile(r"^склад(?:\(ы\)|ы)?\s*:\s*", re.I)


class Field(StrEnum):
    GROUP = "group"
    CATEGORY = "category"
    ITEM = "item"
    QUANTITY = "quantity"
    REVENUE_GROSS = "revenue_gross"
    DISCOUNT = "discount"
    COST = "cost"
    PROFIT = "profit"
    REVENUE = "revenue"


# Порядок важен: «Выручка без вычета скидок» надо распознать раньше, чем просто «Выручка».
# Справа — начала названий столбцов (без учёта регистра) в разных отчётах iiko.
HEADER_RULES: tuple[tuple[Field, tuple[str, ...]], ...] = (
    (Field.GROUP, ("группа",)),  # «Группа», «Группа блюда»
    (Field.CATEGORY, ("категория",)),  # «Категория», «Категория блюда»
    (Field.ITEM, ("элемент номенклатуры", "номенклатура", "блюдо", "наименование")),
    (Field.QUANTITY, ("количество",)),
    (Field.REVENUE_GROSS, ("выручка без", "сумма без скидки")),
    (Field.DISCOUNT, ("сумма скид", "скидк")),
    (Field.COST, ("себестоимость",)),
    (Field.PROFIT, ("валовая прибыль",)),
    (Field.REVENUE, ("выручка", "сумма со скидкой")),
)
MONEY_FIELDS = frozenset({Field.REVENUE, Field.REVENUE_GROSS, Field.COST})

_HUMAN_NAMES = {
    Field.QUANTITY: "Количество",
    Field.REVENUE_GROSS: "Выручка без вычета скидок",
    Field.DISCOUNT: "Сумма скидок",
    Field.COST: "Себестоимость",
    Field.REVENUE: "Выручка",
}


def classify_header(text: object) -> Field | None:
    norm = clean(text).lower()
    if not norm:
        return None
    for field, prefixes in HEADER_RULES:
        if any(norm.startswith(p) for p in prefixes):
            return field
    return None


@dataclass(frozen=True, slots=True)
class _Header:
    row_index: int
    columns: dict[Field, int]


def _find_header(rows: Sequence[Sequence[object]]) -> _Header | None:
    for idx, row in enumerate(rows[:HEADER_SEARCH_ROWS]):
        columns: dict[Field, int] = {}
        seen: Counter[Field] = Counter()
        for col, value in enumerate(row):
            field = classify_header(value)
            if field is None:
                continue
            seen[field] += 1
            columns.setdefault(field, col)
        if any(seen[f] > 1 for f in MONEY_FIELDS):
            # «Выручка» или «Себестоимость» несколько раз — это сводная таблица по складам,
            # а не плоский отчёт. Взять первый столбец значило бы молча потерять остальные.
            continue
        has_name = bool({Field.ITEM, Field.GROUP, Field.CATEGORY} & columns.keys())
        has_money = Field.REVENUE in columns or Field.REVENUE_GROSS in columns
        if has_name and has_money and Field.COST in columns:
            return _Header(idx, columns)
    return None


def _parse_meta(rows: Sequence[Sequence[object]], sheet_name: str) -> ReportMeta:
    title = ""
    date_from: date | None = None
    date_to: date | None = None
    warehouses: tuple[str, ...] = ()
    for row in rows:
        for value in row:
            text = clean(value)
            if not text:
                continue
            if not title and "отч" in text.lower():
                title = text
            if _WAREHOUSES.match(text):
                rest = _WAREHOUSES.sub("", text)
                warehouses = tuple(w.strip() for w in rest.split(",") if w.strip())
            period = find_period(text)
            if period and date_from is None:
                date_from, date_to = period
    if not title:
        title = "Отчет о продажах"
    return ReportMeta(
        title=title,
        date_from=date_from,
        date_to=date_to,
        warehouses=warehouses,
        sheet_name=sheet_name,
        source_format=FORMAT_ID,
    )


class _RowReader:
    def __init__(self, header: _Header) -> None:
        self.columns = header.columns

    def text(self, row: Sequence[object], field: Field) -> str:
        col = self.columns.get(field)
        return clean(row[col]) if col is not None and col < len(row) else ""

    def number(self, row: Sequence[object], field: Field, row_number: int) -> Decimal:
        col = self.columns.get(field)
        if col is None or col >= len(row):
            return Decimal(0)
        try:
            return parse_decimal(row[col])
        except NumberFormatError as exc:
            name = _HUMAN_NAMES.get(field, field.value)
            raise ParseError(f"Строка {row_number}, столбец «{name}»: {exc}.") from exc


def _parse_table(
    rows: Sequence[Sequence[object]], header: _Header
) -> tuple[tuple[SaleLine, ...], FileTotals | None]:
    reader = _RowReader(header)
    has = header.columns.__contains__
    lines: list[SaleLine] = []
    totals: FileTotals | None = None
    last_group = last_category = ""

    for idx in range(header.row_index + 1, len(rows)):
        row = rows[idx]
        row_number = idx + 1
        if is_blank(row):
            continue
        if is_total_row(row):
            # Если в файле есть промежуточные «Итого», последнее — общий итог.
            revenue_field = Field.REVENUE if has(Field.REVENUE) else Field.REVENUE_GROSS
            totals = FileTotals(
                revenue=reader.number(row, revenue_field, row_number),
                cost=reader.number(row, Field.COST, row_number),
            )
            continue

        group = reader.text(row, Field.GROUP)
        category = reader.text(row, Field.CATEGORY)
        item = reader.text(row, Field.ITEM)
        # iiko иногда пишет группу только в первой строке блока — протягиваем вниз.
        if not group and item and has(Field.GROUP):
            group = last_group
        if not category and item and has(Field.CATEGORY):
            category = last_category
        last_group = group or last_group
        last_category = category or last_category
        group = group or category or NO_GROUP
        category = category or group

        revenue_gross = reader.number(row, Field.REVENUE_GROSS, row_number)
        discount = reader.number(row, Field.DISCOUNT, row_number)
        if has(Field.REVENUE):
            revenue = reader.number(row, Field.REVENUE, row_number)
        else:
            revenue = revenue_gross - discount
        if not has(Field.REVENUE_GROSS):
            revenue_gross = revenue + discount

        lines.append(
            SaleLine(
                group=group,
                category=category,
                item=item or group,
                quantity=reader.number(row, Field.QUANTITY, row_number),
                revenue_gross=revenue_gross,
                discount=discount,
                revenue=revenue,
                cost=reader.number(row, Field.COST, row_number),
                row_number=row_number,
            )
        )

    return tuple(lines), totals


def parse_rows(rows: Iterable[Sequence[object]], sheet_name: str = "") -> SalesReport | None:
    """Разбирает одну таблицу (список строк). None — если таблицы продаж в ней нет."""
    materialized = [tuple(r) for r in rows]
    header = _find_header(materialized)
    if header is None:
        return None
    lines, totals = _parse_table(materialized, header)
    if not lines:
        return None
    meta = _parse_meta(materialized[: header.row_index], sheet_name)
    return SalesReport(meta=meta, lines=lines, file_totals=totals)


def parse_sales_report(source: bytes | BinaryIO | Path) -> SalesReport:
    """Читает .xlsx как «Отчет о продажах» — с первого листа, где нашлась таблица.

    Только этот формат. Чтобы формат определился сам, используйте parsing.parse_report.
    """
    for sheet in iter_sheets(source):
        report = parse_rows(sheet.rows, sheet.title)
        if report is not None:
            return report
    raise ParseError(
        "Не нашёл таблицу продаж. Нужна выгрузка «Отчет о продажах» из iiko "
        "со столбцами «Группа» или «Категория», «Выручка» и «Себестоимость»."
    )
