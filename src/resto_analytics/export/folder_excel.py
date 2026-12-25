"""Один Excel на папку NEON Alisa: листы продаж и кассы одного периода в одном файле."""

from __future__ import annotations

import re

from resto_analytics.domain.models import ReportMeta
from resto_analytics.export.book import empty_workbook, workbook_bytes
from resto_analytics.export.cashbox_excel import add_cashbox_sheets
from resto_analytics.export.excel import add_sales_sheets
from resto_analytics.reports.cashbox import CashboxSummary
from resto_analytics.reports.group_summary import SalesSummary

_NOT_IN_FILENAMES = re.compile(r'[\\/:*?"<>|\s]+')


def write_folder_xlsx(sales: SalesSummary | None, cash: CashboxSummary | None) -> bytes:
    """Сначала продажи («Сводка», «Позиции»…), потом касса («Касса», «Расходы»)."""
    if sales is None and cash is None:
        raise ValueError("в папке нет ни продаж, ни кассы")
    wb = empty_workbook()
    if sales is not None:
        add_sales_sheets(wb, sales)
    if cash is not None:
        add_cashbox_sheets(wb, cash)
    return workbook_bytes(wb)


def folder_filename(restaurant: str, meta: ReportMeta | None) -> str:
    """«Сводка_Ресторан_01.11.26-30.11.26.xlsx»; чего нет — того нет и в имени."""
    parts = ["Сводка"]
    if restaurant.strip():
        parts.append(_NOT_IN_FILENAMES.sub("_", restaurant.strip()).strip("_"))
    period = meta.period_for_filename if meta is not None else ""
    return "_".join(p for p in parts if p) + period + ".xlsx"
