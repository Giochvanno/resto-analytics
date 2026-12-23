"""Чтение выгрузок iiko. Формат файла определяется сам: parse_report()."""

from resto_analytics.parsing.errors import ParseError
from resto_analytics.parsing.iiko_sales import parse_sales_report
from resto_analytics.parsing.registry import KNOWN_FORMATS, AnyDocument, AnyReport, parse_report

__all__ = [
    "KNOWN_FORMATS",
    "AnyDocument",
    "AnyReport",
    "ParseError",
    "parse_report",
    "parse_sales_report",
]
