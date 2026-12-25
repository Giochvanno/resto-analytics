"""Касса NEON Alisa снаружи: сервис, экраны и кнопки бота, период для отчёта по блюдам,
CLI, API и Excel."""

from __future__ import annotations

import io
import json
import re
from collections.abc import Iterator
from html import unescape
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook

from resto_analytics.bot.cashbox_views import (
    BoxAction,
    cashbox_overview_view,
    cashbox_view_for,
    expenses_view,
)
from resto_analytics.cli import EXIT_BAD_INPUT, EXIT_OK, main
from resto_analytics.domain.cashbox import CashboxDetails, CashboxReport
from resto_analytics.export.cashbox_excel import cashbox_filename, write_cashbox_xlsx
from resto_analytics.parsing import parse_report
from resto_analytics.reports.cashbox import CashboxSummary
from resto_analytics.service import (
    CASHBOX_HERE,
    DETAILS_ONLY,
    NOT_DETAILS,
    WrongReportError,
    analyze,
    read_details,
    summarize,
    summarize_cashflow,
    to_excel,
)
from resto_analytics.settings import AppSettings
from resto_analytics.web.app import create_app
from tests.factories import (
    make_alisa_cash_details_xlsx,
    make_alisa_cashbox_xlsx,
)

CASHBOX = make_alisa_cashbox_xlsx()
DETAILS = make_alisa_cash_details_xlsx()


def summary_of(details: bool = False) -> CashboxSummary:
    result = analyze(CASHBOX, details=read_details(DETAILS) if details else None)
    assert isinstance(result, CashboxSummary)
    return result


def plain(html_text: str) -> str:
    return unescape(re.sub(r"<[^>]+>", "", html_text))


def buttons(markup: object) -> list[str]:
    return [b.text for row in markup.inline_keyboard for b in row]  # type: ignore[attr-defined]


# ---------- распознавание и сервис ----------


def test_files_are_recognised() -> None:
    assert isinstance(parse_report(CASHBOX), CashboxReport)
    assert isinstance(parse_report(DETAILS), CashboxDetails)


def test_service_messages() -> None:
    for call in (summarize, summarize_cashflow):
        with pytest.raises(WrongReportError) as err:
            call(CASHBOX)
        assert str(err.value) == CASHBOX_HERE
    with pytest.raises(WrongReportError) as err2:
        analyze(DETAILS)
    assert str(err2.value) == DETAILS_ONLY
    with pytest.raises(WrongReportError) as err3:
        read_details(CASHBOX)
    assert str(err3.value) == NOT_DETAILS


# ---------- экраны бота ----------


def test_overview_without_details() -> None:
    view = cashbox_overview_view(summary_of(), 5)
    text = plain(view.text)
    assert text.startswith("💰 Касса · Ноябрь 2026\n✓ на начало + приход − расход = на конец")
    assert "Остаток на начало  200 тыс" in text
    assert "Приход            +500 тыс" in text
    assert "пришло 400 тыс · ушло 190 тыс · итог +210 тыс" in text
    assert "Между своими кассами переложили 100 тыс; на счёт вывезли 80 тыс." in text
    assert (
        "Гости заплатили по счетам 380 тыс: продажи 346 тыс + обслуживание 35 тыс (10,0%)" in text
    )
    assert "Кухня 98 тыс · Бар 248 тыс" in text
    assert "Больше всего ушло: Поставщик овощей 160 тыс · Зарплата 90 тыс" in text
    assert "Статьи включают переводы между кассами (100 тыс)" in text
    assert buttons(view.keyboard) == ["📤 Куда ушли деньги", "📎 Excel"]


def test_overview_with_details() -> None:
    text = plain(cashbox_overview_view(summary_of(details=True), 5).text)
    assert "Больше всего ушло: Зарплата 90 тыс · Поставщик овощей 60 тыс" in text
    assert "Статьи включают" not in text


def test_overview_with_problems() -> None:
    data = make_alisa_cashbox_xlsx(opening=None, closing=None)
    s = analyze(data)
    assert isinstance(s, CashboxSummary)
    text = plain(cashbox_overview_view(s, 1).text)
    assert "Приход 500 тыс · расход 370 тыс" in text
    assert "на конец" not in text.splitlines()[1]
    s = analyze(make_alisa_cashbox_xlsx(closing=329_000))
    assert isinstance(s, CashboxSummary)
    text = plain(cashbox_overview_view(s, 1).text)
    assert "⚠️ на начало + приход − расход ≠ на конец" in text
    assert "⚠️ Начало + приход − расход ≠ конец: −1 тыс" in text


def test_expenses_screen() -> None:
    text = plain(expenses_view(summary_of(details=True), 5).text)
    assert text.startswith("Куда ушли деньги · 190 тыс")
    assert "Зарплата            90 тыс  47,4%" in text
    assert "Инкассация 80 тыс — вывезли на счёт, не расход." in text
    rough = plain(expenses_view(summary_of(), 5).text)
    assert "Доля" not in rough  # с переводами доли врут — не показываем
    assert plain(cashbox_view_for(BoxAction.OVERVIEW, summary_of(), 5).text).startswith("💰")


# ---------- бот целиком ----------


def test_excel() -> None:
    s = summary_of(details=True)
    wb = load_workbook(io.BytesIO(write_cashbox_xlsx(s)))
    assert wb.sheetnames == ["Касса", "Расходы"]
    ws = wb["Касса"]
    top = {ws.cell(row=r, column=1).value: ws.cell(row=r, column=2).value for r in range(4, 8)}
    assert top == {
        "Остаток на начало": 200_000,
        "Приход": 500_000,
        "Расход": 370_000,
        "Остаток на конец": 330_000,
    }
    assert ws["A8"].value == "✓ на начало + приход − расход = на конец"
    values = {ws.cell(row=r, column=1).value: ws.cell(row=r, column=2).value for r in range(1, 40)}
    assert values["Пришло"] == 400_000
    assert values["Ушло"] == 190_000
    assert values["Вывезли на счёт (инкассация)"] == 80_000
    assert values["Обслуживание (оплачено сверх продаж)"] == 34_550
    assert values["    Бар"] == 248_000
    kinds = {ws.cell(row=r, column=1).value: ws.cell(row=r, column=3).value for r in range(1, 40)}
    assert kinds["Перевод на другую кассу"] == "перевод между кассами — не считаем"
    expenses = [tuple(r) for r in wb["Расходы"].iter_rows(values_only=True)]
    assert expenses[1] == ("Зарплата", 90_000, pytest.approx(47.4))
    assert ("Итого расходов", 190_000, None) in expenses
    assert ("Инкассация — вывезли на счёт, не расход", 80_000, None) in expenses
    assert cashbox_filename(s) == "Касса_01.11.26-30.11.26.xlsx"
    assert to_excel(s).filename == "Касса_01.11.26-30.11.26.xlsx"


def test_one_day_is_one_date() -> None:
    """Ежедневный отчёт: «24.12.2026», а не «24.12.2026 – 24.12.2026»."""
    day = "Отчет по кассе от: 24 декабря 2026 до: 24 декабря 2026"
    s = analyze(make_alisa_cashbox_xlsx(title=day))
    assert isinstance(s, CashboxSummary)
    assert s.meta.period_label == "24.12.2026"
    assert cashbox_filename(s) == "Касса_24.12.26.xlsx"
    assert plain(cashbox_overview_view(s, 1).text).startswith("💰 Касса · 24.12.2026\n")


def test_many_articles_fit_one_message() -> None:
    articles = [(f"Поставщик {n:02d}", 1000 + n) for n in range(70)]
    s = analyze(make_alisa_cashbox_xlsx(expenses=articles))
    assert isinstance(s, CashboxSummary)
    text = plain(expenses_view(s, 1).text)
    assert "и ещё 10 статей — в Excel, лист «Расходы»" in text
    assert len(text) < 4096


def test_excel_without_details_or_period() -> None:
    s = analyze(make_alisa_cashbox_xlsx(title="Отчет по кассе", opening=None, closing=None))
    assert isinstance(s, CashboxSummary)
    wb = load_workbook(io.BytesIO(write_cashbox_xlsx(s)))
    assert wb["Касса"]["A2"].value == "период не указан"
    assert wb["Касса"]["A8"].value == "остатков в файле нет — проверить нечем"
    rows = [r[0] for r in wb["Расходы"].iter_rows(values_only=True)]
    assert any(str(r).startswith("Статьи взяты из «Отчета по кассе»") for r in rows)
    assert cashbox_filename(s) == "Касса.xlsx"
    mismatch = analyze(make_alisa_cashbox_xlsx(closing=1))
    assert isinstance(mismatch, CashboxSummary)
    sheet = load_workbook(io.BytesIO(write_cashbox_xlsx(mismatch)))["Касса"]
    assert str(sheet["A8"].value).startswith("не сходится")


# ---------- CLI и API ----------


@pytest.fixture
def files(tmp_path: Path) -> tuple[Path, Path]:
    cash, det = tmp_path / "касса.xlsx", tmp_path / "расходы.xlsx"
    cash.write_bytes(CASHBOX)
    det.write_bytes(DETAILS)
    return cash, det


def test_cli(files: tuple[Path, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    cash, det = files
    none = ["--config", str(tmp_path / "none.toml")]
    assert main(["summary", str(cash), *none]) == EXIT_OK
    out = capsys.readouterr().out
    assert out.startswith("Отчет по кассе · 01.11.2026 – 30.11.2026")
    assert "Реально: пришло 400 000, ушло 190 000, итог 210 000" in out
    assert "(включают переводы между кассами — точнее с --expenses)" in out
    assert main(["summary", str(cash), "--expenses", str(det), "--json", *none]) == EXIT_OK
    body = json.loads(capsys.readouterr().out)
    assert body["real_expense"] == 190000.0
    assert body["articles_include_transfers"] is False
    assert body["expenses"][0] == {"name": "Зарплата", "amount": 90000.0}
    out_file = tmp_path / "out.xlsx"
    assert main(["summary", str(cash), "-o", str(out_file), *none]) == EXIT_OK
    assert load_workbook(out_file).sheetnames == ["Касса", "Расходы"]
    assert main(["summary", str(cash), "--expenses", str(cash), *none]) == EXIT_BAD_INPUT
    assert "Это не расшифровка расходов" in capsys.readouterr().err


def test_cli_mismatch(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = tmp_path / "касса.xlsx"
    path.write_bytes(make_alisa_cashbox_xlsx(closing=329_000))
    assert main(["summary", str(path), "--config", str(tmp_path / "none.toml")]) == EXIT_OK
    out = capsys.readouterr().out
    assert "НЕ сходится" in out
    assert "⚠ Начало + приход − расход ≠ конец: -1 000" in out


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    settings = AppSettings(summary_config=tmp_path / "none.toml", max_upload_mb=1)
    with TestClient(create_app(settings)) as c:
        yield c


@pytest.mark.parametrize("route", ["/api/v1/sales-summary", "/api/v1/cash-flow"])
def test_api_points_to_bot(client: TestClient, route: str) -> None:
    resp = client.post(route, files={"file": ("касса.xlsx", CASHBOX)})
    assert resp.status_code == 422
    assert resp.json()["detail"] == CASHBOX_HERE
