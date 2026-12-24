"""Точки сети на выходе: бот, Excel, API, командная строка."""

import io
import re
from pathlib import Path

import pytest
from aiogram.methods import EditMessageText, SendMessage
from fastapi.testclient import TestClient
from openpyxl import load_workbook

from resto_analytics.bot.app import create_dispatcher
from resto_analytics.bot.store import InMemoryReportStore
from resto_analytics.bot.views import Action, Nav, overview_view, point_view, points_view
from resto_analytics.cli import main
from resto_analytics.config import SummaryConfig
from resto_analytics.export.excel import write_summary_xlsx
from resto_analytics.parsing import parse_report
from resto_analytics.reports.group_summary import SalesSummary, build_group_summary
from resto_analytics.settings import AppSettings
from resto_analytics.web.app import create_app
from tests.factories import make_olap_xlsx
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


@pytest.fixture(scope="module")
def olap_xlsx() -> bytes:
    return make_olap_xlsx()


@pytest.fixture
def olap(olap_xlsx: bytes) -> SalesSummary:
    return build_group_summary(parse_report(olap_xlsx), SummaryConfig(group_overrides={}))


def plain(html: str) -> str:
    return re.sub(r"</?(b|i|pre|code)>", "", html)


def buttons(view: object) -> list[str]:
    keyboard = view.keyboard  # type: ignore[attr-defined]
    return [b.text for row in keyboard.inline_keyboard for b in row]


# ---------- бот: экраны ----------


def test_overview_mentions_network(olap: SalesSummary) -> None:
    view = overview_view(olap, 1)
    text = plain(view.text)
    assert text.startswith("📊 Тестовая сеть · Декабрь 2026")
    assert "По точкам (4)" in text
    assert "Центр 210 тыс · Абайская 130 тыс · Вокзал 50 тыс" in text
    assert "Наценка: лучше Киоск 24 2,11 · хуже Абайская 1,51" in text
    assert buttons(view) == ["📋 Все группы", "🏪 По точкам (4)", "⚠️ Проблемы (2)", "📎 Excel"]


def test_no_service_toggle_when_report_has_no_service(olap: SalesSummary) -> None:
    assert not any("обслуживанием" in b for b in buttons(overview_view(olap, 1)))


def test_points_view(olap: SalesSummary) -> None:
    view = points_view(olap, 1)
    text = plain(view.text)
    assert "по точкам" in text
    assert "Центр       210 тыс  1,56  51,2%" in text
    assert buttons(view) == ["Центр", "Абайская", "Вокзал", "Киоск 24", "« Назад"]


def test_point_view_shows_bar_and_kitchen(olap: SalesSummary) -> None:
    text = plain(point_view(olap, 1, 0).text)
    assert text.startswith("Центр · 210 тыс · коэф. 1,56 · 51,2% сети")
    assert "Центр Кухня      180 тыс  1,44" in text
    assert "Центр бар         30 тыс  3,00" in text
    assert "Бургеры          100 тыс  2,00" in text


def test_point_view_out_of_range(olap: SalesSummary) -> None:
    assert point_view(olap, 1, 99).text == points_view(olap, 1).text


def test_long_category_list_is_truncated() -> None:
    data = {
        f"Категория {n:02d}": {"Центр бар": (n * 100, n * 50), "Абайская Кухня": (100, 50)}
        for n in range(1, 21)
    }  # fmt: skip — две точки: у одной точки свой экран
    summary = build_group_summary(parse_report(make_olap_xlsx(data)))
    text = point_view(summary, 1, 0).text
    assert "и ещё 5 — в Excel" in text


# ---------- бот: целиком через Dispatcher ----------


def test_bot_flow_with_olap(olap_xlsx: bytes) -> None:
    session = FakeSession()
    store = InMemoryReportStore()
    dp = create_dispatcher(
        config=SummaryConfig(), allowed_user_ids=frozenset({OWNER.id}),
        max_upload_bytes=1024 * 1024, store=store,
    )  # fmt: skip
    bot = make_bot(session)
    session.files["olap"] = olap_xlsx
    run(feed(dp, bot, document_update("olap", "OLAP_Отчет_по_продажам.xlsx")))
    assert "По точкам (4)" in plain(session.sent(SendMessage)[-1].text)

    stored = store.get(CHAT.id)
    assert stored is not None
    run(
        feed(dp, bot, callback_update(Nav(action=Action.POINTS, report_id=stored.report_id).pack()))
    )
    assert "по точкам" in session.sent(EditMessageText)[-1].text
    nav = Nav(action=Action.POINT, report_id=stored.report_id, index=1).pack()
    run(feed(dp, bot, callback_update(nav)))
    assert session.sent(EditMessageText)[-1].text.startswith("<b>Абайская</b>")


# ---------- Excel ----------


def test_excel_points_sheet(olap: SalesSummary) -> None:
    wb = load_workbook(io.BytesIO(write_summary_xlsx(olap)))
    assert wb.sheetnames == [
        "Сводка",
        "Позиции",
        "По точкам",
        "Категории × точки",
        "Проверка данных",
    ]
    rows = list(wb["По точкам"].iter_rows(values_only=True))
    assert rows[1][:3] == ("Центр", 210000, 135000)
    assert rows[2][:5] == ("    Центр Кухня", 180000, 125000, 55000, 1.44)
    assert rows[3][:5] == ("    Центр бар", 30000, 10000, 20000, 3)
    assert rows[-1][:3] == ("Итого", 410000, 254500)
    assert rows[-1][5] == 100


def test_excel_matrix_sheet(olap: SalesSummary) -> None:
    rows = list(
        load_workbook(io.BytesIO(write_summary_xlsx(olap)))["Категории × точки"].iter_rows(
            values_only=True
        )
    )
    assert rows[0] == ("Категория", "Центр", "Абайская", "Вокзал", "Киоск 24", "Итого")
    assert rows[1] == ("Бургеры", 100000, 60000, 40000, None, 200000)
    assert rows[-1] == ("Итого", 210000, 130000, 50000, 20000, 410000)


def test_excel_summary_mentions_restaurant(olap: SalesSummary) -> None:
    ws = load_workbook(io.BytesIO(write_summary_xlsx(olap)))["Сводка"]
    assert ws["B3"].value.startswith("Ресторан: Тестовая сеть · Точек: 4")


def test_flat_report_has_no_point_sheets(sample_report: object) -> None:
    summary = build_group_summary(sample_report)  # type: ignore[arg-type]
    names = load_workbook(io.BytesIO(write_summary_xlsx(summary))).sheetnames
    assert "По точкам" not in names


# ---------- API и командная строка ----------


def test_api_returns_points(olap_xlsx: bytes, tmp_path: Path, sample_xlsx: bytes) -> None:
    with TestClient(create_app(AppSettings(summary_config=tmp_path / "none.toml"))) as client:
        body = client.post("/api/v1/sales-summary", files={"file": ("olap.xlsx", olap_xlsx)}).json()
        flat = client.post("/api/v1/sales-summary", files={"file": ("f.xlsx", sample_xlsx)}).json()
    assert body["meta"]["source_format"] == "iiko_olap"
    assert body["meta"]["restaurant"] == "Тестовая сеть"
    first = body["points"][0]
    assert (first["name"], first["sales"], first["share"]) == (
        "Центр",
        210000.0,
        pytest.approx(51.2195, abs=1e-3),
    )
    assert [w["name"] for w in first["warehouses"]] == ["Центр Кухня", "Центр бар"]
    assert flat["points"] == []
    assert flat["meta"]["source_format"] == "iiko_sales"


def test_cli_prints_points(
    olap_xlsx: bytes, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "olap.xlsx"
    path.write_bytes(olap_xlsx)
    assert main(["summary", str(path), "--config", str(tmp_path / "none.toml")]) == 0
    out = capsys.readouterr().out
    assert "По точкам (4):" in out
    assert "Абайская" in out
