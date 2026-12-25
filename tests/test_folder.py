"""Папка NEON Alisa: что куда кладётся и что получается на «Сводке»."""

from __future__ import annotations

from datetime import date

import pytest

from resto_analytics.bot.folder import (
    MAX_SKIPPED,
    FileRole,
    Folder,
    FolderFile,
    SkippedFile,
    build_folder_report,
    role_of,
)
from resto_analytics.bot.store import InMemoryReportStore
from resto_analytics.config import MarginBase, SummaryConfig
from resto_analytics.domain.models import SalesReport
from resto_analytics.parsing.registry import AnyDocument, parse_report
from tests.factories import (
    ALISA_DISHES,
    SAMPLE_LINES,
    AlisaDish,
    make_alisa_cash_details_xlsx,
    make_alisa_cashbox_xlsx,
    make_alisa_menu_xlsx,
    make_alisa_sales_xlsx,
    make_cashflow_xlsx,
    make_iiko_xlsx,
)

NOVEMBER = (date(2026, 11, 1), date(2026, 11, 30))
DECEMBER_TITLE = "Отчет по кассе от: 01 декабря 2026 до: 31 декабря 2026"
CONFIG = SummaryConfig()


def doc(data: bytes) -> AnyDocument:
    return parse_report(data)


def put(folder: Folder, data: bytes, name: str = "file.xlsx") -> Folder:
    document = doc(data)
    role = role_of(document)
    assert role is not None
    return folder.with_file(FolderFile(role, name, document, data))  # type: ignore[arg-type]


@pytest.fixture(scope="module")
def full() -> Folder:
    folder = Folder(1, "Кафе")
    for data in (
        make_alisa_sales_xlsx(),
        make_alisa_cash_details_xlsx(),
        make_alisa_menu_xlsx(),
        make_alisa_cashbox_xlsx(),
    ):
        folder = put(folder, data)
    return folder


def test_roles() -> None:
    assert role_of(doc(make_alisa_cashbox_xlsx())) is FileRole.CASHBOX
    assert role_of(doc(make_alisa_cash_details_xlsx())) is FileRole.EXPENSES
    assert role_of(doc(make_alisa_menu_xlsx())) is FileRole.MENU
    assert role_of(doc(make_alisa_sales_xlsx())) is FileRole.DISHES
    incomes = make_alisa_cash_details_xlsx("Приходы")
    assert role_of(doc(incomes)) is None  # «Приходы» сводке не нужны
    assert role_of(doc(make_iiko_xlsx(SAMPLE_LINES))) is None  # iiko — без папок
    assert role_of(doc(make_cashflow_xlsx())) is None


def test_files_keep_one_per_role_in_fixed_order(full: Folder) -> None:
    assert [f.role for f in full.files] == list(FileRole)
    newer = put(full, make_alisa_sales_xlsx(), "второй.xlsx")
    assert [f.filename for f in newer.files if f.role is FileRole.DISHES] == ["второй.xlsx"]
    assert len(newer.files) == len(full.files)
    assert full.file(FileRole.DISHES).filename == "file.xlsx"  # type: ignore[union-attr]


def test_period_comes_from_cash_or_expenses() -> None:
    assert Folder(1).period is None
    only_dishes = put(Folder(1), make_alisa_sales_xlsx())
    assert only_dishes.period is None
    assert put(only_dishes, make_alisa_cash_details_xlsx()).period == NOVEMBER
    assert put(Folder(1), make_alisa_cashbox_xlsx()).period == NOVEMBER


def test_what_fits(full: Folder) -> None:
    assert Folder(1).fits(NOVEMBER)
    assert full.fits(None)  # «Блюда» и «Отчет по блюдам» без дат — в любую папку
    assert full.fits(NOVEMBER)
    assert not full.fits((date(2026, 12, 1), date(2026, 12, 31)))


def test_missing_and_reports() -> None:
    menu_only = put(Folder(1), make_alisa_menu_xlsx())
    assert not menu_only.has_report
    assert menu_only.missing == (FileRole.CASHBOX, FileRole.DISHES, FileRole.EXPENSES)
    assert put(menu_only, make_alisa_sales_xlsx()).has_report


def test_skipped_files_are_few_and_unique() -> None:
    folder = Folder(1)
    for n in range(MAX_SKIPPED + 2):
        folder = folder.with_skipped(SkippedFile(f"{n}.xlsx", "Приходы", "не нужны"))
    folder = folder.with_skipped(SkippedFile("6.xlsx", "Приходы", "не нужны"))
    assert [s.filename for s in folder.skipped] == [
        "2.xlsx",
        "3.xlsx",
        "4.xlsx",
        "5.xlsx",
        "6.xlsx",
    ]


def test_next_period_keeps_the_menu(full: Folder) -> None:
    with_messages = Folder(1, "Кафе", full.files, card_message_id=10, summary_message_id=11)
    nxt = with_messages.successor(7)
    assert nxt.folder_id == 7
    assert nxt.restaurant == "Кафе"
    assert [f.role for f in nxt.files] == [FileRole.MENU]
    assert nxt.card_message_id is None
    assert nxt.summary_message_id is None
    assert Folder(1).successor(2).files == ()


def test_report_of_a_full_folder(full: Folder) -> None:
    report = build_folder_report(full, CONFIG)
    assert report.notes == (
        "В «Блюдах» одно название в разных категориях: соус сырный — беру первую категорию.",
        "В «Блюдах» нет: Подарочный сертификат. Их продажи — в группе «Нет в меню»; "
        "если блюда новые, пришлите свежую выгрузку «Блюда».",
    )
    assert report.sales is not None
    assert report.sales.meta.date_from == NOVEMBER[0]  # период — из кассы той же папки
    assert report.sales.meta.date_to == NOVEMBER[1]
    assert {line.category for line in report.sales.lines} >= {"ПИВО", "КАЛЬЯНЫ"}
    assert {line.point for line in report.sales.lines} == {"Кафе"}
    assert report.cash is not None
    assert report.details is not None
    assert report.meta is report.cash.meta


def test_report_without_cash_has_no_period() -> None:
    report = build_folder_report(put(Folder(1), make_alisa_sales_xlsx()), CONFIG)
    assert report.sales is not None
    assert report.sales.meta.date_from is None
    assert report.cash is None
    assert report.meta is report.sales.meta
    assert build_folder_report(Folder(1), CONFIG).meta is None


def test_reports_of_different_periods_are_flagged() -> None:
    other = make_alisa_sales_xlsx([*ALISA_DISHES, AlisaDish("Пицца", 10, 50_000, 15_000)])
    folder = put(put(Folder(1), other), make_alisa_cashbox_xlsx())
    report = build_folder_report(folder, CONFIG)
    assert report.sales is not None
    assert report.sales.meta.date_from is None  # чужой период не подставляем
    assert report.notes == (
        "Продажи в «Отчете по блюдам» (396 тыс) и в «Отчете по кассе» (346 тыс) не сходятся — "
        "похоже, отчёты за разные периоды или из разных заведений.",
    )
    assert report.mismatch == report.notes[0]


def test_many_dishes_not_in_menu_are_counted() -> None:
    new = [AlisaDish(f"Новое {n}", 1, 1_000, 300) for n in range(4)]
    dishes = make_alisa_sales_xlsx([*ALISA_DISHES, *new])
    report = build_folder_report(put(put(Folder(1), dishes), make_alisa_menu_xlsx()), CONFIG)
    assert report.notes[1].startswith(
        "В «Блюдах» нет: Подарочный сертификат, Новое 0, Новое 1 и ещё 2."
    )


def test_expenses_of_another_period_are_not_used() -> None:
    december = make_alisa_cashbox_xlsx(title=DECEMBER_TITLE)
    folder = Folder(1).with_file(
        FolderFile(FileRole.EXPENSES, "e.xlsx", doc(make_alisa_cash_details_xlsx()))  # type: ignore[arg-type]
    )
    folder = folder.with_file(FolderFile(FileRole.CASHBOX, "c.xlsx", doc(december)))  # type: ignore[arg-type]
    assert build_folder_report(folder, CONFIG).details is None


def test_store_keeps_folders_and_shares_numbers() -> None:
    store = InMemoryReportStore(max_chats=1)
    first = store.save(1, doc(make_iiko_xlsx(SAMPLE_LINES)), "a.xlsx", MarginBase.WITHOUT_SERVICE)  # type: ignore[arg-type]
    folder_id = store.next_id()
    assert folder_id > first.report_id
    store.save_folder(1, Folder(folder_id))
    assert store.get_folder(1) == Folder(folder_id)
    store.forget(1)
    assert store.get(1) is None
    assert store.get_folder(1) is not None  # папка живёт отдельно от загрузки
    store.save_folder(2, Folder(store.next_id()))
    assert store.get_folder(1) is None  # самые давние чаты вытесняются


def test_dish_report_is_a_sales_report(full: Folder) -> None:
    assert isinstance(full.document(FileRole.DISHES), SalesReport)
