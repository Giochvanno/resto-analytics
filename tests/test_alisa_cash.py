"""Касса NEON Alisa: разбор «Отчета по кассе» и блока «Расходы», расчёт «реально пришло / ушло».

Все суммы посчитаны вручную — см. комментарий к ALISA_CASH_TYPES.
"""

from __future__ import annotations

from datetime import date

import pytest

from resto_analytics.config import CashboxConfig, SummaryConfig
from resto_analytics.domain.cashbox import CashboxDetails, CashboxReport
from resto_analytics.domain.cashflow import Direction
from resto_analytics.parsing import ParseError
from resto_analytics.parsing.alisa_cash import (
    DETAILS_FORMAT_ID,
    REPORT_FORMAT_ID,
    find_ru_period,
    parse_details_rows,
    parse_report_rows,
)
from resto_analytics.parsing.common import iter_sheets
from resto_analytics.reports.cashbox import (
    CashboxIssueKind,
    build_cashbox_summary,
    describe_type,
    usable_details,
)
from tests.factories import (
    ALISA_CASH_TYPES,
    make_alisa_cash_details_xlsx,
    make_alisa_cashbox_xlsx,
    make_alisa_menu_xlsx,
    make_alisa_sales_xlsx,
    make_cashflow_xlsx,
)

NOV = (date(2026, 11, 1), date(2026, 11, 30))


def rows_of(data: bytes) -> tuple[tuple[object, ...], ...]:
    return next(iter_sheets(data)).rows


def report(data: bytes | None = None) -> CashboxReport:
    result = parse_report_rows(rows_of(data or make_alisa_cashbox_xlsx()), "Sheet1")
    assert result is not None
    return result


def details(data: bytes | None = None) -> CashboxDetails:
    result = parse_details_rows(rows_of(data or make_alisa_cash_details_xlsx()), "Sheet1")
    assert result is not None
    return result


# ---------- период ----------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Отчет по кассе от: 01 ноября 2026 до: 30 ноября 2026", NOV),
        ("от 1 Декабря 2026 до 15 декабря 2026", (date(2026, 12, 1), date(2026, 12, 15))),
        ("от: 01 ноября 2026", None),
        ("от: 31 февраля 2026 до: 01 марта 2026", None),
        ("от: 01 брюмера 2026 до: 30 ноября 2026", None),
    ],
)
def test_find_ru_period(text: str, expected: tuple[date, date] | None) -> None:
    assert find_ru_period(text) == expected


# ---------- «Отчет по кассе» ----------


def test_report_is_read() -> None:
    r = report()
    assert r.meta.source_format == REPORT_FORMAT_ID
    assert r.meta.system == "NEON Alisa"
    assert r.meta.title == "Отчет по кассе"
    assert (r.meta.date_from, r.meta.date_to) == NOV
    assert (r.opening, r.income, r.expense, r.closing) == (200_000, 500_000, 370_000, 330_000)
    assert [(t.name, t.amount) for t in r.types] == list(ALISA_CASH_TYPES)
    assert [a.name for a in r.income_articles] == [
        "Оплата счета",
        "Приход",
        "Приход из другой кассы",
    ]
    first = r.expense_articles[0]
    assert (first.name, first.amount) == ("Поставщик овощей", 160_000)
    assert [(d.name, d.amount) for d in r.departments] == [
        ("Все отделы", 345_500),
        ("Кухня", 97_500),
        ("Бар", 248_000),
    ]


def test_report_without_balances() -> None:
    r = report(make_alisa_cashbox_xlsx(opening=None, closing=None))
    assert (r.opening, r.closing) == (None, None)
    assert build_cashbox_summary(r).balance_ok is None


def test_report_without_period_in_title() -> None:
    r = report(make_alisa_cashbox_xlsx(title="Отчет по кассе"))
    assert (r.meta.date_from, r.meta.date_to) == (None, None)


def test_text_in_amount_names_the_row() -> None:
    rows = [list(r) for r in rows_of(make_alisa_cashbox_xlsx())]
    rows[6][7] = "много"  # «Итого» у типа «Приход»
    with pytest.raises(ParseError, match=r"Строка 7, «Приход»"):
        parse_report_rows(rows)


@pytest.mark.parametrize(
    "data",
    [
        make_alisa_sales_xlsx(),
        make_alisa_menu_xlsx(),
        make_cashflow_xlsx(),
        make_alisa_cash_details_xlsx(),
    ],
)
def test_report_parser_refuses_other_files(data: bytes) -> None:
    assert parse_report_rows(rows_of(data)) is None


def test_report_parser_needs_all_parts() -> None:
    title = [["Отчет по кассе от: 01 ноября 2026 до: 30 ноября 2026"]]
    types = [["№", "Тип", "Итого"], [1, "Приход", 10], [None, "Баланс", 10]]
    assert parse_report_rows(title) is None  # нет таблицы типов
    assert parse_report_rows([*title, ["№", "Тип", "Итого"], [1, "Приход", 10]]) is None
    assert parse_report_rows([*title, *types]) is None  # нет блоков «Приходы»/«Расходы»
    blocks = [["Приходы", None, None, None, "Расходы"], [10, None, None, None, 0]]
    assert parse_report_rows([*title, *types, *blocks]) is None  # нет итогов внизу


# ---------- блок «Расходы» / «Приходы» ----------


def test_details_are_read() -> None:
    d = details()
    assert d.meta.source_format == DETAILS_FORMAT_ID
    assert (d.meta.date_from, d.meta.date_to) == NOV
    assert d.direction is Direction.OUT
    assert d.total == 270_000
    assert [(a.name, a.amount) for a in d.articles][:2] == [
        ("Поставщик овощей", 60_000),
        ("Зарплата", 90_000),
    ]


def test_incomes_block() -> None:
    d = details(make_alisa_cash_details_xlsx("Приходы", [("Оплата счета", 380_050)]))
    assert d.direction is Direction.IN


@pytest.mark.parametrize(
    "data", [make_alisa_cashbox_xlsx(), make_alisa_sales_xlsx(), make_cashflow_xlsx()]
)
def test_details_parser_refuses_other_files(data: bytes) -> None:
    assert parse_details_rows(rows_of(data)) is None


def test_details_without_total_row() -> None:
    assert parse_details_rows([["Отчет по кассе от: 01 ноября 2026"], ["Расходы"]]) is None


# ---------- расчёт ----------


def test_owner_balance_and_real_money() -> None:
    s = build_cashbox_summary(report())
    assert s.balance_ok
    assert s.expected_closing == 330_000
    assert (s.transfers_in, s.transfers_out, s.collection) == (100_000, 100_000, 80_000)
    assert (s.real_income, s.real_expense, s.real_net) == (400_000, 190_000, 210_000)
    assert s.issues == ()


def test_service_is_bills_over_sales() -> None:
    s = build_cashbox_summary(report())
    assert (s.bills_paid, s.sales, s.service) == (380_050, 345_500, 34_550)
    assert s.service_pct == 10
    assert [d.name for d in s.departments] == ["Кухня", "Бар"]


def test_no_service_when_bills_below_sales() -> None:
    data = make_alisa_cashbox_xlsx(departments=[("Все отделы", 400_000)])
    s = build_cashbox_summary(report(data))
    assert (s.service, s.service_pct) == (None, None)
    s = build_cashbox_summary(report(make_alisa_cashbox_xlsx(departments=[])))
    assert (s.sales, s.service) == (None, None)


def test_articles_without_details_include_transfers() -> None:
    s = build_cashbox_summary(report())
    assert s.articles_include_transfers
    assert [(a.name, a.amount) for a in s.expenses] == [
        ("Поставщик овощей", 160_000),
        ("Зарплата", 90_000),
        ("ком услуги", 40_000),
    ]


def test_articles_from_details_are_exact() -> None:
    s = build_cashbox_summary(report(), details=details())
    assert not s.articles_include_transfers
    assert [(a.name, a.amount) for a in s.expenses] == [
        ("Зарплата", 90_000),
        ("Поставщик овощей", 60_000),
        ("ком услуги", 40_000),
    ]
    assert sum(a.amount for a in s.expenses) == s.real_expense
    assert float(s.share(s.expenses[0].amount) or 0) == pytest.approx(47.37, abs=0.01)


def test_details_of_another_period_are_ignored() -> None:
    december = "Отчет по кассе от: 01 декабря 2026 до: 31 декабря 2026"
    other = details(make_alisa_cash_details_xlsx(title=december))
    assert not usable_details(report(), other)
    assert build_cashbox_summary(report(), details=other).articles_include_transfers
    incomes = details(make_alisa_cash_details_xlsx("Приходы"))
    assert not usable_details(report(), incomes)
    assert not usable_details(report(), None)


def test_details_that_do_not_add_up_are_reported() -> None:
    off = details(make_alisa_cash_details_xlsx(total=260_000))
    s = build_cashbox_summary(report(), details=off)
    assert [(i.kind, i.amount) for i in s.issues] == [(CashboxIssueKind.DETAILS_MISMATCH, -10_000)]
    assert s.articles_include_transfers  # не сошлось — берём статьи из главного отчёта


def test_balance_mismatch_and_negative_closing() -> None:
    s = build_cashbox_summary(report(make_alisa_cashbox_xlsx(closing=329_000)))
    assert s.balance_ok is False
    assert [(i.kind, i.amount) for i in s.issues] == [(CashboxIssueKind.BALANCE_MISMATCH, -1_000)]
    s = build_cashbox_summary(report(make_alisa_cashbox_xlsx(opening=-460_000, closing=-330_000)))
    assert [i.kind for i in s.issues] == [CashboxIssueKind.NEGATIVE_CLOSING]
    assert CashboxIssueKind.NEGATIVE_CLOSING.label == "На конец периода в кассе минус"


def test_describe_type() -> None:
    s = build_cashbox_summary(report())
    assert describe_type(s, "Приход из другой кассы") == "перевод между кассами — не считаем"
    assert describe_type(s, "Оплата счета") == "приход: оплата счетов"
    assert describe_type(s, "Приход") == "приход"
    assert describe_type(s, "Оплата поставщику") == "расход"


def test_keywords_are_configurable() -> None:
    cfg = SummaryConfig(cashbox=CashboxConfig(collection_keywords=("зарплат",)))
    s = build_cashbox_summary(report(), cfg)
    assert s.collection == 90_000
    assert "инкассация" in [a.name for a in s.expenses]
