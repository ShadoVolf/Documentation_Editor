"""Вход по учётным данным из таблицы «Пользователи» базы данных.

Механика перенесена из RoketBot (auth_service.py): логин и пароль
проверяются по общей таблице пользователей (по умолчанию
``пользователи``; если её нет — пробуется ``users``), а роль решает,
что разрешено вошедшему:

    * роль «Администратор» (``auth.admin_role``) — полное право:
      редактирование документации, настройки, пользователи;
    * любая другая роль — только чтение документации (шаг 11.1).

Колонки таблицы подбираются автоматически, если не заданы явно в
config.ini (``auth.users_table`` — таблица, имена колонок пока
подбираются по синонимам, как в RoketBot):

    * логин — login, логин, username, user, name, имя, email, почта;
    * пароль — password, пароль, pass, passwd, pwd;
    * роль — Role, роль, role_id, id_role, users_roles_id.

Роль в таблице может храниться двумя способами (проверяются оба):

    * текстом («Администратор», «Наблюдатель») — сравнивается без
      учёта регистра с ``auth.admin_role``;
    * числом-ссылкой на справочник ролей (``auth.roles_table``,
      по умолчанию ``users_roles_id``) — имя роли берётся из справочника
      по колонкам id/name.

Пароли в таблице пользователей: сравниваются открытым текстом, а если
в БД хранится hex-хеш длиной 32/40/64 символа — по MD5/SHA-1/SHA-256,
как в RoketBot. Пустой пароль в БД не даёт войти.

Таблицы приложения Documentation Editor при этом остаются в силе:
пользователь, вошедший по общей таблице, синхронизируется в ``app_user``
(см. app/services/auth.py), где хранятся его сеансы, имя и внутренняя
роль. Пароль наружу не копируется: в ``app_user.PasswordHash`` записывается
маркер ``external-db``, который локальную проверку пароля не проходит.
"""
from __future__ import annotations

import hashlib
import logging
import secrets
from typing import Any

from app.db import DatabaseError, fetchall, fetchone

log = logging.getLogger(__name__)

# Кандидаты колонок таблицы пользователей (как в RoketBot).
LOGIN_CANDIDATES = (
    "login", "логин", "username", "user", "name", "имя", "email", "почта",
)
PASSWORD_CANDIDATES = ("password", "пароль", "pass", "passwd", "pwd")
ROLE_CANDIDATES = ("role", "роль", "role_id", "id_role", "users_roles_id")
# Колонка с именем для подписи статей — необязательная.
NAME_CANDIDATES = ("name", "имя", "fio", "фио", "full_name", "фио")


class DbAuthUnavailable(Exception):
    """Схема авторизации в БД не готова (нет таблицы или колонок логина/пароля)."""


def pick_column(columns: list[str], configured: str, candidates: tuple[str, ...]) -> str | None:
    """Колонка по имени из настройки (без учёта регистра) или по синонимам."""
    if configured:
        for col in columns:
            if col.lower() == configured.strip().lower():
                return col
    lowered = {col.lower(): col for col in columns}
    for cand in candidates:
        got = lowered.get(cand.lower())
        if got:
            return got
    return None


def verify_password(stored: Any, given: str) -> bool:
    """Пароль из таблицы: открытый текст или hex-хеш MD5/SHA-1/SHA-256.

    Пустой пароль в БД вход не даёт. Сравнение — ``secrets.compare_digest``,
    чтобы время ответа не подсказывало длину совпадения.
    """
    stored = str(stored or "")
    if not stored.strip():
        return False  # пустой пароль в БД не даёт войти
    if secrets.compare_digest(stored.encode("utf-8"), given.encode("utf-8")):
        return True
    hexed = stored.strip().lower()
    algo = {32: "md5", 40: "sha1", 64: "sha256"}.get(len(hexed))
    if algo and all(c in "0123456789abcdef" for c in hexed):
        digest = hashlib.new(algo, given.encode("utf-8")).hexdigest()
        return secrets.compare_digest(hexed, digest)
    return False


def _table_columns(table: str) -> list[str]:
    """Колонки таблицы в текущей схеме; пустой список — таблицы нет."""
    rows = fetchall(
        "SELECT COLUMN_NAME AS name FROM information_schema.COLUMNS "
        "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = :t",
        t=table,
    )
    return [str(row["name"]) for row in rows]


def resolve_role_name(role_id: Any, roles_table: str) -> str | None:
    """Имя роли из справочника (users_roles_id) по значению поля Role."""
    if role_id in (None, ""):
        return None
    try:
        columns = _table_columns(roles_table)
        if not columns:
            return None
        id_col = pick_column(columns, "id", ("id",))
        name_col = pick_column(columns, "name", ("name", "название", "имя"))
        if not id_col or not name_col:
            return None
        row = fetchone(
            f"SELECT `{name_col}` AS role_name FROM `{roles_table}` "
            f"WHERE `{id_col}` = :rid LIMIT 1",
            rid=role_id,
        )
        if row and row.get("role_name") is not None:
            return str(row["role_name"]).strip()
    except DatabaseError as exc:  # справочника может не быть — это не ошибка входа
        log.warning("Не удалось получить имя роли (id=%s) из %s: %s",
                    role_id, roles_table, exc)
    return None


def status(users_table: str, roles_table: str, admin_role: str) -> dict:
    """Готовность авторизации через БД: найдены ли таблица и колонки.

    Используется настройками («Проверить таблицу») и решением о включении
    входа без локальных пользователей: если таблицу найти нельзя, вход
    по БД заблокирует всех, и включать его нельзя.
    """
    result: dict[str, Any] = {
        "ok": False,
        "users_table": users_table,
        "roles_table": roles_table,
        "admin_role": admin_role,
        "login_col": None,
        "password_col": None,
        "role_col": None,
        "users": 0,
        "admins": 0,
        "detail": "",
    }
    table = users_table
    columns = _table_columns(table)
    if not columns and table.lower() != "users":
        table = "users"
        columns = _table_columns(table)
    result["users_table"] = table
    if not columns:
        result["detail"] = f"Таблица {users_table!r} не найдена в базе (пробовалась и таблица users)."
        return result
    login_col = pick_column(columns, "", LOGIN_CANDIDATES)
    password_col = pick_column(columns, "", PASSWORD_CANDIDATES)
    role_col = pick_column(columns, "", ROLE_CANDIDATES)
    result["login_col"] = login_col
    result["password_col"] = password_col
    result["role_col"] = role_col
    if not login_col or not password_col:
        result["detail"] = (
            f"В таблице {table!r} не найдены колонки логина и пароля "
            "(ожидаются login/логин и password/пароль)."
        )
        return result
    try:
        row = fetchone(f"SELECT COUNT(*) AS cnt FROM `{table}`")
        result["users"] = int(row["cnt"]) if row else 0
        if role_col:
            admins = _count_admins(table, role_col, roles_table, admin_role)
            result["admins"] = admins
    except DatabaseError as exc:
        result["detail"] = str(exc)
        return result
    result["ok"] = True
    return result


def _count_admins(table: str, role_col: str, roles_table: str, admin_role: str) -> int:
    """Число пользователей с ролью «Администратор» (текстом или по справочнику).

    Справочник читается целиком (он небольшой): соответствие id → имя
    сравнивается в Python, одним запросом к таблице пользователей.
    """
    rows = fetchall(f"SELECT `{role_col}` AS role FROM `{table}`")
    names: dict[str, int] = {}
    for row in rows:
        value = row.get("role")
        if value in (None, ""):
            continue
        if isinstance(value, int) or str(value).strip().isdigit():
            name = resolve_role_name(value, roles_table)
            key = (name or str(value)).strip().lower()
        else:
            key = str(value).strip().lower()
        names[key] = names.get(key, 0) + 1
    return names.get(admin_role.strip().lower(), 0)


def authenticate(
    username: str, password: str, users_table: str, roles_table: str, admin_role: str
) -> dict:
    """Проверить логин и пароль по таблице пользователей БД.

    Возвращает ``{"ok": True, "Login": ..., "Name": ..., "Role": "admin"|"editor"}``
    либо ``{"ok": False, "found": bool, "error": сообщение}`` — ``found``
    отличает неверный пароль существующего пользователя (локальный запасной
    вход не проверяется) от отсутствия логина в общей таблице.

    ``DbAuthUnavailable`` — таблицы или колонок нет: вызывающий код
    переходит к локальной проверке (app_user).
    """
    deny = {"ok": False, "found": False, "error": "Неверный логин или пароль."}
    table = users_table
    columns = _table_columns(table)
    if not columns and table.lower() != "users":
        table = "users"
        columns = _table_columns(table)
    if not columns:
        raise DbAuthUnavailable(
            f"Таблица пользователей {users_table!r} не найдена в базе"
        )
    login_col = pick_column(columns, "", LOGIN_CANDIDATES)
    password_col = pick_column(columns, "", PASSWORD_CANDIDATES)
    role_col = pick_column(columns, "", ROLE_CANDIDATES)
    name_col = pick_column(columns, "", NAME_CANDIDATES)
    if not login_col or not password_col:
        raise DbAuthUnavailable(
            f"В таблице {table!r} не найдены колонки логина/пароля"
        )
    row = fetchone(
        f"SELECT * FROM `{table}` WHERE `{login_col}` = :login LIMIT 1",
        login=username,
    )
    if row is None:
        # Логина нет в общей таблице: локальная проверка ещё возможна.
        return {**deny, "found": False}
    if not verify_password(row.get(password_col), password):
        # Пользователь есть, пароль неверный — локальный вход не проверяется.
        return {**deny, "found": True}
    display_name = username
    if name_col and row.get(name_col):
        display_name = str(row[name_col]).strip() or username
    is_admin = False
    role_value = row.get(role_col) if role_col else None
    if role_value not in (None, ""):
        if isinstance(role_value, int) or str(role_value).strip().isdigit():
            role_name = resolve_role_name(role_value, roles_table) or str(role_value)
        else:
            role_name = str(role_value).strip()
        is_admin = role_name.lower() == admin_role.strip().lower()
    if role_value in (None, ""):
        deny["error"] = (
            "В таблице пользователей не заполнена роль: доступ невозможен. "
            f"Укажите роль (например «{admin_role}») для этого пользователя."
        )
        return {**deny, "found": True}
    return {
        "ok": True,
        "Login": username,
        "Name": display_name,
        "Role": "admin" if is_admin else "editor",
    }


__all__ = [
    "DbAuthUnavailable",
    "LOGIN_CANDIDATES",
    "NAME_CANDIDATES",
    "PASSWORD_CANDIDATES",
    "ROLE_CANDIDATES",
    "authenticate",
    "pick_column",
    "resolve_role_name",
    "status",
    "verify_password",
]
