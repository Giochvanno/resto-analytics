"""Общее для всех парсеров: открыть Excel, почистить текст, найти период и строку «Итого»."""

from __future__ import annotations

import io
import re
import zipfile
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import BinaryIO

from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException

from resto_analytics.parsing.errors import ParseError

HEADER_SEARCH_ROWS = 40

_WS = re.compile(r"\s+")
_PERIOD = re.compile(
    r"с\s*(\d{1,2})\.(\d{1,2})\.(\d{2,4})\s*по\s*(\d{1,2})\.(\d{1,2})\.(\d{2,4})", re.I
)
_TOTAL = re.compile(r"^\s*итого", re.I)

Rows = Sequence[Sequence[object]]


def clean(value: object) -> str:
    """Текст ячейки без лишних пробелов и переносов."""
    return "" if value is None else _WS.sub(" ", str(value)).strip()


def is_blank(row: Sequence[object]) -> bool:
    return all(clean(v) == "" for v in row)


def is_total_row(row: Sequence[object]) -> bool:
    return any(isinstance(v, str) and _TOTAL.match(v) for v in row)


def is_total_label(value: object) -> bool:
    return bool(_TOTAL.match(clean(value)))


def _short_date(day: str, month: str, year: str) -> date | None:
    y = int(year)
    if y < 100:
        y += 2000
    try:
        return date(y, int(month), int(day))
    except ValueError:
        return None


def find_period(text: str) -> tuple[date | None, date | None] | None:
    """«… с 01.11.26 по 30.11.26 …» → (date_from, date_to)."""
    m = _PERIOD.search(text)
    if m is None:
        return None
    return _short_date(*m.group(1, 2, 3)), _short_date(*m.group(4, 5, 6))


def read_bytes(source: bytes | BinaryIO | Path) -> bytes:
    if isinstance(source, bytes):
        return source
    if isinstance(source, Path):
        return source.read_bytes()
    return source.read()


@dataclass(frozen=True, slots=True)
class Sheet:
    title: str
    rows: tuple[tuple[object, ...], ...]


def iter_sheets(source: bytes | BinaryIO | Path) -> Iterator[Sheet]:
    """Листы книги как списки строк. Бросает ParseError, если это не Excel."""
    data = read_bytes(source)
    if not data:
        raise ParseError("Файл пустой.")
    try:
        workbook = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except (zipfile.BadZipFile, InvalidFileException, KeyError, OSError, ValueError) as exc:
        raise ParseError(
            "Не получилось открыть файл как Excel (.xlsx). "
            "Выгрузите отчёт из iiko заново в формате Excel."
        ) from exc
    try:
        for sheet in workbook.worksheets:
            # Некоторые генераторы пишут неверный размер листа — пересчитываем.
            reset = getattr(sheet, "reset_dimensions", None)
            if callable(reset):
                reset()
            yield Sheet(sheet.title, tuple(tuple(r) for r in sheet.iter_rows(values_only=True)))
    finally:
        workbook.close()
