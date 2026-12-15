"""API настроек: чтение и сохранение config.ini (шаг 1.2).

Секретные параметры (пароль базы, токен GitHub) не возвращаются
в ответах: вместо значения отдаётся «***», если оно задано. При сохранении
пустая строка для секретного параметра означает «оставить прежнее значение».
Токен GitHub дополнительно виден маской «ghp_••••••0Dly» (поле
``github_token_hint``: первые и последние символы, середина скрыта) —
по маске видно, что токен сохранён и какой именно; целиком токен
не покидает config.ini. Явное удаление токена — отдельное действие:
``DELETE /api/settings/token`` (пустое поле в PUT означало бы «оставить»).
Изменение настроек базы пересоздаёт соединение. Проверка соединения по
указанным параметрам — в мастере первого запуска (шаг 6.2,
app/api/setup.py: POST /api/setup/check и POST /api/setup/save).

Вход по паролю (шаг 9.1): с включённым входом настройки читает и меняет
только администратор. Правила сохранения: внешний адрес сервера
(``server.host`` не петлевой) требует включённого входа; включить вход
можно только когда в базе есть хотя бы один пользователь.
"""
from __future__ import annotations

from dataclasses import fields, replace
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from app.api.auth import admin_required
from app.config import (
    FALSE_VALUES,
    TRUE_VALUES,
    Config,
    ConfigError,
    is_loopback_host,
    param_to_field,
    save_config,
    validate_config,
)
from app.db import DatabaseError, reset_engine
from app.services import auth as auth_service
from app.services import changes as changes_service

router = APIRouter(prefix="/api/settings", tags=["settings"])

# Какие значения можно передавать в PUT /api/settings (плоские ключи).
EDITABLE_KEYS = frozenset(Config().to_dict(mask_secrets=False).keys())

# Типы полей Config по имени поля: приведение значений из запроса.
_FIELD_TYPES = {fld.name: fld.type for fld in fields(Config)}


class SettingsPayload(BaseModel):
    """Тело запроса: {"server.host": "...", "database.password": "..."}."""

    settings: dict[str, Any]


def _token_hint(token: str) -> str:
    """Маскированный вид токена GitHub — «ghp_••••••0Dly», пусто — не задан.

    Видны первые и последние четыре символа, середина скрыта: так в диалоге
    настроек видно, что токен сохранён и какой именно, а целиком секрет
    не покидает config.ini (маска как у самого GitHub).
    """
    token = (token or "").strip()
    if len(token) < 12:
        return ""  # короткое значение не показываем вовсе
    return f"{token[:4]}••••••{token[-4:]}"


def _convert_update(key: str, field_name: str, value: Any):
    """Привести значение из запроса к типу поля Config.

    Поднимает ConfigError с именем параметра, если значение нельзя
    привести (числом должен быть число, логическим — true/false).
    """
    label = f"Параметр {key}"
    field_type = _FIELD_TYPES[field_name]
    if field_type == "int":
        try:
            return int(value)
        except (TypeError, ValueError):
            raise ConfigError(
                f"{label}: ожидается целое число, получено {value!r}"
            ) from None
    if field_type == "bool":
        if isinstance(value, bool):
            return value
        low = str(value).strip().lower()
        if low in TRUE_VALUES:
            return True
        if low in FALSE_VALUES:
            return False
        raise ConfigError(f"{label}: ожидается true/false, получено {value!r}")
    if value is None:
        raise ConfigError(f"{label}: значение не задано")
    return value


def apply_updates(cfg: Config, updates: dict[str, Any]) -> None:
    """Применить плоские обновления к объекту Config.

    Ключи — «раздел.параметр» из config.ini; соответствие с полями
    Config одно для чтения файла и API (``config.param_to_field``), поэтому
    новый параметр настройки не требует правки здесь.
    Поднимает ConfigError с именем параметра при неизвестном ключе
    или недопустимом значении.
    """
    param_map = param_to_field()
    for key, value in updates.items():
        if key not in param_map:
            raise ConfigError(f"Неизвестный параметр настройки: {key}")
        field_name = param_map[key]
        setattr(cfg, field_name, _convert_update(key, field_name, value))


@router.get("")
def get_settings(request: Request):
    """Текущие настройки; секреты скрыты. Только администратор (шаг 9.1)."""
    denied = admin_required(request)
    if denied is not None:
        return denied
    cfg: Config = request.app.state.config
    return {
        "settings": cfg.to_dict(mask_secrets=True),
        "config_path": str(cfg.source_path or ""),
        "github_token_hint": _token_hint(cfg.github_token),
    }


@router.put("")
def put_settings(payload: SettingsPayload, request: Request):
    """Сохранить настройки в config.ini и пересоздать соединение с базой."""
    denied = admin_required(request)
    if denied is not None:
        return denied
    cfg: Config = request.app.state.config
    updates = dict(payload.settings)
    # Пустое значение секретного параметра — «оставить прежнее».
    for secret_key in ("database.password", "github.token"):
        if updates.get(secret_key, None) in ("", "***"):
            updates.pop(secret_key, None)
    candidate = Config()
    candidate.source_path = cfg.source_path
    try:
        apply_updates(candidate, updates)
        # Остальные параметры — из текущей конфигурации (включая секреты).
        rest = {k: v for k, v in cfg.to_dict(mask_secrets=False).items() if k not in updates}
        apply_updates(candidate, rest)
        validate_config(candidate)
    except ConfigError as exc:
        return JSONResponse(status_code=400, content={"detail": str(exc)})
    # Общий сервер в локальной сети без входа по паролю открыт всем
    # желающим в сети — как и запуск с внешним адресом в main.py.
    if not is_loopback_host(candidate.server_host) and not candidate.auth_enabled:
        return JSONResponse(
            status_code=409,
            content={
                "detail": "Для внешнего адреса сервера включите вход по паролю "
                "(auth.enabled = true), иначе сервер доступен всем "
                "компьютерам сети без защиты."
            },
        )
    auth_turning_on = candidate.auth_enabled and not cfg.auth_enabled
    if auth_turning_on:
        try:
            users = auth_service.user_count()
        except DatabaseError as exc:
            return JSONResponse(status_code=500, content={"detail": str(exc)})
        if users == 0:
            # Шаг 11.1: с источником «db» пользователи приходят из общей
            # таблицы «Пользователи» — включать вход можно и без локальных
            # пользователей, но только если таблица найдена, иначе после
            # включения никто не войдёт.
            if candidate.auth_source == "db":
                from app.services import db_auth

                try:
                    probe = db_auth.status(
                        candidate.auth_users_table,
                        candidate.auth_roles_table,
                        candidate.auth_admin_role,
                    )
                except DatabaseError as exc:
                    return JSONResponse(status_code=500, content={"detail": str(exc)})
                if not probe["ok"]:
                    return JSONResponse(
                        status_code=409,
                        content={
                            "detail": "Включить вход нельзя: таблица пользователей "
                            f"«{candidate.auth_users_table}» в базе не найдена "
                            f"или в ней нет колонок логина и пароля ({probe['detail']}) "
                            "Создайте пользователя приложения в диалоге "
                            "«Пользователи…» или исправьте таблицу."
                        },
                    )
            else:
                return JSONResponse(
                    status_code=409,
                    content={
                        "detail": "Нельзя включить вход по паролю, пока нет ни одного "
                        "пользователя: сначала создайте администратора в диалоге "
                        "«Пользователи…» или выберите источником общую таблицу "
                        "«Пользователи» базы данных (auth.source = db)."
                    },
                )
    try:
        save_config(candidate.source_path, candidate)
    except OSError as exc:
        return JSONResponse(
            status_code=500,
            content={"detail": f"Не удалось записать файл настройки: {exc}"},
        )
    # Обновить конфигурацию приложения и пересоздать соединение.
    request.app.state.config = candidate
    # Режим работы с записями истории (confirm/auto) читает сервис
    # изменений — обновляем и его (шаг 4.6: переключение режимов).
    changes_service.set_config(candidate)
    try:
        reset_engine(candidate)
        db_state = "ок"
    except DatabaseError as exc:
        db_state = str(exc)
    note = "Настройки сохранены. При недоступной базе проверьте параметры."
    if auth_turning_on:
        note = (
            "Вход по паролю включён: откройте страницу приложения и войдите "
            "по логину и паролю."
        )
    return {
        "settings": candidate.to_dict(mask_secrets=True),
        "database": db_state,
        "note": note,
        "github_token_hint": _token_hint(candidate.github_token),
    }


@router.delete("/token")
def delete_token(request: Request):
    """Убрать сохранённый токен GitHub (шаг 5.1; настройки — администратор).

    Пустое поле в PUT означает «оставить прежний», поэтому явное удаление —
    отдельное действие: токен стирается из config.ini и из памяти
    приложения сразу, без перезапуска.
    """
    denied = admin_required(request)
    if denied is not None:
        return denied
    cfg: Config = request.app.state.config
    if not cfg.github_token.strip():
        return JSONResponse(
            status_code=409, content={"detail": "Токен GitHub не задан."}
        )
    candidate = replace(cfg, github_token="")
    try:
        save_config(candidate.source_path, candidate)
    except OSError as exc:
        return JSONResponse(
            status_code=500,
            content={"detail": f"Не удалось записать файл настройки: {exc}"},
        )
    request.app.state.config = candidate
    return {
        "settings": candidate.to_dict(mask_secrets=True),
        "github_token_hint": "",
        "note": "Токен GitHub убран: приватные репозитории станут недоступны, "
                "а лимит запросов без токена — 60 в час.",
    }
