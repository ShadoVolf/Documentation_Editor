"""API релизов GitHub (шаг 9.4).

GET /api/programs/{id}/releases?source_id= — релизы источника с
разобранными записями; уже предложенные или записанные помечены.
POST /api/programs/{id}/releases — выбранные записи становятся
предложенными и проходят обычное подтверждение.
"""
from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from app.api.auth import author_name
from app.services import releases as releases_service
from app.services import sources as sources_service
from app.services.changes import ChangeError, text_hash
from app.services.github import GitHubError, client_for

router = APIRouter(prefix="/api/programs/{program_id}", tags=["releases"])


def _error(status: int, message: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"detail": message})


def _github(request: Request):
    """Клиент GitHub с настройками приложения (токен из config.ini)."""
    return client_for(request.app.state.config)


class ReleaseEntriesPayload(BaseModel):
    """Тело POST: выбранные записи с датой публикации релиза."""

    Entries: list[dict]


@router.get("/releases")
def list_releases(program_id: int, request: Request, source_id: int | None = None):
    """Релизы источника программы с записями для истории обновлений."""
    sources = sources_service.list_sources(program_id)
    if not sources:
        return _error(404, "У программы нет источников GitHub: релизы смотреть неоткуда.")
    source = sources[0]
    if source_id is not None:
        found = [item for item in sources if item["ID"] == source_id]
        if not found:
            return _error(404, "Источник не найден у этой программы.")
        source = found[0]
    try:
        with _github(request) as gh:
            releases = gh.list_releases(source["Owner"], source["Repo"])
    except GitHubError as exc:
        return _error(exc.status, str(exc))
    known = releases_service.known_hashes(program_id)
    view = []
    for release in releases:
        entries = []
        for text in releases_service.parse_release(release["tag"], release["body"]):
            entries.append({
                "text": text,
                "known": text_hash(program_id, text) in known,
            })
        view.append({
            "tag": release["tag"],
            "name": release["name"],
            "published_at": release["published_at"],
            "entries": entries,
        })
    # list_sources() уже возвращает view (LastSyncAt — ISO-строка):
    # повторный source_view() над ним падал с AttributeError, как только
    # у источника появлялась дата синхронизации.
    return {
        "source": source,
        "sources": sources,
        "releases": view,
    }


@router.post("/releases")
def propose_releases(program_id: int, payload: ReleaseEntriesPayload, request: Request):
    """Поставить выбранные записи релизов в очередь подтверждения."""
    try:
        result = releases_service.propose_entries(
            program_id, payload.Entries, author_name(request)
        )
    except ChangeError as exc:
        return _error(exc.status, str(exc))
    return result


__all__ = ["ReleaseEntriesPayload", "router"]
