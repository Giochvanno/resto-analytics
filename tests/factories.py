"""Генератор синтетических выгрузок iiko для тестов.

Настоящие выгрузки с деньгами ресторана в репозиторий не кладём,
поэтому тестовый файл собирается здесь — с той же структурой, что у iiko:
три строки заголовка, шапка таблицы, объединённые ячейки «Сумма скидок» (H:I),
строки позиций и «Итого:».
"""

from __future__ import annotations

import io
import zipfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from decimal import Decimal
from itertools import zip_longest

from openpyxl import Workbook
from openpyxl.styles import Font
from openpyxl.worksheet.worksheet import Worksheet


@dataclass(frozen=True)
class Line:
    group: str
    category: str
    item: str
    qty: int
    price: Decimal | int
    unit_cost: Decimal | int
    service_pct: int = 10

    @property
    def revenue_gross(self) -> Decimal:
        return Decimal(self.qty) * Decimal(self.price)

    @property
    def discount(self) -> Decimal:
        # iiko пишет надбавку за обслуживание как отрицательную скидку
        return -(self.revenue_gross * self.service_pct / 100)

    @property
    def revenue(self) -> Decimal:
        return self.revenue_gross - self.discount

    @property
    def cost(self) -> Decimal:
        return Decimal(self.qty) * Decimal(self.unit_cost)

    @property
    def profit(self) -> Decimal:
        return self.revenue - self.cost


Getter = Callable[[Line], object]

IIKO_COLUMNS: dict[str, Getter] = {
    "Группа": lambda ln: ln.group,
    "Категория": lambda ln: ln.category,
    "Элемент номенклатуры": lambda ln: ln.item,
    "Количество": lambda ln: ln.qty,
    "Средняя цена без вычета скидок, тг.": lambda ln: float(ln.price),
    "Себес. за ед., тг.": lambda ln: float(ln.unit_cost),
    "Выручка без вычета скидок, тг.": lambda ln: float(ln.revenue_gross),
    "Сумма скидок, тг.": lambda ln: float(ln.discount),
    "Себестоимость, тг.": lambda ln: float(ln.cost),
    "Валовая прибыль, тг.": lambda ln: float(ln.profit),
    "Выручка, тг.": lambda ln: float(ln.revenue),
}
TOTAL_FIELDS: dict[str, Callable[[Sequence[Line]], object]] = {
    "Количество": lambda ls: sum(ln.qty for ln in ls),
    "Выручка без вычета скидок, тг.": lambda ls: float(sum(ln.revenue_gross for ln in ls)),
    "Сумма скидок, тг.": lambda ls: float(sum(ln.discount for ln in ls)),
    "Себестоимость, тг.": lambda ls: float(sum(ln.cost for ln in ls)),
    "Валовая прибыль, тг.": lambda ls: float(sum(ln.profit for ln in ls)),
    "Выручка, тг.": lambda ls: float(sum(ln.revenue for ln in ls)),
}

TITLE = "Отчет о продажах с 01.11.26 по 30.11.26"
WAREHOUSES = "Склад(ы): Бар склад Точка 2, Основной склад Точка 2, Кухня склад Точка 2"


def make_iiko_xlsx(
    lines: Sequence[Line],
    *,
    columns: Sequence[str] | None = None,
    with_meta: bool = True,
    with_total: bool = True,
    blank_repeated_groups: bool = False,
    total_override: dict[str, object] | None = None,
    leading_sheet: bool = False,
    cell_overrides: dict[tuple[int, str], object] | None = None,
    rename: dict[str, str] | None = None,
) -> bytes:
    """Собирает .xlsx как у iiko.

    columns — порядок/набор столбцов (по умолчанию как в iiko).
    blank_repeated_groups — как иногда делает iiko: группа пишется только в первой строке блока.
    cell_overrides — {(индекс строки позиции, столбец): значение} — чтобы подложить «кривые» данные.
    rename — другие названия столбцов в шапке, как в других отчётах iiko.
    """
    columns = list(columns or IIKO_COLUMNS)
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    if leading_sheet:
        ws.title = "Инфо"
        ws["A1"] = "Тут нет таблицы продаж"
        ws = wb.create_sheet("Отчет")
    else:
        ws.title = "Отчет о продажах"

    header_row = 1
    if with_meta:
        ws["A1"] = TITLE
        ws["A2"] = "За период: с 01.11.26 по 30.11.26 "
        ws["A3"] = WAREHOUSES
        ws.merge_cells("A3:H3")
        header_row = 4

    # Как в iiko: после «Суммы скидок» идёт объединённая пустая ячейка (H:I)
    layout: list[str | None] = []
    for name in columns:
        layout.append(name)
        if name == "Сумма скидок, тг.":
            layout.append(None)

    for col, name in enumerate(layout, start=1):
        if name is not None:
            ws.cell(row=header_row, column=col, value=(rename or {}).get(name, name))

    overrides = cell_overrides or {}
    previous_group = None
    for idx, line in enumerate(lines):
        row = header_row + 1 + idx
        for col, name in enumerate(layout, start=1):
            if name is None:
                continue
            value = IIKO_COLUMNS[name](line)
            if name == "Группа" and blank_repeated_groups and line.group == previous_group:
                value = None
            if (idx, name) in overrides:
                value = overrides[(idx, name)]
            ws.cell(row=row, column=col, value=value)
            if name == "Сумма скидок, тг.":
                ws.merge_cells(start_row=row, start_column=col, end_row=row, end_column=col + 1)
        previous_group = line.group

    if with_total:
        row = header_row + 1 + len(lines)
        item_col = (
            layout.index("Элемент номенклатуры") + 1 if "Элемент номенклатуры" in layout else 1
        )
        ws.cell(row=row, column=item_col, value="Итого: ")
        totals = {name: fn(lines) for name, fn in TOTAL_FIELDS.items()}
        totals.update(total_override or {})
        for col, name in enumerate(layout, start=1):
            if name in totals:
                ws.cell(row=row, column=col, value=totals[name])  # type: ignore[arg-type]

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# Набор позиций с заранее посчитанными вручную итогами (см. tests/test_group_summary.py)
SAMPLE_LINES: tuple[Line, ...] = (
    Line("Горячие напитки", "Бар", "Ташкентский чай", 10, 690, 65),
    Line("Горячие напитки", "Бар", "Чайник черного чая", 4, 600, 15),
    Line("Десерты", "Бар", "Пахлава", 5, 400, 240),
    Line("Куырдак", "Бар", "Куырдак", 4, 2300, 2050),
    Line("Лагман", "Бар", "Гуйру Лагман", 3, 990, 0),
    Line("Плов", "Плов", "Ханский плов", 6, 1990, 1115),
    Line("Плов", "Плов", "Ханский плов / агрегатор", 2, 2700, 534, service_pct=0),
    Line("Самса", "Самса", "Самса с мясом", 100, 350, 241),
    Line("Супы", "Супы", "Домашние пельмени (суп)", 2, 1600, 3),
    Line("Штрафы", "Штрафы", "Штраф 1000 тг", 1, 1000, 0, service_pct=0),
)


# ---------- OLAP-отчёт по складам ----------

OlapData = dict[str | None, dict[str, tuple[int, int]]]
"""Категория → склад → (сумма со скидкой, себестоимость)."""

OLAP_WAREHOUSES: tuple[tuple[str, int], ...] = (
    # (склад, ширина блока): у некоторых блоков iiko объединяет «Сумму» в две ячейки
    ("Центр бар", 4),
    ("Центр Кухня", 3),
    ("Абайская Кухня", 4),
    ("Абойская  бар", 3),  # опечатка и двойной пробел — как бывает в iiko
    ("Вокзал бар", 3),
    ("Вокзал кухня", 3),
    ("Киоск 24", 3),
)

# Итоги посчитаны вручную, см. tests/test_points.py
OLAP_SAMPLE: OlapData = {
    None: {"Центр Кухня": (0, 5000)},  # себестоимость без продаж (списание)
    "Бургеры": {"Центр Кухня": (100000, 50000), "Абайская Кухня": (60000, 33000),
                "Вокзал кухня": (40000, 20000)},
    "Напитки": {"Центр бар": (30000, 10000), "Абойская  бар": (20000, 8000),
                "Вокзал бар": (10000, 4000), "Киоск 24": (5000, 2000)},
    "Шаурма": {"Центр Кухня": (80000, 70000), "Абайская Кухня": (50000, 45000),
               "Киоск 24": (15000, 7500)},
}  # fmt: skip


def make_olap_xlsx(
    data: OlapData = OLAP_SAMPLE,
    *,
    with_total_block: bool = True,
    with_total_row: bool = True,
    trailing_notes: bool = True,
    cell_override: tuple[str | None, str, object] | None = None,
) -> bytes:
    """Сводный OLAP-отчёт iiko: категории × склады, у склада блок «Сумма / Себестоимость / Наценка».

    cell_override — (категория, склад, значение суммы), чтобы подложить «кривые» данные.
    """
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    blocks = _olap_header(ws, with_total_block=with_total_block)
    head_row = 6

    row = head_row + 1
    totals: dict[str, list[int]] = {name: [0, 0] for name, _, _ in blocks}
    for category, by_warehouse in data.items():
        ws.cell(row=row, column=1, value=category)
        sum_rev = sum_cost = 0
        for name, rev_col, cost_col in blocks:
            if name == "Итого":
                continue
            if name not in by_warehouse:
                continue
            revenue, cost = by_warehouse[name]
            value: object = revenue
            if cell_override and cell_override[:2] == (category, name):
                value = cell_override[2]
            ws.cell(row=row, column=rev_col, value=value)
            ws.cell(row=row, column=cost_col, value=cost)
            ws.cell(row=row, column=cost_col + 1, value=revenue - cost)
            totals[name][0] += revenue
            totals[name][1] += cost
            sum_rev += revenue
            sum_cost += cost
        if with_total_block:
            _, rev_col, cost_col = blocks[-1]
            ws.cell(row=row, column=rev_col, value=sum_rev)
            ws.cell(row=row, column=cost_col, value=sum_cost)
            totals["Итого"][0] += sum_rev
            totals["Итого"][1] += sum_cost
        row += 1

    if with_total_row:
        ws.cell(row=row, column=1, value="Итого")
        for name, rev_col, cost_col in blocks:
            ws.cell(row=row, column=rev_col, value=totals[name][0])
            ws.cell(row=row, column=cost_col, value=totals[name][1])
        row += 1
    if trailing_notes:
        # Как в настоящем файле: ниже таблицы кто-то посчитал руками
        ws.cell(row=row + 3, column=3, value="Центр")
        ws.cell(row=row + 3, column=4, value="выручка")
        ws.cell(row=row + 4, column=3, value="Бар")
        ws.cell(row=row + 4, column=4, value=30000)

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _olap_header(ws: Worksheet, *, with_total_block: bool) -> list[tuple[str, int, int]]:
    """Шапка OLAP: название, ресторан, период, строка складов и строка показателей.

    Возвращает блоки складов: (склад, столбец суммы, столбец себестоимости).
    """
    ws.title = "OLAP Отчет по продажам"
    ws["A1"] = "OLAP Отчет по продажам"
    ws["A2"] = "Название ресторана: Тестовая сеть"
    ws["A3"] = "Период: с 01.12.2026 по 31.12.2026"
    ws.cell(row=4, column=2, value="Со склада")
    names_row, head_row = 5, 6
    ws.cell(row=head_row, column=1, value="Категория блюда")
    blocks: list[tuple[str, int, int]] = []
    col = 2
    warehouses = [*OLAP_WAREHOUSES, *((("Итого", 3),) if with_total_block else ())]
    for name, width in warehouses:
        ws.cell(row=names_row, column=col, value=name)
        ws.cell(row=head_row, column=col, value="Сумма со скидкой, тг")
        cost_col = col + width - 2
        ws.cell(row=head_row, column=cost_col, value="Себестоимость, тг")
        ws.cell(row=head_row, column=cost_col + 1, value="Наценка, тг")
        if width == 4:
            ws.merge_cells(
                start_row=head_row, start_column=col, end_row=head_row, end_column=col + 1
            )
        blocks.append((name, col, cost_col))
        col += width
    return blocks


# ---------- «Отчет о движении денежных средств» ----------

CASH_ACCOUNTS = (
    "Касса зала",
    "Денежные средства, банк",
    "Каспи Парк",
    "ИП Поставщик",
    "Подотчёт",
    "Архив",
    "Недостача в кассе",
    "Главная касса",
)
CASH_OPENING = {
    "Касса зала": 10_000,
    "Денежные средства, банк": 500_000,
    "Каспи Парк": 20_000,
    "ИП Поставщик": -100_000,  # долг контрагенту — минус здесь нормален
    "Архив": 5_000,  # без движения
    "Недостача в кассе": -1_000,  # учётный счёт, не деньги
    "Главная касса": -7_000,  # минус на кассе — ошибка учёта
}


@dataclass(frozen=True)
class CashMove:
    article: str
    direction: str  # «Приход» или «Расход»
    amounts: dict[str, int]  # счёт → сумма (всегда положительная, знак ставит генератор)
    subarticle: str = ""


# Посчитано вручную (проверяется в tests/test_cashflow.py):
#   Касса зала   10 000 + 300 000 − 255 000 =  55 000
#   банк        500 000 +  50 000 − 240 000 = 310 000
#   Каспи Парк   20 000 + 200 000 −  43 000 = 177 000
#   Подотчёт          0 + 250 000 − 120 000 = 130 000
#   Итого       427 000 + 800 000 − 658 000 = 569 000
#   Реально: пришло 500 000 (выручка), ушло 358 000, переложили 300 000
CASH_MOVES = (
    CashMove(
        "Выручка", "Приход", {"Касса зала": 300_000, "Каспи Парк": 200_000, "Подотчёт": 250_000}
    ),
    CashMove("Выручка", "Расход", {"Касса зала": 250_000}),  # из кассы в подотчёт
    CashMove(
        "Оплата накладных", "Расход", {"Денежные средства, банк": 180_000, "Подотчёт": 120_000}
    ),
    CashMove("Аренда", "Приход", {"Денежные средства, банк": 10_000}),  # возврат
    CashMove("Аренда", "Расход", {"Денежные средства, банк": 60_000}),
    CashMove("Прочие расходы", "Расход", {"Касса зала": 5_000}),
    CashMove("Прочие расходы", "Расход", {"Каспи Парк": 3_000}, subarticle="Связь"),
    CashMove("Внутреннее перемещение", "Приход", {"Денежные средства, банк": 40_000}),
    CashMove("Внутреннее перемещение", "Расход", {"Каспи Парк": 40_000}),
)
CASH_TITLE = "Отчет о движении денежных средств"
CASH_PERIOD = "За период: с 01.12.2026 по 15.12.2026 "
_FIRST_ACCOUNT_COL = 8  # в iiko счета начинаются со столбца H


def make_cashflow_xlsx(
    moves: Sequence[CashMove] = CASH_MOVES,
    *,
    accounts: Sequence[str] = CASH_ACCOUNTS,
    opening: dict[str, int] | None = None,
    closing_override: dict[str, int] | None = None,
    article_total_override: dict[str, int] | None = None,
    closing_total_override: int | None = None,
    with_total_col: bool = True,
    notes_below: bool = False,
) -> bytes:
    """ДДС в разметке iiko: шапка, «Остаток на начало», строки статей с итогами,
    итог вида деятельности, «Остаток на конец». Итоги считаются из движений,
    а *_override портят их, чтобы проверить сверку."""
    opening = CASH_OPENING if opening is None else opening
    signed = [
        (m, {a: v if m.direction == "Приход" else -v for a, v in m.amounts.items()}) for m in moves
    ]
    closing = {a: opening.get(a, 0) for a in accounts}
    for _, amounts in signed:
        for account, value in amounts.items():
            closing[account] += value
    closing.update(closing_override or {})

    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.append([CASH_TITLE])
    ws.append([CASH_PERIOD])
    ws.append(["Подразделение", None, None, None, "Концепция"])
    ws.append([])
    ws.append(["Сумма", *[None] * (_FIRST_ACCOUNT_COL - 2), "Счет"])
    total_head = ["Итого"] if with_total_col else []
    ws.append(
        [
            "Тип статьи",
            "Статья ДДС 1-ого уровня",
            None,
            "Статья ДДС 2-ого уровня",
            "Статья ДДС 3-ого уровня",
            "Приход/Расход",
            None,
            *accounts,
            *total_head,
        ]
    )

    def put(head: list[object], values: dict[str, int], total: int | None = None) -> None:
        """head — столбцы A…F; счета начинаются с H, как в iiko."""
        lead = [*head, *[None] * (_FIRST_ACCOUNT_COL - 1 - len(head))]
        cells = [values.get(a) or None for a in accounts]
        tail = [sum(values.values()) if total is None else total] if with_total_col else []
        ws.append([*lead, *cells, *tail])

    put(["Остаток на начало"], dict(opening))
    activity: str | None = "Операционная деятельность"  # только в первой строке, как в iiko
    for article in dict.fromkeys(m.article for m, _ in signed):
        rows = [(m, a) for m, a in signed if m.article == article]
        article_sum: dict[str, int] = {}
        level1: str | None = article  # имя статьи — только в первой её строке
        for subarticle in dict.fromkeys(m.subarticle for m, _ in rows):
            sub_sum: dict[str, int] = {}
            level2: str | None = subarticle or None  # то же для подстатьи
            for move, amounts in (r for r in rows if r[0].subarticle == subarticle):
                put([activity, level1, None, level2, None, move.direction], amounts)
                activity = level1 = level2 = None
                for account, value in amounts.items():
                    sub_sum[account] = sub_sum.get(account, 0) + value
                    article_sum[account] = article_sum.get(account, 0) + value
            if subarticle:
                put([None, None, None, subarticle, None, None], sub_sum)
        override = (article_total_override or {}).get(article)
        put([None, article, None, None, None, None], article_sum, override)
    flows = {a: closing[a] - opening.get(a, 0) for a in accounts}
    put(["Операционная деятельность"], flows)
    put(["Остаток на конец"], closing, closing_total_override)
    if notes_below:
        ws.append([])
        ws.append(
            [None, None, None, None, None, None, None, "Остаток на начало", "смотреть сверху"]
        )
        ws.append(
            [None, None, None, None, None, None, None, "Ост начало+приход-расход=остат на конец"]
        )
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# ---------- NEON Alisa ----------


def break_styles(data: bytes) -> bytes:
    """Портит стили так же, как NEON Alisa: <u val="true"/>. Excel это прощает, openpyxl — нет."""
    src = zipfile.ZipFile(io.BytesIO(data))
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as dst:
        for item in src.infolist():
            content = src.read(item)
            if item.filename == "xl/styles.xml":
                assert b'<u val="single" />' in content
                content = content.replace(b'<u val="single" />', b'<u val="true"/>')
            dst.writestr(item, content)
    return out.getvalue()


@dataclass(frozen=True)
class AlisaDish:
    name: str
    quantity: int
    sales: int
    cost: int


# Посчитано вручную: продажи 345 500, себестоимость 91 500.
# По меню: бар (пиво, кальян, лимонад) 248 000 / 56 000; кухня (шашлык, салат, соус) 92 500 /
# 35 500; сертификата в меню нет — 5 000 / 0.
ALISA_DISHES = (
    AlisaDish("пиво  светлое 0,5", 100, 150_000, 50_000),  # регистр и пробелы — как бывает
    AlisaDish("Кальян классический", 10, 80_000, 0),
    AlisaDish("Шашлык из курицы", 20, 60_000, 25_000),
    AlisaDish("Салат овощной", 15, 30_000, 10_000),
    AlisaDish("Лимонад домашний", 12, 18_000, 6_000),
    AlisaDish("Соус сырный", 5, 2_500, 500),
    AlisaDish("Подарочный сертификат", 1, 5_000, 0),
)


def make_alisa_sales_xlsx(
    dishes: Sequence[AlisaDish] = ALISA_DISHES, *, broken: bool = True, total: bool = True
) -> bytes:
    """«Отчет по блюдам» в разметке NEON Alisa: заголовок в A3, шапка в две строки."""
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.append([])
    ws.append([])
    ws.append(["Отчет по блюдам"])
    ws["A3"].font = Font(underline="single")  # нужно, чтобы было что портить
    ws.append([None, "№", "Наименование", "Кол-во", "Отпускные", None, "Закупочные", None,
               "Наценка", None, "Средняя наценка", None])  # fmt: skip
    ws.append([None, None, None, None, "Средняя цена", "Сумма", "Средняя цена", "Сумма",
               "Средняя наценка", "Сумма", None, None])  # fmt: skip
    for n, d in enumerate(dishes, start=1):
        price = d.sales / d.quantity if d.quantity else 0
        unit_cost = d.cost / d.quantity if d.quantity else 0
        markup = round((d.sales - d.cost) / d.cost * 100, 2) if d.cost else None
        ws.append([None, n, d.name, d.quantity, price, d.sales, unit_cost, d.cost,
                   price - unit_cost, d.sales - d.cost, markup, None])  # fmt: skip
    if total:
        sales, cost = sum(d.sales for d in dishes), sum(d.cost for d in dishes)
        ws.append([None, None, "Итого", sum(d.quantity for d in dishes), None, sales, None, cost,
                   None, sales - cost, None, None])  # fmt: skip
    buf = io.BytesIO()
    wb.save(buf)
    return break_styles(buf.getvalue()) if broken else buf.getvalue()


@dataclass(frozen=True)
class AlisaMenuItem:
    name: str
    category: str
    warehouse: str
    price: int = 1_000
    cost: int = 300


ALISA_MENU = (
    AlisaMenuItem("Пиво светлое 0,5", "ПИВО", "Склад Бар", 1_500, 500),
    AlisaMenuItem("Кальян классический", "КАЛЬЯНЫ", "Склад Бар", 8_000, 0),
    AlisaMenuItem("Шашлык из курицы", "НА УГЛЯХ", "Склад Кухня", 3_000, 1_250),
    AlisaMenuItem("Салат овощной", "САЛАТЫ", "Склад Кухня", 2_000, 667),
    AlisaMenuItem("Лимонад домашний", "ЛИМОНАДЫ", "Склад Бар", 1_500, 500),
    AlisaMenuItem("Соус сырный", "СОУСЫ", "Склад Кухня", 500, 100),
    AlisaMenuItem("Соус сырный", "ПИЦЦА", "Склад Кухня", 500, 100),  # дубль в другой категории
    AlisaMenuItem("Чай чёрный", "ГОРЯЧИЕ НАПИТКИ", "Склад Бар", 800, 100),  # не продавался
)


def make_alisa_menu_xlsx(
    items: Sequence[AlisaMenuItem] = ALISA_MENU, *, broken: bool = True
) -> bytes:
    """Выгрузка «Блюда» NEON Alisa: время выгрузки в заголовке, латинская C в «Cебестоимость»."""
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.append([])
    ws.append(["Блюда  2026-12-23 23:44:28"])
    ws["A2"].font = Font(underline="single")
    ws.append([])
    ws.append([None, "№", "Наименование", "Цена", "Cебестоимость", "Наценка", "Наценка %",
               "Категория", "Склад списания"])  # fmt: skip
    for n, i in enumerate(items, start=1):
        ratio = round(i.price / i.cost, 2) if i.cost else 0
        ws.append([None, n, i.name, i.price, i.cost, i.price - i.cost, ratio, i.category,
                   i.warehouse])  # fmt: skip
    ws.append([None, None, "Итого", sum(i.price for i in items), sum(i.cost for i in items)])
    buf = io.BytesIO()
    wb.save(buf)
    return break_styles(buf.getvalue()) if broken else buf.getvalue()


# ---------- NEON Alisa: касса ----------

CASH_PERIOD_TITLE = "Отчет по кассе от: 01 ноября 2026 до: 30 ноября 2026"

# Посчитано вручную:
#   на начало 200 000 + приход 500 000 − расход 370 000 = на конец 330 000
#   переводы между кассами 100 000 (в приходе и в расходе), инкассация 80 000
#   реально: пришло 400 000, ушло 190 000, итог +210 000
#   по счетам 380 050 = продажи 345 500 + обслуживание 34 550 (10%)
#   в статьях главного отчёта перевод сидит в «Поставщик овощей» (160 000 = 60 000 + 100 000)
ALISA_CASH_TYPES = (
    ("Приход", 19_950),
    ("Приход из другой кассы", 100_000),
    ("Оплата счета", 380_050),
    ("Расход", 150_000),
    ("Перевод на другую кассу", 100_000),
    ("Оплата поставщику", 120_000),
)
ALISA_CASH_INCOMES = (
    ("Оплата счета", 380_050),
    ("Приход", 19_950),
    ("Приход из другой кассы", 100_000),
)
ALISA_CASH_EXPENSES = (
    ("Поставщик овощей", 160_000),
    ("Зарплата", 90_000),
    ("инкассация", 80_000),
    ("ком услуги", 40_000),
)
ALISA_CASH_DETAILS = (  # блок «Расходы» — без перевода между кассами
    ("Поставщик овощей", 60_000),
    ("Зарплата", 90_000),
    ("инкассация", 80_000),
    ("ком услуги", 40_000),
)
ALISA_DEPARTMENTS = (("Все отделы", 345_500), ("Кухня", 97_500), ("Бар", 248_000))


def _save(wb: Workbook, broken: bool) -> bytes:
    ws = wb.active
    assert ws is not None
    ws["A1"].font = Font(underline="single")
    buf = io.BytesIO()
    wb.save(buf)
    return break_styles(buf.getvalue()) if broken else buf.getvalue()


def make_alisa_cashbox_xlsx(
    *,
    title: str = CASH_PERIOD_TITLE,
    opening: int | None = 200_000,
    closing: int | None = 330_000,
    types: Sequence[tuple[str, int]] = ALISA_CASH_TYPES,
    incomes: Sequence[tuple[str, int]] = ALISA_CASH_INCOMES,
    expenses: Sequence[tuple[str, int]] = ALISA_CASH_EXPENSES,
    departments: Sequence[tuple[str, int]] = ALISA_DEPARTMENTS,
    broken: bool = True,
) -> bytes:
    """«Отчет по кассе» в разметке NEON Alisa."""
    income = sum(v for name, v in types if name.startswith(("Приход", "Оплата счета")))
    expense = sum(v for _, v in types) - income
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.append(["Касса"])
    ws.append([])
    ws.append([title])
    ws.append([])
    ws.append([])
    ws.append(["№", "Тип", "Наличные", "Безналичные", "Долг", "Не оплаченный", "Депозит", "Итого"])
    for n, (name, value) in enumerate(types, start=1):
        ws.append([n, name, value, 0, 0, 0, 0, value])
    ws.append([None, "Баланс", None, None, 0, 0, 0, income - expense])
    ws.append([])
    ws.append([])
    ws.append(["Приходы", None, None, None, "Расходы"])
    ws.append([income, None, None, None, expense])
    for left, right in zip_longest(incomes, expenses):
        head: list[object] = [None] * 8
        sub: list[object] = [None] * 8
        if left:
            head[0], head[2] = left
            sub[1], sub[2] = "Наличные", left[1]
        if right:
            head[4], head[6] = right
            sub[5], sub[6] = "Безналичные", right[1]
        ws.append(head)
        ws.append(sub)
    ws.append([])
    ws.append(["Отделы"])
    for name, value in departments:
        ws.append([name, None, value])
    ws.append([])
    ws.append(["Баланс дня: ", income - expense])
    if opening is not None:
        ws.append(["На начало дня: ", opening])
    ws.append(["Приходы: ", income])
    ws.append(["Расходы: ", expense])
    if closing is not None:
        ws.append(["На конец дня: ", closing])
    ws.append([])
    ws.append(["Долговые счета: ", 0])
    return _save(wb, broken)


def make_alisa_cash_details_xlsx(
    label: str = "Расходы",
    articles: Sequence[tuple[str, int]] = ALISA_CASH_DETAILS,
    *,
    title: str = CASH_PERIOD_TITLE,
    total: int | None = None,
    broken: bool = True,
) -> bytes:
    """Выгрузка блока «Расходы» (или «Приходы») со страницы отчёта по кассе."""
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.append([title])
    ws.append([])
    ws.append([])
    ws.append([label])
    ws.append([sum(v for _, v in articles) if total is None else total])
    for name, value in articles:
        ws.append([name, None, None, None, value])
        ws.append([None, "Безналичные", None, None, value])
        ws.append([None, None, "№", "Дата", "Сумма", "Описание"])
        ws.append([None, None, 1, "02 ноября 2026", value, "оплата"])
    return _save(wb, broken)
