"""Обработчики aiogram. Тонкие: принять событие → вызвать ядро → показать экран из views."""

from __future__ import annotations

import asyncio
import io
import logging
import time
from dataclasses import replace

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest, TelegramNetworkError
from aiogram.filters import Command, CommandStart
from aiogram.types import BufferedInputFile, CallbackQuery, Document, ErrorEvent, Message
from aiohttp import ClientError

from resto_analytics.bot.answers import SEND_FILE, QuestionAnswerer
from resto_analytics.bot.cash_views import CashAction, CashNav, cash_overview_view, cash_view_for
from resto_analytics.bot.cashbox_views import (
    BoxAction,
    BoxNav,
    cashbox_overview_view,
    cashbox_view_for,
    details_saved_text,
)
from resto_analytics.bot.store import ReportStore, StoredReport
from resto_analytics.bot.views import (
    HELP_TEXT,
    START_TEXT,
    Action,
    Nav,
    View,
    group_view,
    groups_view,
    issues_view,
    menu_saved_text,
    overview_view,
    point_view,
    points_view,
)
from resto_analytics.config import MarginBase, SummaryConfig
from resto_analytics.domain.cashbox import CashboxDetails, CashboxReport
from resto_analytics.domain.cashflow import CashFlowReport, Direction
from resto_analytics.domain.menu import Menu
from resto_analytics.domain.models import SalesReport
from resto_analytics.parsing.errors import ParseError
from resto_analytics.parsing.registry import OwnExcelError, UnknownFormatError, parse_report
from resto_analytics.reports.cashbox import (
    CashboxSummary,
    build_cashbox_summary,
    details_collection,
    usable_details,
)
from resto_analytics.reports.cashflow import CashFlowSummary, build_cashflow_summary
from resto_analytics.reports.group_summary import SalesSummary, build_group_summary
from resto_analytics.reports.menu_join import apply_menu, needs_menu
from resto_analytics.service import to_excel

logger = logging.getLogger(__name__)

XLSX_SUFFIXES = (".xlsx", ".xlsm")
OLD_XLS = "Это старый формат .xls. Выгрузите отчёт заново в формате Excel (.xlsx) и пришлите."
NOT_EXCEL = "Нужен файл Excel (.xlsx) — выгрузка отчёта из iiko или NEON Alisa."
TOO_BIG = "Файл больше {limit:g} МБ — для выгрузки отчёта это слишком много. Это точно тот файл?"
CANT_READ = "Не получилось прочитать файл.\n\n{error}"
SEE_HELP = "Откуда их выгрузить — в /help."
EXPIRED = "Отчёт уже не в памяти бота. Пришлите файл ещё раз."
STALE = "Это кнопки старого отчёта. Используйте последний обзор."
DOWNLOAD_FAILED = "Не получилось скачать файл из Telegram — похоже, сбой сети. Пришлите ещё раз."
FAILED = "Что-то пошло не так — ошибку я записал. Пришлите файл ещё раз."
FAILED_BUTTON = "Что-то пошло не так — ошибку я записал. Нажмите ещё раз или пришлите файл заново."
OUTDATED_BUTTON = "Эта кнопка устарела. Пришлите файл ещё раз."
TELEGRAM_FILE_LIMIT = 20 * 1024 * 1024
"""Файлы больше 20 МБ Telegram боту не отдаёт."""
DOWNLOAD_ATTEMPTS = 2
_NETWORK_ERRORS = (TelegramNetworkError, ClientError, TimeoutError)


def build_router() -> Router:
    """Новый Router на каждый Dispatcher: один Router нельзя подключить дважды."""
    router = Router(name="sales")
    router.message.register(on_start, CommandStart())
    router.message.register(on_help, Command("help"))
    router.message.register(on_document, F.document)
    router.message.register(on_text, F.text)
    router.message.register(on_other)
    router.callback_query.register(on_nav, Nav.filter())
    router.callback_query.register(on_cash, CashNav.filter())
    router.callback_query.register(on_box, BoxNav.filter())
    router.callback_query.register(on_unknown_button)
    return router


async def on_error(event: ErrorEvent) -> bool:
    """Любой сбой: записать в лог и сказать человеку, а не молчать с крутящейся кнопкой."""
    update = event.update
    logger.error("bot failed on update %s", update.update_id, exc_info=event.exception)
    try:
        if update.message is not None:
            await update.message.answer(FAILED)
        elif update.callback_query is not None:
            await update.callback_query.answer(FAILED_BUTTON, show_alert=True)
    except TelegramAPIError:  # если лежит сама связь с Telegram, ответить некому
        logger.warning("could not report the failure to the user")
    return True


async def on_unknown_button(callback: CallbackQuery) -> None:
    """Кнопка, которую не узнал ни один обработчик, — например, от прошлой версии бота."""
    await callback.answer(OUTDATED_BUTTON, show_alert=True)


async def on_start(message: Message) -> None:
    await message.answer(START_TEXT)


async def on_help(message: Message) -> None:
    await message.answer(HELP_TEXT)


async def on_document(
    message: Message,
    bot: Bot,
    store: ReportStore,
    config: SummaryConfig,
    max_upload_bytes: int,
) -> None:
    document = message.document
    assert document is not None  # гарантирует фильтр F.document
    if refusal := _refusal(document, max_upload_bytes):
        await message.answer(refusal)
        return

    name = document.file_name or ""
    started = time.perf_counter()
    data = await _download(bot, document)
    if data is None:
        await message.answer(DOWNLOAD_FAILED)
        return
    try:
        report = await asyncio.to_thread(parse_report, data)
    except ParseError as exc:
        await message.answer(_cant_read(exc))
        return

    previous = store.get(message.chat.id)
    if isinstance(report, Menu):
        await _on_menu(message, store, config, report, previous)
        return
    if isinstance(report, CashboxDetails):
        await _on_details(message, store, config, report, previous)
        return
    if isinstance(report, SalesReport):
        report = _prepare_sales(report, store, message.chat.id)
    base = previous.margin_base if previous else config.margin_base
    stored = store.save(message.chat.id, report, name, base)
    elapsed = (time.perf_counter() - started) * 1000
    if isinstance(report, CashboxReport):
        box = build_cashbox_summary(report, config, store.get_details(message.chat.id))
        _remember_period(store, message.chat.id, box)
        logger.info(
            "bot cashbox: chat=%s expenses=%d issues=%d %.0f ms",
            message.chat.id,
            len(box.expenses),
            len(box.issues),
            elapsed,
        )
        matches = _dish_report_matches(previous, box)
        view = cashbox_overview_view(box, stored.report_id, dish_report_matches=matches)
    elif isinstance(report, CashFlowReport):
        cash = build_cashflow_summary(report, config)
        logger.info(
            "bot cash flow: chat=%s accounts=%d moved=%d issues=%d %.0f ms",
            message.chat.id,
            len(cash.accounts),
            len(cash.moved_accounts),
            len(cash.issues),
            elapsed,
        )
        view = cash_overview_view(cash, stored.report_id)
    else:
        summary = _summary(report, stored.margin_base, config)
        logger.info(
            "bot report: chat=%s lines=%d groups=%d issues=%d %.0f ms",
            message.chat.id,
            summary.line_count,
            len(summary.groups),
            len(summary.issues),
            elapsed,
        )
        view = overview_view(summary, stored.report_id)
    await message.answer(view.text, reply_markup=view.keyboard)


def _cant_read(error: ParseError) -> str:
    if isinstance(error, OwnExcelError):
        return str(error)
    if isinstance(error, UnknownFormatError):
        return f"{error}\n\n{SEE_HELP}"
    return CANT_READ.format(error=error)


def _refusal(document: Document, max_upload_bytes: int) -> str | None:
    """Почему файл даже не скачиваем: не Excel или слишком большой."""
    lowered = (document.file_name or "").lower()
    if lowered.endswith(".xls"):
        return OLD_XLS
    if not lowered.endswith(XLSX_SUFFIXES):
        return NOT_EXCEL
    limit = min(max_upload_bytes, TELEGRAM_FILE_LIMIT)
    if document.file_size and document.file_size > limit:
        return TOO_BIG.format(limit=limit / 1024 / 1024)
    return None


async def _download(bot: Bot, document: Document) -> bytes | None:
    """Файл из Telegram. Сбой сети — ещё одна попытка; не вышло и со второй — None."""
    for attempt in range(1, DOWNLOAD_ATTEMPTS + 1):
        buffer = io.BytesIO()
        try:
            await bot.download(document, destination=buffer)
        except _NETWORK_ERRORS as exc:
            logger.warning("download failed, attempt %d: %s", attempt, exc)
            continue
        return buffer.getvalue()
    return None


def _prepare_sales(report: SalesReport, store: ReportStore, chat_id: int) -> SalesReport:
    """Отчёт по блюдам Алисы: категории — из списка блюд, период — из отчёта по кассе."""
    if needs_menu(report):
        menu = store.get_menu(chat_id)
        if menu is not None:
            report = apply_menu(report, menu).report
    if report.meta.date_from is None and report.file_totals is not None:
        period = store.period_for(chat_id, report.file_totals.revenue)
        if period is not None:
            meta = replace(report.meta, date_from=period[0], date_to=period[1])
            report = replace(report, meta=meta)
    return report


def _remember_period(store: ReportStore, chat_id: int, box: CashboxSummary) -> None:
    meta = box.meta
    if box.sales is not None and meta.date_from is not None and meta.date_to is not None:
        store.remember_period(chat_id, box.sales, (meta.date_from, meta.date_to))


def _dish_report_matches(previous: StoredReport | None, box: CashboxSummary) -> bool:
    """Перед кассой прислали «Отчет по блюдам» с той же суммой продаж — это один период."""
    if previous is None or not isinstance(previous.report, SalesReport) or box.sales is None:
        return False
    totals = previous.report.file_totals
    return totals is not None and abs(totals.revenue - box.sales) <= 1


async def _on_details(
    message: Message,
    store: ReportStore,
    config: SummaryConfig,
    details: CashboxDetails,
    previous: StoredReport | None,
) -> None:
    """«Расходы» Алисы: запоминаем; если уже есть касса того же периода — пересчитываем её."""
    if details.direction is Direction.IN:
        await message.answer(details_saved_text(details, applied=False))
        return
    store.save_details(message.chat.id, details)
    collection = details_collection(details, config.cashbox)
    if (
        previous is None
        or not isinstance(previous.report, CashboxReport)
        or not usable_details(previous.report, details)
    ):
        await message.answer(details_saved_text(details, applied=False, collection=collection))
        return
    await message.answer(details_saved_text(details, applied=True, collection=collection))
    stored = store.save(message.chat.id, previous.report, previous.filename, previous.margin_base)
    box = build_cashbox_summary(previous.report, config, details)
    view = cashbox_overview_view(box, stored.report_id)
    await message.answer(view.text, reply_markup=view.keyboard)


async def on_box(
    callback: CallbackQuery,
    callback_data: BoxNav,
    store: ReportStore,
    config: SummaryConfig,
) -> None:
    message = callback.message
    if not isinstance(message, Message):
        await callback.answer(EXPIRED, show_alert=True)
        return
    stored = await _current(callback, message, store, callback_data.report_id)
    if stored is None or not isinstance(stored.report, CashboxReport):
        return
    box = build_cashbox_summary(stored.report, config, store.get_details(message.chat.id))
    if callback_data.action is BoxAction.EXCEL:
        await _send_excel(callback, message, box)
        return
    await _show(message, cashbox_view_for(callback_data.action, box, stored.report_id))
    await callback.answer()


async def _on_menu(
    message: Message,
    store: ReportStore,
    config: SummaryConfig,
    menu: Menu,
    previous: StoredReport | None,
) -> None:
    """Список блюд Алисы: запоминаем и, если уже есть отчёт без категорий, пересчитываем его."""
    store.save_menu(message.chat.id, menu)
    if previous is None or not isinstance(previous.report, SalesReport):
        await message.answer(menu_saved_text(menu))
        return
    if not needs_menu(previous.report):
        await message.answer(menu_saved_text(menu))
        return
    joined = apply_menu(previous.report, menu)
    await message.answer(menu_saved_text(menu, joined.missing))
    stored = store.save(message.chat.id, joined.report, previous.filename, previous.margin_base)
    view = overview_view(_summary(joined.report, stored.margin_base, config), stored.report_id)
    await message.answer(view.text, reply_markup=view.keyboard)


async def on_text(message: Message, store: ReportStore, answerer: QuestionAnswerer) -> None:
    reply = await answerer.answer(message.text or "", store.get(message.chat.id))
    await message.answer(reply)


async def on_other(message: Message) -> None:
    await message.answer(SEND_FILE)


async def on_nav(
    callback: CallbackQuery,
    callback_data: Nav,
    store: ReportStore,
    config: SummaryConfig,
) -> None:
    message = callback.message
    if not isinstance(message, Message):  # сообщение слишком старое, Telegram его не отдаёт
        await callback.answer(EXPIRED, show_alert=True)
        return
    stored = await _current(callback, message, store, callback_data.report_id)
    if stored is None or not isinstance(stored.report, SalesReport):
        return
    report = stored.report

    action = callback_data.action
    if action is Action.TOGGLE:
        other = (
            MarginBase.WITHOUT_SERVICE
            if stored.margin_base is MarginBase.WITH_SERVICE
            else MarginBase.WITH_SERVICE
        )
        stored = replace(stored, margin_base=other)
        store.update(message.chat.id, stored)

    summary = _summary(report, stored.margin_base, config)
    if action is Action.EXCEL:
        await _send_excel(callback, message, summary)
        return

    await _show(message, _view_for(action, summary, stored.report_id, callback_data.index))
    await callback.answer()


async def on_cash(
    callback: CallbackQuery,
    callback_data: CashNav,
    store: ReportStore,
    config: SummaryConfig,
) -> None:
    message = callback.message
    if not isinstance(message, Message):
        await callback.answer(EXPIRED, show_alert=True)
        return
    stored = await _current(callback, message, store, callback_data.report_id)
    if stored is None or not isinstance(stored.report, CashFlowReport):
        return
    summary = build_cashflow_summary(stored.report, config)
    if callback_data.action is CashAction.EXCEL:
        await _send_excel(callback, message, summary)
        return
    view = cash_view_for(callback_data.action, summary, stored.report_id, callback_data.index)
    await _show(message, view)
    await callback.answer()


async def _current(
    callback: CallbackQuery, message: Message, store: ReportStore, report_id: int
) -> StoredReport | None:
    """Последняя загрузка чата, если кнопка от неё. Иначе — объясняет, что не так."""
    stored = store.get(message.chat.id)
    if stored is None:
        await callback.answer(EXPIRED, show_alert=True)
        return None
    if stored.report_id != report_id:
        await callback.answer(STALE, show_alert=True)
        return None
    return stored


async def _send_excel(
    callback: CallbackQuery,
    message: Message,
    summary: SalesSummary | CashFlowSummary | CashboxSummary,
) -> None:
    result = await asyncio.to_thread(to_excel, summary)
    await message.answer_document(BufferedInputFile(result.content, filename=result.filename))
    await callback.answer()


def _view_for(action: Action, summary: SalesSummary, report_id: int, index: int) -> View:
    if action is Action.GROUPS:
        return groups_view(summary, report_id)
    if action is Action.GROUP:
        return group_view(summary, report_id, index)
    if action is Action.ISSUES:
        return issues_view(summary, report_id)
    if action is Action.POINTS:
        return points_view(summary, report_id)
    if action is Action.POINT:
        return point_view(summary, report_id, index)
    return overview_view(summary, report_id)


async def _show(message: Message, view: View) -> None:
    try:
        await message.edit_text(view.text, reply_markup=view.keyboard)
    except TelegramBadRequest as exc:
        # Повторное нажатие той же кнопки — Telegram отвечает «message is not modified»
        if "message is not modified" not in str(exc):
            raise


def _summary(report: SalesReport, base: MarginBase, config: SummaryConfig) -> SalesSummary:
    return build_group_summary(report, config.model_copy(update={"margin_base": base}))
