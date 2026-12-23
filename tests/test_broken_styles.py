"""Книги с ошибкой в стилях (так выгружает NEON Alisa) открываются, данные не меняются."""

from __future__ import annotations

import io
import zipfile

import pytest
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font

from resto_analytics.parsing.common import CANT_OPEN, iter_sheets, open_workbook, repair_styles
from resto_analytics.parsing.errors import ParseError
from tests.factories import break_styles


def underlined_book() -> bytes:
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.append(["Отчет", None])
    ws.append(["Чай", 1500.5])
    ws["A1"].font = Font(underline="single")
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_openpyxl_alone_cannot_read_it() -> None:
    """Проверяем, что генератор действительно воспроизводит ошибку."""
    with pytest.raises(ValueError, match="stylesheet"):
        load_workbook(io.BytesIO(break_styles(underlined_book())), read_only=True)


def test_broken_book_opens_with_the_same_values() -> None:
    sheet = next(iter_sheets(break_styles(underlined_book())))
    assert sheet.rows == (("Отчет",), ("Чай", 1500.5))


def test_repair_changes_only_styles() -> None:
    broken = break_styles(underlined_book())
    repaired = repair_styles(broken)
    assert repaired is not None
    before, after = zipfile.ZipFile(io.BytesIO(broken)), zipfile.ZipFile(io.BytesIO(repaired))
    assert before.namelist() == after.namelist()
    for name in before.namelist():
        if name != "xl/styles.xml":
            assert before.read(name) == after.read(name)
    assert b'<u val="true"/>' not in after.read("xl/styles.xml")


def test_nothing_to_repair() -> None:
    assert repair_styles(underlined_book()) is None
    assert repair_styles(b"not a zip") is None
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("hello.txt", "no styles here")
    assert repair_styles(buf.getvalue()) is None


def test_other_damage_is_still_a_clear_error() -> None:
    broken = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(underlined_book())) as src, zipfile.ZipFile(broken, "w") as dst:
        for item in src.infolist():
            data = src.read(item)
            if item.filename == "xl/styles.xml":
                data = data.replace(b"<fonts", b"<fonts broken=", 1)  # невалидный XML
            dst.writestr(item, data)
    with pytest.raises(ParseError, match="Не получилось открыть файл"):
        open_workbook(broken.getvalue())
    with pytest.raises(ParseError) as err:
        open_workbook(b"PK\x03\x04 not really a zip")
    assert str(err.value) == CANT_OPEN
