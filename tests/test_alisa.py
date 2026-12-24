"""NEON Alisa: «Отчет по блюдам» и «Блюда» — разбор файлов и склейка с меню.

Суммы в синтетических файлах посчитаны вручную — см. комментарий к ALISA_DISHES.
"""

from __future__ import annotations

import io

import pytest
from openpyxl import Workbook

from resto_analytics.config import ChecksConfig, SummaryConfig
from resto_analytics.domain.menu import Menu, fold_name
from resto_analytics.domain.models import ReportMeta, SalesReport
from resto_analytics.parsing import ParseError, parse_report
from resto_analytics.parsing.alisa import (
    MENU_FORMAT_ID,
    NO_CATEGORY,
    SALES_FORMAT_ID,
    parse_menu_rows,
    parse_sales_rows,
)
from resto_analytics.parsing.common import iter_sheets
from resto_analytics.reports.group_summary import build_group_summary
from resto_analytics.reports.menu_join import (
    DEFAULT_POINT,
    NO_WAREHOUSE,
    NOT_IN_MENU,
    apply_menu,
    needs_menu,
    needs_menu_summary,
    short_warehouse,
)
from tests.factories import (
    ALISA_DISHES,
    AlisaDish,
    AlisaMenuItem,
    make_alisa_menu_xlsx,
    make_alisa_sales_xlsx,
)


def rows_of(data: bytes) -> tuple[tuple[object, ...], ...]:
    return next(iter_sheets(data)).rows


def sales(data: bytes | None = None) -> SalesReport:
    report = parse_sales_rows(rows_of(data or make_alisa_sales_xlsx()), "Sheet1")
    assert report is not None
    return report


def menu(data: bytes | None = None) -> Menu:
    result = parse_menu_rows(rows_of(data or make_alisa_menu_xlsx()), "Sheet1")
    assert result is not None
    return result


def sheet_with(*rows: list[object]) -> bytes:
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    for row in rows:
        ws.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# ---------- «Отчет по блюдам» ----------


def test_sales_report_is_read() -> None:
    report = sales()
    assert report.meta.source_format == SALES_FORMAT_ID
    assert report.meta.system == "NEON Alisa"
    assert report.meta.title == "Отчет по блюдам"
    assert (report.meta.date_from, report.meta.date_to) == (None, None)  # Алиса не пишет период
    assert len(report.lines) == len(ALISA_DISHES)
    first = report.lines[0]
    assert (first.item, first.quantity, first.revenue, first.cost) == (
        "пиво светлое 0,5",  # лишние пробелы убраны
        100,
        150_000,
        50_000,
    )
    assert first.category == first.group == NO_CATEGORY
    assert first.discount == 0
    assert first.row_number == 6


def test_sales_totals_from_file() -> None:
    totals = sales().file_totals
    assert totals is not None
    assert (totals.revenue, totals.cost) == (345_500, 91_500)


def test_without_total_row() -> None:
    assert sales(make_alisa_sales_xlsx(total=False)).file_totals is None


def test_empty_dishes_are_skipped() -> None:
    report = sales(make_alisa_sales_xlsx([*ALISA_DISHES, AlisaDish("Пусто", 0, 0, 0)]))
    assert "Пусто" not in [line.item for line in report.lines]


def test_text_in_money_column_names_the_cell() -> None:
    data = sheet_with(
        ["Отчет по блюдам"],
        [None, "№", "Наименование", "Кол-во", "Отпускные", None, "Закупочные", None],
        [None, None, None, None, "Средняя цена", "Сумма", "Средняя цена", "Сумма"],
        [None, 1, "Чай", 1, 500, "пятьсот", 100, 100],
    )
    with pytest.raises(ParseError, match=r"Строка 4, столбец «Отпускные: Сумма»"):
        parse_sales_rows(rows_of(data))


@pytest.mark.parametrize(
    "rows",
    [
        [["Группа", "Выручка", "Себестоимость"], ["Бар", 1, 1]],  # не Алиса
        [  # шапка есть, «Суммы» под группами нет
            [None, "№", "Наименование", "Кол-во", "Отпускные", "Закупочные"],
            [None, None, None, None, "Цена", "Цена"],
        ],
    ],
)
def test_sales_parser_refuses_other_tables(rows: list[list[object]]) -> None:
    assert parse_sales_rows(rows) is None


def test_empty_dish_report_says_so() -> None:
    """День без продаж: это «Отчет по блюдам», только пустой — а не «не узнал файл»."""
    header = [
        [None, "№", "Наименование", "Кол-во", "Отпускные", None, "Закупочные", None],
        [None, None, None, None, "Цена", "Сумма", "Цена", "Сумма"],
    ]
    with pytest.raises(ParseError, match="нет ни одной продажи"):
        parse_sales_rows(header)
    with pytest.raises(ParseError, match="нет ни одной продажи"):
        parse_report(make_alisa_sales_xlsx((AlisaDish("Чай", 0, 0, 0),)))


# ---------- «Блюда» ----------


def test_menu_is_read() -> None:
    m = menu()
    assert m.meta.source_format == MENU_FORMAT_ID
    assert m.meta.title == "Блюда"  # время выгрузки — не часть названия
    assert len(m.items) == 8
    beer = m.items[0]
    assert (beer.name, beer.category, beer.warehouse, beer.price) == (
        "Пиво светлое 0,5",
        "ПИВО",
        "Склад Бар",
        1_500,
    )
    assert beer.cost == 500  # столбец «Cебестоимость» с латинской C
    assert m.warehouses == ("Склад Бар", "Склад Кухня")
    assert m.categories[:3] == ("ПИВО", "КАЛЬЯНЫ", "НА УГЛЯХ")


def test_menu_lookup_ignores_case_and_spaces() -> None:
    m = menu()
    assert m.by_name[fold_name("  пиво   СВЕТЛОЕ 0,5 ")].category == "ПИВО"
    assert m.by_name["соус сырный"].category == "СОУСЫ"  # дубль — берём первый
    assert m.ambiguous == ("соус сырный",)


def test_menu_parser_refuses_sales_report() -> None:
    assert parse_menu_rows(rows_of(make_alisa_sales_xlsx())) is None
    assert parse_sales_rows(rows_of(make_alisa_menu_xlsx())) is None


def test_menu_without_items_is_not_a_menu() -> None:
    head = [None, "№", "Наименование", "Цена", "Категория", "Склад списания"]
    assert parse_menu_rows([head, [None, None, "Итого", 0]]) is None
    assert parse_menu_rows([["Наименование", "Категория"], ["Чай", "Бар"]]) is None  # без склада


# ---------- склейка с меню ----------


def test_short_warehouse() -> None:
    assert short_warehouse("Склад Бар") == "Бар"
    assert short_warehouse("склад кухня") == "Кухня"
    assert short_warehouse("Бар") == "Бар"
    assert short_warehouse("Склад") == "Склад"


def test_apply_menu_sets_category_warehouse_and_point() -> None:
    joined = apply_menu(sales(), menu())
    by_item = {line.item: line for line in joined.report.lines}
    beer = by_item["пиво светлое 0,5"]
    assert (beer.category, beer.group, beer.warehouse, beer.point) == (
        "ПИВО",
        "ПИВО",
        "Бар",
        DEFAULT_POINT,
    )
    assert by_item["Шашлык из курицы"].warehouse == "Кухня"
    gift = by_item["Подарочный сертификат"]
    assert (gift.category, gift.warehouse) == (NOT_IN_MENU, NO_WAREHOUSE)
    assert joined.missing == ("Подарочный сертификат",)
    assert joined.report.meta.warehouses == ("Бар", "Кухня", NO_WAREHOUSE)


def test_point_name_can_be_given() -> None:
    assert apply_menu(sales(), menu(), point="Яблоня").report.lines[0].point == "Яблоня"
    named = sales()
    named = SalesReport(
        meta=ReportMeta(title="x", source_format=SALES_FORMAT_ID, restaurant="Сад"),
        lines=named.lines,
    )
    assert apply_menu(named, menu()).report.lines[0].point == "Сад"


def test_needs_menu_only_for_alisa_without_categories() -> None:
    raw = sales()
    assert needs_menu(raw)
    assert not needs_menu(apply_menu(raw, menu()).report)
    iiko = SalesReport(meta=ReportMeta(title="x", source_format="iiko_sales"), lines=raw.lines)
    assert not needs_menu(iiko)


def test_summary_by_category_with_bar_and_kitchen() -> None:
    summary = build_group_summary(apply_menu(sales(), menu()).report)
    groups = {g.name: (g.sales, g.cost) for g in summary.groups}
    assert groups["ПИВО"] == (150_000, 50_000)
    assert groups["СОУСЫ"] == (2_500, 500)
    assert groups[NOT_IN_MENU] == (5_000, 0)
    assert summary.total.sales == 345_500
    assert summary.reconciliation is not None
    assert summary.reconciliation.ok

    assert len(summary.points) == 1
    point = summary.points[0]
    assert point.name == DEFAULT_POINT
    parts = {w.name: (w.sales, w.cost) for w in point.warehouses}
    assert parts == {"Бар": (248_000, 56_000), "Кухня": (92_500, 35_500), NO_WAREHOUSE: (5_000, 0)}
    assert not needs_menu_summary(summary)


def test_summary_without_menu_is_one_group() -> None:
    summary = build_group_summary(sales())
    assert [g.name for g in summary.groups] == [NO_CATEGORY]
    assert summary.points == ()
    assert needs_menu_summary(summary)
    zero_cost = {i.item for i in summary.issues}
    assert "Подарочный сертификат" in zero_cost
    assert "Кальян классический" not in zero_cost  # по названию: так задумано


def test_menu_item_with_empty_category_or_warehouse() -> None:
    m = menu(make_alisa_menu_xlsx([AlisaMenuItem("Салат овощной", "", "")]))
    line = next(x for x in apply_menu(sales(), m).report.lines if x.item == "Салат овощной")
    assert (line.category, line.warehouse) == (NO_CATEGORY, NO_WAREHOUSE)


def test_zero_cost_is_fine_where_the_owner_said_so() -> None:
    joined = apply_menu(sales(), menu()).report
    flagged = {i.item for i in build_group_summary(joined).issues}
    assert "Кальян классический" not in flagged  # категория КАЛЬЯНЫ в zero_cost_ok по умолчанию
    assert "Подарочный сертификат" in flagged

    strict = SummaryConfig(checks=ChecksConfig(zero_cost_ok=(), zero_cost_ok_in_name=()))
    assert "Кальян классический" in {i.item for i in build_group_summary(joined, strict).issues}

    by_item = SummaryConfig(
        checks=ChecksConfig(zero_cost_ok=("подарочный сертификат",), zero_cost_ok_in_name=())
    )
    flagged = {i.item for i in build_group_summary(joined, by_item).issues}
    assert flagged == {"Кальян классический"}


def test_zero_cost_by_dish_name_without_menu() -> None:
    """Без «Блюд» категорий нет — кальяны узнаём по названию, остальное по-прежнему ловим."""
    report = sales(
        make_alisa_sales_xlsx(
            [
                *ALISA_DISHES,
                AlisaDish("Замена шиши", 3, 6_000, 0),
                AlisaDish("Шиш-кебаб", 2, 4_000, 0),
            ]
        )
    )
    flagged = {i.item for i in build_group_summary(report).issues}
    assert "Кальян классический" not in flagged
    assert "Замена шиши" not in flagged
    assert "Шиш-кебаб" in flagged  # «шиш» — не «шиши»: шашлык без себестоимости — ошибка
    assert "Подарочный сертификат" in flagged
