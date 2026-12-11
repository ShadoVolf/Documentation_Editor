"""Сквозные проверки команд управления пользователями (шаг 9.1).

Команды запускаются отдельным процессом — проверяется настоящая точка
входа main.py, разбор аргументов, ввод пароля без эха и код возврата.
Пароль передаётся только через стандартный ввод (в реальном запуске его
вводят с клавиатуры).

На машине без СУБД выполняются вместе с остальными интеграционными
тестами — пропускаются.
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
ADMIN_PASSWORD = "Пароль-админа-2026"
EDITOR_PASSWORD = "Пароль-редактора-2026"


def _write_test_config(tmp_path: Path, *, port: int | None = None) -> Path:
    """config.ini с параметрами тестовой базы (из DE_TEST_DATABASE_URL)."""
    from tests.conftest import make_test_config

    cfg = make_test_config()
    lines = [
        "[server]",
        "open_browser = false",
        "[database]",
        f"host = {cfg.db_host}",
        f"port = {port or cfg.db_port}",
        f"name = {cfg.db_name}",
        f"user = {cfg.db_user}",
        f"password = {cfg.db_password}",
    ]
    config_path = tmp_path / "config.ini"
    config_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return config_path


def _run_main(config_path: Path, *args: str, stdin: str = "") -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(REPO_ROOT / "main.py"), *args, "--config", str(config_path)],
        cwd=REPO_ROOT,
        input=stdin,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
        check=False,
    )


def _twice(password: str) -> str:
    """Ввод пароля и его подтверждения."""
    return f"{password}\n{password}\n"


def test_user_add_list_passwd(db_engine, tmp_path):
    config_path = _write_test_config(tmp_path)
    from app.services import auth as auth_service

    listing = _run_main(config_path, "user-list")
    assert listing.returncode == 0, listing.stdout + listing.stderr
    assert "Пользователей нет." in listing.stdout

    # первый пользователь без явной роли — администратор
    added = _run_main(
        config_path, "user-add", "admin1", "--name", "Анна", stdin=_twice(ADMIN_PASSWORD)
    )
    assert added.returncode == 0, added.stdout + added.stderr
    assert "Создан пользователь admin1 (Анна), роль: администратор." in added.stdout
    assert "Вход по паролю пока выключен" in added.stdout
    # пароль не напечатан
    assert ADMIN_PASSWORD not in added.stdout + added.stderr

    added = _run_main(
        config_path, "user-add", "editor1", "--name", "Борис", stdin=_twice(EDITOR_PASSWORD)
    )
    assert added.returncode == 0, added.stdout + added.stderr
    assert "Создан пользователь editor1 (Борис), роль: редактор." in added.stdout

    listing = _run_main(config_path, "user-list")
    assert listing.returncode == 0, listing.stdout + listing.stderr
    assert "admin1" in listing.stdout and "Анна" in listing.stdout and "администратор" in listing.stdout
    assert "editor1" in listing.stdout and "Борис" in listing.stdout and "редактор" in listing.stdout
    assert "Вход по паролю выключен" in listing.stdout
    assert auth_service.admin_count() == 1

    changed = _run_main(
        config_path, "user-passwd", "editor1", stdin=_twice("Новый-пароль-2026")
    )
    assert changed.returncode == 0, changed.stdout + changed.stderr
    assert "Пароль пользователя editor1 изменён" in changed.stdout
    assert auth_service.authenticate("editor1", EDITOR_PASSWORD) is None
    assert auth_service.authenticate("editor1", "Новый-пароль-2026") is not None


def test_user_add_rejects_bad_input(db_engine, tmp_path):
    config_path = _write_test_config(tmp_path)
    assert _run_main(
        config_path, "user-add", "admin1", stdin=_twice(ADMIN_PASSWORD)
    ).returncode == 0

    duplicate = _run_main(
        config_path, "user-add", "admin1", stdin=_twice(ADMIN_PASSWORD)
    )
    assert duplicate.returncode == 1
    assert "уже занят" in duplicate.stdout

    short = _run_main(config_path, "user-add", "editor1", stdin=_twice("коротко"))
    assert short.returncode == 1
    assert "не меньше 8 символов" in short.stdout

    mismatch = _run_main(
        config_path, "user-add", "editor1",
        stdin=f"{EDITOR_PASSWORD}\nДругой-пароль-2026\n",
    )
    assert mismatch.returncode == 1
    assert "не совпадают" in mismatch.stdout

    empty = _run_main(config_path, "user-add", "editor1", stdin="\n")
    assert empty.returncode == 1
    assert "Пустой пароль" in empty.stdout

    bad_login = _run_main(config_path, "user-add", "и ван", stdin=_twice(ADMIN_PASSWORD))
    assert bad_login.returncode == 1
    assert "Логин" in bad_login.stdout

    unknown = _run_main(config_path, "user-passwd", "нет-такого", stdin=_twice(EDITOR_PASSWORD))
    assert unknown.returncode == 1
    assert "не найден" in unknown.stdout

    from app.services import auth as auth_service

    assert auth_service.user_count() == 1


def test_user_command_with_unreachable_database(db_engine, tmp_path):
    """База недоступна — понятное сообщение и код возврата 1."""
    config_path = _write_test_config(tmp_path, port=1)
    result = _run_main(config_path, "user-list")
    assert result.returncode == 1
    assert "Команда не выполнена" in result.stdout


def test_user_command_with_broken_config(db_engine, tmp_path):
    config_path = tmp_path / "config.ini"
    config_path.write_text("[server]\nport = не_число\n", encoding="utf-8")
    result = _run_main(config_path, "user-list")
    assert result.returncode == 2
    assert "Ошибка в файле настройки" in result.stdout
