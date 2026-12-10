"""Приложение FastAPI: статические файлы, защита, /api/health.

Безопасность локального сервера:
    * сервер слушает только 127.0.0.1 и отвечает лишь на запросы,
      у которых заголовок Host — 127.0.0.1, localhost или [::1];
      запрос с посторонним Host получает 403;
    * CORS не настроен (запросы с других источников не выполняются);
    * запросы, изменяющие данные (POST, PUT, DELETE, PATCH), принимаются
      только с заголовком X-Requested-With: XMLHttpRequest — их ставит
      интерфейс приложения, а посторонние страницы не могут.
"""
from __future__ import annotations

import sys
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from app import __version__
from app.api import programs as programs_api
from app.api import settings as settings_api
from app.config import Config
from app.db import DatabaseError, check_connection

ALLOWED_HOSTS = frozenset({"127.0.0.1", "localhost", "[::1]", "::1"})
MUTATING_METHODS = frozenset({"POST", "PUT", "DELETE", "PATCH"})


def project_root() -> Path:
    """Корень проекта: каталог app/ находится на один уровень ниже."""
    return Path(__file__).resolve().parent.parent


def web_dir() -> Path:
    """Каталог интерфейса: в exe — распакованные ресурсы, иначе каталог web/."""
    if getattr(sys, "frozen", False):
        meipass = Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
        return meipass / "web"
    return project_root() / "web"


def _error_response(status: int, message: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"detail": message})


async def _security_middleware(request: Request, call_next):
    """Проверка Host и X-Requested-With перед обработкой запроса."""
    host = (request.headers.get("host") or "").split(":", 1)[0].lower()
    raw_host = (request.headers.get("host") or "").lower()
    if raw_host.startswith("["):  # IPv6-адрес в скобках: отрезаем порт вместе со скобкой
        host = raw_host.split("]", 1)[0] + "]"
    if host not in ALLOWED_HOSTS:
        return _error_response(
            403, "Доступ разрешён только с этого компьютера (127.0.0.1)."
        )
    if request.method in MUTATING_METHODS:
        if request.headers.get("x-requested-with") != "XMLHttpRequest":
            return _error_response(
                403,
                "Запросы, изменяющие данные, выполняются только интерфейсом "
                "приложения (заголовок X-Requested-With).",
            )
    return await call_next(request)


def create_app(cfg: Config | None = None) -> FastAPI:
    """Создать приложение FastAPI с текущей конфигурацией."""
    cfg = cfg or Config()
    app = FastAPI(
        title="Documentation Editor",
        description="Чтение и редактирование документации по программам",
        version=__version__,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.config = cfg

    # Ошибки базы данных — единый ответ с понятным сообщением.
    @app.exception_handler(DatabaseError)
    async def database_error_handler(_request: Request, exc: DatabaseError):
        return _error_response(500, str(exc))

    app.middleware("http")(_security_middleware)

    @app.get("/api/health")
    def health():
        """Версия приложения и состояние соединения с базой."""
        state = check_connection()
        if state is None:
            db_state = "недоступна"
            server_version = None
        else:
            db_state = "ок"
            server_version = state.get("server_version")
        return {
            "app": "Documentation Editor",
            "version": __version__,
            "database": db_state,
            "server_version": server_version,
            "user": cfg.user_name,
        }

    # API настроек (шаг 1.2): чтение и сохранение config.ini.
    app.include_router(settings_api.router)

    # API программ (шаг 2.1): список из programs_type и карточка программы.
    app.include_router(programs_api.router)

    static_root = web_dir()
    if static_root.exists():
        app.mount("/", StaticFiles(directory=str(static_root), html=True), name="web")
    else:
        import logging

        logging.getLogger("uvicorn.error").warning(
            "Каталог интерфейса не найден: %s — страница не будет отдана", static_root
        )
    return app


__all__ = ["ALLOWED_HOSTS", "MUTATING_METHODS", "create_app", "project_root", "web_dir"]
