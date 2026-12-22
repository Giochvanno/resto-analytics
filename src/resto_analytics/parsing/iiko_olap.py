"""Парсер сводного OLAP-отчёта iiko «по складам».

Это не плоская таблица, а сводная: строки — категории блюд, столбцы — склады,
у каждого склада свой блок «Сумма со скидкой / Себестоимость / Наценка»:

    OLAP Отчет по продажам
    Название ресторана: …
    Период: с 01.12.2026 по 31.12.2026
                     Со склада
                     Центр бар                   Центр кухня          …  Итого
    Категория блюда  Сумма со скидкой  Себест.   Сумма со скидкой  …    Сумма со скидкой  Себест.
    Бургеры          120 000           60 000    …
    Итого            …

Блоки бывают разной ширины (iiko объединяет ячейки), поэтому столбцы внутри блока
ищем по названию. Блок «Итого» — для сверки: сумма по складам должна с ним сойтись.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal

from resto_analytics.domain.models import FileTotals, ReportMeta, SaleLine, SalesReport
from resto_analytics.domain.money import ZERO, NumberFormatError, parse_decimal
from resto_analytics.parsing.common import (
    HEADER_SEARCH_ROWS,
    clean,
    find_period,
    is_blank,
    is_total_label,
)
from resto_analytics.parsing.errors import ParseError
from resto_analytics.parsing.iiko_sales import Field, classify_header

FORMAT_ID = "iiko_olap"
NO_CATEGORY = "Без категории"
_RESTAURANT_PREFIX = "название ресторана:"


@dataclass(frozen=True, slots=True)
class _Block:
    name: str
    revenue_col: int
    cost_col: int

    @property
    def is_total(self) -> bool:
        return is_total_label(self.name)


@dataclass(frozen=True, slots=True)
class _Layout:
    header_row: int
    name_col: int
    blocks: tuple[_Block, ...]

    @property
    def warehouses(self) -> tuple[_Block, ...]:
        return tuple(b for b in self.blocks if not b.is_total)

    @property
    def total(self) -> _Block | None:
        return next((b for b in self.blocks if b.is_total), None)


def _metric_columns(row: Sequence[object], field: Field) -> list[int]:
    return [col for col, value in enumerate(row) if classify_header(value) is field]


def _find_layout(rows: Sequence[Sequence[object]]) -> _Layout | None:
    for idx, row in enumerate(rows[:HEADER_SEARCH_ROWS]):
        if not row or classify_header(row[0]) not in {Field.CATEGORY, Field.GROUP}:
            continue
        revenue = _metric_columns(row, Field.REVENUE) or _metric_columns(row, Field.REVENUE_GROSS)
        cost = _metric_columns(row, Field.COST)
        if len(revenue) < 2 or len(cost) < 2:  # сводная = минимум два блока
            continue
        blocks = _blocks(rows, idx, revenue, cost)
        if len(blocks) >= 2:
            return _Layout(header_row=idx, name_col=0, blocks=blocks)
    return None


def _blocks(
    rows: Sequence[Sequence[object]], header_row: int, revenue: list[int], cost: list[int]
) -> tuple[_Block, ...]:
    """Названия складов стоят строкой выше шапки — над первым столбцом своего блока."""
    names_row = next(
        (
            rows[r]
            for r in range(header_row - 1, -1, -1)
            if sum(1 for v in rows[r][1:] if clean(v)) >= 2
        ),
        None,
    )
    if names_row is None:
        return ()
    starts = [col for col in range(1, len(names_row)) if clean(names_row[col])]
    blocks = []
    for i, start in enumerate(starts):
        end = starts[i + 1] if i + 1 < len(starts) else max(len(rows[header_row]), start + 1)
        rev = next((c for c in revenue if start <= c < end), None)
        cst = next((c for c in cost if start <= c < end), None)
        if rev is not None and cst is not None:
            blocks.append(_Block(clean(names_row[start]), rev, cst))
    return tuple(blocks)


def _number(row: Sequence[object], col: int, row_number: int, what: str, where: str) -> Decimal:
    if col >= len(row):
        return ZERO
    try:
        return parse_decimal(row[col])
    except NumberFormatError as exc:
        raise ParseError(f"Строка {row_number}, «{where}», столбец «{what}»: {exc}.") from exc


def _meta(rows: Sequence[Sequence[object]], sheet_name: str, layout: _Layout) -> ReportMeta:
    title, restaurant = "", ""
    period: tuple[object, object] | None = None
    for row in rows[: layout.header_row]:
        for value in row:
            text = clean(value)
            if not text:
                continue
            if not title and "отч" in text.lower():
                title = text
            if text.lower().startswith(_RESTAURANT_PREFIX):
                restaurant = text[len(_RESTAURANT_PREFIX) :].strip()
            if period is None:
                period = find_period(text)
    date_from, date_to = period if period else (None, None)
    return ReportMeta(
        title=title or "OLAP-отчёт по продажам",
        date_from=date_from,  # type: ignore[arg-type]
        date_to=date_to,  # type: ignore[arg-type]
        warehouses=tuple(b.name for b in layout.warehouses),
        sheet_name=sheet_name,
        source_format=FORMAT_ID,
        restaurant=restaurant,
    )


def parse_rows(rows: Sequence[Sequence[object]], sheet_name: str = "") -> SalesReport | None:
    """Разбирает лист с OLAP-отчётом. None — если это не он."""
    layout = _find_layout(rows)
    if layout is None:
        return None

    lines: list[SaleLine] = []
    totals: FileTotals | None = None
    for idx in range(layout.header_row + 1, len(rows)):
        row = rows[idx]
        row_number = idx + 1
        if is_blank(row):
            continue
        label = clean(row[layout.name_col]) if row else ""
        if is_total_label(label):
            # Строка «Итого» закрывает таблицу. Ниже бывают ручные заметки и расчёты —
            # их не читаем, иначе они смешаются с продажами.
            totals = _totals(row, row_number, layout)
            break
        category = label or NO_CATEGORY
        for block in layout.warehouses:
            revenue = _number(row, block.revenue_col, row_number, "Сумма", block.name)
            cost = _number(row, block.cost_col, row_number, "Себестоимость", block.name)
            if revenue == ZERO and cost == ZERO:
                continue
            lines.append(
                SaleLine(
                    group=category,
                    category=category,
                    item=f"{category} · {block.name}",
                    quantity=ZERO,
                    revenue_gross=revenue,
                    discount=ZERO,
                    revenue=revenue,
                    cost=cost,
                    row_number=row_number,
                    warehouse=block.name,
                )
            )
    if not lines:
        return None
    return SalesReport(meta=_meta(rows, sheet_name, layout), lines=tuple(lines), file_totals=totals)


def _totals(row: Sequence[object], row_number: int, layout: _Layout) -> FileTotals:
    """Общий итог: ячейка на пересечении строки и блока «Итого», а без блока — сумма складов."""
    total = layout.total
    if total is not None:
        return FileTotals(
            revenue=_number(row, total.revenue_col, row_number, "Сумма", total.name),
            cost=_number(row, total.cost_col, row_number, "Себестоимость", total.name),
        )
    revenue = sum(
        (_number(row, b.revenue_col, row_number, "Сумма", b.name) for b in layout.warehouses),
        ZERO,
    )
    cost = sum(
        (_number(row, b.cost_col, row_number, "Себестоимость", b.name) for b in layout.warehouses),
        ZERO,
    )
    return FileTotals(revenue=revenue, cost=cost)
