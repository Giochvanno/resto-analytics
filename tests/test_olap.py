"""Чтение сводного OLAP-отчёта по складам и выбор формата файла."""

from datetime import date
from decimal import Decimal

import pytest

from resto_analytics.parsing import KNOWN_FORMATS, ParseError, iiko_olap, iiko_sales, parse_report
from resto_analytics.parsing.common import iter_sheets
from tests.factories import IIKO_COLUMNS, SAMPLE_LINES, make_iiko_xlsx, make_olap_xlsx


def olap_rows(data: bytes) -> tuple[tuple[object, ...], ...]:
    return next(iter_sheets(data)).rows


def test_meta() -> None:
    meta = parse_report(make_olap_xlsx()).meta
    assert meta.source_format == "iiko_olap"
    assert meta.title == "OLAP Отчет по продажам"
    assert meta.restaurant == "Тестовая сеть"
    assert (meta.date_from, meta.date_to) == (date(2026, 12, 1), date(2026, 12, 31))
    assert meta.warehouses == (
        "Центр бар",
        "Центр Кухня",
        "Абайская Кухня",
        "Абойская бар",  # двойной пробел из iiko убран
        "Вокзал бар",
        "Вокзал кухня",
        "Киоск 24",
    )  # блок «Итого» — не склад


def test_lines_are_category_times_warehouse() -> None:
    report = parse_report(make_olap_xlsx())
    # 1 списание + 3 бургера + 4 напитка + 3 шаурмы; пустые клетки пропущены
    assert len(report.lines) == 11
    burger = next(ln for ln in report.lines if ln.item == "Бургеры · Абайская Кухня")
    assert (burger.category, burger.warehouse) == ("Бургеры", "Абайская Кухня")
    assert (burger.revenue, burger.cost) == (Decimal(60000), Decimal(33000))
    assert burger.discount == 0  # в OLAP нет обслуживания
    assert burger.quantity == 0  # и нет количества
    assert burger.row_number == 8


def test_row_without_category() -> None:
    report = parse_report(make_olap_xlsx())
    writeoff = report.lines[0]
    assert writeoff.category == "Без категории"
    assert (writeoff.revenue, writeoff.cost) == (Decimal(0), Decimal(5000))


def test_totals_come_from_total_block_and_reconcile() -> None:
    report = parse_report(make_olap_xlsx())
    assert report.file_totals is not None
    assert (report.file_totals.revenue, report.file_totals.cost) == (410000, 254500)
    assert sum(ln.revenue for ln in report.lines) == report.file_totals.revenue
    assert sum(ln.cost for ln in report.lines) == report.file_totals.cost


def test_without_total_block_totals_are_summed() -> None:
    report = parse_report(make_olap_xlsx(with_total_block=False))
    assert report.file_totals is not None
    assert report.file_totals.revenue == 410000


def test_without_total_row() -> None:
    report = parse_report(make_olap_xlsx(with_total_row=False, trailing_notes=False))
    assert report.file_totals is None
    assert len(report.lines) == 11


def test_notes_below_total_are_ignored() -> None:
    """В настоящих файлах под «Итого» бывают ручные расчёты «точка: бар/кухня»."""
    with_notes = parse_report(make_olap_xlsx(trailing_notes=True))
    without = parse_report(make_olap_xlsx(trailing_notes=False))
    assert with_notes.lines == without.lines


def test_bad_number_names_row_and_warehouse() -> None:
    data = make_olap_xlsx(cell_override=("Шаурма", "Киоск 24", "много"))
    with pytest.raises(ParseError, match=r"Строка 10, «Киоск 24», столбец «Сумма»"):
        parse_report(data)


def test_needs_at_least_two_warehouse_blocks() -> None:
    rows = (
        ("Склад А",),
        ("Категория блюда", "Сумма со скидкой, тг", "Себестоимость, тг"),
        ("Бургеры", 100, 50),
    )
    assert iiko_olap.parse_rows(rows) is None


def test_table_without_numbers_is_not_a_report() -> None:
    rows = olap_rows(make_olap_xlsx({"Бургеры": {}}, with_total_row=False, trailing_notes=False))
    assert iiko_olap.parse_rows(rows) is None


def test_header_without_warehouse_names_is_not_a_report() -> None:
    rows = (
        ("Категория блюда", "Сумма со скидкой, тг", "Себестоимость, тг", "Сумма со скидкой, тг",
         "Себестоимость, тг"),
        ("Бургеры", 100, 50, 200, 80),
    )  # fmt: skip
    assert iiko_olap.parse_rows(rows) is None


# ---------- выбор формата ----------


def test_flat_report_is_still_read_as_flat() -> None:
    report = parse_report(make_iiko_xlsx(SAMPLE_LINES))
    assert report.meta.source_format == "iiko_sales"
    assert all(ln.warehouse == "" for ln in report.lines)


def test_flat_parser_refuses_pivot_table() -> None:
    """В OLAP «Сумма со скидкой» повторяется у каждого склада. Плоский парсер не должен
    молча взять первый столбец и потерять остальные склады."""
    assert iiko_sales.parse_rows(olap_rows(make_olap_xlsx())) is None


def test_unknown_format_lists_what_is_supported() -> None:
    data = make_iiko_xlsx([], columns=["Группа", "Количество"])
    with pytest.raises(ParseError) as exc:
        parse_report(data)
    message = str(exc.value)
    assert message.startswith("Не узнал формат отчёта.")
    for fmt in KNOWN_FORMATS:
        assert fmt.title in message


def test_broken_file_is_reported_by_registry_too() -> None:
    with pytest.raises(ParseError, match="как Excel"):
        parse_report(b"not excel")


# ---------- синонимы столбцов ----------


def test_synonyms_from_other_iiko_reports() -> None:
    data = make_iiko_xlsx(
        SAMPLE_LINES,
        rename={
            "Категория": "Категория блюда",
            "Группа": "Группа блюда",
            "Выручка, тг.": "Сумма со скидкой, тг",
            "Выручка без вычета скидок, тг.": "Сумма без скидки, тг",
        },
    )
    report = parse_report(data)
    tea = report.lines[0]
    assert (tea.group, tea.category) == ("Горячие напитки", "Бар")
    assert tea.revenue == Decimal(7590)
    assert tea.revenue_gross == Decimal(6900)


def test_report_without_discount_column_has_no_service() -> None:
    """Как декабрьский «Отчет о продажах»: нет «Группы» и «Суммы скидок», есть «Наценка, %»."""
    cols = [c for c in IIKO_COLUMNS if c not in {"Группа", "Сумма скидок, тг."}]
    report = parse_report(make_iiko_xlsx(SAMPLE_LINES, columns=cols))
    assert all(ln.discount == 0 for ln in report.lines)
    assert report.lines[0].group == "Бар"  # без «Группы» группой становится категория
