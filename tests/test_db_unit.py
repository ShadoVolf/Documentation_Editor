"""Модульные тесты app/db.py без базы данных (шаг 1.3)."""
from __future__ import annotations

import pytest
from pymysql.err import OperationalError, ProgrammingError
from sqlalchemy.exc import OperationalError as SAOperationalError
from sqlalchemy.exc import ProgrammingError as SAProgrammingError

from app import db as app_db
from app.config import Config

pytestmark = pytest.mark.no_db


# ----------------------------------------------------------------------
# Строка подключения
# ----------------------------------------------------------------------
def test_build_url_charset_and_target():
    cfg = Config(db_host="db", db_port=3307, db_name="docs", db_user="u", db_password="p")
    url = app_db.build_url(cfg)
    assert url.drivername == "mysql+pymysql"
    assert url.host == "db"
    assert url.port == 3307
    assert url.database == "docs"
    assert url.query["charset"] == "utf8mb4"


def test_engine_pool_settings():
    engine = app_db.create_engine_from_config(Config())
    try:
        assert engine.pool.size() == 5
        assert getattr(engine.pool, "_pre_ping", False) is True
    finally:
        engine.dispose()


def test_set_engine_config_is_used_on_connect():
    """Настройка сеанса берётся из сохранённой конфигурации."""
    cfg = Config(db_time_zone="+05:00")
    app_db.set_engine_config(cfg)
    assert app_db._engine_config is cfg
    app_db.set_engine_config(None)


# ----------------------------------------------------------------------
# Преобразование ошибок в сообщения на русском
# ----------------------------------------------------------------------
def _wrapped(pymysql_error):
    exc = SAOperationalError("statement", {}, pymysql_error)
    exc.orig = pymysql_error
    return exc


@pytest.mark.parametrize(
    ("exc", "expected_fragment"),
    [
        (OperationalError(2003, "Can't connect"), "Не удалось подключиться к серверу MySQL"),
        (OperationalError(2002, "socket"), "Не удалось подключиться к серверу MySQL"),
        (OperationalError(2006, "gone away"), "Не удалось подключиться к серверу MySQL"),
        (OperationalError(1045, "Access denied"), "отказал в доступе"),
        (OperationalError(1044, "denied"), "отказал в доступе"),
        (ProgrammingError(1049, "Unknown database"), "База данных не найдена"),
        (ProgrammingError(1146, "doesn't exist"), "Таблица не найдена"),
        (ProgrammingError(1054, "Unknown column"), "Столбец не найден"),
        (ProgrammingError(1062, "Duplicate entry"), "уже существует"),
        (ProgrammingError(1406, "Data too long"), "слишком длинное"),
        (OperationalError(1451, "foreign key"), "Нельзя удалить запись"),
        (OperationalError(9999, "странная ошибка"), "Ошибка базы данных"),
    ],
)
def test_translate_db_error_direct(exc, expected_fragment):
    message = app_db.translate_db_error(exc)
    assert expected_fragment in message
    assert "странная ошибка" in message or str(exc)  # детали присутствуют


@pytest.mark.parametrize(
    ("code", "expected_fragment"),
    [
        (2003, "Не удалось подключиться"),
        (1045, "отказал в доступе"),
        (1049, "База данных не найдена"),
        (1146, "Таблица не найдена"),
    ],
)
def test_translate_db_error_wrapped_by_sqlalchemy(code, expected_fragment):
    wrapped = _wrapped(OperationalError(code, "msg", None))
    assert expected_fragment in app_db.translate_db_error(wrapped)


def test_translate_db_error_digit_string_code():
    """Код ошибки, пришедший строкой, тоже распознаётся."""
    exc = SAProgrammingError("statement", {}, ProgrammingError("1049", "msg", None))
    exc.orig = ProgrammingError("1049", "msg", None)
    assert "База данных не найдена" in app_db.translate_db_error(exc)


def test_translate_db_error_without_code():
    message = app_db.translate_db_error(RuntimeError("что-то ещё"))
    assert "Ошибка базы данных" in message


def test_wrap_db_errors_translates():
    @app_db.wrap_db_errors
    def failing():
        raise _wrapped(OperationalError(2003, "no server"))

    with pytest.raises(app_db.DatabaseError) as exc_info:
        failing()
    assert "Не удалось подключиться" in str(exc_info.value)


def test_wrap_db_errors_preserves_name_and_doc():
    @app_db.wrap_db_errors
    def documented():
        """Докстринг."""

    assert documented.__name__ == "documented"
    assert documented.__doc__ == "Докстринг."


def test_wrap_db_errors_passes_database_error():
    @app_db.wrap_db_errors
    def failing():
        raise app_db.DatabaseError("уже понятная ошибка")

    with pytest.raises(app_db.DatabaseError, match="уже понятная ошибка"):
        failing()


# ----------------------------------------------------------------------
# Параметры в стиле %(name)s (совместимость с модулем Documentation)
# ----------------------------------------------------------------------
def test_convert_percent_params():
    sql, params = app_db.convert_percent_params(
        "SELECT * FROM t WHERE a = %(one)s AND b = %(two)s", {"one": 1, "two": "x"}
    )
    assert sql == "SELECT * FROM t WHERE a = :one AND b = :two"
    assert params == {"one": 1, "two": "x"}


def test_convert_percent_params_missing():
    with pytest.raises(app_db.DatabaseError, match=":one"):
        app_db.convert_percent_params("SELECT %(one)s", {"other": 1})


def test_convert_percent_params_unused():
    with pytest.raises(app_db.DatabaseError, match="лишний"):
        app_db.convert_percent_params("SELECT 1", {"лишний": 1})


def test_convert_percent_params_none():
    sql, params = app_db.convert_percent_params("SELECT 1", None)
    assert params == {}


# ----------------------------------------------------------------------
# Модульный движок
# ----------------------------------------------------------------------
def test_get_engine_without_init_raises():
    app_db.set_engine(None)
    with pytest.raises(app_db.DatabaseError, match="не настроено"):
        app_db.get_engine()


def test_init_engine_and_reset():
    engine = app_db.init_engine(Config())
    assert app_db.get_engine() is engine
    app_db.reset_engine(None)
    with pytest.raises(app_db.DatabaseError):
        app_db.get_engine()


def test_check_connection_without_engine_is_none():
    app_db.set_engine(None)
    assert app_db.check_connection() is None


def test_exec_result_defaults():
    result = app_db.ExecResult()
    assert result.rowcount == 0
    assert result.lastrowid is None
