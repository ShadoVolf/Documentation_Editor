"""API документов ТУ из PDF-файлов на сервере.

GET /api/pdfdocs — настроенные папки и их файлы: для каждой папки ключ,
алиас (название), путь, признак существования и файлы (имя и размер —
список отдаётся мгновенно, без открытия PDF). Число страниц и наличие
текстового слоя возвращает GET /api/pdfdocs/{folder}/info/{name} —
интерфейс добирает сведения в фоне.

Папки и алиасы (только администратор, хранятся в config.ini на машине
запуска сервера):
    POST   /api/pdfdocs/folders          {path, alias} — добавить папку;
    PUT    /api/pdfdocs/folders/{key}    {path, alias} — изменить;
    DELETE /api/pdfdocs/folders/{key}                  — удалить.
Раздел [pdf] folder (ключ default) изменяется в диалоге «Настройки…»,
через CRUD он не доступен.

GET /api/pdfdocs/search?q= — поиск по текстовым слоям файлов всех папок
(у сканов текстового слоя нет — они не ищутся); отключается в настройках
(pdf.text_search = false).

GET /api/pdfdocs/{folder}/pages/{name}/{page}/image — страница как
изображение PNG (рендер PyMuPDF; так показываются и сканы, и любой файл
при отключённом тексте), кэш браузера по ETag;
GET /api/pdfdocs/{folder}/pages/{name}/{page}/text — текст страницы;
GET /api/pdfdocs/{folder}/text/{name} — текст всего файла.

Обработчики чтения доступны любой роли (шаг 11.1), изменение списка
папок — только администратору.
"""
from __future__ import annotations

import hashlib
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel

from app.api.auth import admin_required
from app.config import (
    LEGACY_FOLDER_KEY,
    clean_folder_value,
    delete_pdf_folder,
    load_pdf_folders,
    new_folder_key,
    save_pdf_folder,
)
from app.services import pdfdocs as pdfdocs_service

router = APIRouter(prefix="/api/pdfdocs", tags=["pdfdocs"])


def _error(status: int, message: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"detail": message})


class FolderPayload(BaseModel):
    """Тело запроса папки: путь на машине запуска и название (алиас)."""

    path: str
    alias: str = ""


def _existing_folders(cfg) -> dict[str, dict]:
    """Секции [pdf_docs.*] по ключу: для проверки существования папки."""
    return {item["Id"]: item for item in load_pdf_folders(cfg.source_path)}


@router.get("")
def list_pdfs(request: Request):
    """Папки PDF и их файлы (быстрый список, без открытия файлов)."""
    cfg = request.app.state.config
    try:
        return pdfdocs_service.list_folders(cfg)
    except pdfdocs_service.PdfDocsError as exc:
        return _error(exc.status, str(exc))


@router.post("/folders")
def add_folder(request: Request, payload: FolderPayload):
    """Добавить папку PDF: секция [pdf_docs.<ключ>] в config.ini на сервере."""
    denied = admin_required(request)
    if denied:
        return denied
    cfg = request.app.state.config
    value = clean_folder_value(payload.path)
    if not value:
        return _error(400, "Укажите путь к папке на сервере.")
    folder = Path(value).expanduser()
    if not folder.is_dir():
        return _error(400, f"Папка не найдена на машине запуска сервера: {folder}.")
    alias = clean_folder_value(payload.alias) or folder.name
    try:
        key = save_pdf_folder(
            cfg.source_path, new_folder_key(cfg.source_path), value, alias
        )
    except Exception as exc:  # noqa: BLE001 — ошибка записи config.ini
        return _error(500, f"Не удалось сохранить папку в config.ini: {exc}")
    return {"Id": key, "Alias": alias, "Path": str(folder)}


@router.put("/folders/{key}")
def update_folder(request: Request, key: str, payload: FolderPayload):
    """Изменить путь папки или её алиас."""
    denied = admin_required(request)
    if denied:
        return denied
    cfg = request.app.state.config
    if key == LEGACY_FOLDER_KEY:
        return _error(
            400,
            "Единичная папка (pdf.folder) изменяется в диалоге «Настройки…».",
        )
    if key not in _existing_folders(cfg):
        return _error(404, f"Папка «{key}» не найдена в настройках.")
    value = clean_folder_value(payload.path)
    if not value:
        return _error(400, "Укажите путь к папке на сервере.")
    folder = Path(value).expanduser()
    if not folder.is_dir():
        return _error(400, f"Папка не найдена на машине запуска сервера: {folder}.")
    alias = clean_folder_value(payload.alias) or folder.name
    try:
        save_pdf_folder(cfg.source_path, key, value, alias)
    except Exception as exc:  # noqa: BLE001 — ошибка записи config.ini
        return _error(500, f"Не удалось сохранить папку в config.ini: {exc}")
    return {"Id": key, "Alias": alias, "Path": str(folder)}


@router.delete("/folders/{key}")
def remove_folder(request: Request, key: str):
    """Удалить папку из настроек (файлы на диске не трогаются)."""
    denied = admin_required(request)
    if denied:
        return denied
    cfg = request.app.state.config
    if key == LEGACY_FOLDER_KEY:
        return _error(
            400,
            "Единичная папка (pdf.folder) удаляется в диалоге «Настройки…» — "
            "очистите поле «Папка PDF».",
        )
    if key not in _existing_folders(cfg):
        return _error(404, f"Папка «{key}» не найдена в настройках.")
    delete_pdf_folder(cfg.source_path, key)
    return {"Id": key}


@router.get("/search")
def search(request: Request, q: str = "", limit: int = 30):
    """Поиск по текстовым слоям PDF-файлов всех папок."""
    cfg = request.app.state.config
    try:
        return pdfdocs_service.search(cfg, q, limit=limit)
    except pdfdocs_service.PdfDocsError as exc:
        return _error(exc.status, str(exc))


@router.get("/{folder_id}/info/{name}")
def file_info(folder_id: str, name: str, request: Request):
    """Сведения о файле: страницы, текстовый слой, поиск (открывает файл)."""
    cfg = request.app.state.config
    try:
        return pdfdocs_service.file_info(cfg, folder_id, name)
    except pdfdocs_service.PdfDocsError as exc:
        return _error(exc.status, str(exc))


@router.get("/{folder_id}/text/{name}")
def file_text(folder_id: str, name: str, request: Request):
    """Текст всего файла (только у файла с текстовым слоем)."""
    cfg = request.app.state.config
    try:
        return {
            "folder": folder_id,
            "name": name,
            "text": pdfdocs_service.file_text(cfg, folder_id, name),
        }
    except pdfdocs_service.PdfDocsError as exc:
        return _error(exc.status, str(exc))


@router.get("/{folder_id}/pages/{name}/{page}/text")
def page_text(folder_id: str, name: str, page: int, request: Request):
    """Текст одной страницы (нумерация с 1)."""
    cfg = request.app.state.config
    try:
        return {
            "folder": folder_id,
            "name": name,
            "page": page,
            "text": pdfdocs_service.page_text(cfg, folder_id, name, page),
        }
    except pdfdocs_service.PdfDocsError as exc:
        return _error(exc.status, str(exc))


@router.get("/{folder_id}/pages/{name}/{page}/image")
def page_image(
    folder_id: str, name: str, page: int, request: Request, scale: float | None = None
):
    """Страница как изображение PNG с заголовками кэширования."""
    cfg = request.app.state.config
    try:
        data, _pages = pdfdocs_service.page_image(
            cfg, folder_id, name, page, scale=scale
        )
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
