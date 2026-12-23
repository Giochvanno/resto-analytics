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
from openpyxl.workbook.workbook import Workbook

from resto_analytics.parsing.errors import ParseError

HEADER_SEARCH_ROWS = 40

_WS = re.compile(r"\s+")
_PERIOD = re.compile(
    r"с\s*(\d{1,2})\.(\d{1,2})\.(\d{2,4})\s*по\s*(\d{1,2})\.(\d{1,2})\.(\d{2,4})", re.I
)
_TOTAL = re.compile(r"^\s*итого", re.I)
_BAD_UNDERLINE = re.compile(
    rb'<u val="(?!single"|double"|singleAccounting"|doubleAccounting")[^"]*"\s*/>'
)
"""Подчёркивание с недопустимым значением (NEON Alisa пишет val="true"): Excel его прощает,
openpyxl — нет. Заменяем на обычное подчёркивание; на цифры это не влияет."""
_STYLES = "xl/styles.xml"
CANT_OPEN = (
    "Не получилось открыть файл как Excel (.xlsx). "
    "Выгрузите отчёт из учётной программы заново в формате Excel."
)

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


def repair_styles(data: bytes) -> bytes | None:
    """Копия книги с исправленными стилями или None, если чинить нечего.

    Сами данные не трогаем: меняется только оформление, которое мы всё равно не читаем.
    """
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as src:
            if _STYLES not in src.namelist():
                return None
            styles = src.read(_STYLES)
            fixed = _BAD_UNDERLINE.sub(b"<u/>", styles)
            if fixed == styles:
                return None
            out = io.BytesIO()
            with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as dst:
                for item in src.infolist():
                    dst.writestr(item, fixed if item.filename == _STYLES else src.read(item))
    except zipfile.BadZipFile:
        return None
    return out.getvalue()


_OPEN_ERRORS = (
    zipfile.BadZipFile,
    InvalidFileException,
    KeyError,
    OSError,
    ValueError,
    SyntaxError,  # битый XML внутри книги: ElementTree и lxml бросают наследников SyntaxError
)


def open_workbook(data: bytes) -> Workbook:
    """Книга только для чтения значений. Битые стили чиним и пробуем ещё раз."""
    try:
        return load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except _OPEN_ERRORS as exc:
        repaired = repair_styles(data) if isinstance(exc, ValueError) else None
        if repaired is None:
            raise ParseError(CANT_OPEN) from exc
        try:
            return load_workbook(io.BytesIO(repaired), read_only=True, data_only=True)
        except _OPEN_ERRORS as again:
            raise ParseError(CANT_OPEN) from again


def iter_sheets(source: bytes | BinaryIO | Path) -> Iterator[Sheet]:
    """Листы книги как списки строк. Бросает ParseError, если это не Excel."""
    data = read_bytes(source)
    if not data:
        raise ParseError("Файл пустой.")
    workbook = open_workbook(data)
    try:
        for sheet in workbook.worksheets:
            # Некоторые генераторы пишут неверный размер листа — пересчитываем.
            reset = getattr(sheet, "reset_dimensions", None)
            if callable(reset):
                reset()
            yield Sheet(sheet.title, tuple(tuple(r) for r in sheet.iter_rows(values_only=True)))
    finally:
        workbook.close()
