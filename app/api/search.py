"""API полнотекстового поиска (шаг 10.1).

GET /api/search?q=&program_id=&kind=&limit= — статьи, где все слова
запроса встречаются в заголовке, разделе или тексте (для слов от шести
букв — совпадение по основе), с фрагментом текста и рангом.
"""
from __future__ import annotations

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from app.services import search as search_service

router = APIRouter(prefix="/api/search", tags=["search"])


@router.get("")
def search(q: str = "", program_id: int | None = None,
           kind: str | None = None, limit: int = 30):
    """Полнотекстовый поиск по документации."""
    try:
        results = search_service.search(
            q, program_id=program_id, kind=kind, limit=limit)
    except search_service.SearchError as exc:
        return JSONResponse(status_code=exc.status, content={"detail": str(exc)})
    return {"results": results, "query": q}


__all__ = ["router"]
