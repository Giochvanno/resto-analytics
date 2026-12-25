"""Экраны бота для «Отчета по кассе» NEON Alisa.

Главный экран — то, что просил владелец (остаток на начало, приход, расход, остаток на конец),
и сразу — сколько пришло и ушло на самом деле, без переводов между своими кассами и инкассации.
"""

from __future__ import annotations

from decimal import Decimal
from enum import StrEnum
from html import escape

from aiogram.filters.callback_data import CallbackData
from aiogram.types import InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder

from resto_analytics.bot import format as fmt
from resto_analytics.bot.cash_views import balance_block
from resto_analytics.bot.views import TO_SUMMARY, View
from resto_analytics.domain.cashbox import CashboxDetails
from resto_analytics.domain.cashflow import Direction
from resto_analytics.domain.money import ZERO
from resto_analytics.reports.cashbox import CashboxSummary

TOP_EXPENSES = 3
MAX_ARTICLES_ON_SCREEN = 60
"""Больше статей в сообщение Telegram (до 4096 символов) не влезет — остальное в Excel."""

DETAILS_HINT = (
    "Статьи включают переводы между кассами ({moved}). Для точных статей пришлите выгрузку "
    "блока «Расходы» с этой же страницы (кнопка «Экспорт» над ним)."
)
INCOMES_NOT_NEEDED = (
    "Это расшифровка приходов. Для сводки она не нужна: приходы по типам уже есть "
    "в самом «Отчете по кассе»."
)


class BoxAction(StrEnum):
    OVERVIEW = "o"
    EXPENSES = "e"
    EXCEL = "x"


class BoxNav(CallbackData, prefix="box"):
    action: BoxAction
    report_id: int


def signed(value: Decimal) -> str:
    return f"+{fmt.money(value)}" if value > ZERO else fmt.money(value)


def _title(summary: CashboxSummary) -> str:
    meta = summary.meta
    return fmt.period_title(meta.date_from, meta.date_to, meta.title or "Отчет по кассе")


def cashbox_overview_view(
    summary: CashboxSummary,
    report_id: int,
    *,
    dish_report_matches: bool = False,
    back: CallbackData | None = None,
) -> View:
    """back — куда ведёт «« К сводке» (касса, открытая из «Сводки» папки)."""
    s = summary
    lines = [f"<b>💰 Касса · {escape(_title(s))}</b>"]
    if s.balance_ok:
        lines.append("✓ на начало + приход − расход = на конец")
    elif s.balance_ok is False:
        lines.append("⚠️ на начало + приход − расход ≠ на конец — проверьте кассу")
    if s.opening is not None and s.closing is not None:
        lines += ["", balance_block(s.opening, s.income, s.expense, s.closing)]
    else:
        lines.append(f"Приход {fmt.money(s.income)} · расход {fmt.money(s.expense)}")
    lines += _real_lines(s)
    lines += _bills_lines(s, dish_report_matches=dish_report_matches)
    lines += _expense_lines(s)
    lines += [f"⚠️ {issue.kind.label}: {fmt.money(issue.amount)}" for issue in s.issues]
    return View("\n".join(lines), _overview_keyboard(s, report_id, back))


def _real_lines(s: CashboxSummary) -> list[str]:
    lines = [
        "<b>Реально, без переводов между кассами и инкассации</b>",
        f"пришло {fmt.money(s.real_income)} · ушло {fmt.money(s.real_expense)} · "
        f"итог {signed(s.real_net)}",
    ]
    moved = []
    if s.transfers_out:
        moved.append(f"между своими кассами переложили {fmt.money(s.transfers_out)}")
    if s.collection:
        moved.append(f"на счёт вывезли {fmt.money(s.collection)}")
    if moved:
        text = "; ".join(moved)
        lines.append(f"<i>{text[:1].upper()}{text[1:]}.</i>")
    return lines


def _bills_lines(s: CashboxSummary, *, dish_report_matches: bool) -> list[str]:
    if not s.bills_paid:
        return []
    paid = f"Гости заплатили по счетам {fmt.money(s.bills_paid)}"
    if s.service is not None and s.sales is not None:
        paid += (
            f": продажи {fmt.money(s.sales)} + обслуживание {fmt.money(s.service)} "
            f"({fmt.pct(s.service_pct)})"
        )
    lines = ["", paid]
    if s.departments:
        lines.append(" · ".join(f"{escape(d.name)} {fmt.money(d.amount)}" for d in s.departments))
    if dish_report_matches:
        lines.append("✓ продажи по отделам совпадают с «Отчетом по блюдам» — это один период")
        lines.append(
            "<i>Пришлите «Отчет по блюдам» ещё раз — подпишу его сводку этим периодом.</i>"
        )
    return lines


def _expense_lines(s: CashboxSummary) -> list[str]:
    if not s.expenses:
        return []
    top = " · ".join(f"{escape(a.name)} {fmt.money(a.amount)}" for a in s.expenses[:TOP_EXPENSES])
    lines = ["", f"Больше всего ушло: {top}"]
    if s.articles_include_transfers:
        lines.append(f"<i>{escape(DETAILS_HINT.format(moved=fmt.money(s.transfers_out)))}</i>")
    return lines


def _overview_keyboard(
    summary: CashboxSummary, report_id: int, back: CallbackData | None
) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    if summary.expenses:
        kb.button(
            text="📤 Куда ушли деньги",
            callback_data=BoxNav(action=BoxAction.EXPENSES, report_id=report_id),
        )
    kb.button(text="📎 Excel", callback_data=BoxNav(action=BoxAction.EXCEL, report_id=report_id))
    if back is not None:
        kb.button(text=TO_SUMMARY, callback_data=back)
    kb.adjust(2)
    return kb.as_markup()


def expenses_view(summary: CashboxSummary, report_id: int) -> View:
    s = summary
    lines = [f"<b>Куда ушли деньги · {fmt.money(s.real_expense)}</b>"]
    shares = not s.articles_include_transfers
    head = f"{'Статья':<16} {'Сумма':>9}" + (f" {'Доля':>6}" if shares else "")
    rows = [head]
    for article in s.expenses[:MAX_ARTICLES_ON_SCREEN]:
        row = f"{fmt.clip(article.name, 16):<16} {fmt.money(article.amount):>9}"
        if shares:
            row += f" {fmt.pct(s.share(article.amount)):>6}"
        rows.append(row)
    lines.append(f"<pre>{escape(chr(10).join(rows))}</pre>")
    if (hidden := len(s.expenses) - MAX_ARTICLES_ON_SCREEN) > 0:
        lines.append(f"и ещё {fmt.plural(hidden, ARTICLE_FORMS)} — в Excel, лист «Расходы»")
    if s.collection:
        lines.append(f"<i>Инкассация {fmt.money(s.collection)} — вывезли на счёт, не расход.</i>")
    if s.articles_include_transfers:
        lines.append(f"<i>{escape(DETAILS_HINT.format(moved=fmt.money(s.transfers_out)))}</i>")
    kb = InlineKeyboardBuilder()
    kb.button(text="« Назад", callback_data=BoxNav(action=BoxAction.OVERVIEW, report_id=report_id))
    return View("\n".join(lines), kb.as_markup())


def cashbox_view_for(action: BoxAction, summary: CashboxSummary, report_id: int) -> View:
    if action is BoxAction.EXPENSES:
        return expenses_view(summary, report_id)
    return cashbox_overview_view(summary, report_id)


def details_saved_text(
    details: CashboxDetails, *, applied: bool, collection: Decimal = ZERO
) -> str:
    """Ответ на выгрузку «Расходы». collection — инкассация среди её статей."""
    if details.direction is Direction.IN:
        return INCOMES_NOT_NEEDED
    period = details.meta.period_label or "без периода"
    head = (
        f"<b>📤 Расходы сохранены</b> ({escape(period)}): "
        f"{fmt.plural(len(details.articles), ARTICLE_FORMS)}, {fmt.money(details.total)}."
    )
    if collection:
        head += (
            f"\nИз них {fmt.money(collection)} — инкассация (вывезли на счёт, это не расход): "
            f"реально ушло {fmt.money(details.total - collection)}."
        )
    if applied:
        return head + "\nСтатьи в сводке кассы теперь точные — без переводов между кассами."
    return head + "\nПришлите «Отчет по кассе» за этот же период — покажу всё вместе."


ARTICLE_FORMS = ("статья", "статьи", "статей")
