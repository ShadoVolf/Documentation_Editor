"""API публикации статей в GitHub (шаг 9.3).

GET /api/docs/{id}/publish-info — источники программы, путь по умолчанию
и текущий файл в репозитории. POST /api/docs/{id}/publish — запись файла
и изображений; 409 — файл в репозитории изменён (в ответе тексты обеих
версий для сравнения).
"""
from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from app.services import publish as publish_service
from app.services.github import GitHubError, client_for

router = APIRouter(prefix="/api/docs/{doc_id}", tags=["publish"])


def _github(request: Request):
    """Клиент GitHub с настройками приложения (токен из config.ini)."""
    return client_for(request.app.state.config)


def _error(status: int, message: str, **extra) -> JSONResponse:
    return JSONResponse(status_code=status, content={"detail": message, **extra})


class PublishPayload(BaseModel):
    """Тело POST /api/docs/{id}/publish."""

    SourceID: int | None = None
    Path: str | None = None
    Branch: str | None = None
    Message: str | None = None
    Overwrite: bool = False


@router.get("/publish-info")
def publish_info(doc_id: int, request: Request):
    """Сведения для диалога публикации."""
    try:
        with _github(request) as gh:
            info = publish_service.publish_info(
                doc_id, gh,
                token_set=bool(request.app.state.config.github_token),
            )
    except publish_service.PublishError as exc:
        return _error(exc.status, str(exc), **exc.extra)
    except GitHubError as exc:
        return _error(exc.status, str(exc))
    return info


@router.post("/publish")
def publish(doc_id: int, payload: PublishPayload, request: Request):
    """Записать статью и её изображения в репозиторий."""
    try:
        with _github(request) as gh:
            result = publish_service.publish_doc(
                doc_id, payload.model_dump(), gh)
    except publish_service.PublishError as exc:
        return _error(exc.status, str(exc), **exc.extra)
    except GitHubError as exc:
        return _error(exc.status, str(exc))
    return result


__all__ = ["PublishPayload", "router"]
