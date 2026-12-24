"""Касса NEON Alisa снаружи: сервис, экраны и кнопки бота, период для отчёта по блюдам,
CLI, API и Excel."""

from __future__ import annotations

import asyncio
import io
import json
import re
from collections.abc import Iterator
from decimal import Decimal
from html import unescape
from pathlib import Path

import pytest
from aiogram import Bot, Dispatcher
from aiogram.methods import EditMessageText, SendDocument, SendMessage
from aiogram.types import Update
from fastapi.testclient import TestClient
from openpyxl import load_workbook

from resto_analytics.bot.app import create_dispatcher
from resto_analytics.bot.cashbox_views import (
    INCOMES_NOT_NEEDED,
    BoxAction,
    BoxNav,
    cashbox_overview_view,
    cashbox_view_for,
    details_saved_text,
    expenses_view,
)
from resto_analytics.bot.store import InMemoryReportStore
from resto_analytics.bot.views import HELP_TEXT
from resto_analytics.cli import EXIT_BAD_INPUT, EXIT_OK, main
from resto_analytics.config import SummaryConfig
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
    make_alisa_menu_xlsx,
    make_alisa_sales_xlsx,
)
from tests.telegram_fakes import (
    CHAT,
    OWNER,
    FakeSession,
    callback_update,
    document_update,
    feed,
    make_bot,
    run,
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


def test_overview_with_details_and_matching_dish_report() -> None:
    text = plain(cashbox_overview_view(summary_of(details=True), 5, dish_report_matches=True).text)
    assert "Больше всего ушло: Зарплата 90 тыс · Поставщик овощей 60 тыс" in text
    assert "Статьи включают" not in text
    assert "✓ продажи по отделам совпадают с «Отчетом по блюдам»" in text
    assert "Пришлите «Отчет по блюдам» ещё раз — подпишу его сводку этим периодом." in text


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


def test_details_saved_text() -> None:
    d = read_details(DETAILS)
    assert plain(details_saved_text(d, applied=True)).startswith(
        "📤 Расходы сохранены (01.11.2026 – 30.11.2026): 4 статьи, 270 тыс."
    )
    assert "Пришлите «Отчет по кассе»" in details_saved_text(d, applied=False)
    assert "инкассация" not in details_saved_text(d, applied=False)
    explained = plain(details_saved_text(d, applied=True, collection=Decimal(80_000)))
    assert (
        "Из них 80 тыс — инкассация (вывезли на счёт, это не расход): реально ушло 190 тыс."
    ) in explained
    incomes = parse_report(make_alisa_cash_details_xlsx("Приходы"))
    assert isinstance(incomes, CashboxDetails)
    assert details_saved_text(incomes, applied=False) == INCOMES_NOT_NEEDED


# ---------- бот целиком ----------


class Env:
    def __init__(self) -> None:
        self.session = FakeSession()
        self.store = InMemoryReportStore()
        self.dp: Dispatcher = create_dispatcher(
            config=SummaryConfig(),
            allowed_user_ids=frozenset({OWNER.id}),
            max_upload_bytes=1024 * 1024,
            store=self.store,
        )
        self.bot: Bot = make_bot(self.session)
        self._n = 0

    def upload(self, data: bytes) -> None:
        run(feed(self.dp, self.bot, self._document(data)))

    def upload_batch(self, *files: bytes) -> None:
        """Как пачка в Telegram: отдельные сообщения, которые бот обрабатывает одновременно."""

        async def batch() -> None:
            updates = [self._document(data) for data in files]
            await asyncio.gather(*(feed(self.dp, self.bot, u) for u in updates))

        run(batch())

    def _document(self, data: bytes) -> Update:
        self._n += 1
        self.session.files[f"f{self._n}"] = data
        return document_update(f"f{self._n}", "report.xlsx")

    def press(self, data: str) -> None:
        run(feed(self.dp, self.bot, callback_update(data)))

    def replies(self) -> list[str]:
        return [plain(m.text) for m in self.session.sent(SendMessage)]

    @property
    def report_id(self) -> int:
        stored = self.store.get(CHAT.id)
        assert stored is not None
        return stored.report_id


@pytest.fixture
def env() -> Iterator[Env]:
    return Env()  # type: ignore[return-value]


def test_cash_then_expenses(env: Env) -> None:
    env.upload(CASHBOX)
    assert "Статьи включают переводы" in env.replies()[-1]
    env.upload(DETAILS)
    saved, overview = env.replies()[-2:]
    assert saved.startswith("📤 Расходы сохранены")
    assert "реально ушло 190 тыс" in saved  # как «ушло» в сводке кассы
    assert "ушло 190 тыс" in overview
    assert "Зарплата 90 тыс · Поставщик овощей 60 тыс" in overview
    env.press(BoxNav(action=BoxAction.EXPENSES, report_id=env.report_id).pack())
    assert plain(env.session.sent(EditMessageText)[-1].text).startswith("Куда ушли деньги")
    env.press(BoxNav(action=BoxAction.EXCEL, report_id=env.report_id).pack())
    doc = env.session.sent(SendDocument)[-1]
    assert doc.document.filename == "Касса_01.11.26-30.11.26.xlsx"


def test_expenses_first_then_cash(env: Env) -> None:
    env.upload(DETAILS)
    assert "Пришлите «Отчет по кассе»" in env.replies()[-1]
    env.upload(CASHBOX)
    assert "Зарплата 90 тыс · Поставщик овощей 60 тыс" in env.replies()[-1]


def test_batch_is_handled_in_order(env: Env) -> None:
    """Пачка из четырёх файлов: каждый раз тот же результат, в порядке отправки."""
    env.upload_batch(CASHBOX, DETAILS, make_alisa_menu_xlsx(), make_alisa_sales_xlsx())
    replies = env.replies()
    assert replies[0].startswith("💰 Касса")
    assert "Статьи в сводке кассы теперь точные" in replies[1]
    assert replies[2].startswith("💰 Касса")
    assert replies[3].startswith("📋 Список блюд сохранён")
    assert replies[4].startswith("📊 Ноябрь 2026")  # период — из кассы той же пачки
    assert len(replies) == 5
    assert not any("Пришлите «Отчет по кассе»" in r for r in replies)


def test_incomes_block_is_explained(env: Env) -> None:
    env.upload(make_alisa_cash_details_xlsx("Приходы", [("Оплата счета", 1)]))
    assert env.replies() == [INCOMES_NOT_NEEDED]


def test_dish_report_gets_period_from_cash(env: Env) -> None:
    env.upload(make_alisa_menu_xlsx())
    env.upload(CASHBOX)
    env.upload(make_alisa_sales_xlsx())
    overview = env.replies()[-1]
    assert overview.startswith("📊 Ноябрь 2026")
    assert "Дат в «Отчете по блюдам»" not in overview


def test_cash_after_dish_report_says_it_matches(env: Env) -> None:
    env.upload(make_alisa_sales_xlsx())
    env.upload(CASHBOX)
    assert "✓ продажи по отделам совпадают" in env.replies()[-1]


def test_dish_report_with_other_total_keeps_no_period(env: Env) -> None:
    env.upload(make_alisa_cashbox_xlsx(departments=[("Все отделы", 1)]))
    env.upload(make_alisa_sales_xlsx())
    assert env.replies()[-1].startswith("📊 Отчет по блюдам")
    assert "Дат в «Отчете по блюдам» Алисы нет" in env.replies()[-1]


def test_help_explains_alisa_order() -> None:
    text = plain(HELP_TEXT)
    assert "NEON Alisa: в каком порядке" in text
    assert "«Отчет по блюдам» — после кассы" in text


def test_cash_buttons_ignore_other_reports(env: Env) -> None:
    env.upload(make_alisa_sales_xlsx())
    env.press(BoxNav(action=BoxAction.EXPENSES, report_id=env.report_id).pack())
    assert not env.session.sent(EditMessageText)


def test_store_keeps_details_and_periods() -> None:
    store = InMemoryReportStore(max_chats=1)
    d = read_details(DETAILS)
    store.save_details(1, d)
    store.save_details(2, d)
    assert store.get_details(1) is None
    for month in range(1, 15):
        store.remember_period(2, month * 1000, (d.meta.date_from, d.meta.date_to))  # type: ignore[arg-type]
    assert store.period_for(2, 1000) is None  # старые периоды забываются
    assert store.period_for(2, 14_000) is not None


# ---------- Excel ----------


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
