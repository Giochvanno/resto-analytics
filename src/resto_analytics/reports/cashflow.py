"""Сводка по движению денег: то, что просил владелец, плюс проверки.

По каждому счёту: остаток на начало, приход, расход, остаток на конец — и проверка
«начало + приход − расход = конец» (её владелец писал под таблицей вручную).

Дальше — то, без чего легко ошибиться:
- **Перемещения между своими счетами.** Деньги, переложенные из кассы в банк или из Каспи
  в подотчёт, попадают в приход одного счёта и в расход другого, а заработком не являются.
  Поэтому «реально пришло / ушло» — это чистый итог по каждой статье. Статья, у которой
  итог 0 (банк, внутреннее перемещение), — целиком перемещение.
- **Минус на денежном счёте.** В кассе или банке отрицательных денег не бывает — значит,
  в учёте что-то не проведено. У счетов-контрагентов («ИП …») минус может быть долгом, их
  не помечаем. Какие счета денежные — по словам в названии, настраивается в [cashflow].
- **Сверка с файлом:** наши итоги статей и остатки против тех, что посчитала iiko.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from decimal import Decimal
from enum import StrEnum

from resto_analytics.config import CashFlowConfig, SummaryConfig
from resto_analytics.domain.cashflow import CashFlowReport, CashMovement, Direction
from resto_analytics.domain.models import ReportMeta
from resto_analytics.domain.money import ZERO

TOLERANCE = Decimal(1)  # тенге: округления iiko


@dataclass(frozen=True, slots=True)
class AccountRow:
    name: str
    opening: Decimal
    income: Decimal
    expense: Decimal
    """Положительное число: сколько ушло со счёта."""
    closing: Decimal
    """Остаток на конец из файла iiko."""
    is_money: bool = False

    @property
    def expected_closing(self) -> Decimal:
        """Формула владельца: начало + приход − расход."""
        return self.opening + self.income - self.expense

    @property
    def balance_ok(self) -> bool:
        return abs(self.expected_closing - self.closing) <= TOLERANCE

    @property
    def moved(self) -> bool:
        return self.income != ZERO or self.expense != ZERO

    @property
    def change(self) -> Decimal:
        return self.closing - self.opening


@dataclass(frozen=True, slots=True)
class ArticleRow:
    """Статья ДДС 1-го уровня (с подстатьями)."""

    name: str
    activity: str
    income: Decimal
    expense: Decimal
    subarticles: tuple[ArticleRow, ...] = ()

    @property
    def net(self) -> Decimal:
        return self.income - self.expense

    @property
    def is_transfer(self) -> bool:
        """Перемещение между своими счетами: движение было, а в сумме — ноль."""
        return (self.income != ZERO or self.expense != ZERO) and abs(self.net) <= TOLERANCE


class CashIssueKind(StrEnum):
    BALANCE_MISMATCH = "balance_mismatch"
    NEGATIVE_MONEY = "negative_money"
    ARTICLE_MISMATCH = "article_mismatch"
    TOTAL_MISMATCH = "total_mismatch"

    @property
    def label(self) -> str:
        return _LABELS[self]

    @property
    def hint(self) -> str:
        return _HINTS[self]


_LABELS = {
    CashIssueKind.BALANCE_MISMATCH: "Остаток не сходится",
    CashIssueKind.NEGATIVE_MONEY: "Минус на денежном счёте",
    CashIssueKind.ARTICLE_MISMATCH: "Итог статьи не сходится с файлом",
    CashIssueKind.TOTAL_MISMATCH: "Итого не сходится с суммой счетов",
}
_HINTS = {
    CashIssueKind.BALANCE_MISMATCH: "Начало + приход − расход ≠ конец. Проверьте проводки.",
    CashIssueKind.NEGATIVE_MONEY: "В кассе или банке не бывает меньше нуля — что-то не проведено.",
    CashIssueKind.ARTICLE_MISMATCH: "Сумма строк статьи отличается от её итога в файле.",
    CashIssueKind.TOTAL_MISMATCH: "Столбец «Итого» в файле не равен сумме счетов.",
}


@dataclass(frozen=True, slots=True)
class CashIssue:
    kind: CashIssueKind
    subject: str
    """Счёт или статья, о которой речь."""
    amount: Decimal
    """Остаток (для минуса) или разница (для несходящихся сумм)."""


@dataclass(frozen=True, slots=True)
class CashFlowSummary:
    meta: ReportMeta
    config: CashFlowConfig
    accounts: tuple[AccountRow, ...]
    total: AccountRow
    articles: tuple[ArticleRow, ...]
    issues: tuple[CashIssue, ...]
    account_articles: dict[str, tuple[ArticleRow, ...]] = field(default_factory=dict)
    """По каждому счёту: какие статьи его двигали (крупные сначала)."""

    @property
    def moved_accounts(self) -> tuple[AccountRow, ...]:
        return tuple(a for a in self.accounts if a.moved)

    @property
    def balances_ok(self) -> bool:
        return not any(i.kind is CashIssueKind.BALANCE_MISMATCH for i in self.issues)

    @property
    def real_income(self) -> Decimal:
        """Пришло по статьям, без перемещений между своими счетами."""
        return sum((a.net for a in self.articles if a.net > ZERO), ZERO)

    @property
    def real_expense(self) -> Decimal:
        """Ушло по статьям (положительное число), без перемещений."""
        return -sum((a.net for a in self.articles if a.net < ZERO), ZERO)

    @property
    def expenses(self) -> tuple[ArticleRow, ...]:
        """Статьи, на которые ушли деньги, — от крупных к мелким."""
        out = [a for a in self.articles if a.net < ZERO and not a.is_transfer]
        return tuple(sorted(out, key=lambda a: (a.net, a.name)))

    @property
    def incomes(self) -> tuple[ArticleRow, ...]:
        out = [a for a in self.articles if a.net > ZERO and not a.is_transfer]
        return tuple(sorted(out, key=lambda a: (-a.net, a.name)))

    @property
    def transfers(self) -> tuple[ArticleRow, ...]:
        return tuple(a for a in self.articles if a.is_transfer)

    @property
    def internal_volume(self) -> Decimal:
        """Сколько денег просто переложили между своими счетами.

        Это не только статьи-перемещения: внутри «Выручки» деньги тоже идут из торговой
        кассы в банк или подотчёт. Поэтому считаем от итогов: весь приход минус реальный.
        Для расхода получается то же число — итог за период у них общий.
        """
        return self.total.income - self.real_income

    @property
    def negative_money(self) -> tuple[CashIssue, ...]:
        return tuple(i for i in self.issues if i.kind is CashIssueKind.NEGATIVE_MONEY)

    @property
    def mismatched_accounts(self) -> int:
        return sum(1 for i in self.issues if i.kind is CashIssueKind.BALANCE_MISMATCH)


def is_money_account(name: str, config: CashFlowConfig) -> bool:
    folded = name.casefold()
    if any(folded == n.casefold() for n in config.other_accounts):
        return False
    if any(folded == n.casefold() for n in config.money_accounts):
        return True
    if any(word in folded for word in config.not_money_keywords):
        return False
    return any(word in folded for word in config.money_keywords)


def _sum(items: list[CashMovement], direction: Direction) -> Decimal:
    return sum((m.amount for m in items if m.direction is direction), ZERO)


def _articles(movements: tuple[CashMovement, ...]) -> tuple[ArticleRow, ...]:
    by_article: dict[str, list[CashMovement]] = defaultdict(list)
    for m in movements:
        by_article[m.article].append(m)
    rows = []
    for name, items in by_article.items():
        subs: dict[str, list[CashMovement]] = defaultdict(list)
        for m in items:
            if m.subarticle:
                subs[m.subarticle].append(m)
        rows.append(
            ArticleRow(
                name=name,
                activity=items[0].activity,
                income=_sum(items, Direction.IN),
                expense=_sum(items, Direction.OUT),
                subarticles=tuple(
                    ArticleRow(
                        sub, items[0].activity, _sum(s, Direction.IN), _sum(s, Direction.OUT)
                    )
                    for sub, s in subs.items()
                ),
            )
        )
    return tuple(rows)


def build_cashflow_summary(
    report: CashFlowReport, config: SummaryConfig | None = None
) -> CashFlowSummary:
    cfg = (config or SummaryConfig()).cashflow
    income: dict[str, Decimal] = defaultdict(lambda: ZERO)
    expense: dict[str, Decimal] = defaultdict(lambda: ZERO)
    for m in report.movements:
        target = income if m.direction is Direction.IN else expense
        target[m.account] += m.amount

    accounts = tuple(
        AccountRow(
            name=name,
            opening=report.opening.get(name, ZERO),
            income=income[name],
            expense=expense[name],
            closing=report.closing.get(name, ZERO),
            is_money=is_money_account(name, cfg),
        )
        for name in report.accounts
    )
    total = AccountRow(
        name="Итого",
        opening=sum((a.opening for a in accounts), ZERO),
        income=sum((a.income for a in accounts), ZERO),
        expense=sum((a.expense for a in accounts), ZERO),
        closing=sum((a.closing for a in accounts), ZERO),
    )
    articles = _articles(report.movements)
    by_account: dict[str, list[CashMovement]] = defaultdict(list)
    for m in report.movements:
        by_account[m.account].append(m)
    account_articles = {
        name: tuple(sorted(_articles(tuple(items)), key=lambda a: -(a.income + a.expense)))
        for name, items in by_account.items()
    }
    return CashFlowSummary(
        meta=report.meta,
        config=cfg,
        accounts=accounts,
        total=total,
        articles=articles,
        issues=_issues(report, accounts, total, articles),
        account_articles=account_articles,
    )


def _issues(
    report: CashFlowReport,
    accounts: tuple[AccountRow, ...],
    total: AccountRow,
    articles: tuple[ArticleRow, ...],
) -> tuple[CashIssue, ...]:
    issues = [
        CashIssue(CashIssueKind.BALANCE_MISMATCH, a.name, a.closing - a.expected_closing)
        for a in accounts
        if not a.balance_ok
    ]
    negative = sorted(
        (a for a in accounts if a.is_money and a.closing < ZERO), key=lambda a: a.closing
    )
    issues += [CashIssue(CashIssueKind.NEGATIVE_MONEY, a.name, a.closing) for a in negative]
    ours = {a.name: a.net for a in articles}
    for name, theirs in report.file_article_totals.items():
        diff = theirs - ours.get(name, ZERO)
        if abs(diff) > TOLERANCE:
            issues.append(CashIssue(CashIssueKind.ARTICLE_MISMATCH, name, diff))
    for label, file_value, our_value in (
        ("Остаток на начало", report.opening_total, total.opening),
        ("Остаток на конец", report.closing_total, total.closing),
    ):
        if file_value is not None and abs(file_value - our_value) > TOLERANCE:
            issues.append(CashIssue(CashIssueKind.TOTAL_MISMATCH, label, file_value - our_value))
    return tuple(issues)
