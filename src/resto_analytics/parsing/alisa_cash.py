"""«Отчет по кассе» NEON Alisa и выгрузки его блоков «Приходы» / «Расходы».

Главная выгрузка:

    Отчет по кассе от: 01 ноября 2026 до: 30 ноября 2026
    № | Тип                     | Наличные | Безналичные | … | Итого
    1 | Приход                  | …                            | 9 394
    2 | Приход из другой кассы  |                              | 5 000
    …
      | Баланс                  | …
    Приходы          |   |       | Расходы   |              |
    69 394           |   |       | 60 500    |              |
    Оплата счета     |   | 55000 | Поставщик |              | 30 000
                     | Наличные | 55000 |  | Безналичные   | 30 000   ← тип оплаты, пропускаем
    …
    Отделы
    Все отделы       |   | 50 000
    Кухня            |   | 20 000
    Баланс дня:      | 8 894
    На начало дня:   | 1 000
    Приходы:         | 69 394
    Расходы:         | 60 500
    На конец дня:    | 9 894

Выгрузка блока («Расходы» или «Приходы»): заголовок с периодом, слово «Расходы», итог, затем
статьи (название в первом столбце, сумма в пятом), под ними — тип оплаты и сами операции.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import date
from decimal import Decimal

from resto_analytics.domain.cashbox import Amount, CashboxDetails, CashboxReport
from resto_analytics.domain.cashflow import Direction
from resto_analytics.domain.models import ReportMeta
from resto_analytics.domain.money import NumberFormatError, parse_decimal
from resto_analytics.parsing.common import HEADER_SEARCH_ROWS, clean
from resto_analytics.parsing.errors import ParseError

REPORT_FORMAT_ID = "alisa_cashbox"
DETAILS_FORMAT_ID = "alisa_cashbox_details"
TITLE = "Отчет по кассе"

_MONTHS = {
    "января": 1, "февраля": 2, "марта": 3, "апреля": 4, "мая": 5, "июня": 6,
    "июля": 7, "августа": 8, "сентября": 9, "октября": 10, "ноября": 11, "декабря": 12,
}  # fmt: skip
_RU_DATE = re.compile(r"(\d{1,2})\s+([а-яё]+)\s+(\d{4})", re.IGNORECASE)
_DETAIL_AMOUNT_COL = 4
_ARTICLE_AMOUNT_SHIFT = 2
"""В блоках «Приходы»/«Расходы» сумма статьи — через столбец от её названия."""


def find_ru_period(text: str) -> tuple[date, date] | None:
    """«от: 01 ноября 2026 до: 30 ноября 2026» → (2026-11-01, 2026-11-30)."""
    found = []
    for day, month, year in _RU_DATE.findall(text):
        number = _MONTHS.get(month.lower())
        if number is None:
            continue
        try:
            found.append(date(int(year), number, int(day)))
        except ValueError:
            return None
    if len(found) < 2:
        return None
    return found[0], found[1]


def _text(row: Sequence[object], col: int) -> str:
    return clean(row[col]) if col < len(row) else ""


def _amount(row: Sequence[object], col: int, row_number: int, what: str) -> Decimal:
    value = row[col] if col < len(row) else None
    try:
        return parse_decimal(value)
    except NumberFormatError as exc:
        raise ParseError(f"Строка {row_number}, «{what}»: {exc}.") from exc


def _title(rows: Sequence[Sequence[object]]) -> tuple[str, tuple[date, date] | None]:
    for row in rows[:HEADER_SEARCH_ROWS]:
        for value in row:
            text = clean(value)
            if text.lower().startswith(TITLE.lower()):
                return text, find_ru_period(text)
    return "", None


def _meta(title: str, period: tuple[date, date] | None, sheet: str, fmt: str) -> ReportMeta:
    date_from, date_to = period if period else (None, None)
    return ReportMeta(
        title=TITLE if title else "",
        date_from=date_from,
        date_to=date_to,
        sheet_name=sheet,
        source_format=fmt,
    )


# ---------- главная выгрузка ----------


def _types_table(
    rows: Sequence[Sequence[object]],
) -> tuple[int, tuple[Amount, ...]] | None:
    """Таблица «Тип»: где кончается и что в ней. None — если её нет."""
    for idx, row in enumerate(rows[:HEADER_SEARCH_ROWS]):
        texts = [clean(v).lower() for v in row]
        if "тип" not in texts or "итого" not in texts:
            continue
        name_col, total_col = texts.index("тип"), texts.index("итого")
        types: list[Amount] = []
        for n in range(idx + 1, len(rows)):
            name = _text(rows[n], name_col)
            if not name:
                continue
            if name.lower() == "баланс":
                return n, tuple(types)
            types.append(Amount(name, _amount(rows[n], total_col, n + 1, name)))
        return None
    return None


def _blocks(
    rows: Sequence[Sequence[object]], start: int
) -> tuple[tuple[Amount, ...], tuple[Amount, ...], int] | None:
    """Статьи из блоков «Приходы» (слева) и «Расходы» (справа)."""
    for idx in range(start, len(rows)):
        texts = [clean(v).lower() for v in rows[idx]]
        if "приходы" not in texts or "расходы" not in texts:
            continue
        in_col, out_col = texts.index("приходы"), texts.index("расходы")
        incomes: list[Amount] = []
        expenses: list[Amount] = []
        for n in range(idx + 2, len(rows)):  # +1 — строка с итогами блоков
            row = rows[n]
            if _text(row, 0).lower() == "отделы":
                return tuple(incomes), tuple(expenses), n
            for col, target in ((in_col, incomes), (out_col, expenses)):
                name = _text(row, col)
                if name:
                    amount = _amount(row, col + _ARTICLE_AMOUNT_SHIFT, n + 1, name)
                    target.append(Amount(name, amount))
        return tuple(incomes), tuple(expenses), len(rows)
    return None


_FOOTER = {
    "на начало дня": "opening",
    "приходы": "income",
    "расходы": "expense",
    "на конец дня": "closing",
}


def parse_report_rows(
    rows: Sequence[Sequence[object]], sheet_name: str = ""
) -> CashboxReport | None:
    """«Отчет по кассе» NEON Alisa. None — если это не он."""
    title, period = _title(rows)
    types = _types_table(rows)
    if not title or types is None:
        return None
    after_types, type_rows = types
    blocks = _blocks(rows, after_types)
    if blocks is None:
        return None
    incomes, expenses, departments_row = blocks

    departments: list[Amount] = []
    footer: dict[str, Decimal] = {}
    for n in range(departments_row + 1, len(rows)):
        row = rows[n]
        label = _text(row, 0).rstrip(":").strip().lower()
        if not label:
            continue
        if label in _FOOTER:
            footer[_FOOTER[label]] = _amount(row, 1, n + 1, label)
        elif not footer and label != "баланс дня":
            departments.append(Amount(_text(row, 0), _amount(row, 2, n + 1, label)))
        elif label == "баланс дня":
            continue
    if "income" not in footer or "expense" not in footer:
        return None
    return CashboxReport(
        meta=_meta(title, period, sheet_name, REPORT_FORMAT_ID),
        opening=footer.get("opening"),
        income=footer["income"],
        expense=footer["expense"],
        closing=footer.get("closing"),
        types=type_rows,
        income_articles=incomes,
        expense_articles=expenses,
        departments=tuple(departments),
    )


# ---------- выгрузка блока «Расходы» / «Приходы» ----------


def parse_details_rows(
    rows: Sequence[Sequence[object]], sheet_name: str = ""
) -> CashboxDetails | None:
    """Выгрузка блока «Расходы» или «Приходы». None — если это не она."""
    title, period = _title(rows)
    if not title:
        return None
    for idx, row in enumerate(rows[:HEADER_SEARCH_ROWS]):
        label = _text(row, 0).lower()
        if label not in {"расходы", "приходы"} or any(_text(row, c) for c in range(1, len(row))):
            continue
        if idx + 1 >= len(rows):
            return None
        total = _amount(rows[idx + 1], 0, idx + 2, label)
        articles = [
            Amount(_text(r, 0), _amount(r, _DETAIL_AMOUNT_COL, n + 1, _text(r, 0)))
            for n, r in enumerate(rows[idx + 2 :], start=idx + 2)
            if _text(r, 0)
        ]
        return CashboxDetails(
            meta=_meta(title, period, sheet_name, DETAILS_FORMAT_ID),
            direction=Direction.OUT if label == "расходы" else Direction.IN,
            total=total,
            articles=tuple(articles),
        )
    return None
