"""Один Excel на папку: продажи и касса вместе."""

from __future__ import annotations

import io
from datetime import date

import pytest
from openpyxl import load_workbook

from resto_analytics.domain.models import ReportMeta
from resto_analytics.export.folder_excel import folder_filename, write_folder_xlsx
from resto_analytics.parsing.registry import OwnExcelError, parse_report
from resto_analytics.reports.cashbox import CashboxSummary
from resto_analytics.reports.group_summary import SalesSummary
from resto_analytics.service import analyze, read_details, read_menu
from tests.factories import (
    make_alisa_cash_details_xlsx,
    make_alisa_cashbox_xlsx,
    make_alisa_menu_xlsx,
    make_alisa_sales_xlsx,
)


@pytest.fixture(scope="module")
def sales() -> SalesSummary:
    summary = analyze(make_alisa_sales_xlsx(), menu=read_menu(make_alisa_menu_xlsx()))
    assert isinstance(summary, SalesSummary)
    return summary


@pytest.fixture(scope="module")
def cash() -> CashboxSummary:
    summary = analyze(
        make_alisa_cashbox_xlsx(), details=read_details(make_alisa_cash_details_xlsx())
    )
    assert isinstance(summary, CashboxSummary)
    return summary


def sheets(content: bytes) -> list[str]:
    return load_workbook(io.BytesIO(content)).sheetnames


def test_sales_and_cash_in_one_book(sales: SalesSummary, cash: CashboxSummary) -> None:
    content = write_folder_xlsx(sales, cash)
    assert sheets(content) == [
        "Сводка",
        "Позиции",
        "Бар и кухня",
        "Проверка данных",
        "Касса",
        "Расходы",
    ]
    with pytest.raises(OwnExcelError):  # бот узнает свой файл, если его перешлют обратно
        parse_report(content)


def test_only_one_part(sales: SalesSummary, cash: CashboxSummary) -> None:
    assert sheets(write_folder_xlsx(None, cash)) == ["Касса", "Расходы"]
    assert sheets(write_folder_xlsx(sales, None))[0] == "Сводка"
    with pytest.raises(ValueError, match="нет ни продаж, ни кассы"):
        write_folder_xlsx(None, None)


def test_filename() -> None:
    november = ReportMeta(title="t", date_from=date(2026, 11, 1), date_to=date(2026, 11, 30))
    assert folder_filename("Кафе Ромашка", november) == "Сводка_Кафе_Ромашка_01.11.26-30.11.26.xlsx"
    assert folder_filename('Бар "Луна"/2', None) == "Сводка_Бар_Луна_2.xlsx"
    assert folder_filename("", november) == "Сводка_01.11.26-30.11.26.xlsx"
    assert folder_filename("  ", None) == "Сводка.xlsx"
