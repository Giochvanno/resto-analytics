"""Точка входа в ядро для любых интерфейсов: веб, CLI, Telegram-бот, потом iiko API.

Интерфейсы не знают про openpyxl и правила расчёта — они только передают байты файла
и настройки и получают готовую сводку или .xlsx.

Отчёты бывают разных видов: продажи (по группам и точкам) и движение денег (ДДС).
Из iiko или NEON Alisa — для сводки неважно: парсеры приводят их к одним моделям.
analyze() сам узнаёт вид и возвращает нужную сводку; summarize() и summarize_cashflow() —
для мест, где нужен строго один вид (например, отдельные адреса API).
"""

from __future__ import annotations

from dataclasses import dataclass

from resto_analytics.config import SummaryConfig
from resto_analytics.domain.cashbox import CashboxDetails, CashboxReport
from resto_analytics.domain.cashflow import CashFlowReport
from resto_analytics.domain.menu import Menu
from resto_analytics.export.cashbox_excel import cashbox_filename, write_cashbox_xlsx
from resto_analytics.export.cashflow_excel import cashflow_filename, write_cashflow_xlsx
from resto_analytics.export.excel import ExcelOptions, summary_filename, write_summary_xlsx
from resto_analytics.parsing.errors import ParseError
from resto_analytics.parsing.registry import AnyReport, parse_report
from resto_analytics.reports.cashbox import CashboxSummary, build_cashbox_summary
from resto_analytics.reports.cashflow import CashFlowSummary, build_cashflow_summary
from resto_analytics.reports.group_summary import SalesSummary, build_group_summary
from resto_analytics.reports.menu_join import apply_menu, needs_menu

AnySummary = SalesSummary | CashFlowSummary | CashboxSummary

NOT_SALES = (
    "Это «Отчет о движении денежных средств», а не отчёт о продажах. "
    "Его сводка — по адресу /api/v1/cash-flow или в Telegram-боте."
)
MENU_ONLY = (
    "Это список блюд NEON Alisa (раздел «Блюда»), а не отчёт. Он нужен вместе "
    "с «Отчетом по блюдам»: из него берутся категории, бар и кухня."
)
NOT_MENU = "Это не список блюд NEON Alisa. Нужна выгрузка «Блюда → Блюда → Экспорт → Excel»."
CASHBOX_HERE = (
    "Это «Отчет по кассе» NEON Alisa. Его сводка — в Telegram-боте "
    "или в командной строке: resto-analytics summary файл.xlsx."
)
DETAILS_ONLY = (
    "Это расшифровка блока «Расходы» или «Приходы» из отчёта по кассе NEON Alisa. "
    "Она дополняет сам «Отчет по кассе» — пришлите его за тот же период."
)
NOT_DETAILS = (
    "Это не расшифровка расходов NEON Alisa. Нужна выгрузка блока «Расходы» "
    "со страницы «Касса → Отчет по кассе» (кнопка «Экспорт» над блоком)."
)
NOT_CASHFLOW = (
    "Это отчёт о продажах, а не о движении денежных средств. "
    "Его сводка — по адресу /api/v1/sales-summary."
)


class WrongReportError(ParseError):
    """Файл прочитан, но это другой вид отчёта."""


def build_summary(
    report: AnyReport,
    config: SummaryConfig | None = None,
    menu: Menu | None = None,
    details: CashboxDetails | None = None,
) -> AnySummary:
    if isinstance(report, CashFlowReport):
        return build_cashflow_summary(report, config)
    if isinstance(report, CashboxReport):
        return build_cashbox_summary(report, config, details)
    if menu is not None and needs_menu(report):
        report = apply_menu(report, menu).report
    return build_group_summary(report, config)


def read_menu(data: bytes) -> Menu:
    """Список блюд NEON Alisa. Бросает ParseError, если файл — что-то другое."""
    document = parse_report(data)
    if not isinstance(document, Menu):
        raise WrongReportError(NOT_MENU)
    return document


def read_details(data: bytes) -> CashboxDetails:
    """Расшифровка «Расходы» NEON Alisa. Бросает ParseError, если файл — что-то другое."""
    document = parse_report(data)
    if not isinstance(document, CashboxDetails):
        raise WrongReportError(NOT_DETAILS)
    return document


def analyze(
    data: bytes,
    config: SummaryConfig | None = None,
    menu: Menu | None = None,
    details: CashboxDetails | None = None,
) -> AnySummary:
    """Байты .xlsx (вид и формат определяются сами) → сводка. Бросает ParseError.

    menu — список блюд NEON Alisa: из него «Отчет по блюдам» получает категории и склады.
    details — «Расходы» NEON Alisa: точные статьи для «Отчета по кассе».
    """
    document = parse_report(data)
    if isinstance(document, Menu):
        raise WrongReportError(MENU_ONLY)
    if isinstance(document, CashboxDetails):
        raise WrongReportError(DETAILS_ONLY)
    return build_summary(document, config, menu, details)


def summarize(
    data: bytes, config: SummaryConfig | None = None, menu: Menu | None = None
) -> SalesSummary:
    """Только продажи. Для ДДС бросает WrongReportError с подсказкой, куда его отправить."""
    summary = analyze(data, config, menu)
    if isinstance(summary, CashboxSummary):
        raise WrongReportError(CASHBOX_HERE)
    if not isinstance(summary, SalesSummary):
        raise WrongReportError(NOT_SALES)
    return summary


def summarize_cashflow(data: bytes, config: SummaryConfig | None = None) -> CashFlowSummary:
    summary = analyze(data, config)
    if isinstance(summary, CashboxSummary):
        raise WrongReportError(CASHBOX_HERE)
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
    if isinstance(summary, CashboxSummary):
        return ExcelResult(summary, cashbox_filename(summary), write_cashbox_xlsx(summary))
    return ExcelResult(summary, summary_filename(summary), write_summary_xlsx(summary, options))


def summarize_to_excel(
    data: bytes,
    config: SummaryConfig | None = None,
    options: ExcelOptions | None = None,
    menu: Menu | None = None,
) -> ExcelResult:
    return to_excel(summarize(data, config, menu), options)


def cashflow_to_excel(
    data: bytes,
    config: SummaryConfig | None = None,
    options: ExcelOptions | None = None,
) -> ExcelResult:
    return to_excel(summarize_cashflow(data, config), options)
