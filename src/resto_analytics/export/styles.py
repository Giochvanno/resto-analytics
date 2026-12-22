"""Общий вид таблиц: шрифты, заливки, форматы чисел. Один для всех выгрузок."""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal

from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.worksheet import Worksheet

MONEY = "#,##0"
COEF = "0.00"
PCT = "0.0"
DASH = "—"

INK = "16213A"
HEAD_FILL = PatternFill("solid", fgColor="E3E9F3")
TOTAL_FILL = PatternFill("solid", fgColor="F3F5F9")
CRIT_FILL = PatternFill("solid", fgColor="F8D7D4")
WARN_FILL = PatternFill("solid", fgColor="FCEBC7")
THIN = Side(style="thin", color="C9D0DC")
BORDER = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)
TOTAL_BORDER = Border(left=THIN, right=THIN, top=Side(style="medium", color=INK), bottom=THIN)
BOLD = Font(bold=True, color=INK)
TITLE = Font(bold=True, size=14, color=INK)
MUTED = Font(size=9, color="5B6478")
GREY = Font(color="8A93A6")
WRAP_CENTER = Alignment(wrap_text=True, vertical="center", horizontal="center")


def num(value: Decimal) -> float:
    # В xlsx числа всё равно хранятся как double; округляем до тиынов, чтобы не тащить хвосты.
    return float(round(value, 2))


def header_row(ws: Worksheet, heads: Sequence[str], row: int = 1) -> None:
    for col_idx, text in enumerate(heads, start=1):
        cell = ws.cell(row=row, column=col_idx, value=text)
        cell.font = BOLD
        cell.fill = HEAD_FILL
        cell.alignment = WRAP_CENTER


def finish_table(
    ws: Worksheet, heads: Sequence[str], last_row: int, widths: Sequence[int], head_row: int = 1
) -> None:
    for col_idx, width in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(col_idx)].width = width
    ws.freeze_panes = f"A{head_row + 1}"
    if last_row > head_row:
        ws.auto_filter.ref = f"A{head_row}:{get_column_letter(len(heads))}{last_row}"
