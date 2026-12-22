"""Модель «Отчета о движении денежных средств» (ДДС) iiko.

Это не продажи, а деньги: по каждому счёту (касса, банк, Каспи, подотчёт…) есть остаток
на начало, приходы и расходы по статьям ДДС и остаток на конец.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from enum import StrEnum

from resto_analytics.domain.models import ReportMeta


class Direction(StrEnum):
    IN = "in"
    OUT = "out"


@dataclass(frozen=True, slots=True)
class CashMovement:
    """Одна клетка отчёта: статья × счёт × приход или расход."""

    activity: str
    """«Тип статьи»: Операционная деятельность и т.п."""
    article: str
    """Статья ДДС 1-го уровня: Выручка, Оплата накладных, Аренда…"""
    subarticle: str
    """Статья 2-го уровня, если есть (иначе пусто)."""
    account: str
    direction: Direction
    amount: Decimal
    """Всегда «сколько»: у расхода тоже положительное число (в файле оно с минусом)."""
    row_number: int = 0

    @property
    def signed(self) -> Decimal:
        return self.amount if self.direction is Direction.IN else -self.amount


@dataclass(frozen=True, slots=True)
class CashFlowReport:
    meta: ReportMeta
    accounts: tuple[str, ...]
    """Счета в порядке столбцов файла."""
    opening: dict[str, Decimal]
    closing: dict[str, Decimal]
    """Остатки на начало и на конец — как их посчитала iiko."""
    movements: tuple[CashMovement, ...]
    opening_total: Decimal | None = None
    closing_total: Decimal | None = None
    """Столбец «Итого» в строках остатков."""
    file_article_totals: dict[str, Decimal] = field(default_factory=dict)
    """Итог по статье 1-го уровня из самого файла (столбец «Итого»), для сверки."""
