"""API ревизий статей (шаг 2.3).

GET /api/docs/{id}/revisions — список ревизий статьи (свежие сверху).
GET /api/revisions/{id} — текст ревизии.
GET /api/docs/{id}/diff?from_rev=&to_rev= — изменившиеся блоки двух
ревизий в виде JSON для интерфейса.
POST /api/revisions/{id}/restore — возврат к старой версии: статья
обновляется и создаётся новая ревизия с признаком restore.
"""
from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from app.api.auth import author_name
from app.services import diff as diff_service
from app.services import docs as docs_service

router = APIRouter(tags=["revisions"])


def _user(request: Request) -> str:
    """Подпись ревизии восстановления: имя вошедшего, без входа — user.name."""
    return author_name(request)


def _error(status: int, message: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"detail": message})


@router.get("/api/docs/{doc_id}/revisions")
def list_revisions(doc_id: int):
    """Список ревизий статьи; несуществующая статья — 404."""
    if docs_service.get_doc(doc_id) is None:
        return _error(404, "Статья не найдена.")
    return {"revisions": docs_service.list_revisions(doc_id)}


@router.get("/api/revisions/{rev_id}")
def get_revision(rev_id: int):
    """Текст ревизии; несуществующая — 404."""
    revision = docs_service.get_revision(rev_id)
    if revision is None:
        return _error(404, "Ревизия не найдена.")
    return revision


@router.get("/api/docs/{doc_id}/diff")
def diff_revisions(doc_id: int, from_rev: int, to_rev: int):
    """Изменившиеся блоки между двумя ревизиями (по номерам ревизий).

    Ответ содержит только добавленные, удалённые и изменённые блоки:
    совпавшие блоки не возвращаются.
    """
    if docs_service.get_doc(doc_id) is None:
        return _error(404, "Статья не найдена.")
    old = docs_service.get_revision_by_no(doc_id, from_rev)
    new = docs_service.get_revision_by_no(doc_id, to_rev)
    if old is None or new is None:
        return _error(404, "Ревизия не найдена.")
    changes = diff_service.diff_texts(old["Content"], new["Content"])
    return {
        "from": {"ID": old["ID"], "RevNo": old["RevNo"], "SavedAt": old["SavedAt"]},
        "to": {"ID": new["ID"], "RevNo": new["RevNo"], "SavedAt": new["SavedAt"]},
        "blocks": [
            {
                "status": change.status,
                "kind": change.kind,
                "old_text": change.old_text,
                "new_text": change.new_text,
            }
            for change in changes
        ],
    }


@router.post("/api/revisions/{rev_id}/restore")
def restore_revision(rev_id: int, request: Request):
    """Восстановление старой версии: новая ревизия, старые не меняются."""
    if docs_service.get_revision(rev_id) is None:
        return _error(404, "Ревизия не найдена.")
    new_rev = docs_service.restore_revision(rev_id, user=_user(request))
    doc = docs_service.get_doc(new_rev["DocID"])
    return {
        "revision": new_rev,
        "doc": {"ID": doc["ID"], "Title": doc["Title"], "Content": doc["Content"]}
        if doc
        else None,
    }


__all__ = ["router"]
