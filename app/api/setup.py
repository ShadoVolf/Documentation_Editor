"""API мастера первого запуска (шаг 6.2).

Мастер подключения открывается, когда база недоступна или файл настройки
создан при первом запуске. Он позволяет проверить параметры соединения
(`POST /api/setup/check`) и сохранить их в config.ini
(`POST /api/setup/save`) без правки файла вручную.

Соображения безопасности:
    * как и остальные обработчики, меняющие состояние, /api/setup/save
      и /api/setup/check выполняются только с заголовком X-Requested-With
      (проверка в middleware сервера);
    * без входа по паролю сервер отвечает только на запросы
      с 127.0.0.1/localhost; с включённым входом (шаг 9.1) мастер
      подключения доступен только администратору;
    * пароль базы в ответах не возвращается и в журнал не пишется.

Мастер меняет только параметры подключения (и подпись автора, порт
сервера, если они заполнены); остальные настройки — токен GitHub, режим
изменений, пределы — сохраняются как были (исправление по итогам
проверки шага 6.2).

Пустой пароль в запросе означает «оставить прежний» — так же, как
в PUT /api/settings (app/api/settings.py): интерфейс мастера не показывает
сохранённый пароль, а его поле пусто.
"""
from __future__ import annotations

from dataclasses import replace

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy import create_engine, text
from sqlalchemy.exc import SQLAlchemyError

from app.api.auth import admin_required, is_local_peer
from app.config import Config, ConfigError, save_config, validate_config
from app.db import DatabaseError, build_url, reset_engine, translate_db_error
from app.services import changes as changes_service

router = APIRouter(prefix="/api/setup", tags=["setup"])

# Таблицы, необходимые приложению: существующие у программ и собственные.
REQUIRED_TABLES = (
    "programs_type",
    "programs_changes",
    "documentation",
    "documentation_revision",
    "documentation_image",
    "doc_change_entry",
    "program_repo",
    "app_user",
    "app_session",
)

# Временная таблица для проверки права создавать таблицы в базе.
PROBE_TABLE = "doceditor_setup_probe"


class SetupPayload(BaseModel):
    """Параметры соединения из мастера подключения."""

    host: str
    port: int
    name: str
    user: str
    password: str = ""
    time_zone: str = "SYSTEM"


class SetupSavePayload(SetupPayload):
    """Параметры соединения плюс имя пользователя и порт сервера приложения."""

    user_name: str = ""
    server_port: int | None = None


def make_candidate(cfg: Config, payload: SetupPayload) -> Config:
    """Собрать проверяемую конфигурацию: параметры мастера поверх текущей.

    Пустой пароль означает «оставить прежний» (см. докстринг модуля).
    Остальные настройки берутся из текущей конфигурации как есть: токен
    GitHub, режим изменений, пределы, адрес сервера и вход по паролю
    мастер не трогает (исправление по итогам проверки шага 6.2, шаг 9.1).
    """
    candidate = replace(cfg)
    candidate.source_path = cfg.source_path
    candidate.db_host = payload.host.strip() or candidate.db_host
    candidate.db_port = payload.port
    candidate.db_name = payload.name.strip() or candidate.db_name
    candidate.db_user = payload.user.strip() or candidate.db_user
    candidate.db_password = payload.password if payload.password else cfg.db_password
    candidate.db_time_zone = payload.time_zone or candidate.db_time_zone
    return candidate


def probe_database(cfg: Config) -> dict:
    """Подключиться по указанным параметрам и собрать диагностику.

    Возвращает словарь {"ok": bool, "server_version": str | None,
    "messages": [str]}. Отдельный движок — текущее соединение приложения
    не затрагивается. Понятные сообщения об ошибках — из translate_db_error.
    """
    engine = create_engine(build_url(cfg), pool_pre_ping=True)
    try:
        with engine.connect() as conn:
            version = conn.execute(text("SELECT VERSION()")).scalar()
            messages = [f"Соединение установлено, сервер MySQL {version}."]
            existing = set(
                conn.execute(
                    text(
                        "SELECT table_name AS name FROM information_schema.tables "
                        "WHERE table_schema = :schema"
                    ),
                    {"schema": cfg.db_name},
                ).scalars().all()
            )
            # information_schema отдаёт имя в верхнем/нижнем регистре по-разному
            # на разных СУБД — сравниваем без учёта регистра.
            existing_lower = {name.lower() for name in existing}
            missing = [
                name for name in REQUIRED_TABLES if name.lower() not in existing_lower
            ]
            if missing:
                messages.append(
                    "Таблицы приложения отсутствуют: " + ", ".join(missing)
                    + ". Они будут созданы при первом запуске сервера "
                    "или скриптом tools/db_init.py."
                )
            else:
                messages.append("Таблицы приложения и программы на месте.")
            if _probe_create(conn):
                messages.append("Право на создание таблиц есть.")
            else:
                messages.append(
                    "Нет права на создание таблиц: инициализация таблиц "
                    "выполнится только администратором базы."
                )
            return {"ok": True, "server_version": version, "messages": messages}
    except UnicodeEncodeError:
        # MySQL-аутентификация передаёт пароль в latin-1: кириллица в
        # пароле не дойдёт до сервера — сообщаем об этом сразу.
        return {
            "ok": False,
            "server_version": None,
            "messages": [],
            "detail": "Пароль базы содержит символы, которые нельзя использовать "
                      "для подключения к MySQL (например, кириллицу). "
                      "Примените латиницу, цифры и знаки пунктуации.",
        }
    except SQLAlchemyError as exc:
        return {"ok": False, "server_version": None, "messages": [], "detail": translate_db_error(exc)}
    finally:
        engine.dispose()


def _probe_create(conn) -> bool:
    """Проверить право на создание таблиц: создать и удалить временную."""
    try:
        # Если прошлая проверка завершилась аварийно и таблица осталась —
        # она не должна превращать право в «нет права».
        conn.execute(text(f"DROP TABLE IF EXISTS {PROBE_TABLE}"))
        conn.execute(text(f"CREATE TABLE {PROBE_TABLE} (id INT PRIMARY KEY)"))
        conn.execute(text(f"DROP TABLE {PROBE_TABLE}"))
        return True
    except SQLAlchemyError:
        return False


def setup_admin_required(request: Request) -> JSONResponse | None:
    """Ответ 403, если мастер подключения недоступен запросу, иначе None.

    Мастер доступен администратору. Исключение — недоступная база при
    включённом входе: сеанс сверить нельзя (app/server.py помечает запрос
    ``session_unchecked``), и тогда мастером можно воспользоваться с самого
    сервера, где лежит config.ini, — у человека за этим компьютером и так
    есть доступ к файлу настройки. Удалённые запросы получают отказ.
    """
    denied = admin_required(request)
    if denied is None:
        return None
    if not getattr(request.state, "session_unchecked", False):
        return denied
    if is_local_peer(request):
        return None
    return JSONResponse(
        status_code=403,
        content={
            "detail": "База данных недоступна, а вход проверить нельзя. "
                      "Подключение к базе настраивается на самом сервере, "
                      "где запущено приложение."
        },
    )


@router.post("/check")
def check_connection_params(payload: SetupPayload, request: Request):
    """Проверить параметры соединения, не сохраняя их в config.ini."""
    denied = setup_admin_required(request)
    if denied is not None:
        return denied
    cfg: Config = request.app.state.config
    candidate = make_candidate(cfg, payload)
    try:
        validate_config(candidate)
    except ConfigError as exc:
        return JSONResponse(status_code=400, content={"detail": str(exc)})
    return probe_database(candidate)


@router.post("/save")
def save_connection_params(payload: SetupSavePayload, request: Request):
    """Сохранить параметры мастера в config.ini и пересоздать соединение.

    Сначала проверяется соединение по новым параметрам: параметры, с
    которыми база недоступна, не сохраняются. Имя пользователя базы и
    подпись автора (user.name) — разные вещи: имя автора берётся из
    поля мастера, если оно заполнено.
    """
    denied = setup_admin_required(request)
    if denied is not None:
        return denied
    cfg: Config = request.app.state.config
    candidate = make_candidate(cfg, payload)
    if payload.user_name.strip():
        candidate.user_name = payload.user_name.strip()
    if payload.server_port is not None:
        candidate.server_port = payload.server_port
    try:
        validate_config(candidate)
    except ConfigError as exc:
        return JSONResponse(status_code=400, content={"detail": str(exc)})
    probe = probe_database(candidate)
    if not probe["ok"]:
        return JSONResponse(status_code=400, content={"detail": probe["detail"]})
    if candidate.source_path is None:
        return JSONResponse(
            status_code=500,
            content={"detail": "Путь к файлу настройки не определён: параметры "
                               "некуда сохранить. Запустите приложение обычным образом."},
        )
    try:
        save_config(candidate.source_path, candidate)
    except OSError as exc:
        return JSONResponse(
            status_code=500,
            content={"detail": f"Не удалось записать файл настройки: {exc}"},
        )
    request.app.state.config = candidate
    changes_service.set_config(candidate)
    try:
        reset_engine(candidate)
        db_state = "ок"
    except DatabaseError as exc:
        db_state = str(exc)
    note = "Параметры сохранены."
    if payload.server_port is not None and payload.server_port != cfg.server_port:
        note += f" Порт сервера сменится на {payload.server_port} после перезапуска приложения."
    return {
        "ok": True,
        "database": db_state,
        "config_path": str(candidate.source_path),
        "messages": probe["messages"],
        "note": note,
    }


__all__ = ["REQUIRED_TABLES", "SetupPayload", "SetupSavePayload", "make_candidate",
           "probe_database", "router", "setup_admin_required"]
