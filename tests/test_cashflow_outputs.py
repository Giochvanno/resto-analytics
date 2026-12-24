"""Движение денег снаружи: сервис, Excel, экраны и кнопки бота, API, командная строка."""

from __future__ import annotations

import io
import json
import re
from collections.abc import Iterator
from html import unescape
from pathlib import Path

import pytest
from aiogram import Bot, Dispatcher
from aiogram.methods import AnswerCallbackQuery, EditMessageText, SendDocument, SendMessage
from fastapi.testclient import TestClient
from openpyxl import Workbook, load_workbook
from openpyxl.worksheet.worksheet import Worksheet

from resto_analytics.bot.app import create_dispatcher
from resto_analytics.bot.cash_views import (
    CashAction,
    CashNav,
    account_view,
    accounts_view,
    articles_view,
    cash_overview_view,
    cash_view_for,
    checks_view,
    short_account,
)
from resto_analytics.bot.handlers import STALE
from resto_analytics.bot.store import InMemoryReportStore
from resto_analytics.bot.views import Action, Nav
from resto_analytics.cli import EXIT_OK, main
from resto_analytics.config import SummaryConfig
from resto_analytics.domain.cashflow import CashFlowReport
from resto_analytics.domain.models import SalesReport
from resto_analytics.parsing import ParseError, parse_report
from resto_analytics.reports.cashflow import CashFlowSummary
from resto_analytics.service import (
    NOT_CASHFLOW,
    NOT_SALES,
    WrongReportError,
    analyze,
    cashflow_to_excel,
    summarize,
    summarize_cashflow,
)
from resto_analytics.settings import AppSettings
from resto_analytics.web.app import create_app
from tests.factories import CASH_OPENING, SAMPLE_LINES, make_cashflow_xlsx, make_iiko_xlsx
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

CASH = make_cashflow_xlsx()
CLEAN = make_cashflow_xlsx(opening={**CASH_OPENING, "Главная касса": 0})
"""Всё сходится и минусов на кассах нет."""


@pytest.fixture(scope="module")
def summary() -> CashFlowSummary:
    return summarize_cashflow(CASH)


def plain(html_text: str) -> str:
    return unescape(re.sub(r"<[^>]+>", "", html_text))


def buttons(markup: object) -> list[str]:
    return [b.text for row in markup.inline_keyboard for b in row]  # type: ignore[attr-defined]


# ---------- сервис ----------


def test_analyze_picks_the_kind_by_itself(summary: CashFlowSummary) -> None:
    assert isinstance(analyze(CASH), CashFlowSummary)
    assert not isinstance(analyze(make_iiko_xlsx(SAMPLE_LINES)), CashFlowSummary)
    assert summary.total.closing == 569_000


def test_wrong_kind_explains_where_to_send_it() -> None:
    with pytest.raises(WrongReportError, match="движении денежных средств") as sales_err:
        summarize(CASH)
    assert str(sales_err.value) == NOT_SALES
    with pytest.raises(WrongReportError) as cash_err:
        summarize_cashflow(make_iiko_xlsx(SAMPLE_LINES))
    assert str(cash_err.value) == NOT_CASHFLOW
    assert isinstance(cash_err.value, ParseError)  # интерфейсы ловят его как обычную ошибку файла


def test_sales_files_still_go_to_sales_parsers() -> None:
    assert isinstance(parse_report(make_iiko_xlsx(SAMPLE_LINES)), SalesReport)
    assert isinstance(parse_report(CASH), CashFlowReport)


def test_cashflow_excel_through_service() -> None:
    result = cashflow_to_excel(CASH)
    assert result.filename == "Движение_денег_01.12.26-15.12.26.xlsx"
    assert sheet(result.content, "Деньги")["B7"].value == 569_000


def test_unknown_file_mentions_cash_flow_report() -> None:
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.append(["Что-то", "Ещё что-то"])
    ws.append([1, 2])
    buf = io.BytesIO()
    wb.save(buf)
    with pytest.raises(ParseError, match="«Отчет о движении денежных средств»"):
        parse_report(buf.getvalue())


def sheet(content: bytes, name: str) -> Worksheet:
    return load_workbook(io.BytesIO(content))[name]


# ---------- экраны бота ----------


def test_short_account_names() -> None:
    assert short_account("Денежные средства, банк") == "Банк"
    assert short_account("Деньги, выданные под отчет") == "Выданные под отчет"
    assert short_account("Каспи Парк") == "Каспи Парк"


def test_overview(summary: CashFlowSummary) -> None:
    view = cash_overview_view(summary, 7)
    text = plain(view.text)
    assert text.startswith("💰 Деньги · 01.12.2026 – 15.12.2026")
    assert "✓ по всем 8 счетам: начало + приход − расход = конец" in text
    assert "Остаток на начало  427 тыс" in text
    assert "Приход            +800 тыс" in text
    assert "Расход            −658 тыс" in text
    assert "Остаток на конец   569 тыс" in text
    assert "пришло 500 тыс · ушло 358 тыс · итог +142 тыс" in text
    assert "Ещё 300 тыс переложили со счёта на счёт." in text
    assert (
        "Больше всего ушло: Оплата накладных 300 тыс · Аренда 50 тыс · Прочие расходы 8 тыс" in text
    )
    assert "Минус на денежных счетах (1)" in text
    assert "Главная касса −7 тыс" in text
    assert buttons(view.keyboard) == [
        "🏦 По счетам (4)",
        "📤 Куда ушли деньги",
        "⚠️ Проверки (1)",
        "📎 Excel",
    ]
    data = CashNav.unpack(view.keyboard.inline_keyboard[0][0].callback_data)  # type: ignore[union-attr,arg-type]
    assert (data.action, data.report_id) == (CashAction.ACCOUNTS, 7)


def test_overview_when_everything_is_fine() -> None:
    clean = summarize_cashflow(CLEAN)
    view = cash_overview_view(clean, 1)
    assert "✓ На кассах и в банках минусов нет" in view.text
    assert "Проверки" not in " ".join(buttons(view.keyboard))


def test_overview_with_mismatch() -> None:
    bad = summarize_cashflow(make_cashflow_xlsx(closing_override={"Касса зала": 54_000}))
    assert "⚠️ не сходится по 1 счетам" in cash_overview_view(bad, 1).text


def test_accounts_view(summary: CashFlowSummary) -> None:
    view = accounts_view(summary, 1)
    text = plain(view.text)
    assert "Касса зала        55 тыс   +45 тыс" in text
    assert "Банк             310 тыс  −190 тыс" in text
    assert "Ещё 4 без движения — в Excel" in text
    assert buttons(view.keyboard) == [
        "Касса зала",
        "Банк",
        "Каспи Парк",
        "Подотчёт",
        "« Назад",
    ]


def test_account_view(summary: CashFlowSummary) -> None:
    index = [a.name for a in summary.accounts].index("Каспи Парк")
    text = plain(account_view(summary, 1, index).text)
    assert text.startswith("Каспи Парк\n")
    assert "Приход            +200 тыс" in text
    assert "Расход             −43 тыс" in text
    assert "✓ начало + приход − расход = конец" in text
    assert "Выручка              +200 тыс" in text
    assert "Внутреннее переме…    −40 тыс" in text


def test_account_view_shows_problems() -> None:
    bad = summarize_cashflow(make_cashflow_xlsx(closing_override={"Касса зала": 54_000}))
    text = plain(account_view(bad, 1, 0).text)
    assert "⚠️ не сходится: по формуле 55 тыс, в iiko 54 тыс (разница −1 тыс)" in text
    index = [a.name for a in bad.accounts].index("Главная касса")
    assert "минус на денежном счёте" in account_view(bad, 1, index).text


def test_account_view_out_of_range_goes_back_to_list(summary: CashFlowSummary) -> None:
    assert account_view(summary, 1, 99).text == accounts_view(summary, 1).text


def test_articles_view(summary: CashFlowSummary) -> None:
    text = plain(articles_view(summary, 1).text)
    assert text.startswith("Куда ушли деньги · 358 тыс")
    assert "Оплата наклад…   300 тыс  83,8%" in text
    assert "Пришло · 500 тыс\nВыручка 500 тыс" in text
    assert "Ещё 300 тыс переложили между своими счетами" in text
    assert "Статьи только из перемещений: Внутреннее перемещение." in text


def test_checks_view(summary: CashFlowSummary) -> None:
    text = plain(checks_view(summary, 1).text)
    assert "Минус на денежном счёте (1)" in text
    assert "• Главная касса — −7 тыс" in text
    assert "«ИП …»" in text
    clean = summarize_cashflow(CLEAN)
    assert "Всё сходится" in checks_view(clean, 1).text


@pytest.mark.parametrize(
    ("action", "start"),
    [
        (CashAction.OVERVIEW, "💰 Деньги"),
        (CashAction.ACCOUNTS, "01.12.2026 – 15.12.2026 · счета"),
        (CashAction.ACCOUNT, "Касса зала"),
        (CashAction.ARTICLES, "Куда ушли деньги"),
        (CashAction.CHECKS, "⚠️ Что проверить"),
    ],
)
def test_view_routing(summary: CashFlowSummary, action: CashAction, start: str) -> None:
    assert plain(cash_view_for(action, summary, 1, 0).text).startswith(start)


# ---------- бот целиком ----------


class CashBot:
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

    def upload(self, data: bytes, file_id: str = "f1") -> None:
        self.session.files[file_id] = data
        run(feed(self.dp, self.bot, document_update(file_id, "Отчет о движении.xlsx")))

    def press(self, data: str) -> None:
        run(feed(self.dp, self.bot, callback_update(data)))

    @property
    def report_id(self) -> int:
        stored = self.store.get(CHAT.id)
        assert stored is not None
        return stored.report_id


@pytest.fixture
def cash_bot() -> Iterator[CashBot]:
    env = CashBot()
    env.upload(CASH)
    return env


def test_bot_answers_cash_flow_with_its_overview(cash_bot: CashBot) -> None:
    reply = cash_bot.session.sent(SendMessage)[-1]
    assert reply.text.startswith("<b>💰 Деньги · 01.12.2026 – 15.12.2026</b>")
    assert "🏦 По счетам (4)" in buttons(reply.reply_markup)


def test_bot_buttons_walk_the_screens(cash_bot: CashBot) -> None:
    rid = cash_bot.report_id
    cash_bot.press(CashNav(action=CashAction.ACCOUNTS, report_id=rid).pack())
    cash_bot.press(CashNav(action=CashAction.ACCOUNT, report_id=rid, index=2).pack())
    cash_bot.press(CashNav(action=CashAction.ARTICLES, report_id=rid).pack())
    cash_bot.press(CashNav(action=CashAction.CHECKS, report_id=rid).pack())
    cash_bot.press(CashNav(action=CashAction.OVERVIEW, report_id=rid).pack())
    edits = [plain(e.text) for e in cash_bot.session.sent(EditMessageText)]
    assert [e.split("\n")[0] for e in edits] == [
        "01.12.2026 – 15.12.2026 · счета с движением",
        "Каспи Парк",
        "Куда ушли деньги · 358 тыс",
        "⚠️ Что проверить в iiko",
        "💰 Деньги · 01.12.2026 – 15.12.2026",
    ]


def test_bot_sends_cash_flow_excel(cash_bot: CashBot) -> None:
    cash_bot.press(CashNav(action=CashAction.EXCEL, report_id=cash_bot.report_id).pack())
    doc = cash_bot.session.sent(SendDocument)[-1]
    assert doc.document.filename == "Движение_денег_01.12.26-15.12.26.xlsx"
    assert sheet(doc.document.data, "Деньги")["B7"].value == 569_000


def test_old_buttons_after_a_new_upload(cash_bot: CashBot) -> None:
    old = cash_bot.report_id
    cash_bot.upload(make_iiko_xlsx(SAMPLE_LINES), file_id="f2")
    cash_bot.press(CashNav(action=CashAction.ACCOUNTS, report_id=old).pack())
    assert cash_bot.session.sent(AnswerCallbackQuery)[-1].text == STALE
    # и наоборот: кнопки продаж под отчётом о деньгах
    cash_bot.upload(CASH, file_id="f3")
    cash_bot.press(Nav(action=Action.GROUPS, report_id=cash_bot.report_id).pack())
    cash_bot.press(CashNav(action=CashAction.ACCOUNTS, report_id=cash_bot.report_id - 1).pack())
    assert not cash_bot.session.sent(EditMessageText)


# ---------- API ----------


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    settings = AppSettings(summary_config=tmp_path / "none.toml", max_upload_mb=1)
    with TestClient(create_app(settings)) as c:
        yield c


def upload(data: bytes) -> dict[str, tuple[str, bytes]]:
    return {"file": ("Отчет о движении.xlsx", data)}


def test_api_cash_flow_json(client: TestClient) -> None:
    resp = client.post("/api/v1/cash-flow", files=upload(CASH))
    assert resp.status_code == 200
    body = resp.json()
    assert body["meta"]["source_format"] == "iiko_cashflow"
    assert body["meta"]["period"] == "01.12.2026 – 15.12.2026"
    assert body["balances_ok"] is True
    assert body["total"] == {
        "name": "Итого",
        "opening": 427000.0,
        "income": 800000.0,
        "expense": 658000.0,
        "closing": 569000.0,
        "expected_closing": 569000.0,
        "balance_ok": True,
        "is_money": False,
        "moved": True,
    }
    assert (body["real_income"], body["real_expense"], body["internal_volume"]) == (
        500000.0,
        358000.0,
        300000.0,
    )
    other = next(a for a in body["articles"] if a["name"] == "Прочие расходы")
    assert other["subarticles"][0]["name"] == "Связь"
    assert body["issues"] == [
        {
            "kind": "negative_money",
            "label": "Минус на денежном счёте",
            "subject": "Главная касса",
            "amount": -7000.0,
            "hint": "В кассе или банке не бывает меньше нуля — что-то не проведено.",
        }
    ]


def test_api_cash_flow_xlsx(client: TestClient) -> None:
    resp = client.post("/api/v1/cash-flow/xlsx", files=upload(CASH), data={"formulas": "true"})
    assert resp.status_code == 200
    assert "filename*=UTF-8''%D0%94" in resp.headers["content-disposition"]
    assert sheet(resp.content, "Деньги")["B4"].value == "=B21"


def test_api_routes_explain_the_other_kind(client: TestClient) -> None:
    resp = client.post("/api/v1/sales-summary", files=upload(CASH))
    assert resp.status_code == 422
    assert "/api/v1/cash-flow" in resp.json()["detail"]
    resp = client.post("/api/v1/cash-flow", files=upload(make_iiko_xlsx(SAMPLE_LINES)))
    assert resp.status_code == 422
    assert "/api/v1/sales-summary" in resp.json()["detail"]


# ---------- командная строка ----------


@pytest.fixture
def cash_file(tmp_path: Path) -> Path:
    path = tmp_path / "ддс.xlsx"
    path.write_bytes(CASH)
    return path


def test_cli_prints_cash_flow(
    cash_file: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["summary", str(cash_file), "--config", str(tmp_path / "none.toml")]) == EXIT_OK
    out = capsys.readouterr().out
    assert out.startswith("Отчет о движении денежных средств · 01.12.2026 – 15.12.2026")
    assert "Остаток на начало           427 000" in out
    assert "Остаток на конец            569 000" in out
    assert "сходится по всем счетам" in out
    assert "переложили 300 000" in out
    assert "Счета с движением (4 из 8):" in out
    assert "Ещё 4 без движения — в Excel." in out
    assert "Минус на денежном счёте: Главная касса -7 000" in out


def test_cli_cash_flow_json_and_excel(
    cash_file: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out_file = tmp_path / "деньги.xlsx"
    args = ["summary", str(cash_file), "--json", "-o", str(out_file)]
    assert main([*args, "--config", str(tmp_path / "none.toml")]) == EXIT_OK
    body = json.loads(capsys.readouterr().out)
    assert body["total"]["closing"] == 569000.0
    assert load_workbook(out_file).sheetnames[0] == "Деньги"


def test_cli_mismatch_is_visible(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = tmp_path / "ддс.xlsx"
    path.write_bytes(make_cashflow_xlsx(closing_override={"Касса зала": 54_000}))
    assert main(["summary", str(path), "--config", str(tmp_path / "none.toml")]) == EXIT_OK
    out = capsys.readouterr().out
    assert "НЕ сходится" in out
    assert "Касса зала" in out
