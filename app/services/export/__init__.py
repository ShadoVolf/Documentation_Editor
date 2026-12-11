"""Экспорт документации в Word, PDF и статический сайт (шаг 9.2).

Слой над упаковщиками: загрузка изображений статьи, безопасное имя файла
и заголовок Content-Disposition (RFC 5987, имя с кириллицей).
"""
from __future__ import annotations

import re
from datetime import date
from urllib.parse import quote

from app.db import fetchall, fetchone
from app.services import markdown
from app.services.export.docx import build_docx
from app.services.export.pdf import build_pdf
from app.services.export.site import KIND_TITLES, build_site

KINDS_EXPORT = ("user", "tech", None)  # None — оба вида
FORMATS = {
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "pdf": "application/pdf",
    "html": "application/zip",
}


def load_images(doc_id: int) -> dict[str, tuple[str, bytes]]:
    """Изображения статьи: имя → (подпись, данные)."""
    rows = fetchall(
        "SELECT `Placeholder`, `Caption`, `Data` FROM `documentation_image` "
        "WHERE `DocID` = :id ORDER BY `Placeholder`",
        id=doc_id,
    )
    return {row["Placeholder"]: (row["Caption"] or "", row["Data"]) for row in rows}


def safe_filename(name: str, fallback: str) -> str:
    """Имя файла без недопустимых символов; пустое — запасное."""
    cleaned = re.sub(r'[\\/:*?"<>|\r\n\t]+', " ", name or "").strip()
    cleaned = re.sub(r"\s+", " ", cleaned)[:80].strip()
    return cleaned or fallback


def disposition(stem: str, ext: str) -> str:
    """Content-Disposition: имя файла с кириллицей (RFC 5987)."""
    ascii_name = re.sub(r"[^0-9A-Za-z._-]", "", stem)[:60] or "documentation"
    quoted = quote(stem)
    return (
        f'attachment; filename="{ascii_name}.{ext}"; '
        f"filename*=UTF-8''{quoted}.{ext}"
    )


def article_documents(doc: dict, program_name: str, images: dict) -> list[dict]:
    """Статья как один документ для упаковщиков."""
    subtitle = " • ".join(
        part for part in (program_name, doc["Section"],
                          KIND_TITLES.get(doc["Kind"], doc["Kind"])) if part
    )
    return [{
        "title": doc["Title"],
        "subtitle": subtitle,
        "blocks": markdown.parse(doc["Content"] or ""),
        "images": images,
    }]


def program_documents(program: dict, docs: list[dict],
                      images_by_doc: dict[int, dict]) -> list[dict]:
    """Документация программы: титульный лист и по документу на статью."""
    lines = [f"{program['name']}"]
    if program.get("file"):
        lines.append(f"Исполняемый файл: {program['file']}")
    if program.get("note"):
        lines.append(program["note"])
    lines.append(f"Составлено {date.today().strftime('%d.%m.%Y')} редактором документации")
    documents = [{
        "title_page": True,
        "title": program["name"],
        "subtitle": "\n".join(lines[1:]),
        "blocks": [],
        "images": {},
    }]
    for doc in docs:
        documents.extend(
            article_documents(doc, program["name"], images_by_doc.get(doc["ID"], {}))
        )
    return documents


def get_program(program_id: int) -> dict | None:
    """Карточка программы для титульного листа; 0 — общая документация."""
    if program_id == 0:
        return {"id": 0, "name": "Общая документация", "file": "", "note": ""}
    row = fetchone(
        "SELECT `ID`, `Name`, `File`, `Note` FROM `programs_type` WHERE `ID` = :id",
        id=program_id,
    )
    if row is None:
        return None
    name = (row["Name"] or "").strip() or f"Программа №{program_id}"
    return {
        "id": row["ID"], "name": name,
        "file": (row["File"] or "").strip(), "note": (row["Note"] or "").strip(),
    }


def build_export(fmt: str, documents: list[dict], sections: list[dict],
                 site_title: str) -> bytes:
    """Собрать файл выбранного формата."""
    if fmt == "docx":
        return build_docx(documents)
    if fmt == "pdf":
        return build_pdf(documents)
    return build_site(sections, site_title)


__all__ = [
    "FORMATS",
    "KINDS_EXPORT",
    "article_documents",
    "build_export",
    "disposition",
    "get_program",
    "load_images",
    "program_documents",
    "safe_filename",
]
