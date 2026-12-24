"""Касса NEON Alisa: что владелец хочет видеть и как не обмануться итогами.

Формула владельца: на начало + приход − расход = на конец.

Голые итоги кассы вводят в заблуждение. «Баланс дня» за месяц может быть минусом в миллионы,
хотя заведение заработало, потому что в приходе и расходе сидят:
- **переводы между своими кассами** — «Приход из другой кассы» и «Перевод на другую кассу»:
  одни и те же деньги дважды, в приходе и в расходе;
- **инкассация** — деньги вывезли на свой счёт: это не трата.
Без них получается «реально пришло / ушло».

Статьи расходов главного отчёта включают переводы между кассами (Алиса пишет перевод на ту
статью, ради которой переводили). Точные статьи — в выгрузке блока «Расходы»: если она есть
за тот же период, берём статьи из неё.

«Оплата счета» больше продаж по отделам на обслуживание — показываем его отдельно.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from decimal import Decimal
from enum import StrEnum

from resto_analytics.config import CashboxConfig, SummaryConfig
from resto_analytics.domain.cashbox import Amount, CashboxDetails, CashboxReport
from resto_analytics.domain.cashflow import Direction
from resto_analytics.domain.models import ReportMeta
from resto_analytics.domain.money import ZERO, percent

TOLERANCE = Decimal(1)


class CashboxIssueKind(StrEnum):
    BALANCE_MISMATCH = "balance_mismatch"
    NEGATIVE_CLOSING = "negative_closing"
    DETAILS_MISMATCH = "details_mismatch"

    @property
    def label(self) -> str:
        return _LABELS[self]


_LABELS = {
    CashboxIssueKind.BALANCE_MISMATCH: "Начало + приход − расход ≠ конец",
    CashboxIssueKind.NEGATIVE_CLOSING: "На конец периода в кассе минус",
    CashboxIssueKind.DETAILS_MISMATCH: "«Расходы» не сходятся с отчётом по кассе",
}


@dataclass(frozen=True, slots=True)
class CashboxIssue:
    kind: CashboxIssueKind
    amount: Decimal


@dataclass(frozen=True, slots=True)
class CashboxSummary:
    meta: ReportMeta
    opening: Decimal | None
    income: Decimal
    expense: Decimal
    closing: Decimal | None
    transfers_in: Decimal
    transfers_out: Decimal
    """Переводы между своими кассами: пришло из другой / ушло в другую."""
    collection: Decimal
    """Инкассация: вывезли на свой счёт."""
    bills_paid: Decimal
    """Гости заплатили по счетам."""
    sales: Decimal | None
    """Продажи по отделам («Все отделы»)."""
    departments: tuple[Amount, ...]
    """Отделы без «Все отделы»: Кухня, Бар."""
    expenses: tuple[Amount, ...]
    """Статьи, на которые реально ушли деньги (без инкассации), — крупные сначала."""
    articles_include_transfers: bool
    """Статьи взяты из главного отчёта и в них сидят переводы между кассами."""
    issues: tuple[CashboxIssue, ...]
    types: tuple[Amount, ...] = ()
    """Типы операций как в файле — для Excel."""
    config: CashboxConfig = field(default_factory=CashboxConfig)

    @property
    def expected_closing(self) -> Decimal | None:
        if self.opening is None:
            return None
        return self.opening + self.income - self.expense

    @property
    def balance_ok(self) -> bool | None:
        expected = self.expected_closing
        if expected is None or self.closing is None:
            return None
        return abs(expected - self.closing) <= TOLERANCE

    @property
    def real_income(self) -> Decimal:
        return self.income - self.transfers_in

    @property
    def real_expense(self) -> Decimal:
        return self.expense - self.transfers_out - self.collection

    @property
    def real_net(self) -> Decimal:
        return self.real_income - self.real_expense

    @property
    def service(self) -> Decimal | None:
        """Оплачено по счетам сверх продаж — обслуживание (у Алисы оно в счёте, не в блюдах)."""
        if self.sales is None or self.bills_paid < self.sales:
            return None
        return self.bills_paid - self.sales

    @property
    def service_pct(self) -> Decimal | None:
        if self.service is None or self.sales is None:
            return None
        return percent(self.service, self.sales)

    def share(self, amount: Decimal) -> Decimal | None:
        """Доля статьи в реальных расходах."""
        return percent(amount, self.real_expense)


def _matches(name: str, keywords: tuple[str, ...]) -> bool:
    folded = name.casefold()
    return any(word in folded for word in keywords)


def _sum(items: tuple[Amount, ...], keywords: tuple[str, ...]) -> Decimal:
    return sum((i.amount for i in items if _matches(i.name, keywords)), ZERO)


def details_collection(details: CashboxDetails, config: CashboxConfig) -> Decimal:
    """Сколько в выгрузке «Расходы» — инкассация: деньги вывезли на счёт, это не расход."""
    return _sum(details.articles, config.collection_keywords)


def usable_details(report: CashboxReport, details: CashboxDetails | None) -> bool:
    """Подходят ли «Расходы» к этому отчёту: это расходы и период тот же."""
    if details is None or details.direction is not Direction.OUT:
        return False
    return (details.meta.date_from, details.meta.date_to) == (
        report.meta.date_from,
        report.meta.date_to,
    )


def build_cashbox_summary(
    report: CashboxReport,
    config: SummaryConfig | None = None,
    details: CashboxDetails | None = None,
) -> CashboxSummary:
    cfg: CashboxConfig = (config or SummaryConfig()).cashbox
    transfers_in = _sum(
        tuple(t for t in report.types if _matches(t.name, cfg.income_type_keywords)),
        cfg.transfer_keywords,
    )
    transfers_out = _sum(
        tuple(t for t in report.types if not _matches(t.name, cfg.income_type_keywords)),
        cfg.transfer_keywords,
    )
    bills_paid = _sum(report.types, cfg.bills_keywords)
    total_dept = next(
        (d for d in report.departments if _matches(d.name, cfg.all_departments_keywords)), None
    )
    departments = tuple(d for d in report.departments if d is not total_dept)

    issues: list[CashboxIssue] = []
    use_details = usable_details(report, details)
    if use_details and details is not None:
        diff = details.total - (report.expense - transfers_out)
        if abs(diff) > TOLERANCE:
            issues.append(CashboxIssue(CashboxIssueKind.DETAILS_MISMATCH, diff))
            use_details = False
    source = details.articles if use_details and details is not None else report.expense_articles
    collection = _sum(source, cfg.collection_keywords)
    expenses = tuple(
        sorted(
            (a for a in source if not _matches(a.name, cfg.collection_keywords) and a.amount),
            key=lambda a: (-a.amount, a.name),
        )
    )

    summary = CashboxSummary(
        meta=report.meta,
        opening=report.opening,
        income=report.income,
        expense=report.expense,
        closing=report.closing,
        transfers_in=transfers_in,
        transfers_out=transfers_out,
        collection=collection,
        bills_paid=bills_paid,
        sales=total_dept.amount if total_dept else None,
        departments=departments,
        expenses=expenses,
        articles_include_transfers=not use_details and transfers_out > ZERO,
        issues=(),
        types=report.types,
        config=cfg,
    )
    if summary.balance_ok is False and summary.expected_closing is not None:
        assert summary.closing is not None
        issues.insert(
            0,
            CashboxIssue(
                CashboxIssueKind.BALANCE_MISMATCH, summary.closing - summary.expected_closing
            ),
        )
    if summary.closing is not None and summary.closing < ZERO:
        issues.append(CashboxIssue(CashboxIssueKind.NEGATIVE_CLOSING, summary.closing))
    return replace(summary, issues=tuple(issues))


def describe_type(summary: CashboxSummary, name: str) -> str:
    """Как тип операции учтён в «реально пришло / ушло»."""
    cfg = summary.config
    income = _matches(name, cfg.income_type_keywords)
    if _matches(name, cfg.transfer_keywords):
        return "перевод между кассами — не считаем"
    if _matches(name, cfg.bills_keywords):
        return "приход: оплата счетов"
    return "приход" if income else "расход"
