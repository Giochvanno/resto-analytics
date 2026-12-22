"""Склады → точки и сводка по точкам.

Итоги по OLAP_SAMPLE (tests/factories.py), посчитаны вручную:

    точка      склады                          продажи   себест.   коэф.   доля
    Центр      Центр Кухня 180 000 / 125 000   210 000   135 000   1,5556  51,22%
               Центр бар    30 000 /  10 000
    Абайская   Абайская Кухня 110 000 / 78 000 130 000  86 000   1,5116  31,71%
               Абойская бар  20 000 / 8 000    ← опечатка в iiko, склеено
    Вокзал     кухня 40 000 / 20 000, бар 10 000 / 4 000
                                                50 000    24 000   2,0833  12,20%
    Киоск 24   один склад, без «бар/кухня»     20 000     9 500   2,1053   4,88%
    Итого                                      410 000   254 500
"""

from decimal import Decimal

import pytest

from resto_analytics.config import SummaryConfig
from resto_analytics.domain.models import SalesReport
from resto_analytics.insights import build_overview
from resto_analytics.parsing import parse_report
from resto_analytics.reports.group_summary import SalesSummary, build_group_summary
from resto_analytics.reports.points import PointRow, base_name, resolve_points
from tests.factories import make_olap_xlsx


@pytest.fixture(scope="module")
def olap_report() -> SalesReport:
    return parse_report(make_olap_xlsx())


@pytest.fixture
def olap(olap_report: SalesReport) -> SalesSummary:
    return build_group_summary(olap_report, SummaryConfig(group_overrides={}))


def by_name(summary: SalesSummary) -> dict[str, PointRow]:
    return {p.name: p for p in summary.points}


# ---------- склад → точка ----------


@pytest.mark.parametrize(
    ("warehouse", "expected"),
    [
        ("Центр бар", "Центр"),
        ("Центр Кухня", "Центр"),
        ("  Парк   бар ", "Парк"),
        ("Киоск 24", "Киоск 24"),
        ("Бар", "Бар"),  # одно слово не обрезаем
        ("Север kitchen", "Север"),
    ],
)
def test_base_name(warehouse: str, expected: str) -> None:
    assert base_name(warehouse) == expected


def test_typo_is_merged_but_short_names_are_not() -> None:
    cfg = SummaryConfig()
    mapping = resolve_points(
        ["Тюльпанная кухня", "Тюльпаная  бар", "Ось бар", "Оса бар", "Север бар", "Совер кухня"],
        cfg,
    )
    assert mapping["Тюльпаная  бар"] == "Тюльпанная"  # первое написание побеждает
    assert mapping["Ось бар"] != mapping["Оса бар"]  # короче 5 букв — не опечатка
    assert mapping["Совер кухня"] == "Север"


def test_typo_merge_can_be_switched_off() -> None:
    cfg = SummaryConfig(merge_similar_points=False)
    mapping = resolve_points(["Тюльпанная кухня", "Тюльпаная бар"], cfg)
    assert set(mapping.values()) == {"Тюльпанная", "Тюльпаная"}


def test_manual_points_win() -> None:
    cfg = SummaryConfig(points={"Киоск 24": "Вокзал", "центр  бар": "Центральный"})
    mapping = resolve_points(["Центр бар", "Центр кухня", "Киоск 24", "Вокзал бар"], cfg)
    assert mapping == {
        "Центр бар": "Центральный",
        "Центр кухня": "Центр",
        "Киоск 24": "Вокзал",
        "Вокзал бар": "Вокзал",
    }


def test_different_lengths_and_same_name() -> None:
    mapping = resolve_points(["Абай бар", "Абайй кухня", "Абайская бар"], SummaryConfig())
    assert mapping["Абайй кухня"] == "Абай"  # лишняя буква — опечатка
    assert mapping["Абайская бар"] == "Абайская"  # отличается сильнее — другая точка


# ---------- сводка по точкам ----------


def test_points_order_and_totals(olap: SalesSummary) -> None:
    assert [p.name for p in olap.points] == ["Центр", "Абайская", "Вокзал", "Киоск 24"]
    centr = by_name(olap)["Центр"]
    assert (centr.sales, centr.cost, centr.gross) == (210000, 135000, 75000)
    assert round(centr.coefficient or 0, 4) == Decimal("1.5556")
    assert round(centr.share, 2) == Decimal("51.22")
    assert sum(p.share for p in olap.points) == pytest.approx(Decimal(100))
    assert sum(p.sales for p in olap.points) == olap.total.sales == 410000


def test_typo_warehouse_lands_in_its_point(olap: SalesSummary) -> None:
    abaya = by_name(olap)["Абайская"]
    assert [w.name for w in abaya.warehouses] == ["Абайская Кухня", "Абойская бар"]
    assert (abaya.sales, abaya.cost) == (130000, 86000)


def test_bar_and_kitchen_inside_point(olap: SalesSummary) -> None:
    """Точка → бар / кухня → коэффициент: то, что в сети часто считают вручную."""
    centr = by_name(olap)["Центр"]
    kitchen, bar = centr.warehouses
    assert (kitchen.name, kitchen.sales, kitchen.cost) == ("Центр Кухня", 180000, 125000)
    assert (bar.name, bar.sales, bar.cost) == ("Центр бар", 30000, 10000)
    assert bar.coefficient == Decimal(3)
    assert bar.gross == Decimal(20000)


def test_categories_inside_point(olap: SalesSummary) -> None:
    centr = by_name(olap)["Центр"]
    assert [(c.name, c.sales) for c in centr.categories] == [
        ("Бургеры", 100000),
        ("Шаурма", 80000),
        ("Напитки", 30000),
        ("Без категории", 0),
    ]
    assert centr.categories[-1].coefficient == 0  # списание: себестоимость без продаж


def test_point_without_cost_has_no_coefficient() -> None:
    report = parse_report(
        make_olap_xlsx({"Акции": {"Центр бар": (100, 0), "Абайская Кухня": (100, 50)}})
    )
    point = build_group_summary(report).points
    assert {p.name: p.coefficient for p in point}["Центр"] is None


def test_excluded_groups_leave_points_too(olap_report: SalesReport) -> None:
    cfg = SummaryConfig(group_overrides={}, exclude_groups=("Напитки",))
    points = by_name(build_group_summary(olap_report, cfg))
    assert points["Центр"].sales == 180000
    assert "Киоск 24" in points  # у киоска осталась шаурма
    # в баре «Абойская» продавались только напитки — склад пропал из точки
    assert [w.name for w in points["Абайская"].warehouses] == ["Абайская Кухня"]


def test_groups_are_categories_across_all_points(olap: SalesSummary) -> None:
    groups = {g.name: g for g in olap.groups}
    assert groups["Бургеры"].sales == 200000
    assert groups["Шаурма"].cost == 122500
    item = next(i for i in groups["Шаурма"].items if i.warehouse == "Киоск 24")
    assert item.name == "Шаурма · Киоск 24"


def test_olap_issues(olap: SalesSummary) -> None:
    assert [(i.item, round(i.coefficient or 0, 2)) for i in olap.issues] == [
        ("Шаурма · Центр Кухня", Decimal("1.14")),
        ("Шаурма · Абайская Кухня", Decimal("1.11")),
    ]


def test_reconciliation(olap: SalesSummary) -> None:
    assert olap.reconciliation is not None
    assert olap.reconciliation.ok


def test_flat_report_has_no_points(sample_report: SalesReport) -> None:
    assert build_group_summary(sample_report).points == ()


# ---------- обзор месяца ----------


def test_overview_points(olap: SalesSummary) -> None:
    ov = build_overview(olap)
    assert ov.restaurant == "Тестовая сеть"
    assert ov.point_count == 4
    assert [p.name for p in ov.top_points] == ["Центр", "Абайская", "Вокзал"]
    assert ov.best_point is not None
    assert ov.worst_point is not None
    assert (ov.best_point.name, ov.worst_point.name) == ("Киоск 24", "Абайская")


def test_overview_needs_two_comparable_points() -> None:
    report = parse_report(
        make_olap_xlsx({"Акции": {"Центр бар": (100, 50), "Центр Кухня": (100, 50)}})
    )
    ov = build_overview(build_group_summary(report))
    assert ov.point_count == 1
    assert ov.best_point is None
    assert ov.worst_point is None


def test_overview_of_flat_report(sample_report: SalesReport) -> None:
    ov = build_overview(build_group_summary(sample_report))
    assert (ov.point_count, ov.top_points, ov.restaurant) == (0, (), "")
