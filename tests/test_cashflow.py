"""«Отчет о движении денежных средств»: разбор файла и расчёты.

Все суммы в синтетическом файле посчитаны вручную — см. комментарий к CASH_MOVES.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from resto_analytics.config import CashFlowConfig, SummaryConfig, load_config
from resto_analytics.domain.cashflow import CashFlowReport, Direction
from resto_analytics.parsing import ParseError
from resto_analytics.parsing.common import iter_sheets
from resto_analytics.parsing.iiko_cashflow import FORMAT_ID, parse_rows
from resto_analytics.reports.cashflow import (
    CashFlowSummary,
    CashIssueKind,
    build_cashflow_summary,
    is_money_account,
)
from tests.factories import CASH_ACCOUNTS, CashMove, make_cashflow_xlsx

D = Decimal


def parse(data: bytes) -> CashFlowReport:
    sheet = next(iter_sheets(data))
    report = parse_rows(sheet.rows, sheet.title)
    assert report is not None
    return report


def summary_of(data: bytes, config: SummaryConfig | None = None) -> CashFlowSummary:
    return build_cashflow_summary(parse(data), config)


@pytest.fixture(scope="module")
def report() -> CashFlowReport:
    return parse(make_cashflow_xlsx())


@pytest.fixture(scope="module")
def summary(report: CashFlowReport) -> CashFlowSummary:
    return build_cashflow_summary(report)


# ---------- разбор файла ----------


def test_recognised_as_cash_flow(report: CashFlowReport) -> None:
    meta = report.meta
    assert meta.source_format == FORMAT_ID
    assert meta.title == "Отчет о движении денежных средств"
    assert (meta.date_from, meta.date_to) == (date(2026, 12, 1), date(2026, 12, 15))


def test_accounts_and_balances(report: CashFlowReport) -> None:
    assert report.accounts == CASH_ACCOUNTS
    assert report.opening["Касса зала"] == D(10_000)
    assert report.opening["Подотчёт"] == 0  # пустая клетка
    assert report.closing["Каспи Парк"] == D(177_000)
    assert report.opening_total == D(427_000)
    assert report.closing_total == D(569_000)


def test_movements_carry_article_and_direction(report: CashFlowReport) -> None:
    assert len(report.movements) == 12  # непустые клетки «Приход»/«Расход»
    first = report.movements[0]
    assert (first.activity, first.article, first.account) == (
        "Операционная деятельность",
        "Выручка",
        "Касса зала",
    )
    assert first.direction is Direction.IN
    assert first.amount == D(300_000)
    # строка «Расход» без названия — всё ещё «Выручка»; сумма положительная, знак в direction
    out = next(m for m in report.movements if m.direction is Direction.OUT)
    assert (out.article, out.amount, out.signed) == ("Выручка", D(250_000), D(-250_000))


def test_subarticle_belongs_to_its_article(report: CashFlowReport) -> None:
    sub = [m for m in report.movements if m.subarticle]
    assert [(m.article, m.subarticle, m.account) for m in sub] == [
        ("Прочие расходы", "Связь", "Каспи Парк")
    ]
    # строка до подстатьи — сама статья, без подстатьи
    direct = [m for m in report.movements if m.article == "Прочие расходы" and not m.subarticle]
    assert [m.account for m in direct] == ["Касса зала"]


def test_article_totals_from_file_are_kept(report: CashFlowReport) -> None:
    assert report.file_article_totals["Аренда"] == D(-50_000)
    assert report.file_article_totals["Внутреннее перемещение"] == 0
    assert "Связь" not in report.file_article_totals  # итог подстатьи — не статья


def test_manual_notes_below_are_ignored() -> None:
    """Под таблицей владелец пишет заметки — текстом в денежных столбцах."""
    report = parse(make_cashflow_xlsx(notes_below=True))
    assert report.closing_total == D(569_000)


def test_without_total_column() -> None:
    report = parse(make_cashflow_xlsx(with_total_col=False))
    assert report.accounts == CASH_ACCOUNTS
    assert report.opening_total is None
    assert report.file_article_totals == {}
    assert build_cashflow_summary(report).issues[0].kind is CashIssueKind.NEGATIVE_MONEY


def test_text_in_money_cell_names_row_and_account() -> None:
    data = make_cashflow_xlsx([CashMove("Выручка", "Приход", {"Касса зала": 1})])
    from io import BytesIO  # noqa: PLC0415

    from openpyxl import load_workbook  # noqa: PLC0415

    wb = load_workbook(BytesIO(data))
    ws = wb.active
    assert ws is not None
    ws["H8"] = "много"
    buf = BytesIO()
    wb.save(buf)
    with pytest.raises(ParseError, match=r"Строка 8, счёт «Касса зала»"):
        parse(buf.getvalue())


def test_parse_rows_refuses_other_tables() -> None:
    assert parse_rows([["Группа", "Выручка", "Себестоимость"], ["Бар", 1, 1]]) is None
    # шапка есть, но ни остатков, ни движений
    head = ["Тип статьи", "Статья ДДС 1-ого уровня", "Приход/Расход", "Касса"]
    assert parse_rows([head]) is None


# ---------- расчёты ----------


@pytest.mark.parametrize(
    ("name", "opening", "income", "expense", "closing"),
    [
        ("Касса зала", 10_000, 300_000, 255_000, 55_000),
        ("Денежные средства, банк", 500_000, 50_000, 240_000, 310_000),
        ("Каспи Парк", 20_000, 200_000, 43_000, 177_000),
        ("Подотчёт", 0, 250_000, 120_000, 130_000),
        ("Архив", 5_000, 0, 0, 5_000),
    ],
)
def test_account_rows(  # noqa: PLR0917 — строка таблицы
    summary: CashFlowSummary, name: str, opening: int, income: int, expense: int, closing: int
) -> None:
    row = next(a for a in summary.accounts if a.name == name)
    assert (row.opening, row.income, row.expense, row.closing) == (
        opening,
        income,
        expense,
        closing,
    )
    assert row.expected_closing == closing
    assert row.balance_ok
    assert row.change == closing - opening


def test_total_is_what_the_owner_asked_for(summary: CashFlowSummary) -> None:
    t = summary.total
    assert (t.opening, t.income, t.expense, t.closing) == (427_000, 800_000, 658_000, 569_000)
    assert t.balance_ok
    assert summary.balances_ok


def test_moved_accounts(summary: CashFlowSummary) -> None:
    assert [a.name for a in summary.moved_accounts] == [
        "Касса зала",
        "Денежные средства, банк",
        "Каспи Парк",
        "Подотчёт",
    ]


def test_real_money_without_internal_transfers(summary: CashFlowSummary) -> None:
    assert summary.real_income == 500_000
    assert summary.real_expense == 358_000
    # 250 000 из кассы в подотчёт внутри «Выручки» + 40 000 перемещения + 10 000 возврат аренды
    assert summary.internal_volume == 300_000
    assert summary.total.income - summary.total.expense == (
        summary.real_income - summary.real_expense
    )


def test_expenses_biggest_first_and_transfers_apart(summary: CashFlowSummary) -> None:
    assert [(a.name, a.net) for a in summary.expenses] == [
        ("Оплата накладных", -300_000),
        ("Аренда", -50_000),
        ("Прочие расходы", -8_000),
    ]
    assert [a.name for a in summary.incomes] == ["Выручка"]
    assert [a.name for a in summary.transfers] == ["Внутреннее перемещение"]
    other = summary.expenses[2]
    assert [(s.name, s.net) for s in other.subarticles] == [("Связь", -3_000)]


def test_articles_per_account(summary: CashFlowSummary) -> None:
    kaspi = summary.account_articles["Каспи Парк"]
    assert [(a.name, a.net) for a in kaspi] == [
        ("Выручка", 200_000),
        ("Внутреннее перемещение", -40_000),
        ("Прочие расходы", -3_000),
    ]
    assert "Архив" not in summary.account_articles


def test_negative_only_on_money_accounts(summary: CashFlowSummary) -> None:
    """Минус на кассе — ошибка. На «ИП …» — долг, на «Недостаче» — учёт: их не трогаем."""
    assert [(i.kind, i.subject, i.amount) for i in summary.issues] == [
        (CashIssueKind.NEGATIVE_MONEY, "Главная касса", -7_000)
    ]
    assert summary.negative_money == summary.issues


def test_balance_mismatch_is_reported() -> None:
    s = summary_of(make_cashflow_xlsx(closing_override={"Касса зала": 54_000}))
    assert not s.balances_ok
    assert s.mismatched_accounts == 1
    issue = s.issues[0]
    assert (issue.kind, issue.subject, issue.amount) == (
        CashIssueKind.BALANCE_MISMATCH,
        "Касса зала",
        -1_000,
    )
    assert not s.total.balance_ok


def test_rounding_inside_one_tenge_is_fine() -> None:
    data = make_cashflow_xlsx(closing_override={"Касса зала": 55_000})
    assert summary_of(data).balances_ok
    report = parse(data)
    shifted = dict(report.closing, **{"Касса зала": D("55000.6")})
    s = build_cashflow_summary(
        CashFlowReport(report.meta, report.accounts, report.opening, shifted, report.movements)
    )
    assert s.balances_ok


def test_file_totals_are_checked() -> None:
    s = summary_of(
        make_cashflow_xlsx(article_total_override={"Аренда": -49_000}, closing_total_override=1)
    )
    kinds = {(i.kind, i.subject): i.amount for i in s.issues}
    assert kinds[CashIssueKind.ARTICLE_MISMATCH, "Аренда"] == 1_000
    assert kinds[CashIssueKind.TOTAL_MISMATCH, "Остаток на конец"] == 1 - 569_000


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Касса зала", True),
        ("Торговые кассы", True),
        ("Денежные средства, безналичные", True),
        ("Каспий Центр", True),
        ("Kaspi Gold", True),
        ("Народный банк", True),
        ("Недостача и излишка в кассе", False),
        ("ИП Поставщик", False),
        ("Деньги, выданные под отчет", False),
        ("Доставка", False),
    ],
)
def test_money_accounts_by_name(name: str, expected: bool) -> None:
    assert is_money_account(name, CashFlowConfig()) is expected


def test_money_accounts_can_be_configured() -> None:
    cfg = CashFlowConfig(money_accounts=("Сейф",), other_accounts=("Торговые кассы",))
    assert is_money_account("сейф", cfg)
    assert not is_money_account("Торговые кассы", cfg)
    s = summary_of(
        make_cashflow_xlsx(),
        SummaryConfig(cashflow=CashFlowConfig(other_accounts=("Главная касса",))),
    )
    assert s.issues == ()


def test_cashflow_section_in_toml(tmp_path: Path) -> None:
    path = tmp_path / "summary.toml"
    path.write_text(
        '[cashflow]\nmoney_accounts = ["Сейф"]\nother_accounts = ["Торговые кассы"]\n',
        encoding="utf-8",
    )
    cfg = load_config(path).cashflow
    assert cfg.money_accounts == ("Сейф",)
    assert cfg.other_accounts == ("Торговые кассы",)
    assert "касс" in cfg.money_keywords
