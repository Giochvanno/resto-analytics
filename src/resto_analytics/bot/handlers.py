"""Обработчики aiogram. Тонкие: принять событие → вызвать ядро → показать экран из views."""

from __future__ import annotations

import asyncio
import io
import logging
import time
from dataclasses import replace
from html import escape

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest, TelegramNetworkError
from aiogram.filters import Command, CommandStart
from aiogram.types import (
    BufferedInputFile,
    CallbackQuery,
    Document,
    ErrorEvent,
    InlineKeyboardMarkup,
    Message,
)
from aiohttp import ClientError

from resto_analytics.bot.answers import SEND_FILE, QuestionAnswerer
from resto_analytics.bot.cash_views import CashAction, CashNav, cash_overview_view, cash_view_for
from resto_analytics.bot.cashbox_views import (
    INCOMES_NOT_NEEDED,
    BoxAction,
    BoxNav,
    cashbox_overview_view,
    cashbox_view_for,
)
from resto_analytics.bot.folder import (
    Folder,
    FolderFile,
    FolderReport,
    SkippedFile,
    build_folder_report,
    period_of,
    role_of,
)
from resto_analytics.bot.folder_views import (
    ALREADY_THERE,
    INCOMES_REASON,
    RESET_TEXT,
    FolderAction,
    FolderNav,
    back_to_summary,
    folder_card_view,
    folder_summary_view,
    outdated,
)
from resto_analytics.bot.queue import Debouncer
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
    overview_view,
    point_view,
    points_view,
)
from resto_analytics.config import MarginBase, SummaryConfig
from resto_analytics.domain.cashbox import CashboxDetails
from resto_analytics.domain.cashflow import CashFlowReport, Direction
from resto_analytics.domain.models import SalesReport
from resto_analytics.export.folder_excel import folder_filename, write_folder_xlsx
from resto_analytics.parsing.errors import ParseError
from resto_analytics.parsing.registry import (
    AnyDocument,
    OwnExcelError,
    UnknownFormatError,
    parse_report,
)
from resto_analytics.reports.cashbox import CashboxSummary, build_cashbox_summary
from resto_analytics.reports.cashflow import CashFlowSummary, build_cashflow_summary
from resto_analytics.reports.group_summary import SalesSummary, build_group_summary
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
SUMMARY_OUTDATED = "Сводка устарела: папка изменилась. Нажмите «Сводка» на карточке папки."
OLD_CARD = "Это карточка старой папки. Актуальная — последняя карточка в чате."
NO_REPORT_YET = "В папке пока нет отчётов — пришлите «Отчет по кассе» или «Отчет по блюдам»."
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
    router.callback_query.register(on_folder, FolderNav.filter())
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
    *,
    bot: Bot,
    store: ReportStore,
    config: SummaryConfig,
    max_upload_bytes: int,
    restaurant: str,
    cards: Debouncer,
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

    if role_of(report) is not None or _is_incomes(report):
        await _to_folder(
            message,
            bot=bot,
            store=store,
            document=report,
            name=name,
            data=data,
            config=config,
            restaurant=restaurant,
            cards=cards,
        )
        return
    previous = store.get(message.chat.id)
    base = previous.margin_base if previous else config.margin_base
    assert isinstance(report, SalesReport | CashFlowReport)  # остальное — файлы папки
    stored = store.save(message.chat.id, report, name, base, data=data)
    elapsed = (time.perf_counter() - started) * 1000
    if isinstance(report, CashFlowReport):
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


# ---------- папка NEON Alisa ----------


def _is_incomes(document: AnyDocument) -> bool:
    return isinstance(document, CashboxDetails) and document.direction is Direction.IN


async def _to_folder(
    message: Message,
    *,
    bot: Bot,
    store: ReportStore,
    document: AnyDocument,
    name: str,
    data: bytes,
    config: SummaryConfig,
    restaurant: str,
    cards: Debouncer,
) -> None:
    """Файл NEON Alisa — в папку. Считать будем по кнопке «Сводка», а не на каждый файл."""
    chat_id = message.chat.id
    folder = store.get_folder(chat_id)
    role = role_of(document)
    if role is None:  # «Приходы»: узнали, но сводке они не нужны
        if folder is None:
            await message.answer(INCOMES_NOT_NEEDED)
            return
        folder = folder.with_skipped(SkippedFile(name, "Приходы", INCOMES_REASON))
    else:
        same = folder.file(role) if folder is not None else None
        if same is not None and same.data == data:  # тот же файл ещё раз — папка не меняется
            await message.answer(ALREADY_THERE.format(name=escape(name)))
            return
        if folder is None:
            folder = Folder(store.next_id(), restaurant)
        elif not folder.fits(period_of(document)):  # другой период — новая папка
            await _retire(bot, store, config, chat_id, folder)
            folder = folder.successor(store.next_id())
        folder = folder.with_file(FolderFile(role, name, document, data))  # type: ignore[arg-type]
    folder = await _outdate_summary(bot, store, config, chat_id, folder)
    store.save_folder(chat_id, folder)
    logger.info("bot folder: chat=%s file=%s files=%d", chat_id, role, len(folder.files))
    await cards.run(chat_id, lambda: _post_card(bot, store, config, chat_id))


async def _outdate_summary(
    bot: Bot, store: ReportStore, config: SummaryConfig, chat_id: int, folder: Folder
) -> Folder:
    """Папка изменилась — прежняя «Сводка» больше не правда: забываем её и подписываем в чате.

    Сообщение остаётся (это история), но без кнопок и с пометкой, что оно устарело,
    чтобы при прокрутке чата старые цифры не приняли за свежие.
    """
    stored = store.get(chat_id)
    snapshot = stored if stored is not None and isinstance(stored.report, FolderReport) else None
    if snapshot is not None:
        store.forget(chat_id)
    message_id = folder.summary_message_id
    if message_id is None:
        return folder
    if snapshot is None:
        await _strip_buttons(bot, chat_id, message_id)
    else:
        assert isinstance(snapshot.report, FolderReport)
        sales, cash = _folder_summaries(snapshot, config)
        view = folder_summary_view(snapshot.report, sales, cash, snapshot.report_id)
        try:
            await bot.edit_message_text(
                outdated(view.text),
                chat_id=chat_id,
                message_id=message_id,
                reply_markup=InlineKeyboardMarkup(inline_keyboard=[]),
            )
        except TelegramBadRequest:  # сообщение удалили — подписывать нечего
            logger.debug("could not mark summary %s as outdated", message_id)
    return replace(folder, summary_message_id=None)


async def _post_card(bot: Bot, store: ReportStore, config: SummaryConfig, chat_id: int) -> None:
    """Новая карточка — вниз чата, прежнюю убираем."""
    folder = store.get_folder(chat_id)
    if folder is None:
        return
    view = folder_card_view(folder, warning=build_folder_report(folder, config).mismatch)
    sent = await bot.send_message(chat_id, view.text, reply_markup=view.keyboard)
    await _remove_message(bot, chat_id, folder.card_message_id)
    store.save_folder(chat_id, replace(folder, card_message_id=sent.message_id))


async def _retire(
    bot: Bot, store: ReportStore, config: SummaryConfig, chat_id: int, folder: Folder
) -> None:
    """Папку сменила другая: карточку убираем, «Сводку» подписываем как устаревшую."""
    await _remove_message(bot, chat_id, folder.card_message_id)
    await _outdate_summary(bot, store, config, chat_id, folder)


async def _remove_message(bot: Bot, chat_id: int, message_id: int | None) -> None:
    """Удаляет сообщение бота. Старше 48 часов Telegram удалить не даст — тогда снимаем кнопки."""
    if message_id is None:
        return
    try:
        await bot.delete_message(chat_id, message_id)
    except TelegramBadRequest:
        await _strip_buttons(bot, chat_id, message_id)


async def _strip_buttons(bot: Bot, chat_id: int, message_id: int | None) -> None:
    if message_id is None:
        return
    try:
        await bot.edit_message_reply_markup(chat_id=chat_id, message_id=message_id)
    except TelegramBadRequest:  # сообщение уже удалили или кнопок на нём нет
        logger.debug("could not strip buttons from message %s", message_id)


async def on_folder(
    callback: CallbackQuery,
    callback_data: FolderNav,
    bot: Bot,
    store: ReportStore,
    config: SummaryConfig,
) -> None:
    message = callback.message
    if not isinstance(message, Message):
        await callback.answer(EXPIRED, show_alert=True)
        return
    action = callback_data.action
    if action in (FolderAction.SUMMARY, FolderAction.RESET):
        folder = store.get_folder(message.chat.id)
        if folder is None or folder.folder_id != callback_data.ref:
            await callback.answer(OLD_CARD, show_alert=True)
            return
        if action is FolderAction.RESET:
            await _reset(callback, message, bot=bot, store=store, config=config, folder=folder)
        else:
            await _send_summary(
                callback, message, bot=bot, store=store, config=config, folder=folder
            )
        return
    stored = await _current(callback, message, store, callback_data.ref)
    if stored is None or not isinstance(stored.report, FolderReport):
        return
    sales, cash = _folder_summaries(stored, config)
    if action is FolderAction.EXCEL:
        await _send_folder_excel(callback, message, stored.report, sales, cash)
        return
    await _show(message, folder_summary_view(stored.report, sales, cash, stored.report_id))
    await callback.answer()


async def _send_summary(
    callback: CallbackQuery,
    message: Message,
    *,
    bot: Bot,
    store: ReportStore,
    config: SummaryConfig,
    folder: Folder,
) -> None:
    if not folder.has_report:
        await callback.answer(NO_REPORT_YET, show_alert=True)
        return
    report = build_folder_report(folder, config)
    stored = store.save(message.chat.id, report, "", config.margin_base)
    sales, cash = _folder_summaries(stored, config)
    view = folder_summary_view(report, sales, cash, stored.report_id)
    sent = await message.answer(view.text, reply_markup=view.keyboard)
    await _strip_buttons(bot, message.chat.id, folder.summary_message_id)
    store.save_folder(message.chat.id, replace(folder, summary_message_id=sent.message_id))
    await callback.answer()


async def _reset(
    callback: CallbackQuery,
    message: Message,
    *,
    bot: Bot,
    store: ReportStore,
    config: SummaryConfig,
    folder: Folder,
) -> None:
    """Очищает папку и стирает её файлы. «Блюда» переезжают: меню от месяца к месяцу то же."""
    await _retire(bot, store, config, message.chat.id, folder)
    store.save_folder(message.chat.id, folder.successor(store.next_id()))  # «Блюда» — сюда
    store.discard_folder(message.chat.id, folder.folder_id)
    await message.answer(RESET_TEXT)
    await callback.answer()


def _folder_summaries(
    stored: StoredReport, config: SummaryConfig
) -> tuple[SalesSummary | None, CashboxSummary | None]:
    report = stored.report
    assert isinstance(report, FolderReport)
    sales = _summary(report.sales, stored.margin_base, config) if report.sales else None
    cash = build_cashbox_summary(report.cash, config, report.details) if report.cash else None
    return sales, cash


async def _send_folder_excel(
    callback: CallbackQuery,
    message: Message,
    report: FolderReport,
    sales: SalesSummary | None,
    cash: CashboxSummary | None,
) -> None:
    content = await asyncio.to_thread(write_folder_xlsx, sales, cash)
    filename = folder_filename(report.restaurant, report.meta)
    await message.answer_document(BufferedInputFile(content, filename=filename))
    await callback.answer()


async def on_box(
    callback: CallbackQuery,
    callback_data: BoxNav,
    store: ReportStore,
    config: SummaryConfig,
) -> None:
    """Касса NEON Alisa — всегда из «Сводки» папки."""
    message = callback.message
    if not isinstance(message, Message):
        await callback.answer(EXPIRED, show_alert=True)
        return
    stored = await _current(callback, message, store, callback_data.report_id)
    if stored is None or not isinstance(stored.report, FolderReport):
        return
    sales, cash = _folder_summaries(stored, config)
    if cash is None:
        await callback.answer(OUTDATED_BUTTON, show_alert=True)
        return
    if callback_data.action is BoxAction.EXCEL:
        await _send_folder_excel(callback, message, stored.report, sales, cash)
        return
    if callback_data.action is BoxAction.OVERVIEW:
        back = back_to_summary(stored.report_id)
        view = cashbox_overview_view(cash, stored.report_id, back=back)
    else:
        view = cashbox_view_for(callback_data.action, cash, stored.report_id)
    await _show(message, view)
    await callback.answer()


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
    if stored is None:
        return
    folder = stored.report if isinstance(stored.report, FolderReport) else None
    report = folder.sales if folder is not None else stored.report
    if not isinstance(report, SalesReport):
        await callback.answer(OUTDATED_BUTTON, show_alert=True)
        return

    action = callback_data.action
    if action is Action.TOGGLE:
        other = (
            MarginBase.WITHOUT_SERVICE
            if stored.margin_base is MarginBase.WITH_SERVICE
            else MarginBase.WITH_SERVICE
        )
        stored = replace(stored, margin_base=other)
        store.update(message.chat.id, stored)

    if action is Action.EXCEL and folder is not None:
        sales, cash = _folder_summaries(stored, config)
        await _send_folder_excel(callback, message, folder, sales, cash)
        return
    summary = _summary(report, stored.margin_base, config)
    if action is Action.EXCEL:
        await _send_excel(callback, message, summary)
        return
    back = back_to_summary(stored.report_id) if folder is not None else None
    view = _view_for(action, summary, stored.report_id, callback_data.index, back)
    await _show(message, view)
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
    if stored is not None and stored.report_id == report_id:
        return stored
    if store.get_folder(message.chat.id) is not None:
        await callback.answer(SUMMARY_OUTDATED, show_alert=True)
    elif stored is None:
        await callback.answer(EXPIRED, show_alert=True)
    else:
        await callback.answer(STALE, show_alert=True)
    return None


async def _send_excel(
    callback: CallbackQuery,
    message: Message,
    summary: SalesSummary | CashFlowSummary | CashboxSummary,
) -> None:
    result = await asyncio.to_thread(to_excel, summary)
    await message.answer_document(BufferedInputFile(result.content, filename=result.filename))
    await callback.answer()


def _view_for(
    action: Action, summary: SalesSummary, report_id: int, index: int, back: FolderNav | None
) -> View:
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
    return overview_view(summary, report_id, back=back)


async def _show(message: Message, view: View) -> None:
    try:
        await message.edit_text(view.text, reply_markup=view.keyboard)
    except TelegramBadRequest as exc:
        # Повторное нажатие той же кнопки — Telegram отвечает «message is not modified»
        if "message is not modified" not in str(exc):
            raise


def _summary(report: SalesReport, base: MarginBase, config: SummaryConfig) -> SalesSummary:
    return build_group_summary(report, config.model_copy(update={"margin_base": base}))
