"""Проверка на настоящей выгрузке iiko — продажи или движение денег.

Реальный файл в репозиторий не кладём (там деньги ресторана). Запуск локально:

    RESTO_REAL_FILE=data/Отчет_ноябрь.xlsx pytest -m real_data
"""

import os
from pathlib import Path

import pytest

from resto_analytics.domain.cashbox import CashboxDetails
from resto_analytics.domain.menu import Menu
from resto_analytics.parsing import parse_report
from resto_analytics.reports.cashbox import CashboxSummary
from resto_analytics.reports.cashflow import CashFlowSummary, CashIssueKind
from resto_analytics.service import analyze, to_excel

REAL_FILE = os.environ.get("RESTO_REAL_FILE")

pytestmark = [
    pytest.mark.real_data,
    pytest.mark.skipif(not REAL_FILE, reason="задайте RESTO_REAL_FILE=путь/к/выгрузке.xlsx"),
]


@pytest.fixture(scope="module")
def real_bytes() -> bytes:
    assert REAL_FILE is not None
    return Path(REAL_FILE).read_bytes()


def test_real_export_reconciles_with_its_own_total(real_bytes: bytes) -> None:
    document = parse_report(real_bytes)
    if isinstance(document, Menu):  # список блюд NEON Alisa — справочник, сверять нечего
        assert document.items
        return
    if isinstance(document, CashboxDetails):  # блок «Расходы»: сумма статей = итог блока
        assert sum(a.amount for a in document.articles) == document.total
        return
    summary = analyze(real_bytes)
    if isinstance(summary, CashboxSummary):  # касса NEON Alisa: формула владельца
        assert summary.balance_ok is not False
        return
    if isinstance(summary, CashFlowSummary):
        # формула владельца по каждому счёту + итоги статей и остатков совпадают с файлом
        assert summary.balances_ok
        file_checks = {CashIssueKind.ARTICLE_MISMATCH, CashIssueKind.TOTAL_MISMATCH}
        assert not [i for i in summary.issues if i.kind in file_checks]
        assert summary.total.income - summary.total.expense == (
            summary.real_income - summary.real_expense
        )
        return
    assert summary.line_count > 0
    assert summary.reconciliation is not None, "в выгрузке нет строки «Итого»"
    assert summary.reconciliation.ok
    assert summary.total.sales_total == summary.reconciliation.file_revenue


def test_real_export_builds_excel(real_bytes: bytes) -> None:
    if isinstance(parse_report(real_bytes), Menu | CashboxDetails):
        return
    assert to_excel(analyze(real_bytes)).content[:2] == b"PK"
