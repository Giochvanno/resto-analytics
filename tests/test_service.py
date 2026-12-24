import io
from collections.abc import Callable

import pytest
from openpyxl import load_workbook

from resto_analytics.config import SummaryConfig
from resto_analytics.export.excel import ExcelOptions
from resto_analytics.parsing.errors import ParseError
from resto_analytics.parsing.registry import OwnExcelError, parse_report
from resto_analytics.service import (
    ExcelResult,
    analyze,
    read_details,
    read_menu,
    summarize,
    summarize_to_excel,
)
from resto_analytics.service import to_excel as excel_of
from tests.factories import (
    SAMPLE_LINES,
    make_alisa_cash_details_xlsx,
    make_alisa_cashbox_xlsx,
    make_alisa_menu_xlsx,
    make_alisa_sales_xlsx,
    make_cashflow_xlsx,
    make_iiko_xlsx,
)


def test_summarize_uses_given_config(sample_xlsx: bytes) -> None:
    default = summarize(sample_xlsx)
    merged = summarize(sample_xlsx, SummaryConfig(group_overrides={}))
    assert "Лагман" in {g.name for g in default.groups}
    assert "Лагман" not in {g.name for g in merged.groups}


def test_summarize_to_excel(sample_xlsx: bytes) -> None:
    result = summarize_to_excel(sample_xlsx, options=ExcelOptions(formulas=True))
    assert result.filename == "Сводка_продаж_01.11.26-30.11.26.xlsx"
    assert result.summary.total.sales_total == 87371
    assert load_workbook(io.BytesIO(result.content))["Сводка"]["G5"].value == "=C5-F5"


def test_errors_bubble_up_as_parse_error() -> None:
    with pytest.raises(ParseError):
        summarize(b"not excel")


@pytest.mark.parametrize(
    "excel",
    [
        pytest.param(lambda: excel_of(analyze(make_iiko_xlsx(SAMPLE_LINES))), id="iiko sales"),
        pytest.param(
            lambda: excel_of(
                analyze(make_alisa_sales_xlsx(), menu=read_menu(make_alisa_menu_xlsx()))
            ),
            id="alisa dishes",
        ),
        pytest.param(
            lambda: excel_of(
                analyze(
                    make_alisa_cashbox_xlsx(), details=read_details(make_alisa_cash_details_xlsx())
                )
            ),
            id="alisa cash",
        ),
        pytest.param(lambda: excel_of(analyze(make_cashflow_xlsx())), id="iiko cash flow"),
    ],
)
def test_every_excel_we_make_is_recognised_as_ours(excel: Callable[[], ExcelResult]) -> None:
    """Если бот поменяет названия листов, этот тест напомнит поправить OWN_EXCEL_SHEETS."""
    with pytest.raises(OwnExcelError):
        parse_report(excel().content)
