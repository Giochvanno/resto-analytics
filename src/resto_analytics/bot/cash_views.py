"""Экраны бота для «Отчета о движении денежных средств».

Главный экран — то, что просил владелец: остаток на начало, приход, расход, остаток на конец
и проверка, что это сходится. Ниже — сколько реально пришло и ушло без перемещений между
своими счетами и где минус на кассе или в банке. Детали — по кнопкам, всё точно — в Excel.
"""

from __future__ import annotations

from decimal import Decimal
from enum import StrEnum
from html import escape

from aiogram.filters.callback_data import CallbackData
from aiogram.types import InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder

from resto_analytics.bot import format as fmt
from resto_analytics.bot.views import View
from resto_analytics.domain.money import ZERO
from resto_analytics.reports.cashflow import (
    AccountRow,
    ArticleRow,
    CashFlowSummary,
    CashIssueKind,
)

TOP_EXPENSES = 3
NEGATIVE_IN_OVERVIEW = 3
MAX_ISSUES_PER_KIND = 10
ACCOUNT_BUTTONS_PER_ROW = 2


class CashAction(StrEnum):
    OVERVIEW = "o"
    ACCOUNTS = "a"
    ACCOUNT = "c"
    ARTICLES = "e"
    CHECKS = "k"
    EXCEL = "x"


class CashNav(CallbackData, prefix="cash"):
    action: CashAction
    report_id: int
    index: int = -1
    """Номер счёта в summary.accounts — для экрана одного счёта."""


def _signed(value: Decimal) -> str:
    return f"+{fmt.money(value)}" if value > ZERO else fmt.money(value)


def _balance_block(opening: Decimal, income: Decimal, expense: Decimal, closing: Decimal) -> str:
    rows = [
        ("Остаток на начало", fmt.money(opening)),
        ("Приход", f"+{fmt.money(income)}" if income else "0"),
        ("Расход", fmt.money(-expense) if expense else "0"),
        ("Остаток на конец", fmt.money(closing)),
    ]
    width = max(len(v) for _, v in rows)
    return "<pre>" + "\n".join(f"{label:<18}{value:>{width}}" for label, value in rows) + "</pre>"


def short_account(name: str) -> str:
    """«Денежные средства, банк» → «Банк»: в узкой таблице иначе три одинаковых «Денежные сре…»."""
    if ", " not in name:
        return name
    tail = name.rsplit(", ", 1)[1].strip()
    return tail[:1].upper() + tail[1:] if tail else name


def _title(summary: CashFlowSummary) -> str:
    meta = summary.meta
    return fmt.period_title(meta.date_from, meta.date_to, meta.title)


# ---------- главный экран ----------


def cash_overview_view(summary: CashFlowSummary, report_id: int) -> View:
    t = summary.total
    lines = [f"<b>💰 Деньги · {escape(_title(summary))}</b>"]
    if summary.balances_ok:
        lines.append(f"✓ по всем {len(summary.accounts)} счетам: начало + приход − расход = конец")
    else:
        lines.append(f"⚠️ не сходится по {summary.mismatched_accounts} счетам — см. «Проверки»")
    lines += ["", _balance_block(t.opening, t.income, t.expense, t.closing)]

    real_net = summary.real_income - summary.real_expense
    lines += [
        "<b>Реально, без перемещений между своими счетами</b>",
        f"пришло {fmt.money(summary.real_income)} · ушло {fmt.money(summary.real_expense)} · "
        f"итог {_signed(real_net)}",
    ]
    if summary.internal_volume:
        lines.append(
            f"<i>Ещё {fmt.money(summary.internal_volume)} переложили со счёта на счёт.</i>"
        )
    if summary.expenses:
        top = " · ".join(
            f"{escape(a.name)} {fmt.money(-a.net)}" for a in summary.expenses[:TOP_EXPENSES]
        )
        lines.append(f"Больше всего ушло: {top}")

    negative = summary.negative_money
    lines.append("")
    if negative:
        shown = " · ".join(
            f"{escape(i.subject)} {fmt.money(i.amount)}" for i in negative[:NEGATIVE_IN_OVERVIEW]
        )
        rest = len(negative) - NEGATIVE_IN_OVERVIEW
        more = f" и ещё {rest}" if rest > 0 else ""
        lines += [f"<b>⚠️ Минус на денежных счетах ({len(negative)})</b>", shown + more]
    else:
        lines.append("✓ На кассах и в банках минусов нет")
    return View("\n".join(lines), _overview_keyboard(summary, report_id))


def _overview_keyboard(summary: CashFlowSummary, report_id: int) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    moved = len(summary.moved_accounts)
    kb.button(
        text=f"🏦 По счетам ({moved})",
        callback_data=CashNav(action=CashAction.ACCOUNTS, report_id=report_id),
    )
    kb.button(
        text="📤 Куда ушли деньги",
        callback_data=CashNav(action=CashAction.ARTICLES, report_id=report_id),
    )
    if summary.issues:
        kb.button(
            text=f"⚠️ Проверки ({len(summary.issues)})",
            callback_data=CashNav(action=CashAction.CHECKS, report_id=report_id),
        )
    kb.button(text="📎 Excel", callback_data=CashNav(action=CashAction.EXCEL, report_id=report_id))
    kb.adjust(2)
    return kb.as_markup()


# ---------- счета ----------


def accounts_view(summary: CashFlowSummary, report_id: int) -> View:
    moved = summary.moved_accounts
    rows = [f"{'Счёт':<14} {'Конец':>9} {'Изм.':>9}"]
    for a in moved:
        name = fmt.clip(short_account(a.name), 14)
        rows.append(f"{name:<14} {fmt.money(a.closing):>9} {_signed(a.change):>9}")
    lines = [
        f"<b>{escape(_title(summary))} · счета с движением</b>",
        f"<pre>{escape(chr(10).join(rows))}</pre>",
    ]
    quiet = len(summary.accounts) - len(moved)
    if quiet:
        lines.append(f"Ещё {quiet} без движения — в Excel, лист «Деньги».")
    lines.append("Нажмите на счёт: приход, расход и по каким статьям.")

    kb = InlineKeyboardBuilder()
    for index, account in enumerate(summary.accounts):
        if account.moved:
            kb.button(
                text=short_account(account.name),
                callback_data=CashNav(action=CashAction.ACCOUNT, report_id=report_id, index=index),
            )
    kb.adjust(ACCOUNT_BUTTONS_PER_ROW)
    back = InlineKeyboardBuilder()
    _back(back, report_id)
    kb.attach(back)
    return View("\n".join(lines), kb.as_markup())


def account_view(summary: CashFlowSummary, report_id: int, index: int) -> View:
    if not 0 <= index < len(summary.accounts):
        return accounts_view(summary, report_id)
    a = summary.accounts[index]
    lines = [f"<b>{escape(a.name)}</b>", _balance_block(a.opening, a.income, a.expense, a.closing)]
    lines.append(_account_check(a))
    articles = summary.account_articles.get(a.name, ())
    if articles:
        lines += ["<b>По статьям</b>", _articles_table(articles)]

    kb = InlineKeyboardBuilder()
    kb.button(
        text="« Все счета", callback_data=CashNav(action=CashAction.ACCOUNTS, report_id=report_id)
    )
    _back(kb, report_id, text="« К обзору")
    kb.adjust(2)
    return View("\n".join(lines), kb.as_markup())


def _account_check(a: AccountRow) -> str:
    notes = []
    if a.balance_ok:
        notes.append("✓ начало + приход − расход = конец")
    else:
        diff = a.closing - a.expected_closing
        notes.append(
            f"⚠️ не сходится: по формуле {fmt.money(a.expected_closing)}, "
            f"в iiko {fmt.money(a.closing)} (разница {fmt.money(diff)})"
        )
    if a.is_money and a.closing < ZERO:
        notes.append("⚠️ минус на денежном счёте — что-то не проведено")
    return "\n".join(notes)


def _articles_table(articles: tuple[ArticleRow, ...]) -> str:
    rows = []
    for article in articles:
        name = fmt.clip(article.name, 18)
        amounts = [v for v in (article.income, -article.expense) if v]
        for n, value in enumerate(amounts):
            rows.append(f"{name if n == 0 else '':<18} {_signed(value):>10}")
    return f"<pre>{escape(chr(10).join(rows))}</pre>"


# ---------- статьи ----------


def articles_view(summary: CashFlowSummary, report_id: int) -> View:
    spent = summary.real_expense
    lines = [f"<b>Куда ушли деньги · {fmt.money(spent)}</b>"]
    if summary.expenses:
        rows = [f"{'Статья':<14} {'Сумма':>9} {'Доля':>6}"]
        for a in summary.expenses:
            share = -a.net * 100 / spent if spent else None
            rows.append(f"{fmt.clip(a.name, 14):<14} {fmt.money(-a.net):>9} {fmt.pct(share):>6}")
        lines.append(f"<pre>{escape(chr(10).join(rows))}</pre>")
    else:
        lines.append("Расходов по статьям нет.")
    if summary.incomes:
        came = " · ".join(f"{escape(a.name)} {fmt.money(a.net)}" for a in summary.incomes)
        lines += [f"<b>Пришло · {fmt.money(summary.real_income)}</b>", came]
    if summary.internal_volume:
        lines += [
            "",
            f"<i>Ещё {fmt.money(summary.internal_volume)} переложили между своими счетами — "
            "это не доход и не расход, в суммы выше не входит.</i>",
        ]
    if summary.transfers:
        names = ", ".join(escape(a.name) for a in summary.transfers)
        lines.append(f"<i>Статьи только из перемещений: {names}.</i>")
    kb = InlineKeyboardBuilder()
    _back(kb, report_id)
    return View("\n".join(lines), kb.as_markup())


# ---------- проверки ----------


def checks_view(summary: CashFlowSummary, report_id: int) -> View:
    lines = ["<b>⚠️ Что проверить в iiko</b>"]
    if not summary.issues:
        lines.append("Всё сходится, минусов на кассах и в банках нет.")
    for kind in CashIssueKind:
        found = [i for i in summary.issues if i.kind is kind]
        if not found:
            continue
        lines += ["", f"<b>{kind.label}</b> ({len(found)})", f"<i>{escape(kind.hint)}</i>"]
        lines += [
            f"• {escape(i.subject)} — {fmt.money(i.amount)}" for i in found[:MAX_ISSUES_PER_KIND]
        ]
        rest = len(found) - MAX_ISSUES_PER_KIND
        if rest > 0:
            lines.append(f"и ещё {rest} — в Excel, лист «Проверки»")
    lines += [
        "",
        "<i>Минус проверяем только на кассах, банках и Каспи. "
        "У счетов вроде «ИП …» минус может быть долгом — их не трогаем.</i>",
    ]
    kb = InlineKeyboardBuilder()
    _back(kb, report_id)
    return View("\n".join(lines), kb.as_markup())


def cash_view_for(action: CashAction, summary: CashFlowSummary, report_id: int, index: int) -> View:
    if action is CashAction.ACCOUNTS:
        return accounts_view(summary, report_id)
    if action is CashAction.ACCOUNT:
        return account_view(summary, report_id, index)
    if action is CashAction.ARTICLES:
        return articles_view(summary, report_id)
    if action is CashAction.CHECKS:
        return checks_view(summary, report_id)
    return cash_overview_view(summary, report_id)


def _back(kb: InlineKeyboardBuilder, report_id: int, text: str = "« Назад") -> None:
    kb.button(text=text, callback_data=CashNav(action=CashAction.OVERVIEW, report_id=report_id))
