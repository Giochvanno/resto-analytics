"""NEON Alisa снаружи: распознавание файла, сервис, обзор и кнопки бота, CLI, API, Excel."""

from __future__ import annotations

import io
import json
import re
from collections.abc import Iterator
from html import unescape
from pathlib import Path

import pytest
from aiogram import Bot, Dispatcher
from aiogram.methods import AnswerCallbackQuery, EditMessageText, SendMessage
from fastapi.testclient import TestClient
from openpyxl import Workbook, load_workbook

from resto_analytics.bot import format as fmt
from resto_analytics.bot.app import create_dispatcher
from resto_analytics.bot.handlers import STALE
from resto_analytics.bot.store import InMemoryReportStore
from resto_analytics.bot.views import (
    Action,
    Nav,
    groups_view,
    menu_saved_text,
    overview_view,
    point_view,
)
from resto_analytics.cli import EXIT_BAD_INPUT, EXIT_OK, main
from resto_analytics.config import SummaryConfig
from resto_analytics.domain.menu import Menu
from resto_analytics.domain.models import SalesReport
from resto_analytics.export.excel import write_summary_xlsx
from resto_analytics.insights import build_overview
from resto_analytics.parsing import ParseError, parse_report
from resto_analytics.parsing.alisa import NO_CATEGORY
from resto_analytics.reports.group_summary import SalesSummary
from resto_analytics.reports.menu_join import NOT_IN_MENU
from resto_analytics.service import (
    MENU_ONLY,
    NOT_MENU,
    WrongReportError,
    analyze,
    read_menu,
    summarize,
)
from resto_analytics.settings import AppSettings
from resto_analytics.web.app import create_app
from tests.factories import (
    SAMPLE_LINES,
    make_alisa_menu_xlsx,
    make_alisa_sales_xlsx,
    make_iiko_xlsx,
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

SALES = make_alisa_sales_xlsx()
MENU_FILE = make_alisa_menu_xlsx()


@pytest.fixture(scope="module")
def menu() -> Menu:
    return read_menu(MENU_FILE)


@pytest.fixture(scope="module")
def joined(menu: Menu) -> SalesSummary:
    return summarize(SALES, menu=menu)


@pytest.fixture(scope="module")
def raw() -> SalesSummary:
    return summarize(SALES)


def plain(html_text: str) -> str:
    return unescape(re.sub(r"<[^>]+>", "", html_text))


def buttons(markup: object) -> list[str]:
    return [b.text for row in markup.inline_keyboard for b in row]  # type: ignore[attr-defined]


# ---------- распознавание и сервис ----------


def test_formats_are_recognised() -> None:
    assert isinstance(parse_report(SALES), SalesReport)
    assert isinstance(parse_report(MENU_FILE), Menu)
    assert parse_report(make_iiko_xlsx(SAMPLE_LINES)).meta.source_format == "iiko_sales"


def test_unknown_file_mentions_alisa() -> None:
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.append(["Что-то", "Ещё что-то"])
    ws.append([1, 2])
    buf = io.BytesIO()
    wb.save(buf)
    with pytest.raises(ParseError, match="NEON Alisa"):
        parse_report(buf.getvalue())


def test_menu_alone_is_not_a_report() -> None:
    with pytest.raises(WrongReportError) as err:
        analyze(MENU_FILE)
    assert str(err.value) == MENU_ONLY
    with pytest.raises(WrongReportError) as err2:
        read_menu(SALES)
    assert str(err2.value) == NOT_MENU


def test_service_applies_the_menu(raw: SalesSummary, joined: SalesSummary) -> None:
    assert [g.name for g in raw.groups] == [NO_CATEGORY]
    names = {g.name for g in joined.groups}
    assert {"ПИВО", "КАЛЬЯНЫ", "НА УГЛЯХ", NOT_IN_MENU} <= names
    assert joined.total.sales == raw.total.sales == 345_500


def test_menu_does_not_touch_iiko_reports(menu: Menu) -> None:
    iiko = make_iiko_xlsx(SAMPLE_LINES)
    assert [g.name for g in summarize(iiko, menu=menu).groups] == [
        g.name for g in summarize(iiko).groups
    ]


# ---------- обзор ----------


def test_overview_without_menu(raw: SalesSummary) -> None:
    ov = build_overview(raw)
    assert ov.top_items_instead_of_groups
    assert [f.name for f in ov.top_sellers] == [
        "пиво светлое 0,5",
        "Кальян классический",
        "Шашлык из курицы",
    ]
    assert ov.best_margin == ov.worst_margin == ()  # одна группа — сравнивать не с чем
    assert ov.categories_missing
    assert ov.system == "NEON Alisa"
    text = plain(overview_view(raw, 1).text)
    assert text.startswith("📊 Отчет по блюдам")
    assert "✓ сумма совпадает с «Итого» в файле" in text
    assert "Больше всего продаж\nпиво светлое 0,5 150 тыс · Кальян классический 80 тыс" in text
    assert "Выгоднее всего" not in text
    assert "Пришлите один раз выгрузку «Блюда → Блюда → Экспорт → Excel»" in text
    assert "Дат в «Отчете по блюдам» Алисы нет. Пришлите сначала «Отчет по кассе»" in text
    assert "⚠️ Проверьте в NEON Alisa" in text
    assert "нет себестоимости: Подарочный сертификат" in text  # кальян — по названию, задумано
    assert "обслуживания" not in text  # в «Отчете по блюдам» его нет — и уточнять не о чем


def test_overview_with_menu_shows_bar_and_kitchen(joined: SalesSummary) -> None:
    ov = build_overview(joined)
    assert not ov.categories_missing
    assert [(d.name, d.sales) for d in ov.departments] == [
        ("Бар", 248_000),
        ("Кухня", 92_500),
        ("Без склада", 5_000),
    ]
    view = overview_view(joined, 3)
    text = plain(view.text)
    assert "Больше всего продаж\nПИВО 150 тыс · КАЛЬЯНЫ 80 тыс · НА УГЛЯХ 60 тыс" in text
    assert (
        "Бар и кухня (коэффициент в скобках)\n"
        "Бар 248 тыс (4,43) · Кухня 93 тыс (2,61) · Без склада 5 тыс (—)"
    ) in text
    assert "По точкам" not in text
    assert "Пришлите один раз" not in text
    assert buttons(view.keyboard) == [
        "📋 Все группы",
        "🍸 Бар и кухня",
        "⚠️ Проблемы (1)",  # кальяны без себестоимости — так задумано (zero_cost_ok)
        "📎 Excel",
    ]
    data = Nav.unpack(view.keyboard.inline_keyboard[0][1].callback_data)  # type: ignore[union-attr,arg-type]
    assert (data.action, data.index) == (Action.POINT, 0)


def test_single_point_screen(joined: SalesSummary) -> None:
    view = point_view(joined, 3, 0)
    text = plain(view.text)
    assert text.startswith("Бар и кухня · 346 тыс · коэф. 3,78\n")
    assert "сети" not in text
    assert "По категориям" not in text  # категории — на экране «Все группы»
    assert text.endswith("Категории по бару и кухне — в Excel, лист «Бар и кухня».")
    assert "Бар              248 тыс  4,43" in text
    assert buttons(view.keyboard) == ["« К обзору"]


def test_iiko_overview_still_says_iiko() -> None:
    summary = summarize(make_iiko_xlsx(SAMPLE_LINES))
    text = plain(overview_view(summary, 1).text)
    assert "Проверьте в iiko" in text
    assert "Доход и коэффициент — от продаж без обслуживания." in text
    assert plain(groups_view(summary, 1).text).endswith(
        "Продажи — без обслуживания. Нажмите на группу, чтобы увидеть её позиции."
    )


def test_groups_hint_without_service(joined: SalesSummary) -> None:
    text = plain(groups_view(joined, 1).text)
    assert text.endswith("\nНажмите на группу, чтобы увидеть её позиции.")
    assert "обслуживания" not in text


@pytest.mark.parametrize(
    ("count", "expected"),
    [
        (1, "1 блюдо"),
        (3, "3 блюда"),
        (5, "5 блюд"),
        (11, "11 блюд"),
        (21, "21 блюдо"),
        (112, "112 блюд"),
        (393, "393 блюда"),
    ],
)
def test_plural(count: int, expected: str) -> None:
    assert fmt.plural(count, ("блюдо", "блюда", "блюд")) == expected


def test_menu_saved_text(menu: Menu) -> None:
    text = plain(menu_saved_text(menu, ("Подарочный сертификат",)))
    assert text.startswith("📋 Список блюд сохранён: 8 блюд, 8 категорий, склады: Бар, Кухня.")
    assert "Одинаковые названия в разных категориях (1): соус сырный — беру первую." in text
    assert "⚠️ Нет в списке блюд (1): Подарочный сертификат" in text
    many = plain(menu_saved_text(menu, tuple(f"Блюдо {n}" for n in range(8))))
    assert "Блюдо 4 и ещё 3" in many


# ---------- бот целиком ----------


class AlisaBot:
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
        self._files = 0

    def upload(self, data: bytes, name: str = "report.xlsx") -> None:
        self._files += 1
        file_id = f"f{self._files}"
        self.session.files[file_id] = data
        run(feed(self.dp, self.bot, document_update(file_id, name)))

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
def bot_env() -> Iterator[AlisaBot]:
    return AlisaBot()  # type: ignore[return-value]


def test_report_first_then_menu(bot_env: AlisaBot) -> None:
    bot_env.upload(SALES)
    first_id = bot_env.report_id
    assert "Пришлите один раз выгрузку «Блюда" in bot_env.replies()[-1]

    bot_env.upload(MENU_FILE, "Блюда.xlsx")
    saved, overview = bot_env.replies()[-2:]
    assert saved.startswith("📋 Список блюд сохранён: 8 блюд")
    assert "Нет в списке блюд (1): Подарочный сертификат" in saved
    assert "Бар и кухня" in overview
    assert bot_env.report_id != first_id

    bot_env.press(Nav(action=Action.GROUPS, report_id=first_id).pack())
    assert bot_env.session.sent(AnswerCallbackQuery)[-1].text == STALE


def test_menu_first_then_reports(bot_env: AlisaBot) -> None:
    bot_env.upload(MENU_FILE, "Блюда.xlsx")
    assert bot_env.replies() == [
        plain(menu_saved_text(read_menu(MENU_FILE))),
    ]
    bot_env.upload(SALES)
    overview = bot_env.replies()[-1]
    assert "ПИВО 150 тыс" in overview
    bot_env.press(Nav(action=Action.POINT, report_id=bot_env.report_id, index=0).pack())
    edited = plain(bot_env.session.sent(EditMessageText)[-1].text)
    assert edited.startswith("Бар и кухня · 346 тыс")
    bot_env.upload(SALES)  # меню запомнено и для следующих отчётов
    assert "ПИВО 150 тыс" in bot_env.replies()[-1]


def test_menu_after_iiko_report_does_not_redraw(bot_env: AlisaBot) -> None:
    bot_env.upload(make_iiko_xlsx(SAMPLE_LINES))
    before = len(bot_env.replies())
    bot_env.upload(MENU_FILE, "Блюда.xlsx")
    assert len(bot_env.replies()) == before + 1
    assert bot_env.replies()[-1].startswith("📋 Список блюд сохранён")


def test_menu_is_kept_per_chat_and_evicted() -> None:
    store = InMemoryReportStore(max_chats=1)
    m = read_menu(MENU_FILE)
    store.save_menu(1, m)
    store.save_menu(2, m)
    assert store.get_menu(1) is None
    assert store.get_menu(2) is m


# ---------- Excel ----------


def test_excel_for_one_restaurant(joined: SalesSummary) -> None:
    wb = load_workbook(io.BytesIO(write_summary_xlsx(joined)))
    assert wb.sheetnames == ["Сводка", "Позиции", "Бар и кухня", "Проверка данных"]
    summary_ws = wb["Сводка"]
    assert summary_ws["B5"].value == "ПИВО"  # по продажам, без порядка строк из iiko
    assert "Бар и кухня — см. лист «Бар и кухня»" in str(summary_ws["B3"].value)
    assert summary_ws.column_dimensions["D"].hidden  # обслуживания у Алисы нет
    assert summary_ws.column_dimensions["E"].hidden
    assert wb["Позиции"].column_dimensions["F"].hidden

    dep = wb["Бар и кухня"]
    rows = [tuple(r) for r in dep.iter_rows(values_only=True)]
    assert rows[1][:5] == ("Бар", 248_000, 56_000, 192_000, pytest.approx(4.43, abs=0.01))
    assert rows[1][5] == pytest.approx(71.78, abs=0.01)
    assert rows[4][:2] == ("Итого", 345_500)
    assert rows[6] == ("Строка сводки", "Бар", "Кухня", "Без склада", "Итого", None)
    assert rows[7][:5] == ("ПИВО", 150_000, None, None, 150_000)


def test_iiko_excel_keeps_service_and_order() -> None:
    summary = summarize(make_iiko_xlsx(SAMPLE_LINES))
    wb = load_workbook(io.BytesIO(write_summary_xlsx(summary)))
    ws = wb["Сводка"]
    assert not ws.column_dimensions["D"].hidden
    assert [ws.cell(row=5 + i, column=2).value for i in range(3)] == [
        g.name for g in summary.groups[:3]
    ]
    assert summary.groups[0].name == "Бар"  # порядок строк владельца для iiko


def test_excel_names_alisa(joined: SalesSummary) -> None:
    wb = load_workbook(io.BytesIO(write_summary_xlsx(joined)))
    assert "Группа в NEON Alisa" in [c.value for c in wb["Позиции"][1]]
    assert "Бар и кухня" in wb.sheetnames


# ---------- CLI ----------


@pytest.fixture
def files(tmp_path: Path) -> tuple[Path, Path]:
    sales_path, menu_path = tmp_path / "блюда_отчет.xlsx", tmp_path / "блюда.xlsx"
    sales_path.write_bytes(SALES)
    menu_path.write_bytes(MENU_FILE)
    return sales_path, menu_path


def test_cli_with_menu(
    files: tuple[Path, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    sales_path, menu_path = files
    args = ["summary", str(sales_path), "--menu", str(menu_path)]
    assert main([*args, "--config", str(tmp_path / "none.toml")]) == EXIT_OK
    out = capsys.readouterr().out
    assert "КАЛЬЯНЫ" in out
    assert "Обсл." not in out  # обслуживания нет — нет и столбцов
    assert out.splitlines()[1].split()[:2] == ["Группа", "Продажи"]
    assert "Бар и кухня:" in out
    assert re.search(r"Бар\s+248 000\s+56 000\s+192 000\s+4,43\s+71,8", out)


def test_cli_json_with_menu(
    files: tuple[Path, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    sales_path, menu_path = files
    args = ["summary", str(sales_path), "--menu", str(menu_path), "--json"]
    assert main([*args, "--config", str(tmp_path / "none.toml")]) == EXIT_OK
    body = json.loads(capsys.readouterr().out)
    assert body["meta"]["source_format"] == "alisa_courses_report"
    assert {g["name"] for g in body["groups"]} >= {"ПИВО", "КАЛЬЯНЫ"}


@pytest.mark.parametrize("swap", [True, False])
def test_cli_wrong_files(
    files: tuple[Path, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str], swap: bool
) -> None:
    sales_path, menu_path = files
    first, second = (menu_path, sales_path) if swap else (sales_path, sales_path)
    args = ["summary", str(first), "--menu", str(second)]
    assert main([*args, "--config", str(tmp_path / "none.toml")]) == EXIT_BAD_INPUT
    assert "NEON Alisa" in capsys.readouterr().err


# ---------- API ----------


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    settings = AppSettings(summary_config=tmp_path / "none.toml", max_upload_mb=1)
    with TestClient(create_app(settings)) as c:
        yield c


def test_api_with_menu(client: TestClient) -> None:
    resp = client.post(
        "/api/v1/sales-summary",
        files={"file": ("отчет.xlsx", SALES), "menu": ("блюда.xlsx", MENU_FILE)},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert {g["name"] for g in body["groups"]} >= {"ПИВО", "КАЛЬЯНЫ"}
    assert body["points"][0]["name"] == "Ресторан"


def test_api_without_menu_and_xlsx(client: TestClient) -> None:
    resp = client.post("/api/v1/sales-summary", files={"file": ("отчет.xlsx", SALES)})
    assert [g["name"] for g in resp.json()["groups"]] == [NO_CATEGORY]
    resp = client.post(
        "/api/v1/sales-summary/xlsx",
        files={"file": ("отчет.xlsx", SALES), "menu": ("блюда.xlsx", MENU_FILE)},
    )
    assert resp.status_code == 200
    assert "Бар и кухня" in load_workbook(io.BytesIO(resp.content)).sheetnames


def test_api_errors(client: TestClient) -> None:
    resp = client.post(
        "/api/v1/sales-summary",
        files={"file": ("отчет.xlsx", SALES), "menu": ("блюда.xlsx", SALES)},
    )
    assert resp.status_code == 422
    assert resp.json()["detail"].startswith("Поле menu: Это не список блюд")
    resp = client.post("/api/v1/sales-summary", files={"file": ("блюда.xlsx", MENU_FILE)})
    assert resp.status_code == 422
    assert resp.json()["detail"] == MENU_ONLY
    resp = client.post(
        "/api/v1/sales-summary",
        files={"file": ("отчет.xlsx", SALES), "menu": ("блюда.xls", b"old")},
    )
    assert resp.status_code == 415
