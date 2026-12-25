import json
from pathlib import Path

import pytest
from aiogram.exceptions import TelegramNetworkError, TelegramUnauthorizedError
from aiogram.methods import GetMe
from openpyxl import load_workbook

from resto_analytics import __version__
from resto_analytics.bot.sqlite_store import DatabaseError
from resto_analytics.cli import EXIT_BAD_INPUT, EXIT_NETWORK, EXIT_OK, EXIT_USAGE, main
from resto_analytics.settings import AppSettings


@pytest.fixture
def report_file(tmp_path: Path, sample_xlsx: bytes) -> Path:
    path = tmp_path / "выгрузка.xlsx"
    path.write_bytes(sample_xlsx)
    return path


@pytest.fixture
def no_config(tmp_path: Path) -> list[str]:
    return ["--config", str(tmp_path / "none.toml")]


def test_prints_table(
    report_file: Path, no_config: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["summary", str(report_file), *no_config]) == EXIT_OK
    out = capsys.readouterr().out
    assert "Отчет о продажах с 01.11.26 по 30.11.26" in out
    assert "Бар" in out
    assert "20 500" in out  # Бар без обслуживания
    assert "22 550" in out  # Бар с обслуживанием
    assert "80 010" in out
    assert "87 371" in out
    assert "38 036" in out  # валовый доход от продаж без обслуживания
    assert "от продаж без обслуживания" in out
    assert "Сверка с итогом файла: совпадает" in out
    assert "На что обратить внимание: 3" in out


def test_writes_excel(report_file: Path, no_config: list[str], tmp_path: Path) -> None:
    out = tmp_path / "сводка.xlsx"
    assert main(["summary", str(report_file), "-o", str(out), "--formulas", *no_config]) == EXIT_OK
    assert load_workbook(out)["Сводка"]["G5"].value == "=C5-F5"


def test_json_output(
    report_file: Path, no_config: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    assert (
        main(["summary", str(report_file), "--json", "--margin-base", "with_service", *no_config])
        == 0
    )
    body = json.loads(capsys.readouterr().out)
    assert body["settings"]["margin_base"] == "with_service"
    assert body["total"]["sales"] == 87371
    assert body["total"]["gross"] == 45397


def test_efficiency_column(
    report_file: Path, no_config: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    assert (
        main(
            [
                "summary",
                str(report_file),
                "--last-column",
                "efficiency",
                "--service",
                "none",
                *no_config,
            ]
        )
        == 0
    )
    assert "эффективность" in capsys.readouterr().out


def test_missing_file(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["summary", str(tmp_path / "nope.xlsx")]) == EXIT_USAGE
    assert "Файл не найден" in capsys.readouterr().err


def test_broken_file(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    bad = tmp_path / "bad.xlsx"
    bad.write_bytes(b"nope")
    assert main(["summary", str(bad)]) == EXIT_BAD_INPUT
    assert "Ошибка:" in capsys.readouterr().err


def test_broken_config(
    report_file: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cfg = tmp_path / "bad.toml"
    cfg.write_text("group_by = 42", encoding="utf-8")
    assert main(["summary", str(report_file), "--config", str(cfg)]) == EXIT_BAD_INPUT
    assert "bad.toml" in capsys.readouterr().err


def test_version(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["--version"])
    assert exc.value.code == 0
    assert __version__ in capsys.readouterr().out


def test_bot_without_token_explains_what_to_do(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)  # чтобы не подхватить настоящий .env
    monkeypatch.delenv("RESTO_BOT_TOKEN", raising=False)
    assert main(["bot"]) == EXIT_USAGE
    assert "RESTO_BOT_TOKEN" in capsys.readouterr().err


def test_bot_with_empty_allow_list_starts_in_setup_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("RESTO_BOT_TOKEN", "42:TEST")
    monkeypatch.delenv("RESTO_BOT_ALLOWED_USERS", raising=False)
    started: list[frozenset[int]] = []

    async def fake_polling(settings: AppSettings) -> None:  # вместо сети Telegram
        started.append(settings.allowed_user_ids)

    monkeypatch.setattr("resto_analytics.bot.app.run_polling", fake_polling)
    assert main(["bot"]) == EXIT_OK
    assert started == [frozenset()]
    assert "Внимание: RESTO_BOT_ALLOWED_USERS пуст" in capsys.readouterr().err


@pytest.fixture
def bot_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("RESTO_BOT_TOKEN", "42:TEST")
    monkeypatch.setenv("RESTO_BOT_ALLOWED_USERS", "111")
    return monkeypatch


def _failing_polling(error: BaseException):  # type: ignore[no-untyped-def]
    async def fake(settings: AppSettings) -> None:
        raise error

    return fake


def test_bot_without_internet_says_what_to_check(
    bot_env: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    error = TelegramNetworkError(method=GetMe(), message="Cannot connect to host api.telegram.org")
    bot_env.setattr("resto_analytics.bot.app.run_polling", _failing_polling(error))
    assert main(["bot"]) == EXIT_NETWORK
    err = capsys.readouterr().err
    assert "Нет связи с api.telegram.org" in err
    assert "Test-NetConnection" in err
    assert "Traceback" not in err


def test_bot_with_revoked_token(
    bot_env: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    error = TelegramUnauthorizedError(method=GetMe(), message="Unauthorized")
    bot_env.setattr("resto_analytics.bot.app.run_polling", _failing_polling(error))
    assert main(["bot"]) == EXIT_USAGE
    assert "Telegram не принял токен" in capsys.readouterr().err


def test_bot_stopped_with_ctrl_c(
    bot_env: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    bot_env.setattr("resto_analytics.bot.app.run_polling", _failing_polling(KeyboardInterrupt()))
    assert main(["bot"]) == EXIT_OK
    assert "Бот остановлен" in capsys.readouterr().err


def test_bot_with_a_database_from_a_newer_bot(
    bot_env: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    error = DatabaseError("База сделана более новой версией бота")
    bot_env.setattr("resto_analytics.bot.app.run_polling", _failing_polling(error))
    assert main(["bot"]) == EXIT_USAGE
    assert "более новой версией бота" in capsys.readouterr().err
