"""Касса NEON Alisa: «Отчет по кассе» и его расшифровки «Приходы» / «Расходы».

В отличие от ДДС iiko здесь одна касса (или все кассы ресторана вместе): остаток на начало
и на конец, приходы и расходы по типам операций и по статьям, продажи по отделам.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from resto_analytics.domain.cashflow import Direction
from resto_analytics.domain.models import ReportMeta


@dataclass(frozen=True, slots=True)
class Amount:
    name: str
    amount: Decimal


@dataclass(frozen=True, slots=True)
class CashboxReport:
    meta: ReportMeta
    opening: Decimal | None
    """«На начало дня» — так Алиса называет остаток на начало периода."""
    income: Decimal
    expense: Decimal
    """Всего приходов и расходов, положительные числа."""
    closing: Decimal | None
    types: tuple[Amount, ...]
    """Таблица «Тип»: Оплата счета, Приход, Приход из другой кассы, Расход, Оплата поставщику…"""
    income_articles: tuple[Amount, ...]
    expense_articles: tuple[Amount, ...]
    """Статьи из блоков «Приходы» и «Расходы». В расходах тут сидят и переводы между кассами."""
    departments: tuple[Amount, ...] = ()
    """Продажи по отделам: «Все отделы», «Кухня», «Бар»."""


@dataclass(frozen=True, slots=True)
class CashboxDetails:
    """Выгрузка блока «Расходы» или «Приходы» со страницы «Отчет по кассе».

    В ней нет переводов между кассами — поэтому статьи расходов точные.
    """

    meta: ReportMeta
    direction: Direction
    total: Decimal
    articles: tuple[Amount, ...]
