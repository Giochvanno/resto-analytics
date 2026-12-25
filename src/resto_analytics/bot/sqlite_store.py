"""Хранилище бота в SQLite: папки, файлы и кнопки переживают перезапуск.

В базе лежат исходные файлы, а не разобранные отчёты: при чтении их разбирает тот же
парсер, что и при загрузке. Починили парсер — старые папки сразу считаются правильно,
и под каждую цифру отчёта не нужна своя колонка. Разобранное держим в памяти, чтобы
не разбирать файл на каждое нажатие кнопки.

Папки прошлых месяцев не удаляются: когда начинается новый месяц, прежняя папка
остаётся в базе — задел под историю и сравнение с прошлым месяцем. А очищенная кнопкой
«Начать заново» стирается: в ней обычно то, что прислали по ошибке.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

from resto_analytics.bot.folder import (
    FileRole,
    Folder,
    FolderFile,
    FolderReport,
    SkippedFile,
    build_folder_report,
    role_of,
)
from resto_analytics.bot.store import StoredReport
from resto_analytics.config import MarginBase, SummaryConfig
from resto_analytics.domain.cashflow import CashFlowReport
from resto_analytics.domain.models import SalesReport
from resto_analytics.parsing.errors import ParseError
from resto_analytics.parsing.registry import AnyReport, parse_report

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 1
_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS folders (
    folder_id INTEGER PRIMARY KEY,
    chat_id INTEGER NOT NULL,
    restaurant TEXT NOT NULL,
    card_message_id INTEGER,
    summary_message_id INTEGER,
    skipped TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS folders_by_chat ON folders (chat_id);
CREATE TABLE IF NOT EXISTS folder_files (
    folder_id INTEGER NOT NULL REFERENCES folders (folder_id),
    role TEXT NOT NULL,
    filename TEXT NOT NULL,
    data BLOB NOT NULL,
    PRIMARY KEY (folder_id, role)
);
CREATE TABLE IF NOT EXISTS chats (
    chat_id INTEGER PRIMARY KEY,
    folder_id INTEGER REFERENCES folders (folder_id),
    report_id INTEGER,
    report_kind TEXT,
    report_filename TEXT,
    report_data BLOB,
    margin_base TEXT
);
"""
_FILE = "file"
_FOLDER = "folder"


class DatabaseError(Exception):
    """С файлом базы что-то не так — например, его сделала более новая версия бота."""


class SqliteReportStore:
    """ReportStore на SQLite. config нужен, чтобы заново собрать «Сводку» после перезапуска."""

    def __init__(self, path: Path | str, config: SummaryConfig) -> None:
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
        try:
            self._db.execute("PRAGMA foreign_keys = ON")
            self._db.execute("PRAGMA journal_mode = WAL")  # запись не мешает чтению
            self._db.executescript(_SCHEMA)
            self._check_version()
        except BaseException:
            self._db.close()
            raise
        self._config = config
        self._folders: dict[int, Folder | None] = {}
        self._reports: dict[int, StoredReport | None] = {}

    def close(self) -> None:
        self._db.close()

    def _check_version(self) -> None:
        self._db.execute(
            "INSERT OR IGNORE INTO meta (key, value) VALUES ('schema_version', ?)",
            (SCHEMA_VERSION,),
        )
        self._db.execute("INSERT OR IGNORE INTO meta (key, value) VALUES ('next_id', 0)")
        (version,) = self._db.execute(
            "SELECT value FROM meta WHERE key = 'schema_version'"
        ).fetchone()
        if version > SCHEMA_VERSION:
            raise DatabaseError(
                f"База сделана более новой версией бота (схема {version}, а этот бот знает "
                f"{SCHEMA_VERSION}). Обновите бота."
            )

    # ---------- номера ----------

    def next_id(self) -> int:
        (value,) = self._db.execute(
            "UPDATE meta SET value = value + 1 WHERE key = 'next_id' RETURNING value"
        ).fetchone()
        return int(value)

    # ---------- последняя загрузка (для кнопок) ----------

    def get(self, chat_id: int) -> StoredReport | None:
        if chat_id not in self._reports:
            self._reports[chat_id] = self._load_report(chat_id)
        return self._reports[chat_id]

    def save(
        self,
        chat_id: int,
        report: AnyReport | FolderReport,
        filename: str,
        margin_base: MarginBase,
        data: bytes = b"",
    ) -> StoredReport:
        stored = StoredReport(self.next_id(), report, filename, margin_base)
        kind = _FOLDER if isinstance(report, FolderReport) else _FILE
        if kind == _FILE and not data:
            logger.debug("report %s has no source file: kept in memory only", stored.report_id)
        else:
            self._ensure_chat(chat_id)
            self._db.execute(
                "UPDATE chats SET report_id = ?, report_kind = ?, report_filename = ?, "
                "report_data = ?, margin_base = ? WHERE chat_id = ?",
                (stored.report_id, kind, filename, data or None, margin_base.value, chat_id),
            )
        self._reports[chat_id] = stored
        return stored

    def update(self, chat_id: int, stored: StoredReport) -> None:
        current = self.get(chat_id)
        if current is None or current.report_id != stored.report_id:
            return
        self._db.execute(
            "UPDATE chats SET margin_base = ? WHERE chat_id = ? AND report_id = ?",
            (stored.margin_base.value, chat_id, stored.report_id),
        )
        self._reports[chat_id] = stored

    def forget(self, chat_id: int) -> None:
        self._db.execute(
            "UPDATE chats SET report_id = NULL, report_kind = NULL, report_filename = NULL, "
            "report_data = NULL, margin_base = NULL WHERE chat_id = ?",
            (chat_id,),
        )
        self._reports[chat_id] = None

    def _load_report(self, chat_id: int) -> StoredReport | None:
        row = self._db.execute(
            "SELECT report_id, report_kind, report_filename, report_data, margin_base "
            "FROM chats WHERE chat_id = ? AND report_id IS NOT NULL",
            (chat_id,),
        ).fetchone()
        if row is None:
            return None
        report_id, kind, filename, data, base = row
        report: AnyReport | FolderReport
        if kind == _FOLDER:
            folder = self.get_folder(chat_id)
            if folder is None:
                return None
            report = build_folder_report(folder, self._config)
        else:
            try:
                parsed = parse_report(data)
            except ParseError:
                logger.warning("stored report %s of chat %s no longer parses", report_id, chat_id)
                return None
            if not isinstance(parsed, SalesReport | CashFlowReport):
                return None
            report = parsed
        return StoredReport(report_id, report, filename, MarginBase(base))

    # ---------- папка ----------

    def get_folder(self, chat_id: int) -> Folder | None:
        if chat_id not in self._folders:
            self._folders[chat_id] = self._load_folder(chat_id)
        return self._folders[chat_id]

    def save_folder(self, chat_id: int, folder: Folder) -> None:
        previous = self._folders.get(chat_id)
        now = datetime.now(UTC).isoformat(timespec="seconds")
        skipped = json.dumps(
            [[s.filename, s.title, s.reason] for s in folder.skipped], ensure_ascii=False
        )
        self._db.execute("BEGIN")
        try:
            self._db.execute(
                "INSERT INTO folders (folder_id, chat_id, restaurant, card_message_id, "
                "summary_message_id, skipped, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT (folder_id) DO UPDATE SET restaurant = excluded.restaurant, "
                "card_message_id = excluded.card_message_id, "
                "summary_message_id = excluded.summary_message_id, "
                "skipped = excluded.skipped, updated_at = excluded.updated_at",
                (
                    folder.folder_id,
                    chat_id,
                    folder.restaurant,
                    folder.card_message_id,
                    folder.summary_message_id,
                    skipped,
                    now,
                    now,
                ),
            )
            self._save_files(folder, previous)
            self._ensure_chat(chat_id)
            self._db.execute(
                "UPDATE chats SET folder_id = ? WHERE chat_id = ?", (folder.folder_id, chat_id)
            )
            self._db.execute("COMMIT")
        except BaseException:
            self._db.execute("ROLLBACK")
            raise
        self._folders[chat_id] = folder

    def discard_folder(self, chat_id: int, folder_id: int) -> None:
        current = self.get_folder(chat_id)
        if current is not None and current.folder_id == folder_id:
            return  # текущую папку не стираем
        self._db.execute("BEGIN")
        try:
            self._db.execute("DELETE FROM folder_files WHERE folder_id = ?", (folder_id,))
            self._db.execute(
                "DELETE FROM folders WHERE folder_id = ? AND chat_id = ?", (folder_id, chat_id)
            )
            self._db.execute("COMMIT")
        except BaseException:
            self._db.execute("ROLLBACK")
            raise

    def _save_files(self, folder: Folder, previous: Folder | None) -> None:
        kept = [f.role.value for f in folder.files]
        marks = ", ".join("?" * len(kept))
        self._db.execute(
            f"DELETE FROM folder_files WHERE folder_id = ? AND role NOT IN ({marks})",
            (folder.folder_id, *kept),
        )
        same_folder = previous is not None and previous.folder_id == folder.folder_id
        for file in folder.files:
            old = previous.file(file.role) if same_folder and previous is not None else None
            if old is not None and old.filename == file.filename and old.data == file.data:
                continue  # тот же файл — второй раз не пишем
            if not file.data:
                logger.debug("file %s has no source bytes: not stored", file.filename)
                continue
            self._db.execute(
                "INSERT INTO folder_files (folder_id, role, filename, data) VALUES (?, ?, ?, ?) "
                "ON CONFLICT (folder_id, role) DO UPDATE SET "
                "filename = excluded.filename, data = excluded.data",
                (folder.folder_id, file.role.value, file.filename, file.data),
            )

    def _load_folder(self, chat_id: int) -> Folder | None:
        row = self._db.execute(
            "SELECT f.folder_id, f.restaurant, f.card_message_id, f.summary_message_id, "
            "f.skipped FROM chats c JOIN folders f ON f.folder_id = c.folder_id "
            "WHERE c.chat_id = ?",
            (chat_id,),
        ).fetchone()
        if row is None:
            return None
        folder_id, restaurant, card_id, summary_id, skipped = row
        folder = Folder(
            folder_id,
            restaurant,
            skipped=tuple(SkippedFile(*item) for item in json.loads(skipped)),
            card_message_id=card_id,
            summary_message_id=summary_id,
        )
        files = self._db.execute(
            "SELECT role, filename, data FROM folder_files WHERE folder_id = ?", (folder_id,)
        ).fetchall()
        for role, filename, data in files:
            file = _restore_file(FileRole(role), filename, data)
            if file is not None:
                folder = folder.with_file(file)
        return folder

    def _ensure_chat(self, chat_id: int) -> None:
        self._db.execute("INSERT OR IGNORE INTO chats (chat_id) VALUES (?)", (chat_id,))


def _restore_file(role: FileRole, filename: str, data: bytes) -> FolderFile | None:
    """Файл папки из базы. Перестал читаться (поменялся парсер) — пропускаем, а не падаем."""
    try:
        document = parse_report(data)
    except ParseError:
        logger.warning("stored file %s no longer parses: skipped", filename)
        return None
    if role_of(document) is not role:
        logger.warning("stored file %s is no longer a %s: skipped", filename, role.value)
        return None
    return FolderFile(role, filename, document, data)  # type: ignore[arg-type]
