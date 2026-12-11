"""Соединение с MySQL и обёртки запросов.

По образцу `ResonatorGraph/db.py` приложения DashBoard: SQLAlchemy 2,
драйвер PyMySQL, запросы `text()` с именованными параметрами
(стиль `:name`).

Правила соединения:
    * кодировка сеанса — utf8mb4 (SET NAMES utf8mb4 при каждом соединении);
    * часовой пояс сеанса берётся из config.ini ([database] time_zone) —
      от него зависит значение столбцов TIMESTAMP, например `Date`
      в таблице `programs_changes`;
    * pool_pre_ping=True — разорванные соединения восстанавливаются;
    * размер пула — 5 соединений.

Ошибки базы преобразуются в понятные сообщения на русском языке
(см. `translate_db_error`): приложение показывает их пользователю
вместо трассировки.
"""
from __future__ import annotations

import re
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass

from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL, Engine
from sqlalchemy.event import listen
from sqlalchemy.exc import SQLAlchemyError

from app.config import Config


class DatabaseError(Exception):
    """Ошибка работы с базой с понятным сообщением на русском языке."""


@dataclass(frozen=True)
class ExecResult:
    """Результат записи: число затронутых строк и ID вставленной строки."""

    rowcount: int = 0
    lastrowid: int | None = None


_engine: Engine | None = None
_engine_config: Config | None = None


# ----------------------------------------------------------------------
# Движок
# ----------------------------------------------------------------------
def build_url(cfg: Config) -> URL:
    """Строка подключения mysql+pymysql с кодировкой utf8mb4."""
    return URL.create(
        drivername="mysql+pymysql",
        username=cfg.db_user,
        password=cfg.db_password,
        host=cfg.db_host,
        port=cfg.db_port,
        database=cfg.db_name,
        query={"charset": cfg.db_charset},
    )


def _on_connect(dbapi_connection, _record) -> None:
    """Настройка каждого соединения: кодировка и часовой пояс."""
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute("SET NAMES utf8mb4")
        time_zone = "SYSTEM"
        if _engine_config is not None:
            time_zone = _engine_config.db_time_zone or "SYSTEM"
        cursor.execute("SET time_zone = %s", (time_zone,))
    finally:
        cursor.close()


def create_engine_from_config(cfg: Config) -> Engine:
    """Создать движок SQLAlchemy по настройкам."""
    engine = create_engine(
        build_url(cfg),
        pool_pre_ping=True,
        pool_size=cfg.db_pool_size,
        pool_recycle=3600,
        pool_reset_on_return="commit",
    )
    set_engine_config(cfg)
    listen(engine, "connect", _on_connect)
    return engine


def set_engine_config(cfg: Config) -> None:
    """Запомнить конфигурацию для настройки новых соединений."""
    global _engine_config
    _engine_config = cfg


def init_engine(cfg: Config) -> Engine:
    """Создать и запомнить движок приложения (используется обёртками)."""
    global _engine
    _engine = create_engine_from_config(cfg)
    return _engine


def get_engine() -> Engine:
    """Текущий движок. Без инициализации поднимает DatabaseError."""
    if _engine is None:
        raise DatabaseError(
            "Соединение с базой не настроено. Запустите приложение или "
            "вызовите init_engine."
        )
    return _engine


def set_engine(engine: Engine | None) -> None:
    """Подменить движок (для тестов)."""
    global _engine
    _engine = engine


def reset_engine(cfg: Config | None = None) -> None:
    """Закрыть текущий движок и создать новый (после правки настроек)."""
    global _engine
    if _engine is not None:
        _engine.dispose()
    if cfg is not None:
        init_engine(cfg)
    else:
        _engine = None


# ----------------------------------------------------------------------
# Преобразование ошибок
# ----------------------------------------------------------------------
def translate_db_error(exc: Exception) -> str:
    """Понятное сообщение на русском языке по коду ошибки MySQL/PyMySQL."""
    code, message = _extract_code(exc)
    if code in (2002, 2003, 2006):
        return (
            "Не удалось подключиться к серверу MySQL. Проверьте, что сервер "
            f"запущен и доступен по адресу из настройки. ({message})"
        )
    if code in (1044, 1045):
        return (
            "Сервер MySQL отказал в доступе: проверьте имя пользователя, "
            f"пароль и права на базу данных. ({message})"
        )
    if code == 1049:
        return (
            "База данных не найдена. Проверьте имя базы в настройке "
            f"database.name. ({message})"
        )
    if code == 1146:
        return (
            "Таблица не найдена в базе данных. Запустите tools/db_init.py "
            f"для создания таблиц приложения. ({message})"
        )
    if code == 1054:
        return (
            "Столбец не найден: структура базы отличается от ожидаемой. "
            f"Проверьте версию таблиц. ({message})"
        )
    if code == 1062:
        return (
            "Запись с такими данными уже существует (нарушение уникальности). "
            f"({message})"
        )
    if code == 1451:
        return (
            "Нельзя удалить запись: на неё ссылаются другие данные. "
            f"({message})"
        )
    if code == 1406:
        return f"Значение слишком длинное для столбца базы данных. ({message})"
    return f"Ошибка базы данных: {message}"


def _extract_code(exc: Exception) -> tuple[int | None, str]:
    """Достать код ошибки MySQL из исключения SQLAlchemy или PyMySQL."""
    original = getattr(exc, "orig", None) or exc
    args = getattr(original, "args", ())
    code = None
    if args:
        first = args[0]
        if isinstance(first, int):
            code = first
        elif isinstance(first, str) and first.isdigit():
            code = int(first)
    message = str(original)
    return code, message


def wrap_db_errors(func):
    """Декоратор: превращает ошибки SQLAlchemy в DatabaseError с сообщением."""

    def wrapper(*args, **kwargs):
        try:
            return func(*args, **kwargs)
        except DatabaseError:
            raise
        except SQLAlchemyError as exc:
            raise DatabaseError(translate_db_error(exc)) from exc

    wrapper.__name__ = func.__name__
    wrapper.__doc__ = func.__doc__
    return wrapper


# ----------------------------------------------------------------------
# Обёртки запросов
# ----------------------------------------------------------------------
@wrap_db_errors
def fetchall(sql: str, **params) -> list[dict]:
    """Выполнить SELECT и вернуть список строк-словарей."""
    with get_engine().connect() as conn:
        result = conn.execute(text(sql), params)
        rows = result.mappings().all()
        return [dict(row) for row in rows]


@wrap_db_errors
def fetchone(sql: str, **params) -> dict | None:
    """Выполнить SELECT и вернуть первую строку или None."""
    with get_engine().connect() as conn:
        result = conn.execute(text(sql), params)
        row = result.mappings().first()
        return dict(row) if row is not None else None


@wrap_db_errors
def execute(sql: str, **params) -> ExecResult:
    """Выполнить запрос на запись и зафиксировать изменения.

    Возвращает число затронутых строк и lastrowid для INSERT
    (нужно для таблиц без транзакций, например `programs_changes`).
    """
    with get_engine().connect() as conn:
        result = conn.execute(text(sql), params)
        lastrowid = getattr(result, "lastrowid", None)
        rowcount = result.rowcount
        conn.commit()
        return ExecResult(rowcount=rowcount, lastrowid=lastrowid)


@wrap_db_errors
def execute_raw(sql: str, params: dict | None = None) -> ExecResult:
    """Выполнить произвольный запрос (DDL, миграции) и зафиксировать.

    Отличается от `execute` тем, что параметры передаются словарём
    (как в модуле Documentation) и допускаются запросы без параметров.
    """
    with get_engine().connect() as conn:
        result = conn.execute(text(sql), params or {})
        lastrowid = getattr(result, "lastrowid", None)
        rowcount = result.rowcount
        conn.commit()
        return ExecResult(rowcount=rowcount, lastrowid=lastrowid)


@wrap_db_errors
def check_connection() -> dict | None:
    """Проверить соединение: SELECT 1 и версия сервера.

    Возвращает словарь с версией сервера или None при недоступной базе.
    """
    try:
        row = fetchone("SELECT VERSION() AS server_version")
    except DatabaseError:
        return None
    return row


class Transaction:
    """Соединение с открытой транзакцией для последовательности запросов.

    Обычные обёртки (`fetchone`, `execute`) открывают и фиксируют
    отдельное соединение на каждый запрос; для проверок, которые должны
    пройти атомарно (сохранение статьи с проверкой исходной ревизии),
    запросы выполняются на одном соединении. `SELECT ... FOR UPDATE`
    внутри транзакции блокирует строку до фиксации.
    """

    def __init__(self, conn):
        self._conn = conn

    def fetchall(self, sql: str, **params) -> list[dict]:
        result = self._conn.execute(text(sql), params)
        return [dict(row) for row in result.mappings().all()]

    def fetchone(self, sql: str, **params) -> dict | None:
        result = self._conn.execute(text(sql), params)
        row = result.mappings().first()
        return dict(row) if row is not None else None

    def execute(self, sql: str, **params) -> ExecResult:
        result = self._conn.execute(text(sql), params)
        lastrowid = getattr(result, "lastrowid", None)
        return ExecResult(rowcount=result.rowcount, lastrowid=lastrowid)


@contextmanager
def transaction() -> Iterator[Transaction]:
    """Открыть транзакцию и зафиксировать её при выходе без ошибок.

    При исключении транзакция откатывается, соединение возвращается
    в пул. Ошибки базы переводятся в `DatabaseError` с понятным
    сообщением так же, как у обычных обёрток.
    """
    conn = get_engine().connect()
    try:
        conn.execute(text("SET NAMES utf8mb4"))
        yield Transaction(conn)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


# ----------------------------------------------------------------------
# Именованные параметры в стиле %(name)s (совместимость с модулем)
# ----------------------------------------------------------------------
_FMT_NAMED = re.compile(r"%\((\w+)\)s")


def convert_percent_params(sql: str, params: dict | None = None) -> tuple[str, dict]:
    """Перевести SQL со стиль-параметрами %(name)s в стиль :name.

    Функции модуля Documentation используют %(name)s; SQLAlchemy — :name.
    Перевод нужен, чтобы перенесённые запросы работали без правки.
    """
    if params is None:
        return sql, {}

    def _replace(match: re.Match) -> str:
        name = match.group(1)
        if name not in params:
            raise DatabaseError(f"В запросе есть параметр :{name}, но он не передан")
        return f":{name}"

    converted = _FMT_NAMED.sub(_replace, sql)
    used = set(_FMT_NAMED.findall(sql))
    unused = set(params) - used
    if unused:
        raise DatabaseError(
            "Переданы параметры, которых нет в запросе: " + ", ".join(sorted(unused))
        )
    return converted, dict(params)


__all__ = [
    "DatabaseError",
    "ExecResult",
    "build_url",
    "check_connection",
    "convert_percent_params",
    "create_engine_from_config",
    "execute",
    "execute_raw",
    "fetchall",
    "fetchone",
    "get_engine",
    "init_engine",
    "reset_engine",
    "set_engine",
    "set_engine_config",
    "transaction",
    "translate_db_error",
]
