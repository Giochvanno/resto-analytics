"""Книга Excel из листов разных выгрузок: продажи и касса одного периода — в одном файле."""

from __future__ import annotations

import io

from openpyxl import Workbook


def empty_workbook() -> Workbook:
    """Книга без листов: каждая выгрузка добавляет свои листы в конец."""
    wb = Workbook()
    default = wb.active
    if default is not None:
        wb.remove(default)
    return wb


def workbook_bytes(wb: Workbook) -> bytes:
    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()
