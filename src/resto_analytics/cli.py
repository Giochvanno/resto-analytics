"""Командная строка.

resto-analytics summary выгрузка.xlsx                 # таблица в терминале (продажи, ДДС, касса)
resto-analytics summary выгрузка.xlsx -o сводка.xlsx  # + Excel
resto-analytics summary выгрузка.xlsx --json          # JSON (как отдаёт API)
    resto-analytics summary выгрузка.xlsx --margin-base with_service  # доход с обслуживанием
resto-analytics serve --port 8000                     # веб-интерфейс
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from decimal import Decimal
from pathlib import Path

from resto_analytics import __version__
from resto_analytics.config import (
    ConfigError,
    LastColumn,
    MarginBase,
    ServiceSource,
    SummaryConfig,
    load_config,
)
from resto_analytics.domain.money import percent
from resto_analytics.export.excel import (
    ExcelOptions,
    has_service,
    last_column_title,
    margin_base_label,
)
from resto_analytics.parsing.errors import ParseError
from resto_analytics.reports.cashbox import CashboxSummary
from resto_analytics.reports.cashflow import CashFlowSummary
from resto_analytics.reports.group_summary import GroupRow, SalesSummary
from resto_analytics.service import analyze, read_details, read_menu, to_excel
from resto_analytics.settings import DEFAULT_CONFIG_PATH

EXIT_OK = 0
EXIT_USAGE = 1
EXIT_BAD_INPUT = 2
EXIT_NETWORK = 3

NO_TELEGRAM = (
    "Нет связи с api.telegram.org. Проверьте интернет, VPN или прокси и антивирус "
    "(проверку HTTPS-трафика). Проверка из PowerShell: "
    "Test-NetConnection api.telegram.org -Port 443\nПодробно: {error}"
)
BAD_TOKEN = (
    "Telegram не принял токен. Проверьте RESTO_BOT_TOKEN в .env "
    "или выпустите новый у @BotFather: /mybots → бот → API Token.\nПодробно: {error}"
)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="resto-analytics", description="Отчёты из выгрузок iiko.")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    s = sub.add_parser("summary", help="сводка по выгрузке: продажи или движение денег")
    s.add_argument(
        "input",
        type=Path,
        help="выгрузка из iiko (.xlsx): «Отчет о продажах» или «…о движении денежных средств»",
    )
    s.add_argument("-o", "--output", type=Path, help="куда сохранить сводку (.xlsx)")
    s.add_argument(
        "--menu",
        type=Path,
        help="NEON Alisa: выгрузка «Блюда» — категории, бар и кухня для «Отчета по блюдам»",
    )
    s.add_argument(
        "--expenses",
        type=Path,
        help="NEON Alisa: выгрузка блока «Расходы» — точные статьи для «Отчета по кассе»",
    )
    s.add_argument("--config", type=Path, default=DEFAULT_CONFIG_PATH, help="файл настроек TOML")
    s.add_argument(
        "--margin-base",
        choices=[v.value for v in MarginBase],
        help="от чего считать доход и коэффициент (по умолчанию without_service)",
    )
    s.add_argument("--service", dest="service_source", choices=[v.value for v in ServiceSource])
    s.add_argument("--last-column", choices=[v.value for v in LastColumn])
    s.add_argument("--formulas", action="store_true", help="писать формулы в Excel")
    s.add_argument("--json", action="store_true", help="вывести JSON вместо таблицы")

    srv = sub.add_parser("serve", help="запустить веб-интерфейс")
    srv.add_argument("--host", default="127.0.0.1")
    srv.add_argument("--port", type=int, default=8000)

    sub.add_parser("bot", help="запустить Telegram-бота (настройки RESTO_BOT_* в .env)")
    return parser


def _config_from_args(args: argparse.Namespace) -> SummaryConfig:
    config = load_config(args.config)
    update = {
        key: value
        for key in ("margin_base", "service_source", "last_column")
        if (value := getattr(args, key)) is not None
    }
    return config.model_validate({**config.model_dump(), **update}) if update else config


def _fmt_money(value: Decimal) -> str:
    return f"{round(value):,}".replace(",", " ")


def _fmt_ratio(value: Decimal | None, digits: int) -> str:
    return "—" if value is None else f"{value:.{digits}f}".replace(".", ",")


def render_table(summary: SalesSummary) -> str:
    service = has_service(summary)  # нет обслуживания (NEON Alisa) — нет и его столбцов
    heads = ["Группа", "Без обсл.", "Обсл.", "С обсл.", "Себест.", "Вал. доход", "Коэф.", "%"]
    if not service:
        heads = ["Группа", "Продажи", "Себест.", "Вал. доход", "Коэф.", "%"]
    rows: list[list[str]] = []

    def add(row: GroupRow) -> None:
        sales = [_fmt_money(row.sales_net)]
        if service:
            sales += [_fmt_money(row.service), _fmt_money(row.sales_total)]
        rows.append(
            [
                row.name,
                *sales,
                _fmt_money(row.cost),
                _fmt_money(row.gross),
                _fmt_ratio(row.coefficient, 2),
                _fmt_ratio(summary.last_value(row), 1),
            ]
        )

    for group in summary.groups:
        add(group)
    add(summary.total)
    widths = [max(len(r[i]) for r in [heads, *rows]) for i in range(len(heads))]

    def line(cells: Sequence[str]) -> str:
        first = cells[0].ljust(widths[0])
        rest = (c.rjust(w) for c, w in zip(cells[1:], widths[1:], strict=True))
        return "  ".join([first, *rest])

    out = [summary.meta.title, line(heads), "-" * (sum(widths) + 2 * (len(widths) - 1))]
    out += [line(r) for r in rows[:-1]]
    out += ["-" * len(out[-1]), line(rows[-1])]
    if summary.points:
        out += ["", *render_points(summary)]
    out.append(f"Доход, коэффициент и % — от {margin_base_label(summary)}.")
    out.append(f"% — {last_column_title(summary).lower()}")
    rec = summary.reconciliation
    if rec is not None:
        out.append("Сверка с итогом файла: " + ("совпадает" if rec.ok else "НЕ совпадает"))
    if summary.issues:
        out.append(f"На что обратить внимание: {len(summary.issues)} позиц. (см. Excel)")
    return "\n".join(out)


def render_points(summary: SalesSummary) -> list[str]:
    """Точки сети; если точка одна (ресторан NEON Alisa) — её бар и кухня."""
    single = len(summary.points) == 1
    title = "Бар и кухня:" if single else f"По точкам ({len(summary.points)}):"
    heads = ["Склад" if single else "Точка", "Продажи", "Себест.", "Вал. доход", "Коэф.", "%"]
    if single:
        point = summary.points[0]
        parts = [(w, percent(w.sales, point.sales)) for w in point.warehouses]
    else:
        parts = [(p, p.share) for p in summary.points]
    rows = [
        [
            part.name,
            _fmt_money(part.sales),
            _fmt_money(part.cost),
            _fmt_money(part.gross),
            _fmt_ratio(part.coefficient, 2),
            _fmt_ratio(share, 1),
        ]
        for part, share in parts
    ]
    widths = [max(len(r[i]) for r in [heads, *rows]) for i in range(len(heads))]

    def line(cells: Sequence[str]) -> str:
        rest = (c.rjust(w) for c, w in zip(cells[1:], widths[1:], strict=True))
        return "  ".join([cells[0].ljust(widths[0]), *rest])

    return [title, line(heads), *[line(r) for r in rows]]


def render_cashflow(summary: CashFlowSummary) -> str:
    """Итог как просил владелец + таблица по счетам, где было движение."""
    t = summary.total
    out = [
        f"{summary.meta.title} · {summary.meta.period_label}".rstrip(" ·"),
        f"Остаток на начало  {_fmt_money(t.opening):>16}",
        f"Приход             {_fmt_money(t.income):>16}",
        f"Расход             {_fmt_money(t.expense):>16}",
        f"Остаток на конец   {_fmt_money(t.closing):>16}",
        "Начало + приход − расход = конец: "
        + ("сходится по всем счетам" if summary.balances_ok else "НЕ сходится (см. Excel)"),
        f"Без перемещений: пришло {_fmt_money(summary.real_income)}, "
        f"ушло {_fmt_money(summary.real_expense)}; "
        f"между своими счетами переложили {_fmt_money(summary.internal_volume)}",
        "",
    ]
    heads = ["Счёт", "Начало", "Приход", "Расход", "Конец", ""]
    rows = [
        [
            a.name,
            _fmt_money(a.opening),
            _fmt_money(a.income),
            _fmt_money(a.expense),
            _fmt_money(a.closing),
            "✓" if a.balance_ok else "≠",
        ]
        for a in summary.moved_accounts
    ]
    widths = [max(len(r[i]) for r in [heads, *rows]) for i in range(len(heads))]

    def line(cells: Sequence[str]) -> str:
        rest = (c.rjust(w) for c, w in zip(cells[1:], widths[1:], strict=True))
        return "  ".join([cells[0].ljust(widths[0]), *rest]).rstrip()

    quiet = len(summary.accounts) - len(rows)
    out += [f"Счета с движением ({len(rows)} из {len(summary.accounts)}):", line(heads)]
    out += [line(r) for r in rows]
    if quiet:
        out.append(f"Ещё {quiet} без движения — в Excel.")
    if summary.issues:
        out += ["", f"Что проверить: {len(summary.issues)}"]
        out += [f"  {i.kind.label}: {i.subject} {_fmt_money(i.amount)}" for i in summary.issues]
    return "\n".join(out)


def render_cashbox(summary: CashboxSummary) -> str:
    """Касса NEON Alisa: итог владельца, реальные приход и расход, статьи расходов."""
    s = summary
    out = [f"Отчет по кассе · {s.meta.period_label}".rstrip(" ·")]
    if s.opening is not None and s.closing is not None:
        out += [
            f"Остаток на начало  {_fmt_money(s.opening):>16}",
            f"Приход             {_fmt_money(s.income):>16}",
            f"Расход             {_fmt_money(s.expense):>16}",
            f"Остаток на конец   {_fmt_money(s.closing):>16}",
            "Начало + приход − расход = конец: " + ("сходится" if s.balance_ok else "НЕ сходится"),
        ]
    out += [
        f"Реально: пришло {_fmt_money(s.real_income)}, ушло {_fmt_money(s.real_expense)}, "
        f"итог {_fmt_money(s.real_net)}",
        f"Переводы между кассами {_fmt_money(s.transfers_out)}, "
        f"инкассация {_fmt_money(s.collection)}",
    ]
    if s.service is not None and s.sales is not None:
        out.append(
            f"По счетам {_fmt_money(s.bills_paid)} = продажи {_fmt_money(s.sales)} + "
            f"обслуживание {_fmt_money(s.service)} ({_fmt_ratio(s.service_pct, 1)}%)"
        )
    if s.expenses:
        width = max(len(a.name) for a in s.expenses)
        out += ["", "Расходы по статьям:"]
        out += [f"  {a.name:<{width}}  {_fmt_money(a.amount):>14}" for a in s.expenses]
        if s.articles_include_transfers:
            out.append("  (включают переводы между кассами — точнее с --expenses)")
    out += [f"⚠ {i.kind.label}: {_fmt_money(i.amount)}" for i in s.issues]
    return "\n".join(out)


def _summary(args: argparse.Namespace) -> int:
    if not args.input.exists():
        print(f"Файл не найден: {args.input}", file=sys.stderr)
        return EXIT_USAGE
    try:
        config = _config_from_args(args)
        menu = read_menu(args.menu.read_bytes()) if args.menu else None
        details = read_details(args.expenses.read_bytes()) if args.expenses else None
        summary = analyze(args.input.read_bytes(), config, menu, details)
    except (ParseError, ConfigError) as exc:
        print(f"Ошибка: {exc}", file=sys.stderr)
        return EXIT_BAD_INPUT

    if args.json:
        print(_json(summary))
    elif isinstance(summary, CashFlowSummary):
        print(render_cashflow(summary))
    elif isinstance(summary, CashboxSummary):
        print(render_cashbox(summary))
    else:
        print(render_table(summary))
    if args.output:
        args.output.write_bytes(to_excel(summary, ExcelOptions(formulas=args.formulas)).content)
        print(f"Сохранено: {args.output}", file=sys.stderr)
    return EXIT_OK


def _json(summary: SalesSummary | CashFlowSummary | CashboxSummary) -> str:
    # схемы API нужны только здесь — не тянем pydantic-модели ответа в каждый запуск
    from resto_analytics.web.schemas import CashboxOut, CashFlowOut, SummaryOut  # noqa: PLC0415

    if isinstance(summary, CashboxSummary):
        return CashboxOut.from_domain(summary).model_dump_json(indent=2)

    if isinstance(summary, CashFlowSummary):
        return CashFlowOut.from_domain(summary).model_dump_json(indent=2)
    return SummaryOut.from_domain(summary).model_dump_json(indent=2)


def _serve(args: argparse.Namespace) -> int:  # pragma: no cover — запускает сервер
    import uvicorn  # noqa: PLC0415

    uvicorn.run("resto_analytics.web.app:create_app", factory=True, host=args.host, port=args.port)
    return EXIT_OK


def _bot() -> int:
    import asyncio  # noqa: PLC0415
    import logging  # noqa: PLC0415

    from aiogram.exceptions import (  # noqa: PLC0415
        TelegramNetworkError,
        TelegramUnauthorizedError,
    )

    from resto_analytics.bot import app as bot_app  # noqa: PLC0415
    from resto_analytics.bot.sqlite_store import DatabaseError  # noqa: PLC0415
    from resto_analytics.settings import AppSettings  # noqa: PLC0415

    settings = AppSettings()
    try:
        bot_app.check_settings(settings)
    except bot_app.BotConfigError as exc:
        print(f"Ошибка: {exc}", file=sys.stderr)
        return EXIT_USAGE
    if warning := bot_app.setup_warning(settings):
        print(f"Внимание: {warning}", file=sys.stderr)
    logging.basicConfig(
        level=settings.log_level.upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    try:
        asyncio.run(bot_app.run_polling(settings))
    except TelegramUnauthorizedError as exc:
        print(f"Ошибка: {BAD_TOKEN.format(error=exc)}", file=sys.stderr)
        return EXIT_USAGE
    except TelegramNetworkError as exc:
        print(f"Ошибка: {NO_TELEGRAM.format(error=exc)}", file=sys.stderr)
        return EXIT_NETWORK
    except DatabaseError as exc:
        print(f"Ошибка: {exc}", file=sys.stderr)
        return EXIT_USAGE
    except KeyboardInterrupt:
        print("Бот остановлен.", file=sys.stderr)
    return EXIT_OK


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    if args.command == "summary":
        return _summary(args)
    if args.command == "bot":
        return _bot()
    return _serve(args)  # pragma: no cover


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
