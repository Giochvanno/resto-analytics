"""Обзор месяца: главные цифры и выводы, без форматирования.

Модели — pydantic: их легко отдать в JSON (API, а потом и LLM как контекст
или результат инструмента), а форматирование под Telegram/веб живёт отдельно.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from pydantic import BaseModel, ConfigDict

from resto_analytics.config import MarginBase
from resto_analytics.domain.money import ZERO, percent
from resto_analytics.reports.data_checks import IssueKind
from resto_analytics.reports.group_summary import GroupRow, ItemRow, SalesSummary
from resto_analytics.reports.menu_join import needs_menu_summary
from resto_analytics.reports.points import PointPart, PointRow

TOP_SELLERS = 3
MARGIN_EXAMPLES = 2
ISSUE_EXAMPLES = 2
MIN_SHARE_FOR_MARGIN = Decimal(2)
"""Группы меньше 2% продаж не попадают в «выгоднее/слабее всего»: на них выводы шумные."""


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True)


class GroupFact(_Frozen):
    name: str
    sales: Decimal
    """Сумма, от которой считается доход (см. MonthOverview.margin_base)."""
    coefficient: Decimal | None
    share: Decimal


class IssueExample(_Frozen):
    item: str
    sales: Decimal
    coefficient: Decimal | None


class IssueFact(_Frozen):
    kind: IssueKind
    count: int
    examples: tuple[IssueExample, ...]
    """Самые крупные по продажам позиции этого вида."""


class MonthOverview(_Frozen):
    title: str
    restaurant: str = ""
    date_from: date | None
    date_to: date | None
    reconciled: bool | None
    """Совпала ли сумма строк с «Итого» файла. None — в файле нет итога."""
    margin_base: MarginBase
    sales_total: Decimal
    sales_net: Decimal
    service: Decimal
    cost: Decimal
    gross: Decimal
    coefficient: Decimal | None
    top_sellers: tuple[GroupFact, ...]
    best_margin: tuple[GroupFact, ...]
    worst_margin: tuple[GroupFact, ...]
    issues: tuple[IssueFact, ...]
    point_count: int = 0
    top_points: tuple[GroupFact, ...] = ()
    """Точки сети с наибольшими продажами (только для OLAP-отчётов по складам)."""
    best_point: GroupFact | None = None
    worst_point: GroupFact | None = None
    """Лучшая и худшая точка по коэффициенту — среди точек не меньше 2% продаж."""
    departments: tuple[GroupFact, ...] = ()
    """Бар и кухня, когда точка одна (ресторан из NEON Alisa): их и показываем вместо точек."""
    top_items_instead_of_groups: bool = False
    """Группа одна (категорий в отчёте нет) — в top_sellers лежат блюда, а не группы."""
    system: str = "iiko"
    """Учётная программа, из которой файл: «Проверьте в iiko» / «Проверьте в NEON Alisa»."""
    categories_missing: bool = False
    period_missing: bool = False
    """Отчёт NEON Alisa без дат: период можно взять из отчёта по кассе."""
    """Отчёт NEON Alisa без списка блюд: категорий, бара и кухни пока нет."""

    @property
    def issue_count(self) -> int:
        return sum(i.count for i in self.issues)


def _fact(row: GroupRow | PointRow) -> GroupFact:
    return GroupFact(name=row.name, sales=row.sales, coefficient=row.coefficient, share=row.share)


def _item_fact(item: ItemRow, total: Decimal) -> GroupFact:
    return GroupFact(
        name=item.name,
        sales=item.sales,
        coefficient=item.coefficient,
        share=percent(item.sales, total) or ZERO,
    )


def _part_fact(part: PointPart, total: Decimal) -> GroupFact:
    return GroupFact(
        name=part.name,
        sales=part.sales,
        coefficient=part.coefficient,
        share=percent(part.sales, total) or ZERO,
    )


def _point_extremes(points: tuple[PointRow, ...]) -> tuple[GroupFact | None, GroupFact | None]:
    comparable = [
        p for p in points if p.coefficient is not None and p.share >= MIN_SHARE_FOR_MARGIN
    ]
    if len(comparable) < 2:
        return None, None
    ranked = sorted(comparable, key=lambda p: (-(p.coefficient or 0), p.name))
    return _fact(ranked[0]), _fact(ranked[-1])


def build_overview(summary: SalesSummary) -> MonthOverview:
    groups = summary.groups
    by_sales = sorted(groups, key=lambda g: (-g.sales, g.name))
    comparable = [
        g for g in groups if g.coefficient is not None and g.share >= MIN_SHARE_FOR_MARGIN
    ]
    by_margin = sorted(comparable, key=lambda g: (-(g.coefficient or 0), g.name))
    if len(by_margin) < 2:  # одна группа — сравнивать не с чем
        by_margin = []
    best = by_margin[:MARGIN_EXAMPLES]
    worst = [g for g in reversed(by_margin) if g not in best][:MARGIN_EXAMPLES]

    issues = []
    for kind in IssueKind:
        found = [i for i in summary.issues if i.kind is kind]
        if found:
            examples = tuple(
                IssueExample(item=i.item, sales=i.sales, coefficient=i.coefficient)
                for i in found[:ISSUE_EXAMPLES]
            )
            issues.append(IssueFact(kind=kind, count=len(found), examples=examples))

    total = summary.total
    rec = summary.reconciliation
    best_point, worst_point = _point_extremes(summary.points)
    single_group = len(groups) == 1
    if single_group:
        # без категорий «группа» одна — полезнее показать, какие блюда продаются лучше всего
        top = tuple(_item_fact(i, total.sales) for i in groups[0].items[:TOP_SELLERS])
    else:
        top = tuple(_fact(g) for g in by_sales[:TOP_SELLERS])
    departments: tuple[GroupFact, ...] = ()
    if len(summary.points) == 1:
        point = summary.points[0]
        departments = tuple(_part_fact(w, point.sales) for w in point.warehouses)
    return MonthOverview(
        title=summary.meta.title,
        restaurant=summary.meta.restaurant,
        date_from=summary.meta.date_from,
        date_to=summary.meta.date_to,
        reconciled=None if rec is None else rec.ok,
        margin_base=summary.config.margin_base,
        sales_total=total.sales_total,
        sales_net=total.sales_net,
        service=total.service,
        cost=total.cost,
        gross=total.gross,
        coefficient=total.coefficient,
        top_sellers=top,
        best_margin=tuple(_fact(g) for g in best),
        worst_margin=tuple(_fact(g) for g in worst),
        issues=tuple(issues),
        point_count=len(summary.points),
        top_points=tuple(_fact(p) for p in summary.points[:TOP_SELLERS]),
        best_point=best_point,
        worst_point=worst_point,
        departments=departments,
        top_items_instead_of_groups=single_group,
        system=summary.meta.system,
        categories_missing=needs_menu_summary(summary),
        period_missing=summary.meta.system != "iiko" and summary.meta.date_from is None,
    )
