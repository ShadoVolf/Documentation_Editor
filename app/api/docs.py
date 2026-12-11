"""API статей: чтение для дерева и карточки (шаг 2.2), запись (шаг 2.4).

GET /api/docs — статьи для дерева с параметрами program_id, kind, q.
GET /api/docs/{id} — карточка: статья, изображения, текущая ревизия
и источник GitHub, если статья импортирована.
POST /api/docs — создание, PUT /api/docs/{id} — сохранение с защитой
от перезаписи чужих правок (base_rev_id), DELETE — удаление.

Ошибки: 400 — неверное поле (ответ содержит имя поля), 404 — статья
не найдена, 409 — занятый Slug или конфликт ревизии (ответ содержит
данные для сравнения версий).
"""
from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from app.api.auth import author_name
from app.services import docs as docs_service
from app.services.docs import (
    KINDS,
    DocConflictError,
    DocValidationError,
)

router = APIRouter(prefix="/api/docs", tags=["docs"])


class DocPayload(BaseModel):
    """Тело POST и PUT: поля статьи и исходная ревизия для PUT."""

    ProgramID: int = 0
    Kind: str = "user"
    Section: str = "Общее"
    Title: str | None = None
    Slug: str | None = None
    Content: str | None = None
    SortOrder: int = 0
    BaseRevID: int | None = None


def _user(request: Request) -> str:
    """Подпись статей и ревизий: имя вошедшего, без входа — user.name (9.1)."""
    return author_name(request)


def _error(status: int, message: str, **extra) -> JSONResponse:
    return JSONResponse(status_code=status, content={"detail": message, **extra})


def _card(doc_id: int) -> dict | None:
    """Карточка статьи: статья, изображения, ревизия, источник GitHub."""
    doc = docs_service.get_doc(doc_id)
    if doc is None:
        return None
    current = docs_service.get_current_revision(doc_id)
    card = dict(doc)
    card["Images"] = docs_service.list_images(doc_id)
    card["Revision"] = (
        {"ID": current["ID"], "RevNo": current["RevNo"], "SavedAt": current["SavedAt"]}
        if current
        else None
    )
    if doc.get("SourceRepo"):
        card["Source"] = {
            "Repo": doc["SourceRepo"],
            "Path": doc["SourcePath"],
            "Sha": doc["SourceSha"],
            "SyncedAt": doc["SourceSyncedAt"],
        }
    else:
        card["Source"] = None
    return card


@router.get("")
def list_docs(program_id: int | None = None, kind: str | None = None, q: str | None = None):
    """Статьи для дерева: сортировка Section, SortOrder, Title."""
    if kind is not None and kind not in KINDS:
        return _error(400, "Вид документации — tech или user.")
    rows = docs_service.list_docs(program_id=program_id, kind=kind, q=q)
    return {"docs": rows}


@router.get("/{doc_id}")
def get_doc(doc_id: int):
    """Карточка статьи; несуществующий ID — 404."""
    card = _card(doc_id)
    if card is None:
        return _error(404, "Статья не найдена.")
    return card


@router.post("")
def create_doc(payload: DocPayload, request: Request):
    """Создание статьи; первая ревизия создаётся вместе со статьёй."""
    try:
        fields = docs_service.validate_doc_fields(
            title=payload.Title,
            slug=payload.Slug,
            kind=payload.Kind,
            section=payload.Section,
            program_id=payload.ProgramID,
        )
        doc = docs_service.create_doc(
            program_id=payload.ProgramID,
            kind=payload.Kind,
            section=fields["section"],
            title=fields["title"],
            slug=fields["slug"],
            content=payload.Content,
            sort_order=payload.SortOrder,
            user=_user(request),
        )
    except DocValidationError as exc:
        return _error(400, str(exc), field=exc.field)
    except DocConflictError as exc:
        return _error(409, str(exc))
    return _card(doc["ID"])


@router.put("/{doc_id}")
def update_doc(doc_id: int, payload: DocPayload, request: Request):
    """Сохранение статьи с проверкой исходной ревизии (base_rev_id).

    Slug существующей статьи не меняется: попытка передать другой Slug
    отклоняется с понятным сообщением. При конфликте ревизии ответ 409
    содержит данные для сравнения версий (исходная и текущая ревизии).
    """
    doc = docs_service.get_doc(doc_id)
    if doc is None:
        return _error(404, "Статья не найдена.")
    if payload.Slug is not None and payload.Slug.strip() != doc["Slug"]:
        return _error(400, "Slug существующей статьи нельзя изменить.", field="Slug")
    # ProgramID из запроса берётся, только если поле передано явно:
    # статья может стать общей (ProgramID = 0).
    provided = payload.model_dump(exclude_unset=True)
    new_program = provided.get("ProgramID", doc["ProgramID"])
    try:
        fields = docs_service.validate_doc_fields(
            title=payload.Title,
            slug=doc["Slug"],
            kind=payload.Kind,
            section=payload.Section,
            program_id=new_program,
        )
        doc = docs_service.update_doc(
            doc_id,
            kind=payload.Kind,
            section=fields["section"],
            title=fields["title"],
            content=payload.Content,
            sort_order=payload.SortOrder,
            user=_user(request),
            program_id=new_program,
            base_rev_id=payload.BaseRevID,
        )
    except DocValidationError as exc:
        return _error(400, str(exc), field=exc.field)
    except DocConflictError as exc:
        conflict = None
        if exc.conflict is not None:
            conflict = {
                "base": _revision_view(exc.conflict.get("base")),
                "current": _revision_view(exc.conflict.get("current")),
            }
        return _error(409, str(exc), conflict=conflict)
    return _card(doc["ID"])


@router.delete("/{doc_id}")
def delete_doc(doc_id: int):
    """Удаление статьи; изображения и ревизии удаляются каскадом."""
    if not docs_service.delete_doc(doc_id):
        return _error(404, "Статья не найдена.")
    return {"deleted": True}


def _revision_view(revision: dict | None) -> dict | None:
    """Ревизия для диалога сравнения: поля без служебных деталей.

    Даты переводятся в ISO-строки: ответ строится через JSONResponse,
    который не кодирует datetime автоматически.
    """
    if revision is None:
        return None
    saved_at = revision.get("SavedAt")
    return {
        "ID": revision["ID"],
        "RevNo": revision["RevNo"],
        "Title": revision["Title"],
        "Content": revision["Content"],
        "SavedBy": revision.get("SavedBy"),
        "SavedAt": saved_at.isoformat() if saved_at is not None else None,
    }


__all__ = ["DocPayload", "router"]
