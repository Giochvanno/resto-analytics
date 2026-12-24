"""Касса NEON Alisa в .xlsx.

Листы:
    «Касса»   — вверху четыре строки владельца (на начало, приход, расход, на конец) и проверка;
                ниже — что реально пришло и ушло, переводы между кассами, инкассация, оплата
                счетов и обслуживание, продажи по отделам и все типы операций.
    «Расходы» — статьи расходов от крупных к мелким, с долей; инкассация отдельно.
"""

from __future__ import annotations

import io
from decimal import Decimal

from openpyxl import Workbook
from openpyxl.worksheet.worksheet import Worksheet

from resto_analytics.export.styles import (
    BOLD,
    GREY,
    MONEY,
    MUTED,
    PCT,
    TITLE,
    TOTAL_FILL,
    finish_table,
    fit_width_landscape,
    header_row,
    num,
)
from resto_analytics.reports.cashbox import CashboxSummary, describe_type

OK_MARK = "✓"


def cashbox_filename(summary: CashboxSummary) -> str:
    meta = summary.meta
    if meta.date_from and meta.date_to:
        return f"Касса_{meta.date_from:%d.%m.%y}-{meta.date_to:%d.%m.%y}.xlsx"
    return "Касса.xlsx"


def write_cashbox_xlsx(summary: CashboxSummary) -> bytes:
    wb = Workbook()
    ws = wb.active
    assert ws is not None  # у нового Workbook всегда есть активный лист
    ws.title = "Касса"
    _write_cash_sheet(ws, summary)
    _write_expenses_sheet(wb.create_sheet("Расходы"), summary)
    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


def _put(ws: Worksheet, row: int, label: str, value: Decimal | None, *, bold: bool = False) -> None:
    label_cell = ws.cell(row=row, column=1, value=label)
    cell = ws.cell(row=row, column=2, value=None if value is None else num(value))
    cell.number_format = MONEY
    if bold:
        label_cell.font = BOLD
        cell.font = BOLD


def _check_text(summary: CashboxSummary) -> str:
    if summary.balance_ok is None:
        return "остатков в файле нет — проверить нечем"
    if summary.balance_ok:
        return f"{OK_MARK} на начало + приход − расход = на конец"
    return "не сходится: начало + приход − расход ≠ конец"


def _write_cash_sheet(ws: Worksheet, s: CashboxSummary) -> None:
    ws["A1"] = "Касса"
    ws["A1"].font = TITLE
    ws["A2"] = s.meta.period_label or "период не указан"
    ws["A2"].font = MUTED

    row = 4
    for label, value in (
        ("Остаток на начало", s.opening),
        ("Приход", s.income),
        ("Расход", s.expense),
        ("Остаток на конец", s.closing),
    ):
        _put(ws, row, label, value, bold=True)
        row += 1
    ws.cell(row=row, column=1, value=_check_text(s)).font = MUTED

    row += 2
    ws.cell(
        row=row, column=1, value="Реально, без переводов между кассами и инкассации"
    ).font = BOLD
    for label, value in (
        ("Пришло", s.real_income),
        ("Ушло", s.real_expense),
        ("Итог", s.real_net),
        ("Переложили между своими кассами", s.transfers_out),
        ("Вывезли на счёт (инкассация)", s.collection),
    ):
        row += 1
        _put(ws, row, label, value)

    row += 2
    ws.cell(row=row, column=1, value="Оплата счетов").font = BOLD
    for label, value in (
        ("Гости заплатили по счетам", s.bills_paid),
        ("Продажи по отделам", s.sales),
    ):
        row += 1
        _put(ws, row, label, value)
    for dept in s.departments:
        row += 1
        _put(ws, row, f"    {dept.name}", dept.amount)
    row += 1
    _put(ws, row, "Обслуживание (оплачено сверх продаж)", s.service)
    if s.service_pct is not None:
        cell = ws.cell(row=row, column=3, value=float(round(s.service_pct, 1)))
        cell.number_format = PCT
        ws.cell(row=row, column=4, value="% от продаж").font = MUTED

    row += 2
    header_row(ws, ("Тип операции", "Сумма, тг", "Как считаем"), row=row)
    for t in _types(s):
        row += 1
        ws.cell(row=row, column=1, value=t[0])
        ws.cell(row=row, column=2, value=num(t[1])).number_format = MONEY
        ws.cell(row=row, column=3, value=t[2]).font = GREY
    for col, width in zip("ABCD", (44, 18, 30, 12), strict=True):
        ws.column_dimensions[col].width = width
    fit_width_landscape(ws)


def _types(s: CashboxSummary) -> list[tuple[str, Decimal, str]]:
    """Типы операций и как каждый учтён в «реально пришло / ушло»."""
    return [(t.name, t.amount, describe_type(s, t.name)) for t in s.types]


def _write_expenses_sheet(ws: Worksheet, s: CashboxSummary) -> None:
    heads = ("Статья", "Сумма, тг", "Доля в расходах, %")
    header_row(ws, heads)
    n = 1
    for article in s.expenses:
        n += 1
        ws.cell(row=n, column=1, value=article.name)
        ws.cell(row=n, column=2, value=num(article.amount)).number_format = MONEY
        share = None if s.articles_include_transfers else s.share(article.amount)
        cell = ws.cell(row=n, column=3, value=None if share is None else float(round(share, 1)))
        cell.number_format = PCT
    n += 1
    for col in range(1, 4):
        ws.cell(row=n, column=col).fill = TOTAL_FILL
        ws.cell(row=n, column=col).font = BOLD
    ws.cell(row=n, column=1, value="Итого расходов")
    total = sum((a.amount for a in s.expenses), Decimal(0))
    ws.cell(row=n, column=2, value=num(total)).number_format = MONEY
    if s.collection:
        n += 2
        ws.cell(row=n, column=1, value="Инкассация — вывезли на счёт, не расход").font = GREY
        ws.cell(row=n, column=2, value=num(s.collection)).number_format = MONEY
    if s.articles_include_transfers:
        n += 2
        moved = f"{round(s.transfers_out):,}".replace(",", " ")
        note = (
            f"Статьи взяты из «Отчета по кассе» и включают переводы между кассами ({moved} тг). "
            "Точные статьи — в выгрузке блока «Расходы»."
        )
        ws.cell(row=n, column=1, value=note).font = MUTED
    finish_table(ws, heads, 0, widths=(40, 18, 18))
    fit_width_landscape(ws)
