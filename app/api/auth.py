"""API входа по паролю и управления пользователями (шаг 9.1).

Обработчики (раздел 6 плана):

    * GET  /api/auth/me     — требуется ли вход и кто вошёл;
    * POST /api/auth/login  — вход: сеанс в cookie ``HttpOnly`` с
      ``SameSite=Strict``; в базе — только хеш токена и срок действия;
    * POST /api/auth/logout — выход: сеанс удаляется из базы;
    * POST /api/auth/setup  — первый администратор, только пока в базе
      нет ни одного пользователя;
    * GET/POST /api/users, PUT/DELETE /api/users/{id} — только администратору;
    * GET /api/auth/db-check — готовность входа через общую таблицу
      «Пользователи» базы данных (шаг 11.1), только администратору.

Особенности:
    * cookie сеанса ставится без ``Secure``: общий сервер в локальной сети
      работает по HTTP, cookie с ``Secure`` браузер не отправит. Для
      публикации в интернете нужен HTTPS-прокси перед сервером;
    * вход разрешён и при выключенном входе (``auth.enabled = false``):
      тогда сеанс нужен только для подписи статей именем вошедшего, а
      доступ с этого компьютера не ограничивается;
    * ответы входа не раскрывают, существует ли логин: при неверной паре
      всегда 401 «Неверный логин или пароль», а при неизвестном логине
      хеш заведомо неверного пароля вычисляется так же, как при верном.

Вспомогательные функции для остальных модулей API: ``current_user`` (кто
вошёл), ``author_name`` (подпись статей и решений), ``admin_required``
(проверка прав администратора).
"""
from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from app.config import is_loopback_host
from app.db import DatabaseError
from app.services import auth as auth_service
from app.services.auth import ROLE_ADMIN, AuthError

router = APIRouter(prefix="/api/auth", tags=["auth"])
users_router = APIRouter(prefix="/api/users", tags=["users"])


class LoginPayload(BaseModel):
    """Логин и пароль для входа."""

    Login: str
    Password: str


class SetupPayload(BaseModel):
    """Первый администратор: логин, пароль и имя."""

    Login: str
    Password: str
    Name: str = ""


class UserCreatePayload(BaseModel):
    """Новый пользователь: логин, пароль, имя и роль."""

    Login: str
    Password: str
    Name: str
    Role: str = "editor"


class UserUpdatePayload(BaseModel):
    """Изменение пользователя: любое подмножество пароля, имени и роли."""

    Password: str = ""
    Name: str | None = None
    Role: str | None = None


def _view(user: dict | None) -> dict | None:
    """Пользователь для ответа API: только открытые поля."""
    if user is None:
        return None
    return {
        "ID": user["ID"],
        "Login": user["Login"],
        "Name": user["Name"],
        "Role": user["Role"],
    }


def _error(status: int, message: str, **extra) -> JSONResponse:
    return JSONResponse(status_code=status, content={"detail": message, **extra})


def auth_error_response(exc: AuthError) -> JSONResponse:
    """Ответ HTTP из AuthError сервиса (status и сообщение)."""
    return _error(exc.status, str(exc))


# ----------------------------------------------------------------------
# Вспомогательные функции для остальных модулей API
# ----------------------------------------------------------------------
def current_user(request: Request) -> dict | None:
    """Пользователь действующего сеанса; None — вход выключен или сеанса нет."""
    return getattr(request.state, "user", None)


def author_name(request: Request) -> str:
    """Подпись статей, ревизий и решений: имя вошедшего.

    Без действующего сеанса — значение ``user.name`` из config.ini,
    как было до шага 9.1.
    """
    user = current_user(request)
    if user:
        return user.get("Name") or user.get("Login")
    return request.app.state.config.user_name


def is_admin(request: Request) -> bool:
    """Права администратора: вход выключен (локальный режим) или роль admin."""
    cfg = request.app.state.config
    if not cfg.auth_enabled:
        return True
    user = current_user(request)
    return bool(user) and user.get("Role") == ROLE_ADMIN


def admin_required(request: Request) -> JSONResponse | None:
    """Ответ 403, если у запроса нет прав администратора, иначе None."""
    if is_admin(request):
        return None
    return _error(
        403,
        "Доступно только администратору.",
    )


def is_local_peer(request: Request) -> bool:
    """Запрос пришёл с самого сервера (соединение с 127.0.0.1 или ::1).

    Адрес берётся из соединения, а не из заголовка Host: его задаёт
    клиент. Адрес в IPv6-записи IPv4 (::ffff:127.0.0.1) учитывается.
    """
    address = request.client.host if request.client else ""
    if address.startswith("::ffff:"):
        address = address[7:]
    return is_loopback_host(address)


def local_admin_view(cfg) -> dict:
    """Пользователь для ответа /api/auth/me при выключенном входе."""
    return {"ID": 0, "Login": "", "Name": cfg.user_name, "Role": ROLE_ADMIN}


# ----------------------------------------------------------------------
# Вход и выход
# ----------------------------------------------------------------------
@router.get("/me")
def me(request: Request):
    """Требуется ли вход, кто вошёл и источник учётных данных (проверка
    сеанса — в middleware)."""
    cfg = request.app.state.config
    user = _view(current_user(request))
    setup = False
    if cfg.auth_enabled and user is None:
        try:
            # Ни одного пользователя: странице входа предложить создать
            # первого администратора (POST /api/auth/setup).
            setup = auth_service.user_count() == 0
        except DatabaseError as exc:
            return {
                "required": True,
                "user": None,
                "setup": False,
                "database": "недоступна",
                "detail": str(exc),
            }
        if setup and cfg.auth_source == auth_service.AUTH_SOURCE_DB:
            # Пользователей приложения нет, но источник — общая таблица
            # «Пользователи»: форма создания администратора нужна только
            # когда таблица не найдена и запасной локальный вход — единственный.
            from app.services import db_auth

            try:
                probe = db_auth.status(
                    cfg.auth_users_table, cfg.auth_roles_table, cfg.auth_admin_role
                )
                setup = not probe["ok"]
            except DatabaseError:
                setup = True
    if user is None and not cfg.auth_enabled:
        user = local_admin_view(cfg)
    return {
        "required": cfg.auth_enabled,
        "user": user,
        "setup": setup,
        "source": cfg.auth_source,
        "database": "ок",
    }


@router.get("/db-check")
def db_check(request: Request, users_table: str = "", roles_table: str = "", admin_role: str = ""):
    """Готовность входа через общую таблицу «Пользователи» (шаг 11.1).

    Показывает, найдена ли таблица и колонки логина/пароля/роли, сколько
    в ней пользователей и администраторов. Используется настройками:
    кнопка «Проверить таблицу» рядом с выбором источника входа. Параметры
    запроса подставляют значения из формы ещё до сохранения настроек;
    без параметров берутся значения из config.ini.
    """
    denied = admin_required(request)
    if denied is not None:
        return denied
    from app.services import db_auth

    cfg = request.app.state.config
    try:
        return db_auth.status(
            users_table.strip() or cfg.auth_users_table,
            roles_table.strip() or cfg.auth_roles_table,
            admin_role.strip() or cfg.auth_admin_role,
        )
    except DatabaseError as exc:
        return _error(503, f"База данных недоступна: {exc}")


def _client_key(request: Request) -> str:
    return request.client.host if request.client else ""


def _wait_message(seconds: int) -> str:
    """Сообщение об ограничении входа: через сколько можно повторить."""
    if seconds >= 60:
        return (
            "Слишком много неудачных попыток входа. "
            f"Повторите через {seconds // 60} мин."
        )
    return f"Слишком много неудачных попыток входа. Повторите через {seconds} с."


def _login(request: Request, user: dict) -> JSONResponse:
    """Сеанс для вошедшего и cookie с токеном."""
    cfg = request.app.state.config
    token = auth_service.create_session(user["ID"], cfg.auth_session_hours)
    response = JSONResponse({"user": _view(user)})
    response.set_cookie(
        auth_service.COOKIE_NAME,
        token,
        max_age=cfg.auth_session_hours * 3600,
        httponly=True,
        samesite="strict",
        path="/",
    )
    response.headers["Cache-Control"] = "no-store"
    return response


def _database_unavailable(exc: DatabaseError) -> JSONResponse:
    """Ответ 503: сеанс и пароль проверить нельзя — база недоступна."""
    return _error(503, f"База данных недоступна: {exc}")


@router.post("/login")
def login(payload: LoginPayload, request: Request):
    """Вход по логину и паролю.

    Учётные данные берутся из источника ``auth.source`` (config.ini):
    таблица приложения app_user или общая таблица «Пользователи» базы
    данных, как в RoketBot (шаг 11.1).
    """
    key = _client_key(request)
    wait = auth_service.LOGIN_THROTTLE.blocked_for(key)
    if wait:
        return JSONResponse(
            status_code=429,
            content={
                "detail": _wait_message(wait),
                "retry_after": wait,
            },
            headers={"Retry-After": str(wait)},
        )
    cfg = request.app.state.config
    try:
        user = auth_service.authenticate(
            payload.Login,
            payload.Password,
            cfg.auth_source,
            users_table=cfg.auth_users_table,
            roles_table=cfg.auth_roles_table,
            admin_role=cfg.auth_admin_role,
        )
    except DatabaseError as exc:
        return _database_unavailable(exc)
    except AuthError as exc:
        # Синхронизация пользователя из общей таблицы отклонила логин.
        return auth_error_response(exc)
    if user is None:
        auth_service.LOGIN_THROTTLE.record_failure(key)
        return _error(401, "Неверный логин или пароль.")
    auth_service.LOGIN_THROTTLE.reset(key)
    return _login(request, user)


@router.post("/logout")
def logout(request: Request):
    """Выход: сеанс удаляется из базы, cookie стирается.

    Если база недоступна, сеанс удалить нельзя — об этом сообщается,
    иначе токен остался бы действительным после «Выхода».
    """
    try:
        auth_service.delete_session(request.cookies.get(auth_service.COOKIE_NAME))
    except DatabaseError as exc:
        return _database_unavailable(exc)
    response = JSONResponse({"ok": True})
    response.delete_cookie(auth_service.COOKIE_NAME, path="/")
    return response


@router.post("/setup")
def setup(payload: SetupPayload, request: Request):
    """Создать первого администратора и сразу открыть ему сеанс."""
    try:
        if auth_service.user_count() > 0:
            return _error(
                409,
                "Пользователи уже созданы. Нового пользователя добавляет "
                "администратор в диалоге «Пользователи».",
            )
    except DatabaseError as exc:
        return _database_unavailable(exc)
    name = payload.Name.strip() or payload.Login.strip()
    try:
        user = auth_service.create_user(
            payload.Login, payload.Password, name, ROLE_ADMIN
        )
    except AuthError as exc:
        return auth_error_response(exc)
    return _login(request, user)


# ----------------------------------------------------------------------
# Пользователи (только администратор)
# ----------------------------------------------------------------------
def _actor_id(request: Request) -> int | None:
    user = current_user(request)
    return user["ID"] if user else None


@users_router.get("")
def list_users(request: Request):
    """Список пользователей без хешей паролей."""
    denied = admin_required(request)
    if denied is not None:
        return denied
    return {
        "users": auth_service.list_users(),
        "auth_enabled": request.app.state.config.auth_enabled,
        "auth_source": request.app.state.config.auth_source,
    }


@users_router.post("")
def create_user(payload: UserCreatePayload, request: Request):
    """Добавить пользователя (роль admin или editor)."""
    denied = admin_required(request)
    if denied is not None:
        return denied
    try:
        user = auth_service.create_user(
            payload.Login, payload.Password, payload.Name, payload.Role or "editor"
        )
    except AuthError as exc:
        return auth_error_response(exc)
    return {"user": user}


@users_router.put("/{user_id}")
def update_user(user_id: int, payload: UserUpdatePayload, request: Request):
    """Изменить пароль, имя и (или) роль пользователя.

    При смене пароля все сеансы пользователя завершаются — ему нужно
    войти снова. Последнего администратора понизить нельзя.
    """
    denied = admin_required(request)
    if denied is not None:
        return denied
    password = payload.Password.strip()
    try:
        if password:
            auth_service.validate_password(password)
        if payload.Name is not None or payload.Role is not None:
            auth_service.update_user(
                user_id,
                name=payload.Name,
                role=payload.Role,
                actor_id=_actor_id(request),
            )
        if password:
            auth_service.set_password(user_id, password)
        user = auth_service.get_user(user_id)
        if user is None:
            raise AuthError("Пользователь не найден.", status=404)
    except AuthError as exc:
        return auth_error_response(exc)
    return {"user": _view(user)}


@users_router.delete("/{user_id}")
def delete_user(user_id: int, request: Request):
    """Удалить пользователя; его сеансы завершаются."""
    denied = admin_required(request)
    if denied is not None:
        return denied
    try:
        auth_service.delete_user(user_id, actor_id=_actor_id(request))
    except AuthError as exc:
        return auth_error_response(exc)
    return {"deleted": True}


__all__ = [
    "LoginPayload",
    "SetupPayload",
    "UserCreatePayload",
    "UserUpdatePayload",
    "admin_required",
    "author_name",
    "current_user",
    "is_admin",
    "is_local_peer",
    "router",
    "users_router",
]
