"""Движение денег в .xlsx.

Листы:
    «Деньги»   — вверху четыре строки, которые просил владелец (остаток на начало, приход,
                 расход, остаток на конец), под ними — то же по каждому счёту с проверкой
                 «начало + приход − расход = конец»
    «Статьи»   — откуда пришли и куда ушли деньги; перемещения между своими счетами отдельно
    «Проверки» — что не сходится и где минус на денежном счёте (если такое есть)

Остаток на конец пишем тот, что посчитала iiko. С formulas=True итоги и проверка —
формулами, чтобы можно было поправить цифру руками и увидеть результат.
"""

from __future__ import annotations

import io
from decimal import Decimal

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font
from openpyxl.worksheet.worksheet import Worksheet

from resto_analytics.export.excel import ExcelOptions
from resto_analytics.export.styles import (
    BOLD,
    CRIT_FILL,
    GREY,
    MONEY,
    MUTED,
    PCT,
    TITLE,
    TOTAL_FILL,
    WARN_FILL,
    finish_table,
    fit_width_landscape,
    header_row,
    num,
)
from resto_analytics.reports.cashflow import (
    AccountRow,
    ArticleRow,
    CashFlowSummary,
    CashIssueKind,
)

OK_MARK = "✓"
CENTER = Alignment(horizontal="center")
ACCOUNT_HEADS = (
    "Счёт",
    "Остаток на начало, тг",
    "Приход, тг",
    "Расход, тг",
    "Остаток на конец, тг",
    "Проверка",
)
ARTICLE_HEADS = ("Статья", "Приход, тг", "Расход, тг", "Итог, тг", "Доля в расходах, %")
ISSUE_HEADS = ("Что проверить", "Счёт / статья", "Сумма, тг", "Подсказка")


def cashflow_filename(summary: CashFlowSummary) -> str:
    meta = summary.meta
    if meta.date_from and meta.date_to:
        return f"Движение_денег_{meta.date_from:%d.%m.%y}-{meta.date_to:%d.%m.%y}.xlsx"
    return "Движение_денег.xlsx"


def write_cashflow_xlsx(summary: CashFlowSummary, options: ExcelOptions | None = None) -> bytes:
    options = options or ExcelOptions()
    wb = Workbook()
    ws = wb.active
    assert ws is not None  # у нового Workbook всегда есть активный лист
    ws.title = "Деньги"
    _write_money_sheet(ws, summary, options)
    _write_articles_sheet(wb.create_sheet("Статьи"), summary)
    if summary.issues:
        _write_issues_sheet(wb.create_sheet("Проверки"), summary)
    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


def _check_text(row: AccountRow) -> str:
    if row.balance_ok:
        return OK_MARK
    return f"не сходится на {num(row.closing - row.expected_closing):,.0f}".replace(",", " ")


def _write_money_sheet(ws: Worksheet, summary: CashFlowSummary, options: ExcelOptions) -> None:
    ws["A1"] = "Движение денег"
    ws["A1"].font = TITLE
    period = summary.meta.period_label
    ws["A2"] = (
        f"{period} · счетов с движением: {len(summary.moved_accounts)} из {len(summary.accounts)}"
    )
    ws["A2"].font = MUTED

    head = 12  # строка заголовка таблицы по счетам
    first, last = head + 1, head + len(summary.accounts)
    total_row = last + 1
    t = summary.total
    top = (
        ("Остаток на начало", t.opening, "B"),
        ("Приход", t.income, "C"),
        ("Расход", t.expense, "D"),
        ("Остаток на конец", t.closing, "E"),
    )
    for offset, (label, value, col) in enumerate(top):
        row = 4 + offset
        ws.cell(row=row, column=1, value=label).font = BOLD
        cell = ws.cell(row=row, column=2)
        cell.value = f"={col}{total_row}" if options.formulas else num(value)
        cell.number_format = MONEY
        cell.font = BOLD
    ws["C7"] = (
        f'=IF(ABS(B4+B5-B6-B7)<=1,"{OK_MARK} начало + приход − расход = конец","не сходится")'
        if options.formulas
        else (
            f"{OK_MARK} начало + приход − расход = конец"
            if t.balance_ok
            else "не сходится — см. лист «Проверки»"
        )
    )
    ws["A9"] = "Без перемещений между своими счетами:"
    ws["A9"].font = BOLD
    ws["A10"] = (
        f"пришло {_money(summary.real_income)} · ушло {_money(summary.real_expense)} · "
        f"итог {_money(summary.real_income - summary.real_expense)}"
    )
    if summary.internal_volume:
        ws["A11"] = f"ещё {_money(summary.internal_volume)} переложили со счёта на счёт"
        ws["A11"].font = MUTED

    header_row(ws, ACCOUNT_HEADS, row=head)
    for n, account in enumerate(summary.accounts, start=first):
        _account_row(ws, n, account, options)
    _total_row(ws, total_row, t, rows=(first, last), options=options)
    finish_table(ws, ACCOUNT_HEADS, total_row - 1, widths=(36, 19, 17, 17, 19, 22), head_row=head)
    fit_width_landscape(ws)


def _account_row(ws: Worksheet, n: int, row: AccountRow, options: ExcelOptions) -> None:
    values: tuple[str | float | None, ...] = (
        row.name,
        num(row.opening),
        num(row.income) or None,  # пустая клетка вместо 0: видно, где было движение
        num(row.expense) or None,
        num(row.closing),
    )
    for col, value in enumerate(values, start=1):
        cell = ws.cell(row=n, column=col, value=value)
        if col > 1:
            cell.number_format = MONEY
        if not row.moved:
            cell.font = GREY
    check = ws.cell(row=n, column=6)
    check.alignment = CENTER
    check.value = (
        f'=IF(ABS(B{n}+C{n}-D{n}-E{n})<=1,"{OK_MARK}","не сходится")'
        if options.formulas
        else _check_text(row)
    )
    if not row.balance_ok:
        check.fill = CRIT_FILL
    if row.is_money and row.closing < 0:
        ws.cell(row=n, column=5).fill = CRIT_FILL


def _total_row(
    ws: Worksheet, n: int, t: AccountRow, *, rows: tuple[int, int], options: ExcelOptions
) -> None:
    first, last = rows
    ws.cell(row=n, column=1, value="Итого")
    for letter, value in zip("BCDE", (t.opening, t.income, t.expense, t.closing), strict=True):
        cell = ws[f"{letter}{n}"]
        cell.value = f"=SUM({letter}{first}:{letter}{last})" if options.formulas else num(value)
        cell.number_format = MONEY
    ws.cell(row=n, column=6, value=OK_MARK if t.balance_ok else "не сходится").alignment = CENTER
    for col in range(1, 7):
        ws.cell(row=n, column=col).font = BOLD
        ws.cell(row=n, column=col).fill = TOTAL_FILL


def _money(value: Decimal) -> str:
    sign = "−" if value < 0 else ""
    return f"{sign}{abs(round(value)):,} тг".replace(",", " ")


def _write_articles_sheet(ws: Worksheet, summary: CashFlowSummary) -> None:
    header_row(ws, ARTICLE_HEADS)
    n = 2
    spent = summary.real_expense

    def section(title: str) -> None:
        nonlocal n
        cell = ws.cell(row=n, column=1, value=title)
        cell.font = BOLD
        for col in range(1, len(ARTICLE_HEADS) + 1):
            ws.cell(row=n, column=col).fill = TOTAL_FILL
        n += 1

    def put(name: str, article: ArticleRow, *, share: bool, font: Font | None = None) -> None:
        nonlocal n
        values: tuple[str | float | None, ...] = (
            name,
            num(article.income) or None,
            num(article.expense) or None,
            num(article.net),
            float(round(-article.net * 100 / spent, 1)) if share and spent else None,
        )
        for col, value in enumerate(values, start=1):
            cell = ws.cell(row=n, column=col, value=value)
            cell.number_format = (MONEY, MONEY, MONEY, MONEY, PCT)[col - 1] if col > 1 else "@"
            if font is not None:
                cell.font = font
        n += 1

    if summary.incomes:
        section("Пришло")
        for article in summary.incomes:
            put(article.name, article, share=False)
    if summary.expenses:
        section("Ушло")
        for article in summary.expenses:
            put(article.name, article, share=True)
            for sub in article.subarticles:
                put(f"    {sub.name}", sub, share=True, font=GREY)
    total = ArticleRow("Итого без перемещений", "", summary.real_income, summary.real_expense)
    put(total.name, total, share=False, font=BOLD)
    if summary.transfers:
        section("Статьи только из перемещений между своими счетами — в итог не входят")
        for article in summary.transfers:
            put(article.name, article, share=False, font=GREY)
    finish_table(ws, ARTICLE_HEADS, 0, widths=(44, 17, 17, 17, 14))
    fit_width_landscape(ws)


def _write_issues_sheet(ws: Worksheet, summary: CashFlowSummary) -> None:
    header_row(ws, ISSUE_HEADS)
    for n, issue in enumerate(summary.issues, start=2):
        kind = ws.cell(row=n, column=1, value=issue.kind.label)
        kind.fill = WARN_FILL if issue.kind is CashIssueKind.NEGATIVE_MONEY else CRIT_FILL
        ws.cell(row=n, column=2, value=issue.subject)
        ws.cell(row=n, column=3, value=num(issue.amount)).number_format = MONEY
        ws.cell(row=n, column=4, value=issue.kind.hint)
    finish_table(ws, ISSUE_HEADS, len(summary.issues) + 1, widths=(34, 36, 17, 64))
    fit_width_landscape(ws)
