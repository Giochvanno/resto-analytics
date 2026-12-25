"""Правила Telegram, о которые бот может споткнуться в бою, а фейковая сессия — нет.

Telegram отклоняет сообщение целиком, если в нём больше 4096 символов, неизвестный тег,
незакрытый тег, «<» или «&» не по правилам HTML, больше 100 кнопок или callback_data
длиннее 64 байт. Всплывающий ответ на кнопку — до 200 символов.
"""

from __future__ import annotations

import re
from collections import deque
from html import unescape
from typing import Any

from aiogram import Bot, Dispatcher
from aiogram.methods import AnswerCallbackQuery, EditMessageText, SendMessage, TelegramMethod
from aiogram.types import InlineKeyboardMarkup

from tests.telegram_fakes import FakeSession, callback_update, feed, run

MAX_TEXT = 4096
MAX_BUTTONS = 100
MAX_BUTTONS_IN_ROW = 8
MAX_CALLBACK_DATA = 64
MAX_ALERT = 200
ALLOWED_TAGS = frozenset(
    {"b", "strong", "i", "em", "u", "ins", "s", "strike", "del", "code", "pre", "a",
     "tg-spoiler", "span", "blockquote", "tg-emoji"}
)  # fmt: skip
_TAG = re.compile(r"<(/?)([a-zA-Z][a-zA-Z0-9-]*)((?:\s[^<>]*)?)>")
_BAD_AMP = re.compile(r"&(?!(?:lt|gt|amp|quot|#\d+|#x[0-9a-fA-F]+);)")


def html_violations(text: str) -> list[str]:
    found: list[str] = []
    stack: list[str] = []
    plain: list[str] = []
    pos = 0
    for match in _TAG.finditer(text):
        plain.append(text[pos : match.start()])
        closing, name = match.group(1), match.group(2).lower()
        if name not in ALLOWED_TAGS:
            found.append(f"тег <{name}> Telegram не знает")
        elif not closing:
            stack.append(name)
        elif not stack or stack.pop() != name:
            found.append(f"</{name}> закрывает не тот тег")
        pos = match.end()
    plain.append(text[pos:])
    visible = "".join(plain)
    if "<" in visible or ">" in visible:
        found.append("«<» или «>» не экранированы")
    if stack:
        found.append(f"не закрыты теги {stack}")
    if _BAD_AMP.search(text):
        found.append("«&» не экранирован")
    shown = unescape(visible)
    length = len(shown.encode("utf-16-le")) // 2  # Telegram считает в UTF-16
    if length > MAX_TEXT:
        found.append(f"{length} символов — больше {MAX_TEXT}")
    if not shown.strip():
        found.append("пустой текст")
    return found


def keyboard_violations(markup: object) -> list[str]:
    if not isinstance(markup, InlineKeyboardMarkup):
        return []
    found: list[str] = []
    buttons = [b for row in markup.inline_keyboard for b in row]
    if len(buttons) > MAX_BUTTONS:
        found.append(f"{len(buttons)} кнопок — больше {MAX_BUTTONS}")
    if any(len(row) > MAX_BUTTONS_IN_ROW for row in markup.inline_keyboard):
        found.append(f"больше {MAX_BUTTONS_IN_ROW} кнопок в ряду")
    for b in buttons:
        if not b.text.strip():
            found.append("кнопка без текста")
        if b.callback_data and len(b.callback_data.encode()) > MAX_CALLBACK_DATA:
            found.append(f"callback_data длиннее {MAX_CALLBACK_DATA} байт: {b.callback_data}")
    return found


def violations(method: TelegramMethod[Any]) -> list[str]:
    if isinstance(method, SendMessage | EditMessageText):
        return html_violations(method.text) + keyboard_violations(method.reply_markup)
    if isinstance(method, AnswerCallbackQuery) and method.text and len(method.text) > MAX_ALERT:
        return [f"ответ на кнопку длиннее {MAX_ALERT} символов"]
    return []


def callback_datas(markup: object) -> list[str]:
    if not isinstance(markup, InlineKeyboardMarkup):
        return []
    return [b.callback_data for row in markup.inline_keyboard for b in row if b.callback_data]


LAST = ("fold:r:",)
"""Кнопки, которые всё стирают («Начать заново»): нажимаем их последними."""


def press_everything(dp: Dispatcher, bot: Bot, session: FakeSession) -> int:
    """Нажимает каждую кнопку, до которой можно добраться. Возвращает число нажатий."""
    pending = deque(
        data
        for request in session.requests
        if isinstance(request, SendMessage | EditMessageText)
        for data in callback_datas(request.reply_markup)
    )
    pressed: set[str] = set()
    while pending:
        data = pending.popleft()
        if data in pressed:
            continue
        if data.startswith(LAST) and any(not d.startswith(LAST) for d in pending):
            pending.append(data)
            continue
        pressed.add(data)
        before = len(session.requests)
        run(feed(dp, bot, callback_update(data)))
        for request in session.requests[before:]:
            if isinstance(request, SendMessage | EditMessageText):
                pending.extend(callback_datas(request.reply_markup))
    return len(pressed)
