"""Карточка папки и «Сводка»: что видит человек."""

from __future__ import annotations

import pytest
from aiogram.types import InlineKeyboardMarkup

from resto_analytics.bot.cashbox_views import cashbox_overview_view
from resto_analytics.bot.folder import (
    FileRole,
    Folder,
    FolderFile,
    FolderReport,
    SkippedFile,
    build_folder_report,
    role_of,
)
from resto_analytics.bot.folder_views import (
    INCOMES_REASON,
    FolderAction,
    FolderNav,
    back_to_summary,
    folder_card_view,
    folder_summary_view,
)
from resto_analytics.bot.views import TO_SUMMARY, overview_view
from resto_analytics.config import SummaryConfig
from resto_analytics.parsing.registry import parse_report
from resto_analytics.reports.cashbox import CashboxSummary, build_cashbox_summary
from resto_analytics.reports.group_summary import SalesSummary, build_group_summary
from tests.factories import (
    ALISA_DISHES,
    AlisaDish,
    make_alisa_cash_details_xlsx,
    make_alisa_cashbox_xlsx,
    make_alisa_menu_xlsx,
    make_alisa_sales_xlsx,
)
from tests.telegram_fakes import plain

CONFIG = SummaryConfig()
FILES = {
    FileRole.CASHBOX: ("cashbox_report.xlsx", make_alisa_cashbox_xlsx),
    FileRole.DISHES: ("courses_report.xlsx", make_alisa_sales_xlsx),
    FileRole.MENU: ("courses_report (1).xlsx", make_alisa_menu_xlsx),
    FileRole.EXPENSES: ("cashbox_expences_report.xlsx", make_alisa_cash_details_xlsx),
}


def folder_with(*roles: FileRole, restaurant: str = "Кафе") -> Folder:
    folder = Folder(7, restaurant)
    for role in roles:
        name, make = FILES[role]
        document = parse_report(make())
        assert role_of(document) is role
        folder = folder.with_file(FolderFile(role, name, document))  # type: ignore[arg-type]
    return folder


def buttons(markup: object) -> dict[str, str]:
    assert isinstance(markup, InlineKeyboardMarkup)
    return {b.text: b.callback_data or "" for row in markup.inline_keyboard for b in row}


def summaries(report: FolderReport) -> tuple[SalesSummary | None, CashboxSummary | None]:
    sales = build_group_summary(report.sales, CONFIG) if report.sales else None
    cash = build_cashbox_summary(report.cash, CONFIG, report.details) if report.cash else None
    return sales, cash


def summary_text(folder: Folder) -> str:
    report = build_folder_report(folder, CONFIG)
    return plain(folder_summary_view(report, *summaries(report), 42).text)


# ---------- карточка ----------


def test_card_names_every_file() -> None:
    folder = folder_with(*FileRole).with_skipped(
        SkippedFile("cashbox_incomes_report.xlsx", "Приходы", INCOMES_REASON)
    )
    view = folder_card_view(folder)
    assert plain(view.text) == (
        "📁 Кафе · Ноябрь 2026\n"
        "\n"
        "Отчёты\n"
        "📄 cashbox_report.xlsx\n"
        "    → Отчет по кассе · 01.11.2026 – 30.11.2026\n"
        "📄 courses_report.xlsx\n"
        "    → Отчет по блюдам · 7 позиций\n"
        "\n"
        "Дополнения\n"
        "📄 courses_report (1).xlsx\n"
        "    → Блюда · 8 блюд, 8 категорий\n"
        "📄 cashbox_expences_report.xlsx\n"
        "    → Расходы · 4 статьи\n"
        "\n"
        "Не нужны\n"
        "📄 cashbox_incomes_report.xlsx\n"
        "    → Приходы: для сводки не нужны — по типам они уже есть в «Отчете по кассе»\n"
        "\n"
        "Нажмите «Сводка», когда всё на месте."
    )
    assert buttons(view.keyboard) == {
        "📊 Сводка": FolderNav(action=FolderAction.SUMMARY, ref=7).pack(),
        "🗑 Начать заново": FolderNav(action=FolderAction.RESET, ref=7).pack(),
    }


def test_card_says_what_else_helps() -> None:
    text = plain(folder_card_view(folder_with(FileRole.DISHES, restaurant="")).text)
    assert text.startswith("📁 период появится с «Отчетом по кассе»\n")
    assert text.endswith(
        "Ещё можно прислать: «Отчет по кассе» — деньги и период; "
        "«Блюда» — категории, бар и кухня; «Расходы» — точные статьи расходов.\n"
        "Нажмите «Сводка», когда всё на месте."
    )


def test_card_without_reports_has_no_summary_button() -> None:
    view = folder_card_view(folder_with(FileRole.MENU))
    assert plain(view.text).endswith(
        "Пришлите «Отчет по кассе» или «Отчет по блюдам» — по ним соберу сводку."
    )
    assert list(buttons(view.keyboard)) == ["🗑 Начать заново"]


def test_card_escapes_file_names() -> None:
    folder = Folder(1).with_file(
        FolderFile(FileRole.DISHES, "<отчёт> & ко.xlsx", parse_report(make_alisa_sales_xlsx()))  # type: ignore[arg-type]
    )
    assert "📄 &lt;отчёт&gt; &amp; ко.xlsx" in folder_card_view(folder).text


# ---------- «Сводка» ----------


def test_summary_of_a_full_folder() -> None:
    view_text = summary_text(folder_with(*FileRole))
    assert view_text == (
        "🧾 Сводка · Кафе · Ноябрь 2026\n"
        "\n"
        "📊 Продажи — из «Отчета по блюдам»\n"
        "Выручка 346 тыс · доход 254 тыс · коэффициент 3,78\n"
        "Бар 248 тыс (4,43) · Кухня 93 тыс (2,61) · Без склада 5 тыс (—)\n"
        "Больше всего: ПИВО 150 тыс · КАЛЬЯНЫ 80 тыс · НА УГЛЯХ 60 тыс\n"
        "\n"
        "💰 Деньги — из «Отчета по кассе»\n"
        "Касса: на начало 200 тыс → на конец 330 тыс ✓\n"
        "Реально пришло 400 тыс · ушло 190 тыс · итог +210 тыс\n"
        "Гости заплатили 380 тыс, из них обслуживание 35 тыс\n"
        "Больше всего ушло: Зарплата 90 тыс · Поставщик овощей 60 тыс · ком услуги 40 тыс\n"
        "\n"
        "⚠️ Проверить\n"
        "• нет себестоимости: Подарочный сертификат\n"
        "• В «Блюдах» одно название в разных категориях: соус сырный — беру первую категорию.\n"
        "• В «Блюдах» нет: Подарочный сертификат. Их продажи — в группе «Нет в меню»; "
        "если блюда новые, пришлите свежую выгрузку «Блюда»."
    )


def test_summary_buttons() -> None:
    report = build_folder_report(folder_with(*FileRole), CONFIG)
    view = folder_summary_view(report, *summaries(report), 42)
    assert list(buttons(view.keyboard)) == ["📊 Отчет по блюдам", "💰 Отчет по кассе", "📎 Excel"]
    assert buttons(view.keyboard)["📎 Excel"] == FolderNav(action=FolderAction.EXCEL, ref=42).pack()


def test_summary_with_cash_only() -> None:
    text = summary_text(folder_with(FileRole.CASHBOX))
    assert "Нет «Отчета по блюдам» — продажи и коэффициент появятся с ним." in text
    assert "Пришлите «Расходы» — статьи станут точными." in text
    assert text.endswith("✓ Проблем не найдено")


def test_summary_with_dishes_only() -> None:
    text = summary_text(folder_with(FileRole.DISHES, restaurant=""))
    assert text.startswith("🧾 Сводка · период появится с «Отчетом по кассе»\n")
    assert "Без «Блюд» — без категорий, бара и кухни." in text
    assert "Нет «Отчета по кассе» — деньги и период появятся с ним." in text


def test_summary_flags_reports_of_different_periods() -> None:
    other = make_alisa_sales_xlsx([*ALISA_DISHES, AlisaDish("Пицца", 10, 50_000, 15_000)])
    folder = folder_with(FileRole.CASHBOX).with_file(
        FolderFile(FileRole.DISHES, "d.xlsx", parse_report(other))  # type: ignore[arg-type]
    )
    assert "похоже, отчёты за разные периоды" in summary_text(folder)


@pytest.mark.parametrize("closing", [None, 1])
def test_summary_cash_problems(closing: int | None) -> None:
    folder = Folder(1).with_file(
        FolderFile(
            FileRole.CASHBOX,
            "c.xlsx",
            parse_report(
                make_alisa_cashbox_xlsx(opening=None if closing is None else 0, closing=closing)
            ),  # type: ignore[arg-type]
        )
    )
    text = summary_text(folder)
    if closing is None:
        assert "Приход 500 тыс · расход 370 тыс" in text
    else:
        assert "Касса: на начало 0 → на конец 1 ⚠️" in text
        assert "• касса — начало + приход − расход ≠ конец" in text


def test_overviews_lead_back_to_the_summary() -> None:
    report = build_folder_report(folder_with(*FileRole), CONFIG)
    sales, cash = summaries(report)
    assert sales is not None
    assert cash is not None
    back = back_to_summary(42)
    for view in (overview_view(sales, 42, back=back), cashbox_overview_view(cash, 42, back=back)):
        assert buttons(view.keyboard)[TO_SUMMARY] == back.pack()
    assert TO_SUMMARY not in buttons(overview_view(sales, 42).keyboard)


def test_card_shows_a_warning() -> None:
    text = plain(folder_card_view(folder_with(FileRole.CASHBOX), warning="Не сходится <x>.").text)
    assert "\n\n⚠️ Не сходится <x>. Пришлите верный файл — он заменит этот.\n" in text
