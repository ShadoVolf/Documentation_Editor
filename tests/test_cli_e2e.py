"""Сквозные проверки запуска инструментов командной строки на реальной базе.

Тесты запускают `python tools/db_init.py` и `python tools/db_audit.py`
отдельным процессом — так проверяется настоящая точка входа
(`if __name__ == "__main__"`), разбор аргументов и код возврата.
На машине без СУБД выполняются вместе с остальными интеграционными
тестами — пропускаются.
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


def _write_test_config(tmp_path: Path) -> Path:
    """config.ini с параметрами тестовой базы (из DE_TEST_DATABASE_URL)."""
    from tests.conftest import make_test_config

    cfg = make_test_config()
    lines = [
        "[database]",
        f"host = {cfg.db_host}",
        f"port = {cfg.db_port}",
        f"name = {cfg.db_name}",
        f"user = {cfg.db_user}",
        f"password = {cfg.db_password}",
        "[user]",
        "name = Тест CLI",
    ]
    config_path = tmp_path / "config.ini"
    config_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return config_path


def _run_tool(script: str, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(REPO_ROOT / "tools" / script), *args],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def test_db_init_cli_end_to_end(db_engine, tmp_path):
    """python tools/db_init.py работает от начала до конца на реальной базе."""
    config_path = _write_test_config(tmp_path)
    result = _run_tool("db_init.py", "--config", str(config_path))
    assert result.returncode == 0, result.stdout + result.stderr
    from tests.conftest import make_test_config

    cfg = make_test_config()
    assert f"База: {cfg.db_user}@{cfg.db_host}:{cfg.db_port}/{cfg.db_name}" in result.stdout
    assert "Таблицы приложения на месте" in result.stdout
    assert "documentation" in result.stdout
    assert "Готово." in result.stdout


def test_db_audit_cli_end_to_end(db_engine, tmp_path):
    """python tools/db_audit.py печатает отчёт и сохраняет его с --output."""
    config_path = _write_test_config(tmp_path)
    output_path = tmp_path / "audit-report.md"
    result = _run_tool(
        "db_audit.py", "--config", str(config_path), "--output", str(output_path)
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Диагностика сервера" in result.stdout
    assert "Отчёт сохранён" in result.stdout
    report = output_path.read_text(encoding="utf-8")
    assert "Объём данных" in report
    assert "Поведение столбца Date" in report
    assert "Права пользователя базы" in report
