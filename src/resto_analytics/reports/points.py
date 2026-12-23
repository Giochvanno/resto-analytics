"""Точки сети: склады из OLAP-отчёта собираются в точки.

У точки обычно два склада — «Центр бар» и «Центр кухня». Правила:
0. Если отчёт сам знает точку (NEON Alisa выгружает один ресторан) — она и есть.
1. Если склад указан в настройке points (summary.toml) — берём точку оттуда.
2. Иначе отрезаем в конце «бар», «кухня» и т.п.: «Центр бар» → «Центр».
3. Названия, которые отличаются одной буквой, считаем опечаткой в iiko и склеиваем:
   «Тюльпанная кухня» и «Тюльпаная бар» → одна точка. Отключается merge_similar_points.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from decimal import Decimal

from resto_analytics.config import MarginBase, SummaryConfig
from resto_analytics.domain.money import ZERO, percent
from resto_analytics.parsing.common import clean

STRIP_SUFFIXES = frozenset({"бар", "кухня", "bar", "kitchen", "склад"})
MIN_LEN_FOR_TYPO = 5
"""Короче — не склеиваем: «Ось» и «Оса» — разные слова, а не опечатка."""


def base_name(warehouse: str) -> str:
    """«Центр бар» → «Центр»; «Киоск 24» → «Киоск 24»."""
    words = clean(warehouse).split(" ")
    while len(words) > 1 and words[-1].casefold() in STRIP_SUFFIXES:
        words.pop()
    return " ".join(words)


def _one_edit_apart(a: str, b: str) -> bool:
    """Отличаются ровно одной заменой, вставкой или удалением буквы."""
    if a == b or abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        return sum(x != y for x, y in zip(a, b, strict=True)) == 1
    short, long_ = (a, b) if len(a) < len(b) else (b, a)
    return any(long_[:i] + long_[i + 1 :] == short for i in range(len(long_)))


def resolve_points(warehouses: Iterable[str], config: SummaryConfig) -> dict[str, str]:
    """Склад → точка, в порядке первого появления складов."""
    overrides = {clean(k).casefold(): clean(v) for k, v in config.points.items()}
    canon: list[str] = []
    result: dict[str, str] = {}
    for warehouse in warehouses:
        if warehouse in result:
            continue
        manual = overrides.get(clean(warehouse).casefold())
        if manual:
            result[warehouse] = manual
            continue
        name = base_name(warehouse)
        key = name.casefold()
        match = next((c for c in canon if c.casefold() == key), None)
        if match is None and config.merge_similar_points and len(key) >= MIN_LEN_FOR_TYPO:
            match = next((c for c in canon if _one_edit_apart(c.casefold(), key)), None)
        if match is None:
            canon.append(name)
            match = name
        result[warehouse] = match
    return result


@dataclass(frozen=True, slots=True)
class PointPart:
    """Кусок продаж точки: склад или категория внутри точки."""

    name: str
    sales_net: Decimal
    service: Decimal
    cost: Decimal
    margin_base: MarginBase

    @property
    def sales(self) -> Decimal:
        if self.margin_base is MarginBase.WITH_SERVICE:
            return self.sales_net + self.service
        return self.sales_net

    @property
    def gross(self) -> Decimal:
        return self.sales - self.cost

    @property
    def coefficient(self) -> Decimal | None:
        return None if self.cost == ZERO else self.sales / self.cost


@dataclass(frozen=True, slots=True)
class PointRow(PointPart):
    share: Decimal = ZERO
    warehouses: tuple[PointPart, ...] = ()
    """Склады точки — бар и кухня отдельно, как их часто считают вручную."""
    categories: tuple[PointPart, ...] = ()
    """Категории блюд внутри точки, по убыванию продаж."""


@dataclass(frozen=True, slots=True)
class PointSale:
    """Одна продажа, уже прошедшая через настройки сводки (исключения, обслуживание)."""

    warehouse: str
    category: str
    sales_net: Decimal
    service: Decimal
    cost: Decimal
    point: str = ""
    """Точка, если её указал сам отчёт (NEON Alisa); иначе её находят по складу."""


def _sum(name: str, sales: Sequence[PointSale], base: MarginBase) -> PointPart:
    return PointPart(
        name=name,
        sales_net=sum((s.sales_net for s in sales), ZERO),
        service=sum((s.service for s in sales), ZERO),
        cost=sum((s.cost for s in sales), ZERO),
        margin_base=base,
    )


def _by(sales: Sequence[PointSale], key: str, base: MarginBase) -> tuple[PointPart, ...]:
    buckets: dict[str, list[PointSale]] = defaultdict(list)
    for s in sales:
        buckets[getattr(s, key)].append(s)
    parts = [_sum(name, items, base) for name, items in buckets.items()]
    return tuple(sorted(parts, key=lambda p: (-p.sales, p.name)))


def build_points(sales: Sequence[PointSale], config: SummaryConfig) -> tuple[PointRow, ...]:
    """Сводка по точкам. Пусто, если в отчёте нет складов (обычный «Отчет о продажах»)."""
    with_warehouse = [s for s in sales if s.warehouse]
    if not with_warehouse:
        return ()
    base = config.margin_base
    mapping = resolve_points((s.warehouse for s in with_warehouse if not s.point), config)
    by_point: dict[str, list[PointSale]] = defaultdict(list)
    for s in with_warehouse:
        by_point[s.point or mapping[s.warehouse]].append(s)

    total = _sum("Итого", with_warehouse, base).sales
    rows = []
    for name, items in by_point.items():
        head = _sum(name, items, base)
        rows.append(
            PointRow(
                name=name,
                sales_net=head.sales_net,
                service=head.service,
                cost=head.cost,
                margin_base=base,
                share=percent(head.sales, total) or ZERO,
                warehouses=_by(items, "warehouse", base),
                categories=_by(items, "category", base),
            )
        )
    rows.sort(key=lambda r: (-r.sales, r.name))
    return tuple(rows)
