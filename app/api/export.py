"""API экспорта документации (шаг 9.2).

GET /api/docs/{id}/export/{format} — статья в Word, PDF или статическом
сайте (архив ZIP). GET /api/programs/{id}/export/{format}?kind=user|tech —
документация программы (без kind — оба вида вместе с общими статьями,
как в дереве). Имя файла — заголовок Content-Disposition (RFC 5987).
"""
from __future__ import annotations

from fastapi import APIRouter
from fastapi.responses import JSONResponse, Response

from app.services import docs as docs_service
from app.services import export as export_service

router = APIRouter(prefix="/api", tags=["export"])


def _error(status: int, message: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"detail": message})


def _file(data: bytes, fmt: str, stem: str) -> Response:
    return Response(
        content=data,
        media_type=export_service.FORMATS[fmt],
        headers={
            "Content-Disposition": export_service.disposition(stem, fmt),
            "Cache-Control": "no-store",
        },
    )


@router.get("/docs/{doc_id}/export/{fmt}")
def export_doc(doc_id: int, fmt: str):
    """Экспорт статьи в выбранном формате."""
    if fmt not in export_service.FORMATS:
        return _error(400, "Формат экспорта — docx, pdf или html.")
    doc = docs_service.get_doc(doc_id)
    if doc is None:
        return _error(404, "Статья не найдена.")
    program = export_service.get_program(doc["ProgramID"])
    images = export_service.load_images(doc_id)
    documents = export_service.article_documents(
        doc, program["name"] if program else "", images
    )
    sections = [{"program": None, "docs": [{**doc, "images": images}]}]
    data = export_service.build_export(fmt, documents, sections, doc["Title"])
    return _file(data, fmt, export_service.safe_filename(doc["Title"], f"doc-{doc_id}"))


@router.get("/programs/{program_id}/export/{fmt}")
def export_program(program_id: int, fmt: str, kind: str | None = None):
    """Экспорт документации программы; kind ограничивает вид."""
    if fmt not in export_service.FORMATS:
        return _error(400, "Формат экспорта — docx, pdf или html.")
    if kind is not None and kind not in ("user", "tech"):
        return _error(400, "Вид документации — user или tech.")
    program = export_service.get_program(program_id)
    if program is None:
        return _error(404, "Программа не найдена.")
    docs = []
    images_by_doc: dict[int, dict] = {}
    for row in docs_service.list_docs(program_id=program_id, kind=kind):
        doc = docs_service.get_doc(row["ID"])
        if doc is None:
            continue
        images_by_doc[doc["ID"]] = export_service.load_images(doc["ID"])
        docs.append(doc)
    if not docs:
        return _error(404, "У этой программы нет документации для экспорта.")
    documents = export_service.program_documents(program, docs, images_by_doc)
    sections = [{
        "program": program,
        "docs": [{**doc, "images": images_by_doc[doc["ID"]]} for doc in docs],
    }]
    stem = export_service.safe_filename(program["name"], f"program-{program_id}")
    data = export_service.build_export(fmt, documents, sections, program["name"])
    return _file(data, fmt, stem)


__all__ = ["router"]
