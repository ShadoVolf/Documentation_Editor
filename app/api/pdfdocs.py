"""API документов ТУ из PDF-файлов на сервере.

GET /api/pdfdocs — список PDF-файлов настроенной папки: имя, размер,
страницы, наличие текстового слоя и доступность поиска. Папка задаётся
на машине запуска сервера (config.ini, раздел [pdf], параметр folder).

GET /api/pdfdocs/search?q= — поиск по текстовым слоям файлов (у сканов
текстового слоя нет — они не ищутся); отключается в настройках
(pdf.text_search = false).

GET /api/pdfdocs/{name}/info — сведения о файле;
GET /api/pdfdocs/{name}/text — текст файла (только с текстовым слоем);
GET /api/pdfdocs/{name}/pages/{page}/text — текст одной страницы;
GET /api/pdfdocs/{name}/pages/{page}/image — страница как изображение
PNG (рендер средствами PyMuPDF; так показываются и сканы, и любой файл
при отключённом тексте). Страница кэшируется браузером по ETag: содержимое
файла на диске меняется редко.

Все обработчики только для чтения — доступны любой роли (шаг 11.1).
"""
from __future__ import annotations

import hashlib

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response

from app.services import pdfdocs as pdfdocs_service

router = APIRouter(prefix="/api/pdfdocs", tags=["pdfdocs"])


def _error(status: int, message: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"detail": message})


@router.get("")
def list_pdfs(request: Request):
    """Список PDF-файлов папки и состояние настройки."""
    cfg = request.app.state.config
    try:
        return pdfdocs_service.list_files(cfg)
    except pdfdocs_service.PdfDocsError as exc:
        return _error(exc.status, str(exc))


@router.get("/search")
def search(request: Request, q: str = "", limit: int = 30):
    """Поиск по текстовым слоям PDF-файлов папки."""
    cfg = request.app.state.config
    try:
        return pdfdocs_service.search(cfg, q, limit=limit)
    except pdfdocs_service.PdfDocsError as exc:
        return _error(exc.status, str(exc))


@router.get("/{name}/info")
def file_info(name: str, request: Request):
    """Сведения о файле: страницы, текстовый слой, поиск."""
    cfg = request.app.state.config
    try:
        return pdfdocs_service.file_info(cfg, name)
    except pdfdocs_service.PdfDocsError as exc:
        return _error(exc.status, str(exc))


@router.get("/{name}/text")
def file_text(name: str, request: Request):
    """Текст всего файла (только у файла с текстовым слоем)."""
    cfg = request.app.state.config
    try:
        return {"name": name, "text": pdfdocs_service.file_text(cfg, name)}
    except pdfdocs_service.PdfDocsError as exc:
        return _error(exc.status, str(exc))


@router.get("/{name}/pages/{page}/text")
def page_text(name: str, page: int, request: Request):
    """Текст одной страницы (нумерация с 1)."""
    cfg = request.app.state.config
    try:
        return {
            "name": name,
            "page": page,
            "text": pdfdocs_service.page_text(cfg, name, page),
        }
    except pdfdocs_service.PdfDocsError as exc:
        return _error(exc.status, str(exc))


@router.get("/{name}/pages/{page}/image")
def page_image(name: str, page: int, request: Request, scale: float | None = None):
    """Страница как изображение PNG с заголовками кэширования."""
    cfg = request.app.state.config
    try:
        data, _pages = pdfdocs_service.page_image(cfg, name, page, scale=scale)
    except pdfdocs_service.PdfDocsError as exc:
        return _error(exc.status, str(exc))
    # ETag по содержимому рендера: замена файла на диске меняет картинку,
    # и браузер получает новую страницу без очистки кэша.
    etag = '"' + hashlib.md5(data).hexdigest() + '"'
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers={"ETag": etag})
    return Response(
        content=data,
        media_type="image/png",
        headers={
            "ETag": etag,
            "Cache-Control": "private, max-age=86400",
        },
    )


__all__ = ["router"]
