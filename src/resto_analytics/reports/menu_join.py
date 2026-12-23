"""Категория и склад для «Отчета по блюдам» NEON Alisa — из справочника «Блюда».

В отчёте по блюдам Алиса пишет только название блюда. Из раздела «Блюда» берём категорию
(ВОДКА, САЛАТЫ, КАЛЬЯНЫ…) и склад списания: «Склад Бар» и «Склад Кухня» становятся
баром и кухней одного ресторана — их видно отдельно, как бар и кухню точки сети iiko.

Блюдо ищем по названию без учёта регистра и лишних пробелов. Не нашлось — оно попадает
в строку «Нет в меню», а не теряется: сумма сводки всегда равна сумме отчёта.
"""

from __future__ import annotations

from dataclasses import dataclass, replace

from resto_analytics.domain.menu import Menu, fold_name
from resto_analytics.domain.models import SalesReport
from resto_analytics.parsing.alisa import NO_CATEGORY, SALES_FORMAT_ID
from resto_analytics.parsing.common import clean
from resto_analytics.reports.group_summary import SalesSummary

DEFAULT_POINT = "Ресторан"
NOT_IN_MENU = "Нет в меню"
NO_WAREHOUSE = "Без склада"
_WAREHOUSE_PREFIX = "склад "


@dataclass(frozen=True, slots=True)
class MenuJoin:
    report: SalesReport
    missing: tuple[str, ...]
    """Проданные блюда, которых нет в справочнике."""


def needs_menu(report: SalesReport) -> bool:
    """Отчёт Алисы, где категории ещё не подставлены."""
    return report.meta.source_format == SALES_FORMAT_ID and all(
        line.category == NO_CATEGORY for line in report.lines
    )


def needs_menu_summary(summary: SalesSummary) -> bool:
    """То же по готовой сводке: отчёт Алисы, где все продажи «Без категории»."""
    return summary.meta.source_format == SALES_FORMAT_ID and all(
        g.name == NO_CATEGORY for g in summary.groups
    )


def short_warehouse(name: str) -> str:
    """«Склад Бар» → «Бар»."""
    text = clean(name)
    if text.casefold().startswith(_WAREHOUSE_PREFIX) and len(text) > len(_WAREHOUSE_PREFIX):
        rest = text[len(_WAREHOUSE_PREFIX) :]
        return rest[:1].upper() + rest[1:]
    return text


def apply_menu(report: SalesReport, menu: Menu, point: str = "") -> MenuJoin:
    point_name = point or report.meta.restaurant or DEFAULT_POINT
    lines = []
    missing: list[str] = []
    for line in report.lines:
        item = menu.by_name.get(fold_name(line.item))
        if item is None:
            missing.append(line.item)
            category, warehouse = NOT_IN_MENU, NO_WAREHOUSE
        else:
            category = item.category or NO_CATEGORY
            warehouse = short_warehouse(item.warehouse) or NO_WAREHOUSE
        lines.append(
            replace(line, group=category, category=category, warehouse=warehouse, point=point_name)
        )
    warehouses = tuple(dict.fromkeys(line.warehouse for line in lines))
    meta = replace(report.meta, warehouses=warehouses)
    return MenuJoin(replace(report, meta=meta, lines=tuple(lines)), tuple(missing))
