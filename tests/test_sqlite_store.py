"""Хранилище в SQLite: то же, что в памяти, плюс переживает перезапуск бота."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import closing
from dataclasses import replace
from pathlib import Path

import pytest
from aiogram.methods import AnswerCallbackQuery, EditMessageText, SendMessage
from aiogram.types import InlineKeyboardMarkup

from resto_analytics.bot.app import create_dispatcher
from resto_analytics.bot.folder import (
    FileRole,
    Folder,
    FolderFile,
    FolderReport,
    SkippedFile,
    build_folder_report,
    role_of,
)
from resto_analytics.bot.sqlite_store import SCHEMA_VERSION, DatabaseError, SqliteReportStore
from resto_analytics.bot.store import InMemoryReportStore, ReportStore
from resto_analytics.config import MarginBase, SummaryConfig
from resto_analytics.domain.models import SalesReport
from resto_analytics.parsing.registry import parse_report
from tests.factories import (
    SAMPLE_LINES,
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

CONFIG = SummaryConfig()
IIKO = make_iiko_xlsx(SAMPLE_LINES)
FILES = {
    FileRole.CASHBOX: ("cashbox_report.xlsx", make_alisa_cashbox_xlsx()),
    FileRole.DISHES: ("courses_report.xlsx", make_alisa_sales_xlsx()),
    FileRole.MENU: ("courses_report (1).xlsx", make_alisa_menu_xlsx()),
    FileRole.EXPENSES: ("cashbox_expences_report.xlsx", make_alisa_cash_details_xlsx()),
}


def folder_file(role: FileRole) -> FolderFile:
    name, data = FILES[role]
    document = parse_report(data)
    assert role_of(document) is role
    return FolderFile(role, name, document, data)  # type: ignore[arg-type]


def full_folder(folder_id: int) -> Folder:
    folder = Folder(folder_id, "Кафе", card_message_id=10, summary_message_id=11)
    for role in FileRole:
        folder = folder.with_file(folder_file(role))
    return folder.with_skipped(SkippedFile("incomes.xlsx", "Приходы", "не нужны"))


@pytest.fixture(params=["memory", "sqlite"])
def store(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[ReportStore]:
    if request.param == "memory":
        yield InMemoryReportStore()
        return
    sqlite = SqliteReportStore(tmp_path / "data" / "resto.db", CONFIG)
    yield sqlite
    sqlite.close()


# ---------- общее для обоих хранилищ ----------


def test_numbers_never_repeat(store: ReportStore) -> None:
    first = store.next_id()
    saved = store.save(1, parse_report(IIKO), "a.xlsx", MarginBase.WITHOUT_SERVICE, data=IIKO)  # type: ignore[arg-type]
    assert first < saved.report_id < store.next_id()


def test_report_roundtrip(store: ReportStore) -> None:
    report = parse_report(IIKO)
    assert isinstance(report, SalesReport)
    saved = store.save(1, report, "a.xlsx", MarginBase.WITHOUT_SERVICE, data=IIKO)
    assert store.get(1) == saved
    toggled = replace(saved, margin_base=MarginBase.WITH_SERVICE)
    store.update(1, toggled)
    assert store.get(1) == toggled
    store.update(1, replace(toggled, report_id=999))  # чужой номер — не трогаем
    assert store.get(1) == toggled
    store.forget(1)
    assert store.get(1) is None
    assert store.get(2) is None


def test_folder_roundtrip(store: ReportStore) -> None:
    assert store.get_folder(1) is None
    folder = full_folder(store.next_id())
    store.save_folder(1, folder)
    assert store.get_folder(1) == folder
    smaller = Folder(folder.folder_id, "Кафе").with_file(folder_file(FileRole.MENU))
    store.save_folder(1, smaller)
    assert store.get_folder(1) == smaller


# ---------- только SQLite ----------


def reopen(path: Path) -> SqliteReportStore:
    return SqliteReportStore(path, CONFIG)


def test_folder_and_summary_survive_a_restart(tmp_path: Path) -> None:
    path = tmp_path / "resto.db"
    first = reopen(path)
    folder = full_folder(first.next_id())
    first.save_folder(CHAT.id, folder)
    summary = first.save(
        CHAT.id, build_folder_report(folder, CONFIG), "", MarginBase.WITHOUT_SERVICE
    )
    first.close()

    second = reopen(path)
    restored = second.get_folder(CHAT.id)
    assert restored == folder  # те же файлы, байт в байт, и те же сообщения бота
    stored = second.get(CHAT.id)
    assert stored is not None
    assert stored.report_id == summary.report_id  # кнопки старой «Сводки» узнают себя
    assert isinstance(stored.report, FolderReport)
    assert stored.report.sales is not None
    assert stored.report.sales.meta.date_from is not None  # период снова из кассы
    assert second.next_id() > summary.report_id
    second.close()


def test_iiko_report_survives_a_restart_only_with_its_file(tmp_path: Path) -> None:
    path = tmp_path / "resto.db"
    first = reopen(path)
    report = parse_report(IIKO)
    assert isinstance(report, SalesReport)
    saved = first.save(1, report, "a.xlsx", MarginBase.WITH_SERVICE, data=IIKO)
    first.save(2, report, "b.xlsx", MarginBase.WITHOUT_SERVICE)  # без исходника — только в памяти
    first.close()
    second = reopen(path)
    assert second.get(1) == saved
    assert second.get(2) is None
    second.close()


def test_old_folders_stay_in_the_database(tmp_path: Path) -> None:
    store = reopen(tmp_path / "resto.db")
    november = full_folder(store.next_id())
    store.save_folder(1, november)
    store.save_folder(1, november.successor(store.next_id()))
    store.close()
    with closing(sqlite3.connect(tmp_path / "resto.db")) as db:
        assert db.execute("SELECT count(*) FROM folders WHERE chat_id = 1").fetchone() == (2,)
        assert db.execute(
            "SELECT count(*) FROM folder_files WHERE folder_id = ?", (november.folder_id,)
        ).fetchone() == (4,)


def test_unchanged_files_are_not_written_again(tmp_path: Path) -> None:
    store = reopen(tmp_path / "resto.db")
    folder = full_folder(store.next_id())
    store.save_folder(1, folder)
    statements: list[str] = []
    store._db.set_trace_callback(statements.append)
    store.save_folder(1, Folder(folder.folder_id, "Кафе", folder.files, card_message_id=99))
    assert not [s for s in statements if s.startswith("INSERT INTO folder_files")]
    store.close()


def test_a_file_that_no_longer_parses_is_skipped(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    path = tmp_path / "resto.db"
    store = reopen(path)
    store.save_folder(1, full_folder(store.next_id()))
    store.close()
    with closing(sqlite3.connect(path)) as db:
        db.execute("UPDATE folder_files SET data = x'00' WHERE role = 'menu'")
        db.commit()
    with closing(reopen(path)) as again:
        folder = again.get_folder(1)
    assert folder is not None
    assert folder.file(FileRole.MENU) is None
    assert folder.file(FileRole.CASHBOX) is not None
    assert "no longer parses" in caplog.text


def test_newer_database_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "resto.db"
    reopen(path).close()
    with closing(sqlite3.connect(path)) as db:
        db.execute("UPDATE meta SET value = ? WHERE key = 'schema_version'", (SCHEMA_VERSION + 1,))
        db.commit()
    with pytest.raises(DatabaseError, match="более новой версией бота"):
        reopen(path)  # закрывает соединение сам: см. SqliteReportStore.__init__


def test_in_memory_database() -> None:
    store = SqliteReportStore(":memory:", CONFIG)
    store.save_folder(1, Folder(store.next_id()))
    assert store.get_folder(1) is not None
    store.close()


# ---------- бот после перезапуска ----------


STORES: list[SqliteReportStore] = []


@pytest.fixture(autouse=True)
def _close_stores() -> Iterator[None]:
    yield
    while STORES:
        STORES.pop().close()


def start_bot(path: Path) -> tuple[FakeSession, object, object]:
    session = FakeSession()
    STORES.append(SqliteReportStore(path, CONFIG))
    dp = create_dispatcher(
        config=CONFIG,
        allowed_user_ids=frozenset({OWNER.id}),
        max_upload_bytes=1024 * 1024,
        store=STORES[-1],
        restaurant="Кафе",
    )
    return session, make_bot(session), dp


def last_buttons(session: FakeSession) -> dict[str, str]:
    for request in reversed(session.requests):
        if isinstance(request, SendMessage | EditMessageText) and isinstance(
            request.reply_markup, InlineKeyboardMarkup
        ):
            return {
                b.text: b.callback_data or ""
                for row in request.reply_markup.inline_keyboard
                for b in row
            }
    raise AssertionError("кнопок нет")


def test_buttons_work_after_a_restart(tmp_path: Path) -> None:
    path = tmp_path / "resto.db"
    session, bot, dp = start_bot(path)
    for n, role in enumerate(FileRole):
        name, data = FILES[role]
        session.files[f"f{n}"] = data
        run(feed(dp, bot, document_update(f"f{n}", name)))  # type: ignore[arg-type]
    card_summary = last_buttons(session)["📊 Сводка"]
    run(feed(dp, bot, callback_update(card_summary)))  # type: ignore[arg-type]
    cash_button = last_buttons(session)["💰 Отчет по кассе"]

    session, bot, dp = start_bot(path)  # бот перезапустился: память пуста, база — нет
    run(feed(dp, bot, callback_update(cash_button)))  # type: ignore[arg-type]
    assert plain(session.requests[-2].text).startswith("💰 Касса · Ноябрь 2026")  # type: ignore[attr-defined]
    run(feed(dp, bot, callback_update(card_summary)))  # type: ignore[arg-type]
    assert plain(session.sent(SendMessage)[-1].text).startswith("🧾 Сводка · Кафе · Ноябрь 2026")
    assert session.sent(AnswerCallbackQuery)[-1].text is None  # без «отчёт уже не в памяти»


def test_discarded_folder_is_deleted_but_not_the_current_one(tmp_path: Path) -> None:
    store = reopen(tmp_path / "resto.db")
    cleared = full_folder(store.next_id())
    store.save_folder(1, cleared)
    store.discard_folder(1, cleared.folder_id)  # текущую не стираем
    assert store.get_folder(1) == cleared
    store.save_folder(1, cleared.successor(store.next_id()))
    store.discard_folder(1, cleared.folder_id)
    store.close()
    with closing(sqlite3.connect(tmp_path / "resto.db")) as db:
        assert db.execute(
            "SELECT count(*) FROM folders WHERE folder_id = ?", (cleared.folder_id,)
        ).fetchone() == (0,)
        assert db.execute("SELECT role FROM folder_files").fetchall() == [("menu",)]
