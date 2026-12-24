"""Каждый экран бота — в рамках правил Telegram. Иначе в бою сообщение просто не дойдёт."""

from __future__ import annotations

from collections.abc import Callable, Sequence

import pytest
from aiogram.methods import AnswerCallbackQuery, SendDocument
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from resto_analytics.bot.app import create_dispatcher
from resto_analytics.config import SummaryConfig
from tests.factories import (
    ALISA_DISHES,
    SAMPLE_LINES,
    AlisaDish,
    AlisaMenuItem,
    make_alisa_cash_details_xlsx,
    make_alisa_cashbox_xlsx,
    make_alisa_menu_xlsx,
    make_alisa_sales_xlsx,
    make_cashflow_xlsx,
    make_iiko_xlsx,
    make_olap_xlsx,
)
from tests.telegram_fakes import OWNER, FakeSession, document_update, feed, make_bot, run
from tests.telegram_limits import html_violations, keyboard_violations, press_everything, violations

BIG = 150
"""Больше, чем помещается на один экран: проверяем, что бот режет списки сам."""


def _big_menu() -> bytes:
    return make_alisa_menu_xlsx(
        [
            AlisaMenuItem(
                f"Блюдо {n}", f"Категория {n:02d}", "Склад Бар" if n % 2 else "Склад Кухня"
            )
            for n in range(BIG)
        ]
    )


def _big_dishes() -> bytes:
    return make_alisa_sales_xlsx([AlisaDish(f"Блюдо {n}", 1, 1_000 + n, 300) for n in range(BIG)])


TRICKY = (AlisaDish("Сет <Мясной> & пиво", 2, 9_000, 3_000), AlisaDish("Чай «Ахмад»", 5, 2_500, 0))

SCENARIOS: dict[str, Callable[[], Sequence[bytes]]] = {
    "iiko: отчёт о продажах": lambda: [make_iiko_xlsx(SAMPLE_LINES)],
    "iiko: OLAP по точкам": lambda: [make_olap_xlsx()],
    "iiko: движение денег": lambda: [make_cashflow_xlsx()],
    "Алиса: отчёт по блюдам без списка блюд": lambda: [make_alisa_sales_xlsx()],
    "Алиса: все файлы": lambda: [
        make_alisa_menu_xlsx(),
        make_alisa_cashbox_xlsx(),
        make_alisa_cash_details_xlsx(),
        make_alisa_sales_xlsx(),
    ],
    "Алиса: 150 категорий": lambda: [_big_menu(), _big_dishes()],
    "Алиса: 150 статей расходов": lambda: [
        make_alisa_cashbox_xlsx(
            expenses=[(f"Поставщик ТОО {n:02d}", 1_000 + n) for n in range(BIG)]
        )
    ],
    "Алиса: «<», «&» и кавычки в названиях": lambda: [
        make_alisa_sales_xlsx([*ALISA_DISHES, *TRICKY])
    ],
}


@pytest.mark.parametrize("files", SCENARIOS.values(), ids=SCENARIOS.keys())
def test_every_screen_fits_telegram(files: Callable[[], Sequence[bytes]]) -> None:
    session = FakeSession()
    bot = make_bot(session)
    dp = create_dispatcher(
        config=SummaryConfig(),
        allowed_user_ids=frozenset({OWNER.id}),
        max_upload_bytes=1024 * 1024,
    )
    for n, data in enumerate(files()):
        session.files[f"f{n}"] = data
        run(feed(dp, bot, document_update(f"f{n}", "report.xlsx")))

    pressed = press_everything(dp, bot, session)

    assert pressed >= 2  # хотя бы «Excel» и ещё одна кнопка — иначе проверять было нечего
    problems = [f"{type(r).__name__}: {v}" for r in session.requests for v in violations(r)]
    assert problems == []
    assert len(session.sent(AnswerCallbackQuery)) == pressed  # ни одна кнопка не крутится вечно
    assert session.sent(SendDocument)  # Excel дошёл


# ---------- сама проверка ловит то, что должна ----------


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        ("<b>жирный</b> и <br> перенос", "тег <br>"),
        ("коэффициент <1", "«<» или «>»"),
        ("Пиво & чипсы", "«&»"),
        ("<b>не закрыт", "не закрыты"),
        ("<b><i>наоборот</b></i>", "не тот тег"),
        ("я" * 4097, "4097 символов"),
        ("<b> </b>", "пустой текст"),
    ],
)
def test_html_check_catches(text: str, problem: str) -> None:
    assert any(problem in v for v in html_violations(text))


def test_html_check_passes_good_text() -> None:
    assert html_violations("<b>Пиво &amp; чипсы</b> · <pre>&lt;1</pre> · 🍺" * 10) == []


def test_keyboard_check_catches() -> None:
    def kb(rows: int, per_row: int, data: str = "x") -> InlineKeyboardMarkup:
        row = [InlineKeyboardButton(text="к", callback_data=data) for _ in range(per_row)]
        return InlineKeyboardMarkup(inline_keyboard=[row] * rows)

    assert keyboard_violations(kb(13, 8)) == ["104 кнопок — больше 100"]
    assert keyboard_violations(kb(1, 9)) == ["больше 8 кнопок в ряду"]
    assert "callback_data длиннее 64 байт" in keyboard_violations(kb(1, 1, "я" * 33))[0]
    assert keyboard_violations(None) == []
