"""Парсер «Отчета о движении денежных средств» iiko (ДДС).

    Отчет о движении денежных средств
    За период: с 01.12.2026 по 15.12.2026
    Тип статьи | Статья ДДС 1 | 2 | 3 | Приход/Расход | Касса | Банк | … | Итого
    Остаток на начало                          | 100   | 50   | … | 150
    Операционная | Выручка  |   |   | Приход     | 30    |      | … | 30
                 |          |   |   | Расход     |       | -10  | … | -10
                 | Выручка                     | 30    | -10  | … | 20    ← итог статьи
    …
    Операционная деятельность                  | …                         ← итог вида
    Остаток на конец                           | 130   | 40   | … | 170

Читаем строки «Приход»/«Расход» — это и есть движения. Итоги статей и остатки из файла
сохраняем, чтобы потом сверить с тем, что насчитали сами. Всё ниже «Остатка на конец»
(ручные заметки) не читаем.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal

from resto_analytics.domain.cashflow import CashFlowReport, CashMovement, Direction
from resto_analytics.domain.models import ReportMeta
from resto_analytics.domain.money import ZERO, NumberFormatError, parse_decimal
from resto_analytics.parsing.common import HEADER_SEARCH_ROWS, clean, find_period, is_total_label
from resto_analytics.parsing.errors import ParseError

FORMAT_ID = "iiko_cashflow"
_IN, _OUT = "приход", "расход"


@dataclass(frozen=True, slots=True)
class _Layout:
    header_row: int
    activity_col: int
    level1_col: int
    level2_col: int | None
    direction_col: int
    accounts: tuple[tuple[int, str], ...]
    total_col: int | None


def _find_layout(rows: Sequence[Sequence[object]]) -> _Layout | None:
    for idx, row in enumerate(rows[:HEADER_SEARCH_ROWS]):
        texts = [clean(v).lower() for v in row]
        level1 = next((c for c, t in enumerate(texts) if t.startswith("статья ддс 1")), None)
        direction = next((c for c, t in enumerate(texts) if t.startswith("приход/расход")), None)
        if level1 is None or direction is None:
            continue
        level2 = next((c for c, t in enumerate(texts) if t.startswith("статья ддс 2")), None)
        activity = next((c for c, t in enumerate(texts) if t.startswith("тип статьи")), 0)
        accounts: list[tuple[int, str]] = []
        total_col = None
        for col in range(direction + 1, len(row)):
            name = clean(row[col])
            if not name:
                continue
            if is_total_label(name):
                total_col = col
            else:
                accounts.append((col, name))
        if accounts:
            return _Layout(idx, activity, level1, level2, direction, tuple(accounts), total_col)
    return None


def _cell(row: Sequence[object], col: int | None) -> str:
    return clean(row[col]) if col is not None and col < len(row) else ""


def _num(row: Sequence[object], col: int, row_number: int, account: str) -> Decimal:
    if col >= len(row):
        return ZERO
    try:
        return parse_decimal(row[col])
    except NumberFormatError as exc:
        raise ParseError(f"Строка {row_number}, счёт «{account}»: {exc}.") from exc


@dataclass
class _Cursor:
    """Где мы в иерархии статей: тип → статья 1-го уровня → статья 2-го уровня."""

    activity: str = ""
    article: str = ""
    subarticle: str = ""


def parse_rows(rows: Sequence[Sequence[object]], sheet_name: str = "") -> CashFlowReport | None:
    """Разбирает лист с ДДС. None — если это не он."""
    layout = _find_layout(rows)
    if layout is None:
        return None

    opening: dict[str, Decimal] = {}
    closing: dict[str, Decimal] = {}
    opening_total = closing_total = None
    movements: list[CashMovement] = []
    article_totals: dict[str, Decimal] = {}
    cur = _Cursor()

    for idx in range(layout.header_row + 1, len(rows)):
        row, row_number = rows[idx], idx + 1
        first = _cell(row, layout.activity_col).lower()
        if first.startswith("остаток на начало") or first.startswith("остаток на конец"):
            balances = {name: _num(row, col, row_number, name) for col, name in layout.accounts}
            total = _num(row, layout.total_col, row_number, "Итого") if layout.total_col else None
            if first.startswith("остаток на начало"):
                opening, opening_total = balances, total
                continue
            closing, closing_total = balances, total
            break  # ниже — ручные заметки

        direction = _cell(row, layout.direction_col).lower()
        level1 = _cell(row, layout.level1_col)
        level2 = _cell(row, layout.level2_col)
        if direction in {_IN, _OUT}:
            if first:
                cur.activity = _cell(row, layout.activity_col)
            if level1:
                cur.article, cur.subarticle = level1, ""
            if level2:
                cur.subarticle = level2
            movements += _movements(row, row_number, layout, cur, direction)
        elif level2:
            cur.subarticle = ""  # итог статьи 2-го уровня закрывает её
        elif level1:
            cur.subarticle = ""
            if layout.total_col is not None:
                article_totals[level1] = _num(row, layout.total_col, row_number, "Итого")

    if not movements and not opening:
        return None
    return CashFlowReport(
        meta=_meta(rows, sheet_name, layout),
        accounts=tuple(name for _, name in layout.accounts),
        opening=opening,
        closing=closing,
        movements=tuple(movements),
        opening_total=opening_total,
        closing_total=closing_total,
        file_article_totals=article_totals,
    )


def _movements(
    row: Sequence[object], row_number: int, layout: _Layout, cur: _Cursor, direction: str
) -> list[CashMovement]:
    out = []
    kind = Direction.IN if direction == _IN else Direction.OUT
    for col, account in layout.accounts:
        value = _num(row, col, row_number, account)
        if value == ZERO:
            continue
        out.append(
            CashMovement(
                activity=cur.activity,
                article=cur.article or "Без статьи",
                subarticle=cur.subarticle,
                account=account,
                direction=kind,
                amount=value if kind is Direction.IN else -value,
                row_number=row_number,
            )
        )
    return out


def _meta(rows: Sequence[Sequence[object]], sheet_name: str, layout: _Layout) -> ReportMeta:
    title = ""
    period = None
    for row in rows[: layout.header_row]:
        for value in row:
            text = clean(value)
            if text and not title and "отч" in text.lower():
                title = text
            if text and period is None:
                period = find_period(text)
    date_from, date_to = period if period else (None, None)
    return ReportMeta(
        title=title or "Отчет о движении денежных средств",
        date_from=date_from,
        date_to=date_to,
        sheet_name=sheet_name,
        source_format=FORMAT_ID,
    )
