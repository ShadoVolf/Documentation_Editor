"""API настроек: чтение и сохранение config.ini (шаг 1.2).

Секретные параметры (пароль базы, токен GitHub) не возвращаются
в ответах: вместо значения отдаётся «***», если оно задано. При сохранении
пустая строка для секретного параметра означает «оставить прежнее значение».
Изменение настроек базы пересоздаёт соединение. Проверка соединения по
указанным параметрам — в мастере первого запуска (шаг 6.2,
app/api/setup.py: POST /api/setup/check и POST /api/setup/save).
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from app.config import Config, ConfigError, save_config, validate_config
from app.db import DatabaseError, reset_engine
from app.services import changes as changes_service

router = APIRouter(prefix="/api/settings", tags=["settings"])

# Какие значения можно передавать в PUT /api/settings (плоские ключи).
EDITABLE_KEYS = frozenset(Config().to_dict(mask_secrets=False).keys())


class SettingsPayload(BaseModel):
    """Тело запроса: {"server.host": "...", "database.password": "..."}."""

    settings: dict[str, Any]


def apply_updates(cfg: Config, updates: dict[str, Any]) -> None:
    """Применить плоские обновления к объекту Config.

    Поднимает ConfigError с именем параметра при неизвестном ключе
    или недопустимом значении.
    """
    param_map = {
        "server.host": "server_host",
        "server.port": "server_port",
        "server.open_browser": "server_open_browser",
        "database.host": "db_host",
        "database.port": "db_port",
        "database.name": "db_name",
        "database.user": "db_user",
        "database.password": "db_password",
        "database.charset": "db_charset",
        "database.time_zone": "db_time_zone",
        "database.pool_size": "db_pool_size",
        "user.name": "user_name",
        "github.token": "github_token",
        "github.api_base": "github_api_base",
        "github.request_timeout": "github_request_timeout",
        "changes.mode": "changes_mode",
        "changes.max_text_length": "changes_max_text_length",
        "limits.max_image_mb": "limits_max_image_mb",
    }
    for key, value in updates.items():
        if key not in param_map:
            raise ConfigError(f"Неизвестный параметр настройки: {key}")
        field_name = param_map[key]
        if field_name in ("server_port", "db_port", "db_pool_size") and value is not None:
            try:
                value = int(value)
            except (TypeError, ValueError):
                raise ConfigError(
                    f"Параметр {key}: ожидается целое число, получено {value!r}"
                ) from None
        if field_name == "server_open_browser" and isinstance(value, str):
            value = value.strip().lower() in ("1", "true", "yes", "on", "да")
        setattr(cfg, field_name, value)


@router.get("")
def get_settings(request: Request):
    """Текущие настройки; секреты скрыты."""
    cfg: Config = request.app.state.config
    return {"settings": cfg.to_dict(mask_secrets=True), "config_path": str(cfg.source_path or "")}


@router.put("")
def put_settings(payload: SettingsPayload, request: Request):
    """Сохранить настройки в config.ini и пересоздать соединение с базой."""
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
    return {
        "settings": candidate.to_dict(mask_secrets=True),
        "database": db_state,
        "note": "Настройки сохранены. При недоступной базе проверьте параметры.",
    }
