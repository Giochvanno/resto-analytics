"""Справочник блюд: в какой категории блюдо и с какого склада оно списывается.

NEON Alisa в «Отчете по блюдам» не пишет категорию — только название. Категорию и склад
(бар или кухня) берём из выгрузки раздела «Блюда» и подставляем по названию блюда.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from functools import cached_property

from resto_analytics.domain.models import ReportMeta


def fold_name(name: str) -> str:
    """Ключ для поиска блюда: без лишних пробелов и регистра."""
    return " ".join(name.split()).casefold()


@dataclass(frozen=True, slots=True)
class MenuItem:
    name: str
    category: str
    warehouse: str
    """«Склад списания» как в файле: «Склад Бар», «Склад Кухня»."""
    price: Decimal
    cost: Decimal


@dataclass(frozen=True)
class Menu:
    meta: ReportMeta
    items: tuple[MenuItem, ...]

    @cached_property
    def by_name(self) -> dict[str, MenuItem]:
        """Первое блюдо с таким названием. Дубли — в ambiguous."""
        index: dict[str, MenuItem] = {}
        for item in self.items:
            index.setdefault(fold_name(item.name), item)
        return index

    @cached_property
    def ambiguous(self) -> tuple[str, ...]:
        """Названия, которые встречаются в меню несколько раз в разных категориях."""
        seen: dict[str, set[str]] = {}
        for item in self.items:
            seen.setdefault(fold_name(item.name), set()).add(item.category)
        return tuple(sorted(name for name, cats in seen.items() if len(cats) > 1))

    @property
    def categories(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(i.category for i in self.items if i.category))

    @property
    def warehouses(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(i.warehouse for i in self.items if i.warehouse))
