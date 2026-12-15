"""Приложение FastAPI: статические файлы, защита, /api/health.

Безопасность сервера:
    * без входа по паролю (auth.enabled = false, значение по умолчанию)
      сервер слушает только 127.0.0.1 и отвечает лишь на запросы, у
      которых заголовок Host — 127.0.0.1, localhost или [::1]; запрос
      с посторонним Host получает 403;
    * с включённым входом (общий сервер в локальной сети, шаг 9.1)
      проверка Host не применяется — к серверу обращаются по адресу или
      имени компьютера, — а запросы к /api/* без действующего сеанса
      получают 401, кроме /api/health и /api/auth/*;
    * права ролей (шаг 11.1): чтение — любая роль, запросы, изменяющие
      данные (POST, PUT, DELETE, PATCH) к /api/*, выполняет только
      администратор; остальные роли получают 403. Исключение — /api/auth/*
      (вход, выход): их выполняет любой вошедший;
    * если при включённом входе база недоступна, сеанс сверить нельзя:
      запрос считается анонимным, состояние сервера, вход и мастер
      подключения остаются доступны, остальные запросы получают 503.
      Мастером в этом случае можно пользоваться с самого сервера
      (app/api/setup.py) — там, где лежит config.ini;
    * CORS не настроен (запросы с других источников не выполняются);
    * запросы, изменяющие данные (POST, PUT, DELETE, PATCH), принимаются
      только с заголовком X-Requested-With: XMLHttpRequest — их ставит
      интерфейс приложения, а посторонние страницы не могут (вход по
      куки с другого сайта так же блокируется).
"""
from __future__ import annotations

import sys
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from app import __version__
from app.api import auth as auth_api
from app.api import changes as changes_api
from app.api import docs as docs_api
from app.api import export as export_api
from app.api import images as images_api
from app.api import issues as issues_api
from app.api import pdfdocs as pdfdocs_api
from app.api import programs as programs_api
from app.api import publish as publish_api
from app.api import releases as releases_api
from app.api import revisions as revisions_api
from app.api import search as search_api
from app.api import settings as settings_api
from app.api import setup as setup_api
from app.api import sources as sources_api
from app.config import Config
from app.db import DatabaseError, check_connection, fetchone
from app.services import auth as auth_service
from app.services import changes as changes_service
from app.services import docs as docs_service

ALLOWED_HOSTS = frozenset({"127.0.0.1", "localhost", "[::1]", "::1"})
MUTATING_METHODS = frozenset({"POST", "PUT", "DELETE", "PATCH"})

# Адреса, доступные без сеанса при включённом входе (шаг 9.1):
# состояние сервера и вход / создание первого администратора.
PUBLIC_API_PREFIXES = ("/api/health", "/api/auth/")
# Мастер подключения при недоступной базе остаётся доступен запросам —
# права решает сам обработчик (app/api/setup.py).
SETUP_API_PREFIX = "/api/setup/"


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
    """Проверка Host, X-Requested-With и сеанса перед обработкой запроса.

    Пользователь действующего сеанса (или None) кладётся в
    ``request.state.user`` — его читают обработчики и подпись автора.
    """
    cfg: Config = request.app.state.config
    host = (request.headers.get("host") or "").split(":", 1)[0].lower()
    raw_host = (request.headers.get("host") or "").lower()
    if raw_host.startswith("["):  # IPv6-адрес в скобках: отрезаем порт вместе со скобкой
        host = raw_host.split("]", 1)[0] + "]"
    # С включённым входом проверка Host не нужна: к общему серверу
    # обращаются по адресу или имени компьютера в локальной сети.
    if not cfg.auth_enabled and host not in ALLOWED_HOSTS:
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
    path = request.url.path
    if path.startswith("/api/"):
        unchecked = False
        try:
            user = auth_service.resolve_session(
                request.cookies.get(auth_service.COOKIE_NAME)
            )
        except DatabaseError as exc:
            # Без входа недоступная база не мешает запросам: подпись
            # автора берётся из user.name, состояние базы видно в /api/health.
            # С входом сеанс сверить невозможно: запрос считается анонимным.
            # Состояние сервера, вход и мастер подключения остаются доступны
            # (базу можно поправить), остальное получает 503.
            user = None
            unchecked = True
            if (
                cfg.auth_enabled
                and not path.startswith(PUBLIC_API_PREFIXES)
                and not path.startswith(SETUP_API_PREFIX)
            ):
                return _error_response(503, f"База данных недоступна: {exc}")
            request.state.session_unchecked = True
        request.state.user = user
        if (
            cfg.auth_enabled
            and user is None
            and path.startswith(SETUP_API_PREFIX)
            and not unchecked
        ):
            # Cookie нет — сеанс с базой не сверялся. Недоступна ли база,
            # узнаём пробой: тогда мастер доходит до обработчика.
            unchecked = check_connection() is None
            if unchecked:
                request.state.session_unchecked = True
        if (
            cfg.auth_enabled
            and user is None
            and not path.startswith(PUBLIC_API_PREFIXES)
            and not (unchecked and path.startswith(SETUP_API_PREFIX))
        ):
            # Мастер подключения при недоступной базе доходит до обработчика:
            # права решает он (app/api/setup.py) — им можно пользоваться
            # на самом сервере.
            return _error_response(
                401, "Требуется вход: откройте страницу входа и войдите по паролю."
            )
        if (
            cfg.auth_enabled
            and user is not None
            and user.get("Role") != auth_service.ROLE_ADMIN
            and request.method in MUTATING_METHODS
            and path.startswith("/api/")
            and not path.startswith(PUBLIC_API_PREFIXES)
        ):
            # Права ролей (шаг 11.1): чтение — любая роль, изменение данных —
            # только администратор. /api/auth/* (вход и выход) доступны всем.
            return _error_response(
                403,
                "Редактирование доступно только администратору: "
                "ваша роль даёт доступ к документации только для чтения.",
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
    def health(request: Request):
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
            "user": auth_api.author_name(request),
        }

    # API настроек (шаг 1.2): чтение и сохранение config.ini.
    # С включённым входом настройки доступны только администратору (9.1).
    app.include_router(settings_api.router)

    # API входа по паролю и пользователей (шаг 9.1): сеансы, первый
    # администратор, управление пользователями.
    app.include_router(auth_api.router)
    app.include_router(auth_api.users_router)

    # API мастера первого запуска (шаг 6.2): проверка соединения
    # и сохранение параметров подключения без правки config.ini вручную.
    app.include_router(setup_api.router)

    # API программ (шаг 2.1): список из programs_type и карточка программы.
    app.include_router(programs_api.router)

    # API статей (шаги 2.2, 2.4): чтение для дерева, карточка, запись.
    app.include_router(docs_api.router)

    # API экспорта (шаг 9.2): статья и документация программы в Word, PDF
    # и статическом сайте (архив ZIP).
    app.include_router(export_api.router)

    # API публикации статей в GitHub (шаг 9.3): сведения для диалога
    # и запись файла с изображениями через API содержимого.
    app.include_router(publish_api.router)

    # API релизов GitHub (шаг 9.4): описания релизов источника
    # в историю обновлений программы.
    app.include_router(releases_api.router)

    # API задач GitHub (issues): открытые и закрытые задачи источника
    # в историю обновлений программы.
    app.include_router(issues_api.router)

    # API полнотекстового поиска (шаг 10.1): все слова запроса в
    # заголовке, разделе или тексте статьи.
    app.include_router(search_api.router)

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

    # API документов ТУ из PDF-файлов на машине запуска: список файлов,
    # страницы как изображения, текст и поиск по текстовым слоям.
    app.include_router(pdfdocs_api.router)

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


__all__ = [
    "ALLOWED_HOSTS",
    "MUTATING_METHODS",
    "PUBLIC_API_PREFIXES",
    "SETUP_API_PREFIX",
    "create_app",
    "project_root",
    "web_dir",
]
