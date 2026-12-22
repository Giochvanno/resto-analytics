"""Движение денег в Excel: итог владельца, таблица по счетам, статьи, проверки, формулы."""

from __future__ import annotations

import io
import shutil
import subprocess
from pathlib import Path

import pytest
from openpyxl import load_workbook
from openpyxl.worksheet.worksheet import Worksheet

from resto_analytics.export.cashflow_excel import cashflow_filename, write_cashflow_xlsx
from resto_analytics.export.excel import ExcelOptions
from resto_analytics.parsing.common import iter_sheets
from resto_analytics.parsing.iiko_cashflow import parse_rows
from resto_analytics.reports.cashflow import CashFlowSummary, build_cashflow_summary
from tests.factories import CASH_OPENING, make_cashflow_xlsx


def summarize_cashflow(data: bytes) -> CashFlowSummary:
    sheet_ = next(iter_sheets(data))
    report = parse_rows(sheet_.rows, sheet_.title)
    assert report is not None
    return build_cashflow_summary(report)


CLEAN = make_cashflow_xlsx(opening={**CASH_OPENING, "Главная касса": 0})


@pytest.fixture(scope="module")
def summary() -> CashFlowSummary:
    return summarize_cashflow(make_cashflow_xlsx())


def sheet(content: bytes, name: str) -> Worksheet:
    return load_workbook(io.BytesIO(content))[name]


def account_rows(ws: Worksheet) -> dict[str, tuple[object, ...]]:
    return {
        str(row[0]): tuple(row)
        for row in ws.iter_rows(min_row=13, values_only=True)
        if row[0] is not None
    }


def test_excel_top_block_is_what_the_owner_asked_for(summary: CashFlowSummary) -> None:
    content = write_cashflow_xlsx(summary)
    ws = sheet(content, "Деньги")
    top = {ws.cell(row=r, column=1).value: ws.cell(row=r, column=2).value for r in range(4, 8)}
    assert top == {
        "Остаток на начало": 427_000,
        "Приход": 800_000,
        "Расход": 658_000,
        "Остаток на конец": 569_000,
    }
    assert str(ws["C7"].value).startswith("✓")
    assert "пришло 500 000 тг · ушло 358 000 тг · итог 142 000 тг" in str(ws["A10"].value)
    assert "300 000 тг" in str(ws["A11"].value)
    assert load_workbook(io.BytesIO(content)).sheetnames == ["Деньги", "Статьи", "Проверки"]


def test_excel_account_table(summary: CashFlowSummary) -> None:
    ws = sheet(write_cashflow_xlsx(summary), "Деньги")
    assert [c.value for c in ws[12]] == [
        "Счёт",
        "Остаток на начало, тг",
        "Приход, тг",
        "Расход, тг",
        "Остаток на конец, тг",
        "Проверка",
    ]
    rows = account_rows(ws)
    assert rows["Касса зала"] == ("Касса зала", 10_000, 300_000, 255_000, 55_000, "✓")
    assert rows["Архив"] == ("Архив", 5_000, None, None, 5_000, "✓")  # без движения — пусто
    assert rows["Итого"] == ("Итого", 427_000, 800_000, 658_000, 569_000, "✓")
    assert ws["E20"].fill.fgColor.rgb.endswith("F8D7D4")  # минус на «Главной кассе»
    assert ws.freeze_panes == "A13"


def test_excel_articles_sheet(summary: CashFlowSummary) -> None:
    ws = sheet(write_cashflow_xlsx(summary), "Статьи")
    rows = [tuple(r) for r in ws.iter_rows(min_row=2, values_only=True)]
    assert rows[0][0] == "Пришло"
    assert rows[1] == ("Выручка", 750_000, 250_000, 500_000, None)
    assert rows[2][0] == "Ушло"
    assert rows[3] == ("Оплата накладных", None, 300_000, -300_000, pytest.approx(83.8))
    assert ("    Связь", None, 3_000, -3_000, pytest.approx(0.8)) in rows
    assert ("Итого без перемещений", 500_000, 358_000, 142_000, None) in rows
    assert rows[-1] == ("Внутреннее перемещение", 40_000, 40_000, 0, None)


def test_excel_issues_sheet(summary: CashFlowSummary) -> None:
    ws = sheet(write_cashflow_xlsx(summary), "Проверки")
    assert [c.value for c in ws[2]][:3] == ["Минус на денежном счёте", "Главная касса", -7_000]


def test_excel_without_issues_has_no_issues_sheet() -> None:
    clean = summarize_cashflow(CLEAN)
    content = write_cashflow_xlsx(clean)
    assert "Проверки" not in load_workbook(io.BytesIO(content)).sheetnames


def test_excel_shows_mismatch() -> None:
    bad = summarize_cashflow(make_cashflow_xlsx(closing_override={"Касса зала": 54_000}))
    ws = sheet(write_cashflow_xlsx(bad), "Деньги")
    assert account_rows(ws)["Касса зала"][5] == "не сходится на -1 000"
    assert "не сходится" in str(ws["C7"].value)
    assert account_rows(ws)["Итого"][5] == "не сходится"


def test_excel_formulas(summary: CashFlowSummary) -> None:
    ws = sheet(write_cashflow_xlsx(summary, ExcelOptions(formulas=True)), "Деньги")
    assert ws["B4"].value == "=B21"
    assert ws["B21"].value == "=SUM(B13:B20)"
    assert ws["F13"].value == '=IF(ABS(B13+C13-D13-E13)<=1,"✓","не сходится")'


def test_excel_filename(summary: CashFlowSummary) -> None:
    assert cashflow_filename(summary) == "Движение_денег_01.12.26-15.12.26.xlsx"


@pytest.mark.skipif(shutil.which("soffice") is None, reason="LibreOffice не установлен")
def test_formulas_recalculate_to_the_same_numbers(summary: CashFlowSummary, tmp_path: Path) -> None:
    src = tmp_path / "cash.xlsx"
    src.write_bytes(write_cashflow_xlsx(summary, ExcelOptions(formulas=True)))
    subprocess.run(
        [
            "soffice",
            "--headless",
            "--calc",
            "--convert-to",
            "xlsx",
            "--outdir",
            str(tmp_path / "out"),
            str(src),
        ],
        check=True,
        capture_output=True,
        timeout=120,
    )
    got = load_workbook(tmp_path / "out" / "cash.xlsx", data_only=True)["Деньги"]
    assert [got.cell(row=r, column=2).value for r in range(4, 8)] == [
        427_000,
        800_000,
        658_000,
        569_000,
    ]
    assert str(got["C7"].value).startswith("✓")
    assert {r[5] for r in account_rows(got).values()} == {"✓"}
