"""API источников документации, импорта и конфликтов (шаги 5.1–5.6).

Обработчики раздела 6 плана:

* `GET /api/programs/{id}/sources` — источники программы;
* `GET /api/github/branches` — ветки репозитория для подсказки
  в диалоге источника;
* `POST /api/programs/{id}/sources`, `PUT /api/sources/{id}`,
  `DELETE /api/sources/{id}` — добавление, изменение, удаление;
* `POST /api/sources/{id}/preview?kind=tech|user` — файлы с состоянием
  «новый», «изменён», «без изменений» (шаг 5.3); состояния считаются
  по статьям выбранного вида документации;
* `POST /api/sources/{id}/import` — запуск импорта в фоне (Kind в теле —
  вид документации: tech по умолчанию, user — пользовательская),
  возвращает идентификатор задания (шаг 5.4); `GET /api/jobs/{job_id}` — ход;
* `GET /api/programs/{id}/conflicts` — статьи с конфликтом версий
  (шаг 5.5); `POST /api/conflicts/{doc_id}/resolve` — «взять из
  GitHub» или «оставить локальную».

Токен GitHub в ответах не возвращается: он хранится только в
config.ini и передаётся клиенту GitHub при запросах (раздел 8.6).

Ошибки: 400 — неверные поля источника или действие, 404 — источник,
программа, статья или задание не найдены, 409 — источник-дубликат,
403/404/413/429/502 — ответы GitHub API с понятными сообщениями.
"""
from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from app.api.auth import author_name
from app.services import importer as importer_service
from app.services import jobs as jobs_service
from app.services import sources as sources_service
from app.services.docs import KINDS
from app.services.github import GitHubClient, GitHubError, client_for

router = APIRouter(prefix="/api", tags=["sources"])


class SourcePayload(BaseModel):
    """Тело POST и PUT источника: поля привязки к репозиторию."""

    Owner: str
    Repo: str
    Branch: str = "main"
    Path: str = ""
    Include: str = "*.md"


class ImportPayload(BaseModel):
    """Тело POST /import: пути файлов из просмотра и вид документации.

    Kind — куда импортировать: tech (по умолчанию, как раньше) или
    user — «экспорт из GitHub в пользовательскую документацию».
    """

    Paths: list[str]
    Kind: str = "tech"


class ConflictActionPayload(BaseModel):
    """Тело POST /conflicts/{id}/resolve: выбор версии."""

    Action: str


def _error(status: int, message: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"detail": message})


def _user(request: Request) -> str:
    """Подпись статей и решений по конфликтам: имя вошедшего, без входа — user.name."""
    return author_name(request)


def _image_limit(request: Request) -> int:
    return request.app.state.config.limits_max_image_mb * 1024 * 1024


def _github(request: Request) -> GitHubClient:
    """Клиент GitHub с настройками приложения (токен из config.ini)."""
    return client_for(request.app.state.config)


def _source_or_404(source_id: int) -> JSONResponse | dict:
    source = sources_service.get_source(source_id)
    if source is None:
        return _error(404, "Источник не найден.")
    return source


def _program_or_404(program_id: int) -> JSONResponse | None:
    from app.db import fetchone

    row = fetchone("SELECT `ID` FROM `programs_type` WHERE `ID` = :id", id=program_id)
    return None if row is None else row


# ----------------------------------------------------------------------
# Источники программы (шаг 5.1)
# ----------------------------------------------------------------------
@router.get("/programs/{program_id}/sources")
def list_sources(program_id: int):
    """Источники технической документации программы."""
    return {"sources": sources_service.list_sources(program_id)}


@router.get("/github/branches")
def github_branches(request: Request, owner: str = "", repo: str = ""):
    """Ветки репозитория для подсказки в диалоге источника (шаг 5.1).

    Имена подставляются в подсказку поля «Ветка», чтобы имя совпадало
    с GitHub посимвольно, включая регистр букв. Ошибки GitHub (нет
    доступа, лимит запросов) передаются с понятными сообщениями.
    """
    try:
        fields = sources_service.validate_source_fields(
            owner=owner, repo=repo, branch="main", path="", include="*.md"
        )
    except sources_service.SourceError as exc:
        return _error(exc.status, str(exc))
    try:
        with _github(request) as client:
            return {"branches": client.list_branches(fields["owner"], fields["repo"])}
    except GitHubError as exc:
        return _error(exc.status, str(exc))


@router.post("/programs/{program_id}/sources")
def add_source(program_id: int, payload: SourcePayload):
    """Привязать программе источник GitHub."""
    try:
        source = sources_service.add_source(
            program_id=program_id,
            owner=payload.Owner,
            repo=payload.Repo,
            branch=payload.Branch,
            path=payload.Path,
            include=payload.Include,
        )
    except sources_service.SourceError as exc:
        return _error(exc.status, str(exc))
    return source


@router.put("/sources/{source_id}")
def update_source(source_id: int, payload: SourcePayload):
    """Изменить источник: репозиторий, ветку, папку, маску."""
    try:
        source = sources_service.update_source(
            source_id,
            owner=payload.Owner,
            repo=payload.Repo,
            branch=payload.Branch,
            path=payload.Path,
            include=payload.Include,
        )
    except sources_service.SourceError as exc:
        return _error(exc.status, str(exc))
    return source


@router.delete("/sources/{source_id}")
def delete_source(source_id: int):
    """Удалить источник; импортированные статьи остаются."""
    try:
        sources_service.delete_source(source_id)
    except sources_service.SourceError as exc:
        return _error(exc.status, str(exc))
    return {"deleted": True}


# ----------------------------------------------------------------------
# Просмотр и импорт (шаги 5.3 и 5.4)
# ----------------------------------------------------------------------
@router.post("/sources/{source_id}/preview")
def preview_source(source_id: int, request: Request, kind: str = "tech"):
    """Файлы источника с состояниями до записи в базу.

    kind — вид документации, в который выполняется импорт: состояния
    «новый»/«без изменений»/«конфликт» считаются по статьям этого
    вида (один и тот же файл в другом виде — «новый»).
    """
    if kind not in KINDS:
        return _error(400, "Вид документации — tech или user.")
    source = _source_or_404(source_id)
    if isinstance(source, JSONResponse):
        return source
    try:
        with _github(request) as client:
            return importer_service.preview_files(source, client, kind=kind)
    except GitHubError as exc:
        return _error(exc.status, str(exc))
    except sources_service.SourceError as exc:
        return _error(exc.status, str(exc))


@router.post("/sources/{source_id}/import")
def import_source(source_id: int, payload: ImportPayload, request: Request):
    """Запустить импорт выбранных файлов в фоне; ответ — job_id.

    Статьи создаются в виде документации payload.Kind (tech — по
    умолчанию, как раньше; user — импорт в пользовательскую
    документацию). Импорт не блокирует интерфейс: ход выполнения
    виден по `GET /api/jobs/{job_id}`; ошибка одного файла не
    отменяет остальные.
    """
    if payload.Kind not in KINDS:
        return _error(400, "Вид документации — tech или user.")
    source = _source_or_404(source_id)
    if isinstance(source, JSONResponse):
        return source
    if not payload.Paths:
        return _error(400, "Не выбран ни один файл: отметьте файлы в таблице.")
    client = _github(request)
    user = _user(request)
    image_limit = _image_limit(request)

    def run(job: jobs_service.Job) -> dict:
        def progress(processed, total, imported, updated, skipped, errors):
            job.total = total
            job.processed = processed
            job.imported = imported
            job.updated = updated
            job.skipped = skipped
            job.errors = list(errors)

        job.total = len(payload.Paths)
        summary = importer_service.run_import(
            source, payload.Paths, client, user, image_limit,
            progress=progress, kind=payload.Kind,
        )
        client.close()
        return summary

    try:
        job_id = jobs_service.start_job("import", run)
    except Exception as exc:  # noqa: BLE001 — ошибка запуска потока
        client.close()
        return _error(500, f"Не удалось запустить импорт: {exc}")
    return {"job_id": job_id}


@router.get("/jobs/{job_id}")
def get_job(job_id: str):
    """Ход выполнения задания: обработано файлов, итоги, ошибки."""
    job = jobs_service.get_job(job_id)
    if job is None:
        return _error(404, "Задание не найдено.")
    return job.snapshot()


# ----------------------------------------------------------------------
# Конфликты повторного импорта (шаг 5.5)
# ----------------------------------------------------------------------
@router.get("/programs/{program_id}/conflicts")
def list_conflicts(program_id: int, request: Request):
    """Статьи с конфликтом «локальная правка против GitHub»."""
    if _program_or_404(program_id) is None:
        return _error(404, "Программа не найдена.")
    try:
        with _github(request) as client:
            return {"conflicts": importer_service.collect_conflicts(program_id, client)}
    except GitHubError as exc:
        return _error(exc.status, str(exc))


@router.post("/conflicts/{doc_id}/resolve")
def resolve_conflict(doc_id: int, payload: ConflictActionPayload, request: Request):
    """Разрешить конфликт: взять версию из GitHub или оставить локальную."""
    try:
        with _github(request) as client:
            return importer_service.resolve_conflict(
                doc_id, payload.Action, client, _user(request), _image_limit(request)
            )
    except sources_service.SourceError as exc:
        return _error(exc.status, str(exc))
    except GitHubError as exc:
        return _error(exc.status, str(exc))


__all__ = [
    "ConflictActionPayload",
    "ImportPayload",
    "SourcePayload",
    "router",
]
