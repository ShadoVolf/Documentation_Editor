"""Общие фикстуры тестов.

Интеграционные тесты выполняются на реальной СУБД. Адрес тестовой базы
задаётся переменной окружения DE_TEST_DATABASE_URL; по умолчанию —
локальный сервер 127.0.0.1:3307 (см. README, раздел «Тесты»).
Если база недоступна, интеграционные тесты пропускаются, модульные —
выполняются всегда.
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine, make_url

from app.config import Config

REPO_ROOT = Path(__file__).resolve().parent.parent

DEFAULT_DB_URL = "mysql+pymysql://root@127.0.0.1:3307/doceditor_test?charset=utf8mb4"

# Таблицы, которые создаёт приложение (очищаются перед каждым тестом).
APP_TABLES = (
    "app_session",
    "app_user",
    "doc_change_entry",
    "documentation_revision",
    "documentation_image",
    "documentation",
    "program_repo",
)
EXISTING_TABLES = ("programs_changes", "programs_type")


def make_test_config(**overrides) -> Config:
    """Конфигурация для тестовой базы из переменной окружения."""
    url = make_url(os.environ.get("DE_TEST_DATABASE_URL", DEFAULT_DB_URL))
    params = dict(
        db_host=url.host or "127.0.0.1",
        db_port=url.port or 3306,
        db_name=url.database or "doceditor_test",
        db_user=url.username or "root",
        db_password=url.password or "",
        db_time_zone=overrides.pop("db_time_zone", "SYSTEM"),
    )
    params.update(overrides)
    return Config(**params)


@pytest.fixture(scope="session")
def db_engine() -> Engine:
    """Движок тестовой базы; при недоступном сервере — пропуск интеграционных тестов."""
    cfg = make_test_config()
    server_url = (
        f"mysql+pymysql://{cfg.db_user}:{cfg.db_password}@{cfg.db_host}:{cfg.db_port}/"
        f"?charset=utf8mb4"
    )
    server = create_engine(server_url, pool_pre_ping=True)
    try:
        with server.connect() as conn:
            conn.execute(
                text(
                    f"CREATE DATABASE IF NOT EXISTS `{cfg.db_name}` CHARACTER SET utf8mb4"
                )
            )
            conn.commit()
    except Exception as exc:  # noqa: BLE001 — сервер недоступен: пропускаем интеграционные
        pytest.skip(f"Тестовая база недоступна ({exc}); интеграционные тесты пропущены")
    finally:
        server.dispose()
    engine = create_engine(
        f"mysql+pymysql://{cfg.db_user}:{cfg.db_password}@{cfg.db_host}:{cfg.db_port}/{cfg.db_name}"
        f"?charset=utf8mb4",
        pool_pre_ping=True,
    )
    return engine


@pytest.fixture(scope="session")
def prepared_schema(db_engine: Engine) -> Engine:
    """Свежая схема: существующие таблицы программ + таблицы приложения."""
    from tools.db_init import run_init

    cfg = make_test_config()
    with db_engine.connect() as conn:
        conn.execute(text("SET FOREIGN_KEY_CHECKS = 0"))
        for table in APP_TABLES + EXISTING_TABLES:
            conn.execute(text(f"DROP TABLE IF EXISTS `{table}`"))
        conn.execute(text("SET FOREIGN_KEY_CHECKS = 1"))
        conn.commit()
        existing_ddl = (REPO_ROOT / "sql" / "002_existing_tables_test.sql").read_text(encoding="utf-8")
        for statement in existing_ddl.split(";"):
            if statement.strip():
                conn.execute(text(statement))
        conn.commit()
    created, _actions = run_init(cfg)
    assert set(created) >= set(APP_TABLES)
    return db_engine


@pytest.fixture(autouse=True)
def clean_tables(request):
    """Очистить таблицы и вернуть движок приложения на тестовую базу.

    Тесты, помеченные маркером `no_db`, выполняются без базы: фикстура
    не создаёт соединение. Остальные тесты получают свежую схему
    и очищенные таблицы.
    """
    from app import db as app_db
    from tools.db_init import run_init

    if "no_db" in request.keywords:
        yield None
        return

    prepared = request.getfixturevalue("prepared_schema")
    cfg = make_test_config()
    with prepared.connect() as conn:
        conn.execute(text("SET FOREIGN_KEY_CHECKS = 0"))
        for table in APP_TABLES + EXISTING_TABLES:
            conn.execute(text(f"TRUNCATE TABLE `{table}`"))
        conn.execute(text("SET FOREIGN_KEY_CHECKS = 1"))
        conn.commit()

    # Повторная инициализация таблиц приложения (должна быть безопасной).
    created, _ = run_init(cfg)
    assert set(created) >= set(APP_TABLES)

    # Обёртки app.db работают через модульный движок.
    app_db.reset_engine(cfg)
    yield prepared
    app_db.reset_engine(None)


def seed_programs(engine: Engine, programs: list[dict]) -> list[int]:
    """Вставить программы в programs_type и вернуть их ID."""
    ids = []
    with engine.connect() as conn:
        for program in programs:
            result = conn.execute(
                text(
                    "INSERT INTO `programs_type` (`Name`, `File`, `Note`) "
                    "VALUES (:name, :file, :note)"
                ),
                program,
            )
            ids.append(result.lastrowid)
        conn.commit()
    return ids


def seed_changes(engine: Engine, program_id: int, entries: list[str]) -> list[int]:
    """Вставить записи истории в programs_changes (Date задаётся явно)."""
    ids = []
    with engine.connect() as conn:
        for entry in entries:
            result = conn.execute(
                text(
                    "INSERT INTO `programs_changes` (`ProgramID`, `Text`, `Date`) "
                    "VALUES (:pid, :text, NOW())"
                ),
                {"pid": program_id, "text": entry},
            )
            ids.append(result.lastrowid)
        conn.commit()
    return ids
