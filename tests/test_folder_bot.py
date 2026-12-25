"""Папка NEON Alisa в боте: файлы → карточка → «Сводка» → подробности и Excel."""

from __future__ import annotations

import asyncio
import io
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from aiogram.methods import (
    AnswerCallbackQuery,
    DeleteMessage,
    EditMessageReplyMarkup,
    EditMessageText,
    SendDocument,
    SendMessage,
)
from aiogram.types import InlineKeyboardMarkup, Update
from openpyxl import load_workbook

from resto_analytics.bot.app import create_dispatcher
from resto_analytics.bot.cashbox_views import INCOMES_NOT_NEEDED
from resto_analytics.bot.folder import FileRole
from resto_analytics.bot.folder_views import OUTDATED_NOTE, RESET_TEXT, outdated
from resto_analytics.bot.handlers import (
    EXPIRED,
    NO_REPORT_YET,
    OLD_CARD,
    OUTDATED_BUTTON,
    SUMMARY_OUTDATED,
)
from resto_analytics.bot.queue import ChatQueue, Debouncer
from resto_analytics.bot.sqlite_store import SqliteReportStore
from resto_analytics.bot.store import InMemoryReportStore, ReportStore
from resto_analytics.bot.views import HELP_TEXT, TO_SUMMARY
from resto_analytics.config import SummaryConfig
from tests.factories import (
    ALISA_DISHES,
    SAMPLE_LINES,
    AlisaDish,
    make_alisa_cash_details_xlsx,
    make_alisa_cashbox_xlsx,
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
    plain,
    run,
)

CASH = (make_alisa_cashbox_xlsx(), "cashbox_report_2026-12-23.xlsx")
EXPENSES = (make_alisa_cash_details_xlsx(), "cashbox_expences_report_2026-12-23.xlsx")
INCOMES = (make_alisa_cash_details_xlsx("Приходы"), "cashbox_incomes_report_2026-12-23.xlsx")
MENU = (make_alisa_menu_xlsx(), "courses_report_2026-12-23 (1).xlsx")
DISHES = (make_alisa_sales_xlsx(), "courses_report_2026-12-23.xlsx")
CASH_AGAIN = (make_alisa_cashbox_xlsx(broken=False), "cashbox_report_2026-12-24.xlsx")
"""Та же касса, выгруженная ещё раз: данные те же, файл другой."""
DECEMBER = (
    make_alisa_cashbox_xlsx(title="Отчет по кассе от: 01 декабря 2026 до: 31 декабря 2026"),
    "cashbox_report_2027-01-02.xlsx",
)


class FolderBot:
    def __init__(
        self,
        *,
        restaurant: str = "Кафе",
        card_delay: float | None = None,
        store: ReportStore | None = None,
    ) -> None:
        self.session = FakeSession()
        self.bot = make_bot(self.session)
        self.store = store if store is not None else InMemoryReportStore()
        self.dp = create_dispatcher(
            config=SummaryConfig(),
            allowed_user_ids=frozenset({OWNER.id}),
            max_upload_bytes=1024 * 1024,
            store=self.store,
            restaurant=restaurant,
            card_delay=card_delay,
        )
        self._n = 0

    def update_for(self, file: tuple[bytes, str]) -> Update:
        self._n += 1
        self.session.files[f"f{self._n}"] = file[0]
        return document_update(f"f{self._n}", file[1])

    def send(self, *files: tuple[bytes, str]) -> None:
        for file in files:
            run(feed(self.dp, self.bot, self.update_for(file)))

    def press(self, data: str) -> None:
        run(feed(self.dp, self.bot, callback_update(data)))

    def screens(self) -> list[SendMessage | EditMessageText]:
        return [r for r in self.session.requests if isinstance(r, SendMessage | EditMessageText)]

    def last_text(self) -> str:
        return plain(self.screens()[-1].text)

    def cards(self) -> list[str]:
        return [plain(r.text) for r in self.session.sent(SendMessage) if r.text.startswith("<b>📁")]

    def button(self, text: str) -> str:
        """callback_data кнопки с таким текстом на последнем экране, где она есть."""
        for screen in reversed(self.screens()):
            markup = screen.reply_markup
            if isinstance(markup, InlineKeyboardMarkup):
                for row in markup.inline_keyboard:
                    for b in row:
                        if b.text == text and b.callback_data:
                            return b.callback_data
        raise AssertionError(f"нет кнопки «{text}»")

    def alert(self) -> AnswerCallbackQuery:
        return self.session.sent(AnswerCallbackQuery)[-1]

    @property
    def folder_card_id(self) -> int | None:
        folder = self.store.get_folder(CHAT.id)
        return folder.card_message_id if folder else None


@pytest.fixture
def env() -> FolderBot:
    return FolderBot()


@pytest.fixture
def summarised(env: FolderBot) -> FolderBot:
    env.send(EXPENSES, INCOMES, CASH, MENU, DISHES)
    env.press(env.button("📊 Сводка"))
    return env


def test_each_file_goes_to_the_card(env: FolderBot) -> None:
    env.send(CASH)
    first_card = env.folder_card_id
    assert env.cards() == [
        "📁 Кафе · Ноябрь 2026\n\nОтчёты\n📄 cashbox_report_2026-12-23.xlsx\n"
        "    → Отчет по кассе · 01.11.2026 – 30.11.2026\n\n"
        "Ещё можно прислать: «Отчет по блюдам» — продажи и коэффициент; "
        "«Блюда» — категории, бар и кухня; «Расходы» — точные статьи расходов.\n"
        "Нажмите «Сводка», когда всё на месте."
    ]
    env.send(DISHES)
    assert len(env.cards()) == 2
    deleted = env.session.sent(DeleteMessage)
    assert [d.message_id for d in deleted] == [first_card]  # прежняя карточка ушла из чата
    assert "📄 courses_report_2026-12-23.xlsx\n    → Отчет по блюдам · 7 позиций" in env.cards()[-1]


def test_a_batch_in_any_order_names_every_file(env: FolderBot) -> None:
    env.send(EXPENSES, INCOMES, CASH, MENU, DISHES)
    card = env.cards()[-1]
    for _, name in (CASH, EXPENSES, INCOMES, MENU, DISHES):
        assert f"📄 {name}" in card
    assert "→ Приходы: для сводки не нужны" in card
    assert "Ещё можно прислать" not in card
    assert len(env.session.sent(SendMessage)) == 5  # по карточке на файл, без лишних просьб


def test_a_batch_shows_one_card() -> None:
    env = FolderBot(card_delay=0.05)

    async def batch() -> None:
        updates = [env.update_for(f) for f in (EXPENSES, CASH, MENU, DISHES)]
        await asyncio.gather(*(feed(env.dp, env.bot, u) for u in updates))
        await asyncio.sleep(0.3)

    run(batch())
    assert len(env.cards()) == 1  # не пять карточек подряд, а одна — после последнего файла
    assert "📄 courses_report_2026-12-23.xlsx" in env.cards()[0]
    assert not env.session.sent(DeleteMessage)


def test_summary(summarised: FolderBot) -> None:
    text = summarised.last_text()
    assert text.startswith("🧾 Сводка · Кафе · Ноябрь 2026\n\n📊 Продажи — из «Отчета по блюдам»\n")
    assert "💰 Деньги — из «Отчета по кассе»" in text
    assert "Реально пришло 400 тыс · ушло 190 тыс · итог +210 тыс" in text
    assert "Больше всего ушло: Зарплата 90 тыс" in text  # статьи точные: «Расходы» в папке


def test_dish_report_before_cash_still_gets_the_period(env: FolderBot) -> None:
    """Слабое место прежнего бота: отчёт по блюдам раньше кассы оставался без дат."""
    env.send(DISHES, MENU, CASH)
    env.press(env.button("📊 Сводка"))
    env.press(env.button("📊 Отчет по блюдам"))
    assert env.last_text().startswith("📊 Ноябрь 2026\n")


def test_summary_buttons_open_details_and_lead_back(summarised: FolderBot) -> None:
    env = summarised
    summary = env.last_text()
    env.press(env.button("📊 Отчет по блюдам"))
    assert env.last_text().startswith("📊 Ноябрь 2026\n✓ сумма совпадает с «Итого» в файле")
    env.press(env.button("📋 Все группы"))
    assert "все группы" in env.last_text()
    env.press(env.button("« Назад"))
    env.press(env.button(TO_SUMMARY))
    assert env.last_text() == summary
    env.press(env.button("💰 Отчет по кассе"))
    assert env.last_text().startswith("💰 Касса · Ноябрь 2026")
    env.press(env.button("📤 Куда ушли деньги"))
    assert env.last_text().startswith("Куда ушли деньги · 190 тыс")
    env.press(env.button("« Назад"))
    env.press(env.button(TO_SUMMARY))
    assert env.last_text() == summary


@pytest.mark.parametrize("where", ["summary", "sales", "cash"])
def test_one_excel_for_the_folder(summarised: FolderBot, where: str) -> None:
    env = summarised
    if where == "sales":
        env.press(env.button("📊 Отчет по блюдам"))
    elif where == "cash":
        env.press(env.button("💰 Отчет по кассе"))
    env.press(env.button("📎 Excel"))
    document = env.session.sent(SendDocument)[-1].document
    assert document.filename == "Сводка_Кафе_01.11.26-30.11.26.xlsx"
    sheets = load_workbook(io.BytesIO(document.data)).sheetnames
    assert sheets[:2] == ["Сводка", "Позиции"]
    assert sheets[-2:] == ["Касса", "Расходы"]


def test_new_file_makes_the_summary_outdated(summarised: FolderBot) -> None:
    env = summarised
    old_button = env.button("💰 Отчет по кассе")
    summary_id = env.store.get_folder(CHAT.id).summary_message_id  # type: ignore[union-attr]
    summary_text = env.screens()[-1].text
    env.send(CASH_AGAIN)
    marked = [r for r in env.session.sent(EditMessageText) if r.message_id == summary_id]
    assert len(marked) == 1  # устаревшую «Сводку» подписали и сняли с неё кнопки
    assert marked[0].text == outdated(summary_text)
    assert plain(marked[0].text).endswith(f"\n\n{OUTDATED_NOTE}")
    assert marked[0].reply_markup.inline_keyboard == []  # type: ignore[union-attr]
    env.press(old_button)
    assert env.alert().text == SUMMARY_OUTDATED
    env.send((make_alisa_sales_xlsx(broken=False), "courses_again.xlsx"))  # подписывать нечего
    assert len([r for r in env.session.sent(EditMessageText) if r.message_id == summary_id]) == 1


def test_summary_without_snapshot_just_loses_buttons(summarised: FolderBot) -> None:
    env = summarised
    summary_id = env.store.get_folder(CHAT.id).summary_message_id  # type: ignore[union-attr]
    env.session.files["iiko"] = make_iiko_xlsx(SAMPLE_LINES)  # отчёт iiko сменил «Сводку» в памяти
    run(feed(env.dp, env.bot, document_update("iiko", "Отчет о продажах.xlsx")))
    env.send(CASH_AGAIN)
    assert summary_id in [r.message_id for r in env.session.sent(EditMessageReplyMarkup)]


def test_another_month_opens_a_new_folder(summarised: FolderBot) -> None:
    env = summarised
    old_card = env.button("📊 Сводка")
    env.send(DECEMBER)
    card = env.cards()[-1]
    assert card.startswith("📁 Кафе · Декабрь 2026\n")
    assert "courses_report_2026-12-23 (1).xlsx\n    → Блюда" in card  # меню переехало
    assert "Отчет по блюдам ·" not in card  # ноябрьский отчёт остался в старой папке
    env.press(old_card)
    assert env.alert().text == OLD_CARD


def test_reset_keeps_the_menu(summarised: FolderBot) -> None:
    env = summarised
    env.press(env.button("🗑 Начать заново"))
    assert env.last_text() == plain(RESET_TEXT)
    folder = env.store.get_folder(CHAT.id)
    assert folder is not None
    assert [f.role for f in folder.files] == [FileRole.MENU]
    env.send(CASH)
    assert "→ Блюда" in env.cards()[-1]


def test_menu_alone_has_no_summary(env: FolderBot) -> None:
    env.send(MENU)
    assert "📊 Сводка" not in str(env.screens()[-1].reply_markup)
    folder = env.store.get_folder(CHAT.id)
    assert folder is not None
    env.press(f"fold:s:{folder.folder_id}")
    assert env.alert().text == NO_REPORT_YET


def test_incomes_alone(env: FolderBot) -> None:
    env.send(INCOMES)
    assert env.last_text() == INCOMES_NOT_NEEDED
    assert env.store.get_folder(CHAT.id) is None


def test_old_messages_lose_buttons_when_they_cannot_be_deleted(env: FolderBot) -> None:
    env.session.delete_error = "Bad Request: message can't be deleted"
    env.send(CASH)
    first_card = env.folder_card_id
    env.send(DISHES)
    assert first_card in [r.message_id for r in env.session.sent(EditMessageReplyMarkup)]


def test_iiko_reports_go_past_the_folder(summarised: FolderBot) -> None:
    env = summarised
    env.session.files["iiko"] = make_iiko_xlsx(SAMPLE_LINES)
    run(feed(env.dp, env.bot, document_update("iiko", "Отчет о продажах.xlsx")))
    assert env.last_text().startswith("📊 Ноябрь 2026")  # обзор iiko — сразу, как раньше
    assert len(env.store.get_folder(CHAT.id).files) == 4  # type: ignore[union-attr]


def test_no_restaurant_name() -> None:
    env = FolderBot(restaurant="")
    env.send(CASH)
    assert env.cards()[-1].startswith("📁 Ноябрь 2026\n")


def test_help_explains_the_folder() -> None:
    text = plain(HELP_TEXT)
    assert "NEON Alisa: папка за месяц" in text
    assert "в любом порядке" in text


def test_cash_button_without_cash(env: FolderBot) -> None:
    env.send(DISHES)
    env.press(env.button("📊 Сводка"))
    stored = env.store.get(CHAT.id)
    assert stored is not None
    env.press(f"box:o:{stored.report_id}")
    assert env.alert().text == OUTDATED_BUTTON


@pytest.mark.parametrize("data", ["fold:b:1", "box:o:1"])
def test_buttons_on_messages_telegram_no_longer_gives(env: FolderBot, data: str) -> None:
    run(feed(env.dp, env.bot, callback_update(data, inaccessible=True)))
    assert env.alert().text == EXPIRED


def test_delayed_card_failure_is_logged(caplog: pytest.LogCaptureFixture) -> None:
    cards = Debouncer(ChatQueue(), 0.01)

    async def boom() -> None:
        raise RuntimeError("карточка не ушла")

    async def main() -> None:
        await cards.run(CHAT.id, boom)
        await asyncio.sleep(0.1)

    run(main())
    assert "delayed action failed" in caplog.text


def test_the_same_file_again_changes_nothing(summarised: FolderBot) -> None:
    env = summarised
    cards_before = len(env.cards())
    cash_button = env.button("💰 Отчет по кассе")
    env.send(CASH)
    assert env.last_text() == f"📄 {CASH[1]} — этот файл уже лежит в папке, ничего не менял."
    assert len(env.cards()) == cards_before  # карточка та же
    env.press(cash_button)  # и «Сводка» не устарела
    assert env.last_text().startswith("💰 Касса · Ноябрь 2026")


def test_card_warns_when_reports_do_not_match(env: FolderBot) -> None:
    other = make_alisa_sales_xlsx([*ALISA_DISHES, AlisaDish("Пицца", 10, 50_000, 15_000)])
    env.send(CASH, (other, "courses_report_other.xlsx"))
    assert (
        "⚠️ Продажи в «Отчете по блюдам» (396 тыс) и в «Отчете по кассе» (346 тыс) не сходятся — "
        "похоже, отчёты за разные периоды или из разных заведений. "
        "Пришлите верный файл — он заменит этот."
    ) in env.cards()[-1]
    env.send(DISHES)  # верный отчёт заменил чужой
    assert "⚠️" not in env.cards()[-1]


def test_reset_deletes_the_files_from_the_database(tmp_path: Path) -> None:
    store = SqliteReportStore(tmp_path / "resto.db", SummaryConfig())
    env = FolderBot(store=store)
    env.send(CASH, MENU, DISHES)
    old = store.get_folder(CHAT.id)
    assert old is not None
    env.press(env.button("🗑 Начать заново"))
    with closing(sqlite3.connect(tmp_path / "resto.db")) as db:
        assert db.execute(
            "SELECT count(*) FROM folder_files WHERE folder_id = ?", (old.folder_id,)
        ).fetchone() == (0,)
        roles = db.execute("SELECT role FROM folder_files").fetchall()
    assert roles == [("menu",)]  # «Блюда» переехали в новую папку
    store.close()
