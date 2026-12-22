"""Точка входа в ядро для любых интерфейсов: веб, CLI, Telegram-бот, потом iiko API.

Интерфейсы не знают про openpyxl и правила расчёта — они только передают байты файла
и настройки и получают готовую сводку или .xlsx.

Отчёты бывают разных видов: продажи (по группам и точкам) и движение денег (ДДС).
analyze() сам узнаёт вид и возвращает нужную сводку; summarize() и summarize_cashflow() —
для мест, где нужен строго один вид (например, отдельные адреса API).
"""

from __future__ import annotations

from dataclasses import dataclass

from resto_analytics.config import SummaryConfig
from resto_analytics.domain.cashflow import CashFlowReport
from resto_analytics.export.cashflow_excel import cashflow_filename, write_cashflow_xlsx
from resto_analytics.export.excel import ExcelOptions, summary_filename, write_summary_xlsx
from resto_analytics.parsing.errors import ParseError
from resto_analytics.parsing.registry import AnyReport, parse_report
from resto_analytics.reports.cashflow import CashFlowSummary, build_cashflow_summary
from resto_analytics.reports.group_summary import SalesSummary, build_group_summary

AnySummary = SalesSummary | CashFlowSummary

NOT_SALES = (
    "Это «Отчет о движении денежных средств», а не отчёт о продажах. "
    "Его сводка — по адресу /api/v1/cash-flow или в Telegram-боте."
)
NOT_CASHFLOW = (
    "Это отчёт о продажах, а не о движении денежных средств. "
    "Его сводка — по адресу /api/v1/sales-summary."
)


class WrongReportError(ParseError):
    """Файл прочитан, но это другой вид отчёта."""


def build_summary(report: AnyReport, config: SummaryConfig | None = None) -> AnySummary:
    if isinstance(report, CashFlowReport):
        return build_cashflow_summary(report, config)
    return build_group_summary(report, config)


def analyze(data: bytes, config: SummaryConfig | None = None) -> AnySummary:
    """Байты .xlsx из iiko (вид и формат определяются сами) → сводка. Бросает ParseError."""
    return build_summary(parse_report(data), config)


def summarize(data: bytes, config: SummaryConfig | None = None) -> SalesSummary:
    """Только продажи. Для ДДС бросает WrongReportError с подсказкой, куда его отправить."""
    summary = analyze(data, config)
    if not isinstance(summary, SalesSummary):
        raise WrongReportError(NOT_SALES)
    return summary


def summarize_cashflow(data: bytes, config: SummaryConfig | None = None) -> CashFlowSummary:
    summary = analyze(data, config)
    if not isinstance(summary, CashFlowSummary):
        raise WrongReportError(NOT_CASHFLOW)
    return summary


@dataclass(frozen=True, slots=True)
class ExcelResult:
    summary: AnySummary
    filename: str
    content: bytes


def to_excel(summary: AnySummary, options: ExcelOptions | None = None) -> ExcelResult:
    if isinstance(summary, CashFlowSummary):
        content = write_cashflow_xlsx(summary, options)
        return ExcelResult(summary, cashflow_filename(summary), content)
    return ExcelResult(summary, summary_filename(summary), write_summary_xlsx(summary, options))


def summarize_to_excel(
    data: bytes,
    config: SummaryConfig | None = None,
    options: ExcelOptions | None = None,
) -> ExcelResult:
    return to_excel(summarize(data, config), options)


def cashflow_to_excel(
    data: bytes,
    config: SummaryConfig | None = None,
    options: ExcelOptions | None = None,
) -> ExcelResult:
    return to_excel(summarize_cashflow(data, config), options)
