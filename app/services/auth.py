"""Вход по паролю, сеансы и пользователи (шаг 9.1).

В базе не хранится ни пароль, ни токен сеанса в открытом виде:

    * пароль — хеш scrypt со случайной солью; алгоритм, параметры и соль
      записаны в той же строке (``scrypt$N$r$p$соль$хеш``), поэтому
      параметры можно менять без миграции старых строк; если в сборке
      Python нет scrypt (OpenSSL собран без него) — PBKDF2-HMAC-SHA256
      с 600 000 итераций (``pbkdf2$итерации$соль$хеш``);
    * токен сеанса — 32 случайных байта (``secrets``); в cookie браузера
      лежит сам токен, в базе — только его SHA-256 и срок действия.

Ограничение входа: не более ``LOGIN_MAX_FAILURES`` неудачных попыток
с одного адреса за ``LOGIN_WINDOW_SECONDS`` секунд, затем ответ 429 до
конца окна. Счётчик держится в памяти процесса и сбрасывается при
перезапуске сервера — для локальной сети этого достаточно.

Проверка «последний администратор» и изменение пользователя выполняются
в одной транзакции с блокировкой строк (``SELECT … FOR UPDATE``), чтобы
два одновременных понижения не оставили базу без администратора.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
import time
from collections import deque
from datetime import datetime, timedelta

from app.db import DatabaseError, _extract_code, execute, fetchall, fetchone, transaction

ROLE_ADMIN = "admin"
ROLE_EDITOR = "editor"
ROLES = (ROLE_ADMIN, ROLE_EDITOR)

# Имя cookie сеанса (HttpOnly, SameSite=Strict — ставит app/api/auth.py).
COOKIE_NAME = "de_session"

LOGIN_MIN_LENGTH = 2
LOGIN_MAX_LENGTH = 64
PASSWORD_MIN_LENGTH = 8
PASSWORD_MAX_LENGTH = 1024
NAME_MAX_LENGTH = 255

# Параметры scrypt: N = 16384, r = 8, p = 1 (16 МиБ памяти, ~50 мс на ядру).
SCRYPT_N = 2 ** 14
SCRYPT_R = 8
SCRYPT_P = 1
KEY_LENGTH = 32
SALT_LENGTH = 16
PBKDF2_ITERATIONS = 600_000
_SCRYPT_MAXMEM = 64 * 1024 * 1024

LOGIN_WINDOW_SECONDS = 600
LOGIN_MAX_FAILURES = 10

_LOGIN_PATTERN = re.compile(r"^[A-Za-z0-9._@-]{2,64}$")
_INVALID_LOGIN_MESSAGE = (
    "Логин: от 2 до 64 символов — латинские буквы, цифры, точка, "
    "подчёркивание, @ и дефис."
)


class AuthError(Exception):
    """Ошибка входа или управления пользователем.

    ``status`` — код ответа HTTP: 400 (неверное поле), 401 (неверный
    логин или пароль), 404 (пользователь не найден), 409 (конфликт).
    """

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


# ----------------------------------------------------------------------
# Хеш пароля
# ----------------------------------------------------------------------
def _b64encode(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _b64decode(text: str) -> bytes:
    return base64.b64decode(text)


def hash_password(password: str) -> str:
    """Хеш пароля с новой случайной солью (строка для app_user.PasswordHash)."""
    salt = secrets.token_bytes(SALT_LENGTH)
    if hasattr(hashlib, "scrypt"):
        digest = hashlib.scrypt(
            password.encode("utf-8"),
            salt=salt,
            n=SCRYPT_N,
            r=SCRYPT_R,
            p=SCRYPT_P,
            maxmem=_SCRYPT_MAXMEM,
            dklen=KEY_LENGTH,
        )
        return f"scrypt${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}${_b64encode(salt)}${_b64encode(digest)}"
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PBKDF2_ITERATIONS)
    return f"pbkdf2${PBKDF2_ITERATIONS}${_b64encode(salt)}${_b64encode(digest)}"


def verify_password(password: str, stored: str) -> bool:
    """Сверить пароль с хешем; неизвестный формат или порченная строка — False."""
    if not password or not stored:
        return False
    try:
        parts = stored.split("$")
        if parts[0] == "scrypt" and len(parts) == 6:
            _scheme, n, r, p, salt, expected = parts
            expected_bytes = _b64decode(expected)
            digest = hashlib.scrypt(
                password.encode("utf-8"),
                salt=_b64decode(salt),
                n=int(n),
                r=int(r),
                p=int(p),
                maxmem=_SCRYPT_MAXMEM,
                dklen=len(expected_bytes),
            )
        elif parts[0] == "pbkdf2" and len(parts) == 4:
            _scheme, iterations, salt, expected = parts
            expected_bytes = _b64decode(expected)
            digest = hashlib.pbkdf2_hmac(
                "sha256", password.encode("utf-8"), _b64decode(salt), int(iterations)
            )
        else:
            return False
    except (TypeError, ValueError, AttributeError):
        return False
    return hmac.compare_digest(digest, expected_bytes)


# ----------------------------------------------------------------------
# Токен сеанса
# ----------------------------------------------------------------------
def new_session_token() -> str:
    """Случайный токен сеанса: 32 байта в кодировке base64url."""
    return secrets.token_urlsafe(32)


def token_hash(token: str) -> str:
    """SHA-256 токена — то, что хранится в app_session.TokenHash."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


# ----------------------------------------------------------------------
# Проверка полей
# ----------------------------------------------------------------------
def validate_login(login: str) -> str:
    """Нормализованный логин или AuthError."""
    value = (login or "").strip()
    if not _LOGIN_PATTERN.match(value):
        raise AuthError(_INVALID_LOGIN_MESSAGE)
    return value


def validate_password(password: str) -> str:
    """Пароль достаточной длины или AuthError."""
    if len(password or "") < PASSWORD_MIN_LENGTH:
        raise AuthError(
            f"Пароль: не меньше {PASSWORD_MIN_LENGTH} символов."
        )
    if len(password) > PASSWORD_MAX_LENGTH:
        raise AuthError(
            f"Пароль: не больше {PASSWORD_MAX_LENGTH} символов."
        )
    return password


def validate_name(name: str) -> str:
    """Имя пользователя (подпись статей) или AuthError."""
    value = (name or "").strip()
    if not value:
        raise AuthError("Имя: укажите имя — им подписываются статьи и решения.")
    if len(value) > NAME_MAX_LENGTH:
        raise AuthError(f"Имя: не больше {NAME_MAX_LENGTH} символов.")
    return value


def validate_role(role: str) -> str:
    if role not in ROLES:
        raise AuthError("Роль: admin (администратор) или editor (редактор).")
    return role


# ----------------------------------------------------------------------
# Ограничение частоты входа
# ----------------------------------------------------------------------
class LoginThrottle:
    """Не более ``limit`` неудачных попыток с адреса за ``window`` секунд."""

    def __init__(
        self,
        limit: int = LOGIN_MAX_FAILURES,
        window: int = LOGIN_WINDOW_SECONDS,
        clock=time.monotonic,
        max_keys: int = 10_000,
    ) -> None:
        self.limit = limit
        self.window = window
        self._clock = clock
        self._max_keys = max_keys
        self._failures: dict[str, deque[float]] = {}

    def _prune(self, key: str, now: float) -> deque[float]:
        stamps = self._failures.get(key)
        if stamps is None:
            return deque()
        cutoff = now - self.window
        while stamps and stamps[0] <= cutoff:
            stamps.popleft()
        if not stamps:
            self._failures.pop(key, None)
            return deque()
        return stamps

    def blocked_for(self, key: str) -> int:
        """Число секунд до разблокировки адреса; 0 — вход не заблокирован."""
        now = self._clock()
        stamps = self._prune(key, now)
        if len(stamps) < self.limit:
            return 0
        elapsed = now - stamps[0]
        return max(1, int(self.window - elapsed) + 1)

    def record_failure(self, key: str) -> None:
        now = self._clock()
        if len(self._failures) >= self._max_keys:
            # Многократные обращения с разных адресов не должны расти бесконечно.
            for stale in list(self._failures):
                self._prune(stale, now)
        stamps = self._failures.get(key)
        if stamps is None:
            stamps = deque()
            self._failures[key] = stamps
        stamps.append(now)

    def reset(self, key: str) -> None:
        self._failures.pop(key, None)

    def clear(self) -> None:
        self._failures.clear()


# Счётчик неудач входа — один на процесс сервера.
LOGIN_THROTTLE = LoginThrottle()


# ----------------------------------------------------------------------
# Пользователи
# ----------------------------------------------------------------------
def _public_view(row: dict) -> dict:
    """Пользователь для ответов API: без хеша пароля."""
    created = row.get("CreatedAt")
    return {
        "ID": row["ID"],
        "Login": row["Login"],
        "Name": row["Name"],
        "Role": row["Role"],
        "CreatedAt": created.isoformat() if hasattr(created, "isoformat") else created,
    }


def user_count() -> int:
    row = fetchone("SELECT COUNT(*) AS cnt FROM `app_user`")
    return int(row["cnt"]) if row else 0


def admin_count() -> int:
    row = fetchone("SELECT COUNT(*) AS cnt FROM `app_user` WHERE `Role` = 'admin'")
    return int(row["cnt"]) if row else 0


def get_user(user_id: int) -> dict | None:
    """Строка пользователя целиком (с хешем) или None."""
    return fetchone("SELECT * FROM `app_user` WHERE `ID` = :id", id=user_id)


def find_user_by_login(login: str) -> dict | None:
    return fetchone(
        "SELECT * FROM `app_user` WHERE `Login` = :login LIMIT 1", login=login
    )


def list_users() -> list[dict]:
    """Все пользователи по алфавиту логина (без хешей паролей)."""
    rows = fetchall("SELECT * FROM `app_user` ORDER BY `Login`")
    return [_public_view(row) for row in rows]


def _is_duplicate_login(exc: Exception) -> bool:
    """Ошибка базы — нарушение уникальности (код 1062): логин уже занят."""
    code, _message = _extract_code(exc.__cause__ or exc)
    return code == 1062


def create_user(
    login: str, password: str, name: str, role: str = ROLE_EDITOR
) -> dict:
    """Создать пользователя. Повтор логина — AuthError 409."""
    login = validate_login(login)
    validate_password(password)
    name = validate_name(name)
    role = validate_role(role)
    if find_user_by_login(login) is not None:
        raise AuthError(f"Логин {login!r} уже занят.", status=409)
    try:
        result = execute(
            "INSERT INTO `app_user` (`Login`, `PasswordHash`, `Name`, `Role`) "
            "VALUES (:login, :hash, :name, :role)",
            login=login,
            hash=hash_password(password),
            name=name,
            role=role,
        )
    except DatabaseError as exc:
        # Два одновременных создания: уникальный ключ uq_user_login защитил
        # от повтора — сообщаем о занятом логине, а не об ошибке базы.
        if _is_duplicate_login(exc):
            raise AuthError(f"Логин {login!r} уже занят.", status=409) from exc
        raise
    row = get_user(int(result.lastrowid))
    return _public_view(row)


# Хеш заведомо неверного пароля: вычисляется при неизвестном логине, чтобы
# время ответа не выдавало, существует ли логин.
_DUMMY_HASH = hash_password("заведомо-неверный-пароль-для-выравнивания-времени")


def authenticate(login: str, password: str) -> dict | None:
    """Пользователь, если логин и пароль верны; иначе None."""
    row = find_user_by_login((login or "").strip())
    if row is None:
        verify_password(password or "не-пароль", _DUMMY_HASH)
        return None
    if not verify_password(password, row["PasswordHash"]):
        return None
    return row


def set_password(user_id: int, password: str) -> dict:
    """Задать новый пароль и завершить все сеансы пользователя."""
    validate_password(password)
    row = get_user(user_id)
    if row is None:
        raise AuthError("Пользователь не найден.", status=404)
    execute(
        "UPDATE `app_user` SET `PasswordHash` = :hash WHERE `ID` = :id",
        hash=hash_password(password),
        id=user_id,
    )
    delete_user_sessions(user_id)
    return _public_view(get_user(user_id))


def update_user(
    user_id: int,
    *,
    name: str | None = None,
    role: str | None = None,
    actor_id: int | None = None,
) -> dict:
    """Изменить имя и (или) роль пользователя.

    ``actor_id`` — кто выполняет изменение (нельзя понизить самого себя);
    последнего администратора понизить нельзя никому.
    """
    if role is not None:
        role = validate_role(role)
    if name is not None:
        name = validate_name(name)
    if name is None and role is None:
        raise AuthError("Нечего изменять: передайте Name или Role.")
    with transaction() as tx:
        row = tx.fetchone("SELECT * FROM `app_user` WHERE `ID` = :id FOR UPDATE", id=user_id)
        if row is None:
            raise AuthError("Пользователь не найден.", status=404)
        if role is not None and row["Role"] == ROLE_ADMIN and role != ROLE_ADMIN:
            if actor_id is not None and row["ID"] == actor_id:
                raise AuthError(
                    "Нельзя снять права администратора с собственной учётной записи.",
                    status=409,
                )
            _guard_last_admin(tx, user_id)
        updates = {}
        if name is not None and name != row["Name"]:
            updates["Name"] = name
        if role is not None and role != row["Role"]:
            updates["Role"] = role
        if not updates:
            return _public_view(row)
        assignments = ", ".join(f"`{field}` = :{field}" for field in updates)
        tx.execute(
            f"UPDATE `app_user` SET {assignments} WHERE `ID` = :id",
            id=user_id,
            **updates,
        )
    return _public_view(get_user(user_id))


def delete_user(user_id: int, *, actor_id: int | None = None) -> None:
    """Удалить пользователя; его сеансы удаляются каскадом (внешний ключ)."""
    with transaction() as tx:
        row = tx.fetchone("SELECT * FROM `app_user` WHERE `ID` = :id FOR UPDATE", id=user_id)
        if row is None:
            raise AuthError("Пользователь не найден.", status=404)
        if actor_id is not None and row["ID"] == actor_id:
            raise AuthError("Нельзя удалить собственную учётную запись.", status=409)
        if row["Role"] == ROLE_ADMIN:
            _guard_last_admin(tx, user_id)
        tx.execute("DELETE FROM `app_user` WHERE `ID` = :id", id=user_id)


def _guard_last_admin(tx, user_id: int) -> None:
    """Заблокировать строки администраторов и проверить, что их больше одного."""
    admins = tx.fetchall("SELECT `ID` FROM `app_user` WHERE `Role` = 'admin' FOR UPDATE")
    if len(admins) <= 1 and (not admins or admins[0]["ID"] == user_id):
        raise AuthError(
            "Нельзя удалить или понизить последнего администратора: "
            "никто не сможет управлять пользователями и настройками.",
            status=409,
        )


# ----------------------------------------------------------------------
# Сеансы
# ----------------------------------------------------------------------
def create_session(user_id: int, hours: int) -> str:
    """Создать сеанс на ``hours`` часов; возвращает токен для cookie."""
    now = datetime.now()
    execute("DELETE FROM `app_session` WHERE `ExpiresAt` <= :now", now=now)
    token = new_session_token()
    execute(
        "INSERT INTO `app_session` (`TokenHash`, `UserID`, `CreatedAt`, `ExpiresAt`) "
        "VALUES (:hash, :user_id, :now, :expires)",
        hash=token_hash(token),
        user_id=user_id,
        now=now,
        expires=now + timedelta(hours=hours),
    )
    return token


def resolve_session(token: str | None) -> dict | None:
    """Пользователь действующего сеанса или None (нет токена, истёк, вышел).

    Данные роли и имени берутся из app_user при каждом обращении, поэтому
    понижение или переименование действует сразу.
    """
    if not token:
        return None
    row = fetchone(
        "SELECT s.`UserID`, s.`ExpiresAt`, u.`Login`, u.`Name`, u.`Role` "
        "FROM `app_session` s JOIN `app_user` u ON u.`ID` = s.`UserID` "
        "WHERE s.`TokenHash` = :hash",
        hash=token_hash(token),
    )
    if row is None:
        return None
    if row["ExpiresAt"] <= datetime.now():
        execute("DELETE FROM `app_session` WHERE `TokenHash` = :hash", hash=token_hash(token))
        return None
    return {
        "ID": row["UserID"],
        "Login": row["Login"],
        "Name": row["Name"],
        "Role": row["Role"],
    }


def delete_session(token: str | None) -> bool:
    """Завершить сеанс; True, если сеанс действовал."""
    if not token:
        return False
    result = execute(
        "DELETE FROM `app_session` WHERE `TokenHash` = :hash", hash=token_hash(token)
    )
    return result.rowcount > 0


def delete_user_sessions(user_id: int) -> int:
    result = execute("DELETE FROM `app_session` WHERE `UserID` = :id", id=user_id)
    return result.rowcount


__all__ = [
    "AuthError",
    "COOKIE_NAME",
    "LOGIN_MAX_FAILURES",
    "LOGIN_THROTTLE",
    "LOGIN_WINDOW_SECONDS",
    "LoginThrottle",
    "PASSWORD_MIN_LENGTH",
    "ROLE_ADMIN",
    "ROLE_EDITOR",
    "ROLES",
    "admin_count",
    "authenticate",
    "create_session",
    "create_user",
    "delete_session",
    "delete_user",
    "delete_user_sessions",
    "find_user_by_login",
    "get_user",
    "hash_password",
    "list_users",
    "new_session_token",
    "resolve_session",
    "set_password",
    "token_hash",
    "update_user",
    "user_count",
    "validate_login",
    "validate_name",
    "validate_password",
    "validate_role",
    "verify_password",
]
