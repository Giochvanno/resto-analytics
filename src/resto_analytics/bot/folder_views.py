"""Экраны папки NEON Alisa: карточка (что лежит в папке) и «Сводка» (что из этого вышло)."""

from __future__ import annotations

from enum import StrEnum
from html import escape

from aiogram.filters.callback_data import CallbackData
from aiogram.types import InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder

from resto_analytics.bot import format as fmt
from resto_analytics.bot.cashbox_views import ARTICLE_FORMS, BoxAction, BoxNav, signed
from resto_analytics.bot.folder import ROLES, Folder, FolderFile, FolderReport
from resto_analytics.bot.views import (
    CATEGORY_FORMS,
    DISH_FORMS,
    Action,
    Nav,
    View,
    issue_line,
)
from resto_analytics.domain.cashbox import CashboxDetails, CashboxReport
from resto_analytics.domain.menu import Menu
from resto_analytics.domain.models import SalesReport
from resto_analytics.insights import build_overview
from resto_analytics.reports.cashbox import CashboxSummary
from resto_analytics.reports.group_summary import SalesSummary

POSITION_FORMS = ("позиция", "позиции", "позиций")
TOP_EXPENSES = 3
NO_PERIOD = "период появится с «Отчетом по кассе»"
INCOMES_REASON = "Приходы: для сводки не нужны — по типам они уже есть в «Отчете по кассе»"


class FolderAction(StrEnum):
    SUMMARY = "s"
    """Собрать «Сводку» по папке (новым сообщением)."""
    BACK = "b"
    """Вернуться к «Сводке» из обзора продаж или кассы."""
    EXCEL = "x"
    RESET = "r"


class FolderNav(CallbackData, prefix="fold"):
    action: FolderAction
    ref: int
    """Номер папки (карточка) или «Сводки» (кнопки под ней)."""


# ---------- карточка папки ----------


def folder_title(restaurant: str, period_title: str) -> str:
    return f"{escape(restaurant)} · {escape(period_title)}" if restaurant else escape(period_title)


def _period_title(folder: Folder) -> str:
    period = folder.period
    return fmt.period_title(period[0], period[1], NO_PERIOD) if period else NO_PERIOD


def describe(file: FolderFile) -> str:
    """Что это за файл — словами, по которым его узнают в NEON Alisa."""
    title = ROLES[file.role].title
    doc = file.document
    if isinstance(doc, CashboxReport):
        return f"{title} · {doc.meta.period_label or 'без периода'}"
    if isinstance(doc, SalesReport):
        return f"{title} · {fmt.plural(len(doc.lines), POSITION_FORMS)}"
    if isinstance(doc, Menu):
        return (
            f"{title} · {fmt.plural(len(doc.items), DISH_FORMS)}, "
            f"{fmt.plural(len(doc.categories), CATEGORY_FORMS)}"
        )
    assert isinstance(doc, CashboxDetails)
    return f"{title} · {fmt.plural(len(doc.articles), ARTICLE_FORMS)}"


def _file_lines(heading: str, rows: list[tuple[str, str]]) -> list[str]:
    if not rows:
        return []
    lines = ["", f"<b>{heading}</b>"]
    for filename, text in rows:
        lines += [f"📄 {escape(filename)}", f"    → {escape(text)}"]
    return lines


def folder_card_view(folder: Folder, *, warning: str = "") -> View:
    """warning — отчёты в папке не сходятся: показываем сразу, не дожидаясь «Сводки»."""
    lines = [f"<b>📁 {folder_title(folder.restaurant, _period_title(folder))}</b>"]
    reports = [(f.filename, describe(f)) for f in folder.files if ROLES[f.role].report]
    extras = [(f.filename, describe(f)) for f in folder.files if not ROLES[f.role].report]
    lines += _file_lines("Отчёты", reports)
    lines += _file_lines("Дополнения", extras)
    lines += _file_lines("Не нужны", [(s.filename, s.reason) for s in folder.skipped])
    if warning:
        lines += ["", f"⚠️ {escape(warning)} Пришлите верный файл — он заменит этот."]
    lines.append("")
    if folder.has_report:
        missing = [f"«{ROLES[role].title}» — {ROLES[role].purpose}" for role in folder.missing]
        if missing:
            lines.append("Ещё можно прислать: " + "; ".join(missing) + ".")
        lines.append("Нажмите «Сводка», когда всё на месте.")
    else:
        lines.append("Пришлите «Отчет по кассе» или «Отчет по блюдам» — по ним соберу сводку.")
    return View("\n".join(lines), _card_keyboard(folder))


def _card_keyboard(folder: Folder) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    if folder.has_report:
        kb.button(
            text="📊 Сводка",
            callback_data=FolderNav(action=FolderAction.SUMMARY, ref=folder.folder_id),
        )
    kb.button(
        text="🗑 Начать заново",
        callback_data=FolderNav(action=FolderAction.RESET, ref=folder.folder_id),
    )
    kb.adjust(2)
    return kb.as_markup()


RESET_TEXT = (
    "🗑 Папка очищена, её файлы удалены. «Блюда» оставил — меню от месяца к месяцу то же, "
    "присылать его заново не нужно. Присылайте отчёты."
)
ALREADY_THERE = "📄 {name} — этот файл уже лежит в папке, ничего не менял."


# ---------- «Сводка» ----------


def summary_title(report: FolderReport) -> str:
    meta = report.meta
    period = fmt.period_title(meta.date_from, meta.date_to, NO_PERIOD) if meta else NO_PERIOD
    return folder_title(report.restaurant, period)


def folder_summary_view(
    report: FolderReport,
    sales: SalesSummary | None,
    cash: CashboxSummary | None,
    report_id: int,
) -> View:
    lines = [f"<b>🧾 Сводка · {summary_title(report)}</b>"]
    lines += _sales_block(sales)
    lines += _cash_block(cash)
    lines += _check_block(report, sales, cash)
    return View("\n".join(lines), _summary_keyboard(sales, cash, report_id))


def _sales_block(sales: SalesSummary | None) -> list[str]:
    if sales is None:
        return ["", "<i>Нет «Отчета по блюдам» — продажи и коэффициент появятся с ним.</i>"]
    ov = build_overview(sales)
    lines = [
        "",
        "<b>📊 Продажи</b> — из «Отчета по блюдам»",
        f"Выручка {fmt.money(ov.sales_total)} · доход {fmt.money(ov.gross)} · "
        f"коэффициент {fmt.coef(ov.coefficient)}",
    ]
    if ov.departments:
        lines.append(
            " · ".join(
                f"{escape(d.name)} {fmt.money(d.sales)} ({fmt.coef(d.coefficient)})"
                for d in ov.departments
            )
        )
    if ov.top_sellers:
        top = " · ".join(f"{escape(g.name)} {fmt.money(g.sales)}" for g in ov.top_sellers)
        lines.append(f"Больше всего: {top}")
    if ov.categories_missing:
        lines.append("<i>Без «Блюд» — без категорий, бара и кухни.</i>")
    return lines


def _cash_block(cash: CashboxSummary | None) -> list[str]:
    if cash is None:
        return ["", "<i>Нет «Отчета по кассе» — деньги и период появятся с ним.</i>"]
    lines = ["", "<b>💰 Деньги</b> — из «Отчета по кассе»"]
    if cash.opening is not None and cash.closing is not None:
        mark = {True: " ✓", False: " ⚠️", None: ""}[cash.balance_ok]
        lines.append(
            f"Касса: на начало {fmt.money(cash.opening)} → на конец {fmt.money(cash.closing)}{mark}"
        )
    else:
        lines.append(f"Приход {fmt.money(cash.income)} · расход {fmt.money(cash.expense)}")
    lines.append(
        f"Реально пришло {fmt.money(cash.real_income)} · ушло {fmt.money(cash.real_expense)} · "
        f"итог {signed(cash.real_net)}"
    )
    if cash.bills_paid:
        paid = f"Гости заплатили {fmt.money(cash.bills_paid)}"
        if cash.service is not None:
            paid += f", из них обслуживание {fmt.money(cash.service)}"
        lines.append(paid)
    if cash.expenses:
        top = " · ".join(
            f"{escape(a.name)} {fmt.money(a.amount)}" for a in cash.expenses[:TOP_EXPENSES]
        )
        lines.append(f"Больше всего ушло: {top}")
    if cash.articles_include_transfers:
        lines.append("<i>Пришлите «Расходы» — статьи станут точными.</i>")
    return lines


def _check_block(
    report: FolderReport, sales: SalesSummary | None, cash: CashboxSummary | None
) -> list[str]:
    items: list[str] = []
    if sales is not None:
        items += [issue_line(issue) for issue in build_overview(sales).issues]
    if cash is not None:
        items += [
            f"касса — {i.kind.label[:1].lower()}{i.kind.label[1:]}: {fmt.money(i.amount)}"
            for i in cash.issues
        ]
    items += [escape(note) for note in report.notes]
    if not items:
        return ["", "✓ Проблем не найдено"]
    return ["", "<b>⚠️ Проверить</b>", *(f"• {item}" for item in items)]


def _summary_keyboard(
    sales: SalesSummary | None, cash: CashboxSummary | None, report_id: int
) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    if sales is not None:
        kb.button(
            text="📊 Отчет по блюдам",
            callback_data=Nav(action=Action.OVERVIEW, report_id=report_id),
        )
    if cash is not None:
        kb.button(
            text="💰 Отчет по кассе",
            callback_data=BoxNav(action=BoxAction.OVERVIEW, report_id=report_id),
        )
    kb.button(text="📎 Excel", callback_data=FolderNav(action=FolderAction.EXCEL, ref=report_id))
    kb.adjust(2)
    return kb.as_markup()


OUTDATED_NOTE = "⏳ Устарела: папка изменилась. Свежая — по кнопке «Сводка» на карточке папки."


def outdated(summary_text: str) -> str:
    """Текст «Сводки», которую сменили новые файлы: та же, но с пометкой внизу."""
    return f"{summary_text}\n\n<i>{OUTDATED_NOTE}</i>"


def back_to_summary(report_id: int) -> FolderNav:
    return FolderNav(action=FolderAction.BACK, ref=report_id)
