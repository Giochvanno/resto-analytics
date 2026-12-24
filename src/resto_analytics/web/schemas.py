"""Схемы ответа API. Отдельно от доменных моделей, чтобы ядро не зависело от формата JSON."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Annotated

from pydantic import BaseModel, PlainSerializer

from resto_analytics.config import LastColumn, MarginBase, ServiceSource
from resto_analytics.domain.models import ReportMeta
from resto_analytics.export.excel import last_column_title, margin_base_label
from resto_analytics.reports.cashbox import CashboxSummary
from resto_analytics.reports.cashflow import AccountRow, ArticleRow, CashFlowSummary, CashIssueKind
from resto_analytics.reports.data_checks import DataIssue, Reconciliation
from resto_analytics.reports.group_summary import GroupRow, ItemRow, SalesSummary
from resto_analytics.reports.points import PointPart, PointRow

# Внутри — Decimal, наружу — число с двумя знаками: так удобнее и JS, и Telegram-боту.
Money = Annotated[Decimal, PlainSerializer(lambda v: float(round(v, 2)), return_type=float)]
Ratio = Annotated[
    Decimal | None,
    PlainSerializer(lambda v: None if v is None else float(round(v, 4)), return_type=float | None),
]


class ItemOut(BaseModel):
    name: str
    source_group: str
    quantity: Money
    sales_net: Money
    service: Money
    sales_total: Money
    sales: Money
    """Сумма, от которой считаются доход и коэффициент (см. settings.margin_base)."""
    cost: Money
    gross: Money
    coefficient: Ratio

    @classmethod
    def from_domain(cls, item: ItemRow) -> ItemOut:
        return cls(
            name=item.name,
            source_group=item.source_group,
            quantity=item.quantity,
            sales_net=item.sales_net,
            service=item.service,
            sales_total=item.sales_total,
            sales=item.sales,
            cost=item.cost,
            gross=item.gross,
            coefficient=item.coefficient,
        )


class GroupOut(BaseModel):
    name: str
    sales_net: Money
    service: Money
    sales_total: Money
    sales: Money
    """Сумма, от которой считаются доход, коэффициент и доля (см. settings.margin_base)."""
    cost: Money
    gross: Money
    coefficient: Ratio
    share: Ratio
    last_value: Ratio
    sources: list[str]
    items: list[ItemOut]

    @classmethod
    def from_domain(cls, row: GroupRow, summary: SalesSummary) -> GroupOut:
        return cls(
            name=row.name,
            sales_net=row.sales_net,
            service=row.service,
            sales_total=row.sales_total,
            sales=row.sales,
            cost=row.cost,
            gross=row.gross,
            coefficient=row.coefficient,
            share=row.share,
            last_value=summary.last_value(row),
            sources=list(row.sources),
            items=[ItemOut.from_domain(i) for i in row.items],
        )


class IssueOut(BaseModel):
    kind: str
    severity: str
    title: str
    hint: str
    item: str
    group: str
    sales: Money
    cost: Money
    coefficient: Ratio
    row_number: int

    @classmethod
    def from_domain(cls, issue: DataIssue) -> IssueOut:
        return cls(
            kind=issue.kind.value,
            severity=issue.kind.severity,
            title=issue.kind.label,
            hint=issue.kind.hint,
            item=issue.item,
            group=issue.group,
            sales=issue.sales,
            cost=issue.cost,
            coefficient=issue.coefficient,
            row_number=issue.row_number,
        )


class ReconciliationOut(BaseModel):
    ok: bool
    file_revenue: Money
    lines_revenue: Money
    file_cost: Money
    lines_cost: Money

    @classmethod
    def from_domain(cls, rec: Reconciliation) -> ReconciliationOut:
        return cls(
            ok=rec.ok,
            file_revenue=rec.file_revenue,
            lines_revenue=rec.lines_revenue,
            file_cost=rec.file_cost,
            lines_cost=rec.lines_cost,
        )


class PointPartOut(BaseModel):
    name: str
    sales: Money
    cost: Money
    gross: Money
    coefficient: Ratio

    @classmethod
    def from_domain(cls, part: PointPart) -> PointPartOut:
        return cls(
            name=part.name,
            sales=part.sales,
            cost=part.cost,
            gross=part.gross,
            coefficient=part.coefficient,
        )


class PointOut(PointPartOut):
    share: Ratio
    warehouses: list[PointPartOut]
    categories: list[PointPartOut]

    @classmethod
    def from_point(cls, point: PointRow) -> PointOut:
        return cls(
            name=point.name,
            sales=point.sales,
            cost=point.cost,
            gross=point.gross,
            coefficient=point.coefficient,
            share=point.share,
            warehouses=[PointPartOut.from_domain(w) for w in point.warehouses],
            categories=[PointPartOut.from_domain(c) for c in point.categories],
        )


class MetaOut(BaseModel):
    title: str
    restaurant: str
    source_format: str
    period: str
    date_from: date | None
    date_to: date | None
    warehouses: list[str]
    sheet_name: str


def _meta_out(meta: ReportMeta) -> MetaOut:
    return MetaOut(
        title=meta.title,
        restaurant=meta.restaurant,
        source_format=meta.source_format,
        period=meta.period_label,
        date_from=meta.date_from,
        date_to=meta.date_to,
        warehouses=list(meta.warehouses),
        sheet_name=meta.sheet_name,
    )


class SettingsOut(BaseModel):
    margin_base: MarginBase
    service_source: ServiceSource
    last_column: LastColumn


class SummaryOut(BaseModel):
    meta: MetaOut
    settings: SettingsOut
    margin_base_label: str
    """«продаж без обслуживания» — для подписи «доход считается от …»."""
    last_column_title: str
    groups: list[GroupOut]
    total: GroupOut
    issues: list[IssueOut]
    reconciliation: ReconciliationOut | None
    line_count: int
    excluded_lines: int
    points: list[PointOut]
    """Точки сети — только для OLAP-отчёта по складам, иначе пусто."""

    @classmethod
    def from_domain(cls, s: SalesSummary) -> SummaryOut:
        return cls(
            meta=_meta_out(s.meta),
            settings=SettingsOut(
                margin_base=s.config.margin_base,
                service_source=s.config.service_source,
                last_column=s.config.last_column,
            ),
            margin_base_label=margin_base_label(s),
            last_column_title=last_column_title(s),
            groups=[GroupOut.from_domain(g, s) for g in s.groups],
            total=GroupOut.from_domain(s.total, s),
            issues=[IssueOut.from_domain(i) for i in s.issues],
            reconciliation=(
                ReconciliationOut.from_domain(s.reconciliation) if s.reconciliation else None
            ),
            line_count=s.line_count,
            excluded_lines=s.excluded_lines,
            points=[PointOut.from_point(p) for p in s.points],
        )


class ErrorOut(BaseModel):
    detail: str


class HealthOut(BaseModel):
    status: str
    version: str


# ---------- движение денег ----------


class AccountOut(BaseModel):
    name: str
    opening: Money
    income: Money
    expense: Money
    """Положительное число: сколько ушло со счёта."""
    closing: Money
    expected_closing: Money
    """Начало + приход − расход. Если не равно closing — balance_ok=false."""
    balance_ok: bool
    is_money: bool
    """Касса, банк, Каспи — минус на таком счёте попадает в проверки."""
    moved: bool

    @classmethod
    def from_domain(cls, row: AccountRow) -> AccountOut:
        return cls(
            name=row.name,
            opening=row.opening,
            income=row.income,
            expense=row.expense,
            closing=row.closing,
            expected_closing=row.expected_closing,
            balance_ok=row.balance_ok,
            is_money=row.is_money,
            moved=row.moved,
        )


class ArticleOut(BaseModel):
    name: str
    activity: str
    income: Money
    expense: Money
    net: Money
    is_transfer: bool
    subarticles: list[ArticleOut]

    @classmethod
    def from_domain(cls, row: ArticleRow) -> ArticleOut:
        return cls(
            name=row.name,
            activity=row.activity,
            income=row.income,
            expense=row.expense,
            net=row.net,
            is_transfer=row.is_transfer,
            subarticles=[cls.from_domain(sub) for sub in row.subarticles],
        )


class CashIssueOut(BaseModel):
    kind: CashIssueKind
    label: str
    subject: str
    amount: Money
    hint: str


class CashFlowOut(BaseModel):
    meta: MetaOut
    balances_ok: bool
    """По всем счетам начало + приход − расход = конец."""
    total: AccountOut
    real_income: Money
    real_expense: Money
    """Без перемещений между своими счетами."""
    internal_volume: Money
    """Сколько переложили со счёта на счёт."""
    accounts: list[AccountOut]
    articles: list[ArticleOut]
    issues: list[CashIssueOut]

    @classmethod
    def from_domain(cls, s: CashFlowSummary) -> CashFlowOut:
        return cls(
            meta=_meta_out(s.meta),
            balances_ok=s.balances_ok,
            total=AccountOut.from_domain(s.total),
            real_income=s.real_income,
            real_expense=s.real_expense,
            internal_volume=s.internal_volume,
            accounts=[AccountOut.from_domain(a) for a in s.accounts],
            articles=[ArticleOut.from_domain(a) for a in s.articles],
            issues=[
                CashIssueOut(
                    kind=i.kind,
                    label=i.kind.label,
                    subject=i.subject,
                    amount=i.amount,
                    hint=i.kind.hint,
                )
                for i in s.issues
            ],
        )


# ---------- касса NEON Alisa ----------


class AmountOut(BaseModel):
    name: str
    amount: Money


class CashboxOut(BaseModel):
    meta: MetaOut
    opening: Money | None
    income: Money
    expense: Money
    closing: Money | None
    balance_ok: bool | None
    real_income: Money
    real_expense: Money
    """Без переводов между кассами и инкассации."""
    transfers: Money
    collection: Money
    bills_paid: Money
    sales: Money | None
    service: Money | None
    departments: list[AmountOut]
    expenses: list[AmountOut]
    articles_include_transfers: bool
    issues: list[str]

    @classmethod
    def from_domain(cls, s: CashboxSummary) -> CashboxOut:
        return cls(
            meta=_meta_out(s.meta),
            opening=s.opening,
            income=s.income,
            expense=s.expense,
            closing=s.closing,
            balance_ok=s.balance_ok,
            real_income=s.real_income,
            real_expense=s.real_expense,
            transfers=s.transfers_out,
            collection=s.collection,
            bills_paid=s.bills_paid,
            sales=s.sales,
            service=s.service,
            departments=[AmountOut(name=d.name, amount=d.amount) for d in s.departments],
            expenses=[AmountOut(name=a.name, amount=a.amount) for a in s.expenses],
            articles_include_transfers=s.articles_include_transfers,
            issues=[i.kind.label for i in s.issues],
        )
