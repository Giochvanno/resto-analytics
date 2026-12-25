"""Экраны бота: текст в HTML-разметке Telegram + кнопки.

Чистые функции от сводки — без сети и без aiogram Bot, поэтому легко тестируются.
Главный экран отвечает на вопрос «как прошёл месяц?» за 10 секунд;
детали — по кнопкам, точные цифры — в Excel.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from html import escape

from aiogram.filters.callback_data import CallbackData
from aiogram.types import InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder

from resto_analytics.bot import format as fmt
from resto_analytics.config import MarginBase
from resto_analytics.domain.menu import Menu
from resto_analytics.insights import GroupFact, IssueFact, MonthOverview, build_overview
from resto_analytics.insights.overview import IssueExample
from resto_analytics.reports.data_checks import IssueKind
from resto_analytics.reports.group_summary import SalesSummary
from resto_analytics.reports.menu_join import short_warehouse
from resto_analytics.reports.points import PointPart

MAX_ITEMS_IN_GROUP = 20
MAX_GROUPS_ON_SCREEN = 60
"""Больше — не влезет: в сообщении до 4096 символов и до 100 кнопок."""
MAX_ISSUES_PER_KIND = 8
MAX_CATEGORIES_IN_POINT = 15
MAX_AMBIGUOUS = 5
TO_SUMMARY = "« К сводке"
DISH_FORMS = ("блюдо", "блюда", "блюд")
CATEGORY_FORMS = ("категория", "категории", "категорий")
GROUP_BUTTONS_PER_ROW = 3
POINT_BUTTONS_PER_ROW = 2


class Action(StrEnum):
    OVERVIEW = "o"
    GROUPS = "g"
    GROUP = "d"
    ISSUES = "i"
    EXCEL = "x"
    TOGGLE = "t"
    POINTS = "p"
    POINT = "q"


class Nav(CallbackData, prefix="nav"):
    """Данные кнопки. report_id — чтобы кнопки старого отчёта не показывали новый."""

    action: Action
    report_id: int
    index: int = -1


@dataclass(frozen=True, slots=True)
class View:
    text: str
    keyboard: InlineKeyboardMarkup | None = None


SHORT_ISSUE = {
    IssueKind.ZERO_COST: "нет себестоимости",
    IssueKind.SUSPICIOUS_COST: "подозрительно низкая себестоимость",
    IssueKind.LOW_MARGIN: "почти без наценки",
}

START_TEXT = (
    "Здравствуйте! Я считаю сводки по выгрузкам из iiko и NEON Alisa.\n\n"
    "• Продажи: «Отчет о продажах» iiko или «Отчет по блюдам» Алисы — выручка, доход, "
    "что продаётся лучше всего, бар и кухня, точки сети и что проверить в учёте.\n"
    "• Деньги: «Отчет по кассе» Алисы или «Отчет о движении денежных средств» iiko — "
    "остаток на начало, приход, расход, остаток на конец и куда ушли деньги.\n\n"
    "Пришлите файл .xlsx. Подробности и Excel — по кнопкам под обзором, "
    "какие файлы Алисы нужны и в каком порядке — в /help."
)
HELP_TEXT = (
    "<b>Как пользоваться</b>\n"
    "1. В iiko выгрузите в Excel «Отчет о продажах» "
    "или «Отчет о движении денежных средств».\n"
    "   В NEON Alisa — «Отчеты → Отчет по блюдам», «Касса → Отчет по кассе» "
    "и блок «Расходы» с той же страницы (Экспорт → Excel).\n"
    "2. Перешлите файл сюда.\n"
    "3. Под обзором есть кнопки: подробности, проверки, Excel.\n\n"
    "<b>NEON Alisa: в каком порядке</b>\n"
    "• «Блюда → Блюда → Экспорт → Excel» — один раз: из него категории, бар и кухня.\n"
    "• «Отчет по кассе», потом «Расходы» — касса с точными статьями.\n"
    "• «Отчет по блюдам» — после кассы: дат в нём нет, период бот возьмёт из кассы.\n"
    "В другом порядке тоже работает — бот подскажет, чего не хватает.\n\n"
    "<b>iiko: обслуживание</b>\n"
    "Если в отчёте есть обслуживание, доход и коэффициент по умолчанию считаются "
    "от продаж без него: 10% — плата за работу зала, а не за блюдо."
)


# ---------- главный экран ----------


def _missing_hints(ov: MonthOverview) -> list[str]:
    """Чего не хватает отчёту NEON Alisa: категорий (из «Блюд») и дат (из кассы)."""
    lines = []
    if ov.period_missing:
        lines += [
            "",
            "<i>Дат в «Отчете по блюдам» Алисы нет: период даст «Отчет по кассе» "
            "за тот же месяц в этой папке.</i>",
        ]
    if ov.categories_missing:
        lines += [
            "",
            "<i>Категорий в «Отчете по блюдам» Алисы нет: пришлите выгрузку "
            "«Блюда → Блюда → Экспорт → Excel» — разложу продажи по категориям, "
            "бару и кухне.</i>",
        ]
    return lines


def overview_view(
    summary: SalesSummary, report_id: int, *, back: CallbackData | None = None
) -> View:
    """back — куда ведёт «« К сводке» (обзор, открытый из «Сводки» папки)."""
    ov = build_overview(summary)
    title = fmt.period_title(ov.date_from, ov.date_to, ov.title)
    if ov.restaurant:
        title = f"{ov.restaurant} · {title}"
    lines = [f"<b>📊 {escape(title)}</b>"]
    if ov.reconciled is True:
        lines.append("✓ сумма совпадает с «Итого» в файле")
    elif ov.reconciled is False:
        lines.append("⚠️ не совпадает с «Итого» в файле — проверьте выгрузку")

    lines += [
        "",
        f"Выручка <b>{fmt.money(ov.sales_total)}</b> тг",
        f"Валовый доход <b>{fmt.money(ov.gross)}</b> · "
        f"коэффициент <b>{fmt.coef(ov.coefficient)}</b>",
    ]
    if ov.service:  # без обслуживания (NEON Alisa) уточнять не о чем
        lines.append(f"<i>Доход и коэффициент — от {_base_label(ov.margin_base)}.</i>")
    if ov.top_sellers:
        sellers = " · ".join(f"{escape(g.name)} {fmt.money(g.sales)}" for g in ov.top_sellers)
        lines += ["", "<b>Больше всего продаж</b>", sellers]
    if ov.best_margin:
        lines += ["", f"Выгоднее всего: {_margins(ov.best_margin)}"]
    if ov.worst_margin:
        lines.append(f"Слабее всего: {_margins(ov.worst_margin)}")
    if ov.departments:
        parts = " · ".join(
            f"{escape(d.name)} {fmt.money(d.sales)} ({fmt.coef(d.coefficient)})"
            for d in ov.departments
        )
        lines += ["", "<b>Бар и кухня</b> (коэффициент в скобках)", parts]
    elif ov.top_points:
        leaders = " · ".join(f"{escape(p.name)} {fmt.money(p.sales)}" for p in ov.top_points)
        lines += ["", f"<b>По точкам</b> ({ov.point_count})", leaders]
        if ov.best_point and ov.worst_point:
            lines.append(
                f"Наценка: лучше {escape(ov.best_point.name)} {fmt.coef(ov.best_point.coefficient)}"
                f" · хуже {escape(ov.worst_point.name)} {fmt.coef(ov.worst_point.coefficient)}"
            )

    lines += _missing_hints(ov)

    lines.append("")
    if ov.issues:
        lines.append(f"<b>⚠️ Проверьте в {ov.system}</b>")
        lines += [f"• {issue_line(issue)}" for issue in ov.issues]
    else:
        lines.append("✓ Проблем в учёте не найдено")
    return View("\n".join(lines), _overview_keyboard(ov, report_id, back))


def _base_label(base: MarginBase) -> str:
    if base is MarginBase.WITH_SERVICE:
        return "продаж с обслуживанием"
    return "продаж без обслуживания"


def _base_short(base: MarginBase) -> str:
    return "с обслуживанием" if base is MarginBase.WITH_SERVICE else "без обслуживания"


def _margins(groups: tuple[GroupFact, ...]) -> str:
    return " · ".join(f"{escape(g.name)} {escape(fmt.coef_cell(g.coefficient))}" for g in groups)


def issue_line(issue: IssueFact) -> str:
    def example(e: IssueExample) -> str:
        if issue.kind is IssueKind.LOW_MARGIN and e.coefficient is not None:
            return f"{escape(e.item)} {fmt.coef(e.coefficient)}"
        return escape(e.item)

    names = ", ".join(example(e) for e in issue.examples)
    rest = issue.count - len(issue.examples)
    more = f" и ещё {rest}" if rest > 0 else ""
    return f"{SHORT_ISSUE[issue.kind]}: {names}{more}"


def _overview_keyboard(
    ov: MonthOverview, report_id: int, back: CallbackData | None
) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.button(text="📋 Все группы", callback_data=Nav(action=Action.GROUPS, report_id=report_id))
    if ov.departments:
        kb.button(
            text="🍸 Бар и кухня",
            callback_data=Nav(action=Action.POINT, report_id=report_id, index=0),
        )
    elif ov.point_count:
        kb.button(
            text=f"🏪 По точкам ({ov.point_count})",
            callback_data=Nav(action=Action.POINTS, report_id=report_id),
        )
    if ov.issues:
        kb.button(
            text=f"⚠️ Проблемы ({ov.issue_count})",
            callback_data=Nav(action=Action.ISSUES, report_id=report_id),
        )
    kb.button(text="📎 Excel", callback_data=Nav(action=Action.EXCEL, report_id=report_id))
    if ov.service:  # в отчёте без обслуживания переключать нечего
        toggle = (
            "Считать без обслуживания"
            if ov.margin_base is MarginBase.WITH_SERVICE
            else "Считать с обслуживанием"
        )
        kb.button(text=f"🔁 {toggle}", callback_data=Nav(action=Action.TOGGLE, report_id=report_id))
    if back is not None:
        kb.button(text=TO_SUMMARY, callback_data=back)
    kb.adjust(2)
    return kb.as_markup()


# ---------- все группы ----------


def groups_view(summary: SalesSummary, report_id: int) -> View:
    title = fmt.period_title(summary.meta.date_from, summary.meta.date_to, summary.meta.title)
    rows = [f"{'Группа':<9} {'Продажи':>9} {'Коэф':>5} {'Доля':>6}"]
    order = sorted(range(len(summary.groups)), key=lambda i: -summary.groups[i].sales)
    shown = order[:MAX_GROUPS_ON_SCREEN]
    for g in (summary.groups[i] for i in shown):
        rows.append(
            f"{fmt.clip(g.name, 9):<9} {fmt.money(g.sales, 2):>9} "
            f"{fmt.coef_cell(g.coefficient):>5} {fmt.pct(g.share):>6}"
        )
    hidden = len(order) - len(shown)
    if hidden:
        rows.append(f"…и ещё {hidden} — в Excel")
    t = summary.total
    rows.append(
        f"{'Итого':<9} {fmt.money(t.sales, 2):>9} {fmt.coef_cell(t.coefficient):>5} {'100%':>6}"
    )
    text = "\n".join(
        [
            f"<b>{escape(title)} · все группы</b>",
            f"<pre>{escape(chr(10).join(rows))}</pre>",
            _groups_hint(summary),
        ]
    )
    kb = InlineKeyboardBuilder()
    for index in shown:
        kb.button(
            text=summary.groups[index].name,
            callback_data=Nav(action=Action.GROUP, report_id=report_id, index=index),
        )
    kb.adjust(GROUP_BUTTONS_PER_ROW)
    back = InlineKeyboardBuilder()
    _back(back, report_id)
    kb.attach(back)
    return View(text, kb.as_markup())


def _groups_hint(summary: SalesSummary) -> str:
    hint = "Нажмите на группу, чтобы увидеть её позиции."
    if not summary.total.service:
        return hint
    return f"Продажи — {_base_short(summary.config.margin_base)}. {hint}"


# ---------- одна группа ----------


def group_view(summary: SalesSummary, report_id: int, index: int) -> View:
    if not 0 <= index < len(summary.groups):
        return groups_view(summary, report_id)
    g = summary.groups[index]
    head = (
        f"<b>{escape(g.name)}</b> · {fmt.money(g.sales)} · "
        f"коэф. {fmt.coef(g.coefficient)} · {fmt.pct(g.share)}"
    )
    lines = [head]
    if len(g.sources) > 1 or (g.sources and g.sources[0] != g.name):
        system = summary.meta.system
        lines.append(f"<i>Из групп {system}: {escape(', '.join(g.sources))}</i>")
    rows = [f"{'Позиция':<15} {'Продажи':>8} {'Коэф':>5}"]
    for item in g.items[:MAX_ITEMS_IN_GROUP]:
        rows.append(
            f"{fmt.clip(item.name, 15):<15} {fmt.money(item.sales, 2):>8} "
            f"{fmt.coef_cell(item.coefficient):>5}"
        )
    lines.append(f"<pre>{escape(chr(10).join(rows))}</pre>")
    rest = len(g.items) - MAX_ITEMS_IN_GROUP
    if rest > 0:
        lines.append(f"и ещё {rest} — в Excel, лист «Позиции»")

    kb = InlineKeyboardBuilder()
    kb.button(text="« Все группы", callback_data=Nav(action=Action.GROUPS, report_id=report_id))
    _back(kb, report_id, text="« К обзору")
    kb.adjust(2)
    return View("\n".join(lines), kb.as_markup())


# ---------- точки сети ----------


def points_view(summary: SalesSummary, report_id: int) -> View:
    title = fmt.period_title(summary.meta.date_from, summary.meta.date_to, summary.meta.title)
    rows = [f"{'Точка':<9} {'Продажи':>9} {'Коэф':>5} {'Доля':>6}"]
    for p in summary.points:
        rows.append(
            f"{fmt.clip(p.name, 9):<9} {fmt.money(p.sales, 2):>9} "
            f"{fmt.coef_cell(p.coefficient):>5} {fmt.pct(p.share):>6}"
        )
    text = "\n".join(
        [
            f"<b>{escape(title)} · по точкам</b>",
            f"<pre>{escape(chr(10).join(rows))}</pre>",
            "Нажмите на точку, чтобы увидеть бар и кухню отдельно и её категории.",
        ]
    )
    kb = InlineKeyboardBuilder()
    for index, p in enumerate(summary.points):
        kb.button(
            text=p.name, callback_data=Nav(action=Action.POINT, report_id=report_id, index=index)
        )
    kb.adjust(POINT_BUTTONS_PER_ROW)
    back = InlineKeyboardBuilder()
    _back(back, report_id)
    kb.attach(back)
    return View(text, kb.as_markup())


def _parts_table(title: str, parts: tuple[PointPart, ...]) -> str:
    rows = [f"{title:<15} {'Продажи':>8} {'Коэф':>5}"]
    for part in parts:
        rows.append(
            f"{fmt.clip(part.name, 15):<15} {fmt.money(part.sales, 2):>8} "
            f"{fmt.coef_cell(part.coefficient):>5}"
        )
    return f"<pre>{escape(chr(10).join(rows))}</pre>"


def point_view(summary: SalesSummary, report_id: int, index: int) -> View:
    if not 0 <= index < len(summary.points):
        return points_view(summary, report_id)
    p = summary.points[index]
    if len(summary.points) == 1:
        return _departments_view(summary, report_id)
    lines = [
        f"<b>{escape(p.name)}</b> · {fmt.money(p.sales)} · коэф. {fmt.coef(p.coefficient)}"
        f" · {fmt.pct(p.share)} сети"
    ]
    lines += ["<b>По складам</b>", _parts_table("Склад", p.warehouses)]
    lines += [
        "<b>По категориям</b>",
        _parts_table("Категория", p.categories[:MAX_CATEGORIES_IN_POINT]),
    ]
    rest = len(p.categories) - MAX_CATEGORIES_IN_POINT
    if rest > 0:
        lines.append(f"и ещё {rest} — в Excel, лист «Категории × точки»")

    kb = InlineKeyboardBuilder()
    kb.button(text="« Все точки", callback_data=Nav(action=Action.POINTS, report_id=report_id))
    _back(kb, report_id, text="« К обзору")
    kb.adjust(2)
    return View("\n".join(lines), kb.as_markup())


def _departments_view(summary: SalesSummary, report_id: int) -> View:
    """Одно заведение (NEON Alisa): бар и кухня. Категории уже есть на экране «Все группы»."""
    p = summary.points[0]
    lines = [
        f"<b>Бар и кухня</b> · {fmt.money(p.sales)} · коэф. {fmt.coef(p.coefficient)}",
        _parts_table("Склад", p.warehouses),
        "Категории по бару и кухне — в Excel, лист «Бар и кухня».",
    ]
    kb = InlineKeyboardBuilder()
    _back(kb, report_id, text="« К обзору")
    return View("\n".join(lines), kb.as_markup())


# ---------- проблемы ----------


def issues_view(summary: SalesSummary, report_id: int) -> View:
    lines = [f"<b>⚠️ Что проверить в {summary.meta.system}</b>"]
    if not summary.issues:
        lines.append("Проблем в учёте не найдено.")
    for kind in IssueKind:
        found = [i for i in summary.issues if i.kind is kind]
        if not found:
            continue
        lines += ["", f"<b>{kind.label}</b> ({len(found)})", f"<i>{escape(kind.hint)}</i>"]
        for issue in found[:MAX_ISSUES_PER_KIND]:
            detail = fmt.money(issue.sales)
            if issue.coefficient is not None:
                detail = f"коэф. {fmt.coef(issue.coefficient)} · {detail}"
            lines.append(f"• {escape(issue.item)} — {detail}")
        rest = len(found) - MAX_ISSUES_PER_KIND
        if rest > 0:
            lines.append(f"и ещё {rest} — в Excel, лист «Проверка данных»")
    kb = InlineKeyboardBuilder()
    _back(kb, report_id)
    return View("\n".join(lines), kb.as_markup())


def _back(kb: InlineKeyboardBuilder, report_id: int, text: str = "« Назад") -> None:
    kb.button(text=text, callback_data=Nav(action=Action.OVERVIEW, report_id=report_id))


# ---------- список блюд NEON Alisa ----------


def menu_saved_text(menu: Menu, missing: tuple[str, ...] | None = None) -> str:
    """Ответ на загрузку «Блюд». missing — блюда последнего отчёта, которых нет в меню."""
    warehouses = ", ".join(short_warehouse(w) for w in menu.warehouses) or "не указаны"
    lines = [
        f"<b>📋 Список блюд сохранён</b>: {fmt.plural(len(menu.items), DISH_FORMS)}, "
        f"{fmt.plural(len(menu.categories), CATEGORY_FORMS)}, склады: {escape(warehouses)}.",
        "Теперь «Отчет по блюдам» из Алисы раскладываю по категориям, бару и кухне.",
    ]
    if menu.ambiguous:
        names = ", ".join(menu.ambiguous[:MAX_AMBIGUOUS])
        lines.append(
            f"<i>Одинаковые названия в разных категориях ({len(menu.ambiguous)}): "
            f"{escape(names)} — беру первую.</i>"
        )
    if missing:
        names = ", ".join(missing[:MAX_AMBIGUOUS])
        more = f" и ещё {len(missing) - MAX_AMBIGUOUS}" if len(missing) > MAX_AMBIGUOUS else ""
        lines.append(
            f"⚠️ Нет в списке блюд ({len(missing)}): {escape(names)}{more} — "
            "они в строке «Нет в меню»."
        )
    return "\n".join(lines)
