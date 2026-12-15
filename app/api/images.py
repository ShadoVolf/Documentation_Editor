"""API изображений статей (шаг 2.5).

POST /api/docs/{id}/images — загрузка: проверка расширения, размера
и типа файла (сигнатура PNG/JPEG/BMP), правило плейсхолдера, суффикс
_2, _3 при совпадении имени. В текст статьи дописывается маркер
[[img:плейсхолдер]], если его там ещё нет.
GET /api/docs/{id}/images — список, GET /api/docs/{id}/images/{ph} —
файл с заголовками кэширования, DELETE — удаление.

Правила модуля Documentation: расширения .png, .jpg, .jpeg, .bmp без
учёта регистра; лимит размера из config.ini (limits.max_image_mb);
имя плейсхолдера — буквы (латиница и кириллица), цифры, «_», «-», «.»;
если имя берётся из файла (поле не заполнено), пробелы и скобки
типовых имён скриншотов заменяются на «_» (normalize_placeholder).
"""
from __future__ import annotations

import hashlib
import re
from pathlib import PurePosixPath
from typing import Annotated

from fastapi import APIRouter, File, Form, Request, UploadFile
from fastapi.responses import JSONResponse, Response

from app.db import execute, fetchall, fetchone
from app.services import docs as docs_service

router = APIRouter(prefix="/api/docs/{doc_id}/images", tags=["images"])

# Допустимые расширения и соответствующие типы по сигнатуре.
ALLOWED_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg", ".bmp"})

# Имя плейсхолдера: буквы (латиница и кириллица), цифры, «_», «-», «.» (план, шаг 2.5).
PLACEHOLDER_RE = re.compile(r"^[\w\-.]+$")

# Сигнатуры файлов для определения типа (§ «определение типа файла»).
_SIGNATURES: tuple[tuple[bytes, str], ...] = (
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"BM", "image/bmp"),
)


def detect_image_type(data: bytes) -> str | None:
    """Определить тип файла по сигнатуре: PNG, JPEG или BMP."""
    for signature, mime in _SIGNATURES:
        if data.startswith(signature):
            return mime
    return None


def normalize_placeholder(name: str) -> str:
    """Допустимое имя плейсхолдера из произвольного имени файла.

    Типовые имена скриншотов — «Снимок экрана (1).png», «Screenshot
    2026-12-15 at 10.00.png» — содержат пробелы и скобки, которые не
    входят в PLACEHOLDER_RE. Недопустимые символы заменяются на «_»,
    повторные «_» сжимаются, края чистятся; пустой результат — «image».
    """
    cleaned = re.sub(r"[^\w\-.]+", "_", name.strip())
    return cleaned.strip("._-") or "image"


def _error(status: int, message: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"detail": message})


def _image_limit(request: Request) -> int:
    """Лимит загрузки в байтах из config.ini (limits.max_image_mb)."""
    return request.app.state.config.limits_max_image_mb * 1024 * 1024


def _unique_placeholder(doc_id: int, base: str) -> str:
    """Свободное имя плейсхолдера: при совпадении суффикс _2, _3 и далее."""
    taken = {
        row["Placeholder"]
        for row in fetchall(
            "SELECT `Placeholder` FROM `documentation_image` WHERE `DocID` = :id", id=doc_id
        )
    }
    if base not in taken:
        return base
    number = 2
    while f"{base}_{number}" in taken:
        number += 1
    return f"{base}_{number}"


def _append_marker(doc_id: int, placeholder: str) -> None:
    """Дописать маркер [[img:плейсхолдер]] в текст статьи, если его нет."""
    doc = docs_service.get_doc(doc_id)
    if doc is None:
        return
    marker = f"[[img:{placeholder}]]"
    content = doc["Content"] or ""
    if marker in content:
        return
    content = (content.rstrip() + "\n\n" + marker) if content.strip() else marker
    execute(
        "UPDATE `documentation` SET `Content` = :content WHERE `ID` = :id",
        content=content, id=doc_id,
    )


@router.get("")
def list_images(doc_id: int):
    """Список изображений статьи: плейсхолдер, тип, размер, подпись."""
    if docs_service.get_doc(doc_id) is None:
        return _error(404, "Статья не найдена.")
    return {"images": docs_service.list_images(doc_id)}


@router.post("")
async def upload_image(
    doc_id: int,
    request: Request,
    file: Annotated[UploadFile, File()],
    placeholder: Annotated[str | None, Form()] = None,
):
    """Загрузка изображения с проверками расширения, размера и типа."""
    if docs_service.get_doc(doc_id) is None:
        return _error(404, "Статья не найдена.")

    filename = file.filename or ""
    extension = PurePosixPath(filename).suffix.lower()
    if extension not in ALLOWED_EXTENSIONS:
        return _error(
            400,
            "Допустимы файлы PNG, JPG, JPEG и BMP. "
            f"Получено расширение «{extension or 'без расширения'}».",
        )

    limit = _image_limit(request)
    data = await file.read()
    if len(data) > limit:
        megabytes = request.app.state.config.limits_max_image_mb
        return _error(
            413,
            f"Файл больше лимита {megabytes} МБ ({len(data)} байт). "
            "Уменьшите изображение или увеличьте limits.max_image_mb в настройках.",
        )
    mime = detect_image_type(data)
    if mime is None:
        return _error(
            400,
            "Файл не является изображением PNG, JPEG или BMP "
            "(содержимое не совпадает с расширением).",
        )

    # Плейсхолдер из поля формы проверяется строго: пользователь просит
    # конкретное имя. Без заполненного поля имя берётся из файла и
    # нормализуется (пробелы и скобки скриншотов — «Снимок экрана (1).png»).
    typed = (placeholder or "").strip()
    if typed:
        if not PLACEHOLDER_RE.match(typed):
            return _error(
                400,
                "Имя плейсхолдера состоит из букв (латиница и кириллица), цифр, «_», «-» и «.».",
            )
        placeholder = typed
    else:
        placeholder = normalize_placeholder(PurePosixPath(filename).stem)

    unique = _unique_placeholder(doc_id, placeholder)
    execute(
        "INSERT INTO `documentation_image` (`DocID`, `Placeholder`, `MimeType`, `Data`) "
        "VALUES (:doc, :ph, :mime, :data)",
        doc=doc_id, ph=unique, mime=mime, data=data,
    )
    _append_marker(doc_id, unique)
    return {
        "placeholder": unique,
        "mime_type": mime,
        "size": len(data),
        "original_placeholder": placeholder,
    }


@router.get("/{placeholder}")
def get_image(doc_id: int, placeholder: str, request: Request):
    """Файл изображения с заголовками кэширования (ETag, Cache-Control)."""
    row = fetchone(
        "SELECT `MimeType`, `Data` FROM `documentation_image` "
        "WHERE `DocID` = :id AND `Placeholder` = :ph",
        id=doc_id, ph=placeholder,
    )
    if row is None:
        return _error(404, "Изображение не найдено.")
    data = row["Data"]
    if isinstance(data, str):  # LONGBLOB через SQLAlchemy приходит байтами
        data = data.encode("latin-1", errors="replace")
    etag = '"' + hashlib.md5(data).hexdigest() + '"'
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers={"ETag": etag})
    return Response(
        content=data,
        media_type=row["MimeType"],
        headers={
            "ETag": etag,
            "Cache-Control": "private, max-age=86400",
        },
    )


@router.delete("/{placeholder}")
def delete_image(doc_id: int, placeholder: str):
    """Удаление изображения; маркер в тексте статьи остаётся."""
    row = fetchone(
        "SELECT `ID` FROM `documentation_image` "
        "WHERE `DocID` = :id AND `Placeholder` = :ph",
        id=doc_id, ph=placeholder,
    )
    if row is None:
        return _error(404, "Изображение не найдено.")
    execute("DELETE FROM `documentation_image` WHERE `ID` = :id", id=row["ID"])
    return {"deleted": True}


__all__ = [
    "ALLOWED_EXTENSIONS",
    "PLACEHOLDER_RE",
    "detect_image_type",
    "normalize_placeholder",
    "router",
]
