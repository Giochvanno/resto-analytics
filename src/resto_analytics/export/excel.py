"""Выгрузка сводки в .xlsx в том же виде, что и во второй вкладке примера отца.

Листы:
    «Сводка»          — таблица по группам + «Итого»
    «Позиции»         — каждая позиция меню и в какую строку сводки она попала
    «Проверка данных» — позиции, на которые стоит посмотреть (если такие есть)

По умолчанию в ячейки пишутся готовые значения: такой файл одинаково открывается
в Excel, Google Sheets и в превью WhatsApp/Telegram на телефоне. С formulas=True
производные столбцы пишутся формулами, как в примере отца, — но тогда превью
на телефоне может показать пустые ячейки, пока файл не откроют в Excel.
"""

from __future__ import annotations

import io
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from openpyxl import Workbook
from openpyxl.styles import Alignment
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.worksheet import Worksheet

from resto_analytics.config import LastColumn, MarginBase
from resto_analytics.domain.money import percent
from resto_analytics.export.styles import (
    BOLD,
    BORDER,
    COEF,
    CRIT_FILL,
    DASH,
    HEAD_FILL,
    MONEY,
    MUTED,
    PCT,
    TITLE,
    TOTAL_BORDER,
    TOTAL_FILL,
    WARN_FILL,
    WRAP_CENTER,
    finish_table,
    header_row,
    num,
)
from resto_analytics.reports.data_checks import IssueKind
from resto_analytics.reports.group_summary import GroupRow, SalesSummary
from resto_analytics.reports.points import PointPart


@dataclass(frozen=True, slots=True)
class ExcelOptions:
    formulas: bool = False


def margin_base_label(summary: SalesSummary) -> str:
    """«…от продаж без обслуживания» — для подписей и примечаний."""
    if summary.config.margin_base is MarginBase.WITH_SERVICE:
        return "продаж с обслуживанием"
    return "продаж без обслуживания"


def _base_col(summary: SalesSummary, *, without: str, with_: str) -> str:
    """Буква столбца, от которого считаются доход и коэффициент."""
    return with_ if summary.config.margin_base is MarginBase.WITH_SERVICE else without


def last_column_title(summary: SalesSummary) -> str:
    if summary.config.last_column is LastColumn.EFFICIENCY:
        return "Эффективность, % (продажи / себестоимость × 100)"
    return "Доля в продажах, %"


def summary_filename(summary: SalesSummary) -> str:
    meta = summary.meta
    if meta.date_from and meta.date_to:
        return f"Сводка_продаж_{_d(meta.date_from)}-{_d(meta.date_to)}.xlsx"
    return "Сводка_продаж.xlsx"


def _d(value: date) -> str:
    return f"{value:%d.%m.%y}"


def _set(ws: Worksheet, ref: str, value: object, fmt: str | None = None) -> None:
    cell = ws[ref]
    cell.value = value
    cell.border = BORDER
    if fmt:
        cell.number_format = fmt


def has_service(summary: SalesSummary) -> bool:
    """Есть ли в отчёте обслуживание. Нет (как в «Отчете по блюдам» NEON Alisa) — его
    столбцы не показываем."""
    return summary.total.service != 0


def _ratio_or_dash(value: Decimal | None) -> float | str:
    return DASH if value is None else float(value)


def write_summary_xlsx(summary: SalesSummary, options: ExcelOptions | None = None) -> bytes:
    options = options or ExcelOptions()
    wb = Workbook()
    ws = wb.active
    assert ws is not None  # у нового Workbook всегда есть активный лист
    ws.title = "Сводка"
    _write_summary_sheet(ws, summary, options)
    _write_items_sheet(wb.create_sheet("Позиции"), summary, options)
    if len(summary.points) == 1:  # один ресторан (NEON Alisa): вместо точек — бар и кухня
        _write_departments_sheet(wb.create_sheet(DEPARTMENTS_SHEET), summary)
    elif summary.points:
        _write_points_sheet(wb.create_sheet("По точкам"), summary)
        _write_matrix_sheet(wb.create_sheet("Категории × точки"), summary)
    if summary.issues:
        _write_issues_sheet(wb.create_sheet("Проверка данных"), summary)

    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


DEPARTMENTS_SHEET = "Бар и кухня"

SUMMARY_HEADS = (
    "Продажа по группам",
    "Продажи без обслуживания, тг",
    "Обслуживание 10%, тг",
    "Продажи с обслуживанием, тг",
    "Себестоимость, тг",
    "Валовый доход, тг",
    "Средний коэффициент (продажи / себестоимость)",
)
# B — группа, C — без обслуживания, D — обслуживание, E — с обслуживанием,
# F — себестоимость, G — валовый доход, H — коэффициент, I — доля / эффективность
_SUMMARY_COLS = "BCDEFGHI"


def _write_summary_sheet(ws: Worksheet, summary: SalesSummary, options: ExcelOptions) -> None:
    meta = summary.meta
    ws["B2"] = meta.title
    ws["B2"].font = TITLE
    info = []
    if meta.restaurant:
        info.append(f"Ресторан: {meta.restaurant}")
    if len(summary.points) == 1:
        info.append(f"Бар и кухня — см. лист «{DEPARTMENTS_SHEET}»")
    elif summary.points:
        info.append(f"Точек: {len(summary.points)} — см. лист «По точкам»")
    elif meta.warehouses:
        info.append("Склады: " + ", ".join(meta.warehouses))
    info.append(f"Позиций в файле: {summary.line_count}")
    ws["B3"] = " · ".join(info)
    ws["B3"].font = MUTED

    for col_idx, text in enumerate((*SUMMARY_HEADS, last_column_title(summary)), start=2):
        cell = ws.cell(row=4, column=col_idx, value=text)
        cell.font = BOLD
        cell.fill = HEAD_FILL
        cell.alignment = WRAP_CENTER
        cell.border = BORDER
    ws.row_dimensions[4].height = 48

    first = 5
    last = first + len(summary.groups) - 1
    total_row = last + 1
    for offset, row in enumerate(summary.groups):
        _write_group_row(
            ws, n=first + offset, row=row, summary=summary, options=options, total_row=total_row
        )
    _write_total_row(ws, summary, options, first=first, last=last, total_row=total_row)

    notes_row = total_row + 2
    for i, text in enumerate(_notes(summary)):
        ws.cell(row=notes_row + i, column=2, value=text).font = MUTED

    widths = (2, 22, 16, 15, 16, 16, 16, 17, 17)
    for col, width in zip("A" + _SUMMARY_COLS, widths, strict=True):
        ws.column_dimensions[col].width = width
    ws.freeze_panes = "C5"
    if not has_service(summary):  # нечего показывать: столбцы скрыты, формулы целы
        for col in "DE":
            ws.column_dimensions[col].hidden = True
    ws.page_setup.orientation = "landscape"
    ws.page_setup.fitToWidth = 1
    if ws.sheet_properties.pageSetUpPr is not None:
        ws.sheet_properties.pageSetUpPr.fitToPage = True


def _write_group_row(
    ws: Worksheet,
    *,
    n: int,
    row: GroupRow,
    summary: SalesSummary,
    options: ExcelOptions,
    total_row: int,
) -> None:
    base = _base_col(summary, without="C", with_="E")
    efficiency = summary.config.last_column is LastColumn.EFFICIENCY
    _set(ws, f"B{n}", row.name)
    _set(ws, f"C{n}", num(row.sales_net), MONEY)
    _set(ws, f"D{n}", num(row.service), MONEY)
    _set(ws, f"F{n}", num(row.cost), MONEY)
    if options.formulas:
        _set(ws, f"E{n}", f"=C{n}+D{n}", MONEY)
        _set(ws, f"G{n}", f"={base}{n}-F{n}", MONEY)
        _set(ws, f"H{n}", f'=IF(F{n}=0,"{DASH}",{base}{n}/F{n})', COEF)
        last = (
            f'=IF(F{n}=0,"{DASH}",{base}{n}/F{n}*100)'
            if efficiency
            else f"={base}{n}/{base}${total_row}*100"
        )
        _set(ws, f"I{n}", last, PCT)
    else:
        _set(ws, f"E{n}", num(row.sales_total), MONEY)
        _set(ws, f"G{n}", num(row.gross), MONEY)
        _set(ws, f"H{n}", _ratio_or_dash(row.coefficient), COEF)
        _set(ws, f"I{n}", _ratio_or_dash(summary.last_value(row)), PCT)
    for col in "HI":
        ws[f"{col}{n}"].alignment = Alignment(horizontal="right")


def _write_total_row(
    ws: Worksheet,
    summary: SalesSummary,
    options: ExcelOptions,
    *,
    first: int,
    last: int,
    total_row: int,
) -> None:
    t = summary.total
    n = total_row
    base = _base_col(summary, without="C", with_="E")
    _set(ws, f"B{n}", "Итого")
    if options.formulas and summary.groups:
        for col in "CDEFG":
            _set(ws, f"{col}{n}", f"=SUM({col}{first}:{col}{last})", MONEY)
        _set(ws, f"H{n}", f'=IF(F{n}=0,"{DASH}",{base}{n}/F{n})', COEF)
        last_formula = (
            f'=IF(F{n}=0,"{DASH}",{base}{n}/F{n}*100)'
            if summary.config.last_column is LastColumn.EFFICIENCY
            else f"=SUM(I{first}:I{last})"
        )
        _set(ws, f"I{n}", last_formula, PCT)
    else:
        for col, value in zip(
            "CDEFG", (t.sales_net, t.service, t.sales_total, t.cost, t.gross), strict=True
        ):
            _set(ws, f"{col}{n}", num(value), MONEY)
        _set(ws, f"H{n}", _ratio_or_dash(t.coefficient), COEF)
        _set(ws, f"I{n}", _ratio_or_dash(summary.last_value(t)), PCT)
    for col in _SUMMARY_COLS:
        cell = ws[f"{col}{n}"]
        cell.font = BOLD
        cell.fill = TOTAL_FILL
        cell.border = TOTAL_BORDER


def _notes(summary: SalesSummary) -> list[str]:
    notes = [
        f"Валовый доход, коэффициент и доля считаются от {margin_base_label(summary)}.",
        "Валовый доход = продажи − себестоимость. "
        "Коэффициент = продажи / себестоимость (сколько тенге продаж на 1 тг себестоимости).",
        "Как строки собраны из позиций — на листе «Позиции».",
    ]
    rec = summary.reconciliation
    if rec is not None:
        if rec.ok:
            notes.append(
                "Сверка с «Итого» в файле: совпадает "
                f"({_money_text(rec.file_revenue)} тг с обслуживанием)."
            )
        else:
            notes.append(
                f"Внимание: сумма строк ({_money_text(rec.lines_revenue)} тг) не совпадает "
                f"с итогом файла ({_money_text(rec.file_revenue)} тг)."
            )
    if summary.excluded_lines:
        notes.append(f"Не учтено по настройкам: {summary.excluded_lines} позиц.")
    if summary.issues:
        notes.append(
            f"На что обратить внимание: {len(summary.issues)} позиц. — лист «Проверка данных»."
        )
    return notes


def _money_text(value: Decimal) -> str:
    return f"{round(value):,}".replace(",", " ")


def _write_items_sheet(ws: Worksheet, summary: SalesSummary, options: ExcelOptions) -> None:
    heads = [
        "Строка сводки",
        f"Группа в {summary.meta.system}",
        "Позиция",
        "Количество",
        "Без обслуживания, тг",
        "Обслуживание, тг",
        "С обслуживанием, тг",
        "Себестоимость, тг",
        "Валовый доход, тг",
        "Коэффициент",
    ]
    header_row(ws, heads)
    base = _base_col(summary, without="E", with_="G")
    n = 2
    for group in summary.groups:
        for item in group.items:
            ws.cell(row=n, column=1, value=group.name)
            ws.cell(row=n, column=2, value=item.source_group)
            ws.cell(row=n, column=3, value=item.name)
            ws.cell(row=n, column=4, value=float(item.quantity)).number_format = "0.##"
            ws.cell(row=n, column=5, value=num(item.sales_net))
            ws.cell(row=n, column=6, value=num(item.service))
            ws.cell(row=n, column=8, value=num(item.cost))
            if options.formulas:
                ws.cell(row=n, column=7, value=f"=E{n}+F{n}")
                ws.cell(row=n, column=9, value=f"={base}{n}-H{n}")
                ws.cell(row=n, column=10, value=f'=IF(H{n}=0,"{DASH}",{base}{n}/H{n})')
            else:
                ws.cell(row=n, column=7, value=num(item.sales_total))
                ws.cell(row=n, column=9, value=num(item.gross))
                ws.cell(row=n, column=10, value=_ratio_or_dash(item.coefficient))
            for col in range(5, 10):
                ws.cell(row=n, column=col).number_format = MONEY
            ws.cell(row=n, column=10).number_format = COEF
            n += 1
    finish_table(ws, heads, n - 1, widths=(16, 20, 44, 11, 15, 14, 15, 15, 15, 12))
    if not has_service(summary):
        for letter in "FG":
            ws.column_dimensions[letter].hidden = True


def _write_issues_sheet(ws: Worksheet, summary: SalesSummary) -> None:
    heads = [
        "Что проверить",
        "Позиция",
        "Строка сводки",
        "Продажи, тг",
        "Себестоимость, тг",
        "Коэффициент",
        "Строка в исходном файле",
        "Подсказка",
    ]
    header_row(ws, heads)
    for n, issue in enumerate(summary.issues, start=2):
        kind_cell = ws.cell(row=n, column=1, value=issue.kind.label)
        kind_cell.fill = CRIT_FILL if issue.kind is IssueKind.ZERO_COST else WARN_FILL
        ws.cell(row=n, column=2, value=issue.item)
        ws.cell(row=n, column=3, value=issue.group)
        ws.cell(row=n, column=4, value=num(issue.sales)).number_format = MONEY
        ws.cell(row=n, column=5, value=num(issue.cost)).number_format = MONEY
        ws.cell(row=n, column=6, value=_ratio_or_dash(issue.coefficient)).number_format = COEF
        ws.cell(row=n, column=7, value=issue.row_number or None)
        ws.cell(row=n, column=8, value=issue.kind.hint)
    finish_table(ws, heads, len(summary.issues) + 1, widths=(30, 40, 16, 14, 16, 12, 12, 60))


def _write_points_sheet(ws: Worksheet, summary: SalesSummary) -> None:
    """Точки и под каждой — её склады (бар, кухня), как в ручном расчёте."""
    base = "с обслуживанием" if summary.config.margin_base is MarginBase.WITH_SERVICE else ""
    heads = [
        "Точка / склад",
        f"Продажи{', ' + base if base else ''}, тг",
        "Себестоимость, тг",
        "Валовый доход, тг",
        "Коэффициент",
        "Доля в сети, %",
    ]
    header_row(ws, heads)
    n = 2

    def put(name: str, part: PointPart, share: Decimal | None, *, bold: bool) -> None:
        values: tuple[str | float, ...] = (
            name,
            num(part.sales),
            num(part.cost),
            num(part.gross),
            _ratio_or_dash(part.coefficient),
            "" if share is None else float(share),
        )
        for col, value in enumerate(values, start=1):
            cell = ws.cell(row=n, column=col, value=value)
            cell.number_format = (
                (MONEY, MONEY, MONEY, MONEY, COEF, PCT)[col - 1] if col > 1 else "@"
            )
            if bold:
                cell.font = BOLD

    for point in summary.points:
        put(point.name, point, point.share, bold=True)
        n += 1
        for warehouse in point.warehouses:
            put(f"    {warehouse.name}", warehouse, None, bold=False)
            n += 1
    total = summary.total
    put("Итого", total_part(summary), total.share, bold=True)
    for col in range(1, len(heads) + 1):
        ws.cell(row=n, column=col).fill = TOTAL_FILL
    finish_table(ws, heads, 0, widths=(30, 18, 18, 18, 13, 14))


def total_part(summary: SalesSummary) -> PointPart:
    t = summary.total
    return PointPart("Итого", t.sales_net, t.service, t.cost, t.margin_base)


def _write_matrix_sheet(ws: Worksheet, summary: SalesSummary) -> None:
    """Продажи: строки — категории, столбцы — точки. Видно, что где продаётся."""
    points = summary.points
    heads = ["Категория", *[p.name for p in points], "Итого"]
    header_row(ws, heads)
    sales = {(c.name, p.name): c.sales for p in points for c in p.categories}
    categories = sorted(
        {c.name for p in points for c in p.categories},
        key=lambda name: -sum(sales.get((name, p.name), Decimal(0)) for p in points),
    )
    for n, category in enumerate(categories, start=2):
        ws.cell(row=n, column=1, value=category)
        row_total = Decimal(0)
        for col, point in enumerate(points, start=2):
            value = sales.get((category, point.name), Decimal(0))
            row_total += value
            ws.cell(row=n, column=col, value=num(value) if value else None).number_format = MONEY
        cell = ws.cell(row=n, column=len(heads), value=num(row_total))
        cell.number_format = MONEY
        cell.font = BOLD
    total_row = len(categories) + 2
    ws.cell(row=total_row, column=1, value="Итого").font = BOLD
    for col, point in enumerate(points, start=2):
        cell = ws.cell(row=total_row, column=col, value=num(point.sales))
        cell.number_format = MONEY
        cell.font = BOLD
    grand = ws.cell(row=total_row, column=len(heads), value=num(total_part(summary).sales))
    grand.number_format = MONEY
    grand.font = BOLD
    finish_table(ws, heads, 0, widths=(22, *[14] * len(points), 16))
    ws.freeze_panes = "B2"


def _department_sales(summary: SalesSummary) -> dict[tuple[str, str], Decimal]:
    """Продажи по (строка сводки, склад) — из позиций: у каждой известен её склад."""
    sales: dict[tuple[str, str], Decimal] = {}
    for group in summary.groups:
        for item in group.items:
            key = (group.name, item.warehouse)
            sales[key] = sales.get(key, Decimal(0)) + item.sales
    return sales


def _write_departments_sheet(ws: Worksheet, summary: SalesSummary) -> None:
    """Один ресторан: вверху бар и кухня с коэффициентом, ниже — что из чего продано."""
    point = summary.points[0]
    heads = ["Склад", "Продажи, тг", "Себестоимость, тг", "Валовый доход, тг", "Коэффициент",
             "Доля в продажах, %"]  # fmt: skip
    header_row(ws, heads)
    rows: list[tuple[str, PointPart]] = [(w.name, w) for w in point.warehouses]
    rows.append(("Итого", total_part(summary)))
    for n, (name, part) in enumerate(rows, start=2):
        share = percent(part.sales, point.sales)
        values: tuple[str | float, ...] = (
            name,
            num(part.sales),
            num(part.cost),
            num(part.gross),
            _ratio_or_dash(part.coefficient),
            "" if share is None else float(share),
        )
        for col, value in enumerate(values, start=1):
            cell = ws.cell(row=n, column=col, value=value)
            cell.number_format = (
                (MONEY, MONEY, MONEY, MONEY, COEF, PCT)[col - 1] if col > 1 else "@"
            )
            if name == "Итого":
                cell.font = BOLD
                cell.fill = TOTAL_FILL

    warehouses = [w.name for w in point.warehouses]
    sales = _department_sales(summary)
    top = len(rows) + 3  # пустая строка между таблицами
    header_row(ws, ["Строка сводки", *warehouses, "Итого"], row=top)
    for n, group in enumerate(sorted(summary.groups, key=lambda g: -g.sales), start=top + 1):
        ws.cell(row=n, column=1, value=group.name)
        for col, warehouse in enumerate(warehouses, start=2):
            amount = sales.get((group.name, warehouse), Decimal(0))
            cell = ws.cell(row=n, column=col, value=num(amount) if amount else None)
            cell.number_format = MONEY
        total = ws.cell(row=n, column=len(warehouses) + 2, value=num(group.sales))
        total.number_format = MONEY
        total.font = BOLD
    for col, width in enumerate((26, 17, 17, 17, 13, 14), start=1):
        ws.column_dimensions[get_column_letter(col)].width = width
    ws.freeze_panes = "A2"
