"""API задач GitHub (issues) — открытые и закрытые.

GET /api/programs/{id}/issues?source_id=&state= — задачи источника
(state: all|open|closed, по умолчанию all — открытые и закрытые) с
записями «Задача #N: …»; уже предложенные или записанные помечены.
POST /api/programs/{id}/issues — выбранные задачи становятся
предложенными и проходят обычное подтверждение.
"""
from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from app.api.auth import author_name
from app.services import issues as issues_service
from app.services import sources as sources_service
from app.services.changes import ChangeError, text_hash
from app.services.github import GitHubError, client_for

router = APIRouter(prefix="/api/programs/{program_id}", tags=["issues"])

# Допустимые состояния выборки задач.
ISSUE_STATES = ("all", "open", "closed")


def _error(status: int, message: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"detail": message})


def _github(request: Request):
    """Клиент GitHub с настройками приложения (токен из config.ini)."""
    return client_for(request.app.state.config)


class IssueEntriesPayload(BaseModel):
    """Тело POST: выбранные задачи с датой закрытия/создания."""

    Entries: list[dict]


@router.get("/issues")
def list_issues(
    program_id: int, request: Request,
    source_id: int | None = None, state: str = "all",
):
    """Задачи источника программы — открытые и закрытые по умолчанию."""
    if state not in ISSUE_STATES:
        return _error(400, "state может быть all, open или closed.")
    sources = sources_service.list_sources(program_id)
    if not sources:
        return _error(404, "У программы нет источников GitHub: задачи смотреть неоткуда.")
    source = sources[0]
    if source_id is not None:
        found = [item for item in sources if item["ID"] == source_id]
        if not found:
            return _error(404, "Источник не найден у этой программы.")
        source = found[0]
    try:
        with _github(request) as gh:
            issues = gh.list_issues(source["Owner"], source["Repo"], state=state)
    except GitHubError as exc:
        return _error(exc.status, str(exc))
    known = issues_service.known_hashes(program_id)
    view = []
    for issue in issues:
        text = issues_service.issue_entry_text(issue)
        view.append({
            "number": issue["number"],
            "title": issue["title"],
            "state": issue["state"],
            "created_at": issue["created_at"],
            "closed_at": issue["closed_at"],
            "labels": issue["labels"],
            "user": issue["user"],
            "html_url": issue["html_url"],
            "text": text,
            "date": issues_service.entry_date_of(issue),
            "known": text_hash(program_id, text) in known,
        })
    # list_sources() уже возвращает view (LastSyncAt — ISO-строка):
    # повторный source_view() над ним падал с AttributeError, как только
    # у источника появлялась дата синхронизации.
    return {
        "source": source,
        "sources": sources,
        "state": state,
        "issues": view,
    }


@router.post("/issues")
def propose_issues(program_id: int, payload: IssueEntriesPayload, request: Request):
    """Поставить выбранные задачи в очередь подтверждения."""
    try:
        result = issues_service.propose_issues(
            program_id, payload.Entries, author_name(request)
        )
    except ChangeError as exc:
        return _error(exc.status, str(exc))
    return result


__all__ = ["IssueEntriesPayload", "router"]
