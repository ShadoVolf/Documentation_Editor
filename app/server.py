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
from app.api import changes as changes_api
from app.api import docs as docs_api
from app.api import images as images_api
from app.api import programs as programs_api
from app.api import revisions as revisions_api
from app.api import settings as settings_api
from app.api import setup as setup_api
from app.api import sources as sources_api
from app.config import Config
from app.db import DatabaseError, check_connection, fetchone
from app.services import changes as changes_service
from app.services import docs as docs_service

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


def _check_image_limit(cfg: Config) -> None:
    """Предупреждение, если лимит загрузки больше @@max_allowed_packet.

    Изображение крупнее пакета сервера не запишется в LONGBLOB целиком;
    предупреждение печатается в журнал при запуске сервера. База может
    быть ещё недоступна — тогда проверка пропускается без шума.
    """
    import logging

    try:
        row = fetchone("SELECT @@max_allowed_packet AS packet")
    except DatabaseError:
        return
    if row is None or not row.get("packet"):
        return
    limit = cfg.limits_max_image_mb * 1024 * 1024
    if limit > row["packet"]:
        logging.getLogger("uvicorn.error").warning(
            "Лимит загрузки изображений %d байт больше max_allowed_packet %d байт: "
            "крупные скриншоты не сохранятся. Уменьшите limits.max_image_mb.",
            limit,
            row["packet"],
        )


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

    # API мастера первого запуска (шаг 6.2): проверка соединения
    # и сохранение параметров подключения без правки config.ini вручную.
    app.include_router(setup_api.router)

    # API программ (шаг 2.1): список из programs_type и карточка программы.
    app.include_router(programs_api.router)

    # API статей (шаги 2.2, 2.4): чтение для дерева, карточка, запись.
    app.include_router(docs_api.router)

    # API ревизий (шаг 2.3): список, текст, сравнение, восстановление.
    app.include_router(revisions_api.router)

    # API изображений (шаг 2.5): список, файл, загрузка, удаление.
    app.include_router(images_api.router)

    # API изменений (шаг 4.1): история программы, ручное добавление,
    # предложенные записи и их утверждение/отклонение.
    app.include_router(changes_api.router)

    # API источников, импорта из GitHub и конфликтов (шаги 5.1–5.5):
    # источники программы, просмотр файлов, задание импорта, конфликты.
    app.include_router(sources_api.router)

    # Извлечение записей об обновлениях (шаг 4.5): после каждого
    # сохранения статьи предложенные записи попадают в очередь
    # doc_change_entry. Регистрация идемпотентна: create_app может
    # вызываться повторно (тесты).
    changes_service.set_config(cfg)
    if changes_service.handle_doc_saved not in docs_service.on_doc_saved:
        docs_service.on_doc_saved.append(changes_service.handle_doc_saved)

    # Лимит загрузки сверяется с max_allowed_packet при запуске (шаг 2.5):
    # изображение больше пакета сервера не сохранится целиком.
    app.add_event_handler("startup", lambda: _check_image_limit(cfg))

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
