"""Экспорт в DOCX, PDF и статический сайт (шаг 9.2).

Проверки: целостность пакета OOXML, структура PDF (перекрёстные ссылки,
встроенный шрифт, число страниц, изображение), состав архива сайта,
API (заголовок Content-Disposition, фильтр вида, ошибки) и открытие
файлов внешними средствами, когда они есть (LibreOffice, Poppler) —
в CI их может не быть, тогда проверка пропускается.
"""
from __future__ import annotations

import shutil
import struct
import subprocess
import xml.etree.ElementTree as ET
import zipfile

import pytest

from app import db as app_db
from app.services import markdown as md
from app.services.export import build_export, load_images, safe_filename
from app.services.export.media import image_info, rgb_pixels
from app.services.export.pdf import build_pdf
from tests.conftest import make_test_config, seed_programs

PNG = None


def make_png(width=4, height=3, rgb=(200, 30, 40)) -> bytes:
    import zlib

    def chunk(kind, data):
        return (struct.pack(">I", len(data)) + kind + data
                + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF))

    raw = b"".join(b"\x00" + bytes(rgb) * width for _ in range(height))
    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw))
            + chunk(b"IEND", b""))


CONTENT = (
    "# Заголовок статьи\n\n"
    "Абзац с **полужирным** и [ссылкой](https://example.com/док).\n\n"
    "## Раздел\n\n- пункт\n  - вложенный\n\n1. первый\n\n"
    "> Заметка.\n\n```python\nprint('Привет')\n```\n\n"
    "| Столбец 1 | Столбец 2 |\n|---|:--|\n| значение | 42 |\n\n"
    "---\n\n[[img:скрин]]\n"
)


@pytest.fixture
def documents():
    images = {"скрин": ("Подпись рисунка", make_png())}
    return [
        {"title_page": True, "title": "Программа пример",
         "subtitle": "файл example.exe\nСоставлено 11.12.2026"},
        {"title": "Заголовок статьи", "subtitle": "Программа пример • Общее • "
         "Пользовательская", "blocks": md.parse(CONTENT), "images": images},
    ]


# ----------------------------------------------------------------------
# Изображения
# ----------------------------------------------------------------------
class TestMedia:
    def test_png_info_and_pixels(self):
        data = make_png(4, 3)
        info = image_info(data)
        assert info["kind"] == "png" and (info["width"], info["height"]) == (4, 3)
        width, height, pixels = rgb_pixels(data)
        assert (width, height) == (4, 3)
        assert pixels.startswith(b"\xc8\x1e\x28")

    def test_unknown_image_is_rejected(self):
        assert image_info(b"not an image") is None
        assert rgb_pixels(b"not an image") is None


# ----------------------------------------------------------------------
# DOCX
# ----------------------------------------------------------------------
class TestDocxStructure:
    def test_package_parts_and_xml(self, documents):
        from app.services.export.docx import build_docx

        data = build_docx(documents)
        assert data.startswith(b"PK")
        with zipfile.ZipFile(__import__("io").BytesIO(data)) as package:
            names = set(package.namelist())
            assert {"[Content_Types].xml", "_rels/.rels", "word/document.xml",
                    "word/styles.xml", "word/numbering.xml",
                    "word/_rels/document.xml.rels"} <= names
            media = [name for name in names if name.startswith("word/media/")]
            assert len(media) == 1 and media[0].endswith(".png")
            document = package.read("word/document.xml").decode("utf-8")
            types = package.read("[Content_Types].xml").decode("utf-8")
            rels = package.read("word/_rels/document.xml.rels").decode("utf-8")
            # XML корректен
            ET.fromstring(document.encode("utf-8"))
            ET.fromstring(types.encode("utf-8"))
        assert "Заголовок статьи" in document
        assert "Программа пример" in document
        assert "вложенный" in document
        # многоуровневая нумерация списков
        assert 'w:numId w:val=' in document
        assert "<w:abstractNum " in package_xml(data, "word/numbering.xml")
        # связь на изображение и внешняя ссылка
        assert "hyperlink" in document or 'Type="hyperlink"' in rels
        assert "media/" in rels
        assert 'Extension="png"' in types

    def test_libreoffice_opens_docx(self, documents, tmp_path):
        from app.services.export.docx import build_docx

        if shutil.which("soffice") is None:
            pytest.skip("LibreOffice не установлен")
        source = tmp_path / "article.docx"
        source.write_bytes(build_docx(documents))
        result = subprocess.run(
            ["soffice", "--headless", "--convert-to", "pdf",
             "--outdir", str(tmp_path), str(source)],
            capture_output=True, timeout=120,
        )
        assert result.returncode == 0, result.stderr.decode("utf-8", "replace")
        converted = tmp_path / "article.pdf"
        assert converted.exists() and converted.stat().st_size > 0


def package_xml(data: bytes, name: str) -> str:
    with zipfile.ZipFile(__import__("io").BytesIO(data)) as package:
        return package.read(name).decode("utf-8")


# ----------------------------------------------------------------------
# PDF
# ----------------------------------------------------------------------
class TestPdfStructure:
    def test_header_xref_and_font(self, documents):
        data = build_pdf(documents)
        assert data.startswith(b"%PDF-1.4")
        assert b"%%EOF" in data[-32:]
        assert data.count(b"/Type /Page\n") + data.count(b"/Type /Page ") >= 2
        assert b"/CIDFontType2" in data
        assert b"/FontFile2" in data
        assert b"/ToUnicode" in data
        assert b"/Identity-H" in data

    def test_page_count_and_objects(self, documents):
        data = build_pdf(documents)
        # таблица перекрёстных ссылок указывает на все объекты
        assert b"xref\n0 " in data
        objects = data.count(b" obj\n")
        assert objects == data.count(b"endobj")
        assert b"/Type /Catalog" in data

    def test_poppler_reads_cyrillic(self, documents, tmp_path):
        if shutil.which("pdftotext") is None:
            pytest.skip("Poppler не установлен")
        source = tmp_path / "article.pdf"
        source.write_bytes(build_pdf(documents))
        result = subprocess.run(
            ["pdftotext", str(source), "-"], capture_output=True, timeout=60,
        )
        assert result.returncode == 0, result.stderr
        text = result.stdout.decode("utf-8", "replace")
        assert "Заголовок статьи" in text
        assert "вложенный" in text
        assert "Подпись рисунка" in text

    def test_poppler_sees_image(self, documents, tmp_path):
        if shutil.which("pdfimages") is None:
            pytest.skip("Poppler не установлен")
        source = tmp_path / "article.pdf"
        source.write_bytes(build_pdf(documents))
        result = subprocess.run(
            ["pdfimages", "-list", str(source)], capture_output=True, timeout=60,
        )
        assert result.returncode == 0
        assert b"image" in result.stdout


# ----------------------------------------------------------------------
# Сайт
# ----------------------------------------------------------------------
class TestSite:
    def test_zip_contents(self, documents):
        sections = [{
            "program": {"id": 7, "name": "Программа пример", "file": "example.exe",
                         "note": "Заметка"},
            "docs": [{"ID": 1, "Title": "Заголовок статьи", "Section": "Общее",
                      "Kind": "user", "Content": CONTENT,
                      "images": documents[1]["images"]}],
        }]
        data = build_export("html", documents, sections, "Документация пример")
        assert data.startswith(b"PK")
        with zipfile.ZipFile(__import__("io").BytesIO(data)) as package:
            names = set(package.namelist())
            assert {"index.html", "program-7.html", "doc-1.html", "css/site.css",
                    "search.html", "search-index.js"} <= names
            assert any(name.startswith("img/doc1-") and name.endswith(".png")
                       for name in names)
            index = package.read("index.html").decode("utf-8")
            article = package.read("doc-1.html").decode("utf-8")
            program = package.read("program-7.html").decode("utf-8")
            search_index = package.read("search-index.js").decode("utf-8")
        assert "program-7.html" in index and "Программа пример" in index
        assert "doc-1.html" in program
        # страница статьи: содержимое и escapes
        assert "Заголовок статьи" in article
        assert "<strong>полужирным</strong>" in article
        assert 'href="https://example.com/док"' in article
        assert "<h2>Раздел</h2>" in article
        assert "search-index.js" in package_names(data)
        assert "Заголовок статьи" in search_index
        assert "print('Привет')" in search_index

    def test_search_index_is_valid_js(self):
        from app.services.export.site import json_value

        assert json_value('строка "с кавычками" и \\') == (
            '"строка \\"с кавычками\\" и \\\\"'
        )


def package_names(data: bytes) -> list[str]:
    with zipfile.ZipFile(__import__("io").BytesIO(data)) as package:
        return package.namelist()


# ----------------------------------------------------------------------
# Служебные функции
# ----------------------------------------------------------------------
class TestHelpers:
    def test_safe_filename(self):
        assert safe_filename('Отчёт: "Итоги"/2026?', "doc") == "Отчёт Итоги 2026"
        assert safe_filename("", "doc-1") == "doc-1"
        assert safe_filename("   ", "doc-1") == "doc-1"

    def test_disposition(self):
        from app.services.export import disposition

        header = disposition("Обзор системы", "pdf")
        assert "attachment;" in header
        assert "filename*=UTF-8''%D0%9E%D0%B1%D0%B7%D0%BE%D1%80" in header
        assert ".pdf" in header


# ----------------------------------------------------------------------
# API
# ----------------------------------------------------------------------
@pytest.fixture
def client(prepared_schema):
    from fastapi.testclient import TestClient

    from app.server import create_app

    cfg = make_test_config()
    app_db.reset_engine(cfg)
    try:
        yield TestClient(create_app(cfg), base_url="http://127.0.0.1")
    finally:
        app_db.reset_engine(None)


def add_doc(program_id: int, slug: str, title: str, content: str,
            kind: str = "user") -> int:
    result = app_db.execute(
        "INSERT INTO `documentation` (`ProgramID`, `Kind`, `Section`, `Title`, "
        "`Slug`, `Content`, `CreatedBy`) "
        "VALUES (:pid, :kind, 'Общее', :title, :slug, :content, 'Автор теста')",
        pid=program_id, kind=kind, title=title, slug=slug, content=content,
    )
    return int(result.lastrowid)


def add_image(doc_id: int, placeholder: str) -> bytes:
    data = make_png()
    app_db.execute(
        "INSERT INTO `documentation_image` (`DocID`, `Placeholder`, `MimeType`, "
        "`Caption`, `Data`) VALUES (:doc, :ph, 'image/png', 'Подпись', :data)",
        doc=doc_id, ph=placeholder, data=data,
    )
    return data


class TestExportApi:
    def test_doc_export_three_formats(self, client, prepared_schema):
        program_id = seed_programs(prepared_schema, [
            {"name": "Программа пример", "file": "example.exe", "note": ""},
        ])[0]
        doc_id = add_doc(program_id, "overview", "Обзор системы", CONTENT)
        add_image(doc_id, "скрин")
        for fmt, prefix, mime in (
            ("docx", b"PK",
             "application/vnd.openxmlformats-officedocument"
             ".wordprocessingml.document"),
            ("pdf", b"%PDF", "application/pdf"),
            ("html", b"PK", "application/zip"),
        ):
            response = client.get(f"/api/docs/{doc_id}/export/{fmt}")
            assert response.status_code == 200, fmt
            assert response.headers["content-type"].startswith(mime)
            assert response.content.startswith(prefix)
            header = response.headers["content-Disposition"]
            assert 'filename*=UTF-8\'\'%D0%9E%D0%B1%D0%B7%D0%BE%D1%80' in header
            assert f".{fmt}" in header
        # изображения статьи попали в файлы
        docx = client.get(f"/api/docs/{doc_id}/export/docx").content
        assert any(name.startswith("word/media/") for name in package_names(docx))
        site = client.get(f"/api/docs/{doc_id}/export/html").content
        assert any(name.startswith("img/doc") for name in package_names(site))

    def test_program_export_filters_kind(self, client, prepared_schema):
        program_id = seed_programs(prepared_schema, [
            {"name": "Программа пример", "file": "example.exe", "note": ""},
        ])[0]
        add_doc(program_id, "overview", "Пользовательский обзор", CONTENT)
        add_doc(program_id, "api", "Техническое описание", CONTENT, kind="tech")
        both = client.get(f"/api/programs/{program_id}/export/pdf")
        assert both.status_code == 200 and both.content.startswith(b"%PDF")
        header = both.headers["content-Disposition"]
        assert "program" in header or "%D0%9F%D1%80%D0%BE%D0%B3%D1%80%D0%B0%D0%BC%D0%BC%D0%B0" in header
        user_only = client.get(
            f"/api/programs/{program_id}/export/html", params={"kind": "user"})
        assert user_only.status_code == 200
        with zipfile.ZipFile(__import__("io").BytesIO(user_only.content)) as package:
            search = package.read("search-index.js").decode("utf-8")
            assert "Пользовательский обзор" in search
            assert "Техническое описание" not in search

    def test_errors(self, client, prepared_schema):
        program_id = seed_programs(prepared_schema, [
            {"name": "Программа пример", "file": "example.exe", "note": ""},
        ])[0]
        doc_id = add_doc(program_id, "overview", "Обзор системы", CONTENT)
        assert client.get(f"/api/docs/{doc_id}/export/rtf").status_code == 400
        assert client.get("/api/docs/999999/export/pdf").status_code == 404
        assert client.get(f"/api/programs/{program_id}/export/pdf?kind=both").status_code == 400
        assert client.get("/api/programs/999999/export/pdf").status_code == 404
        empty = seed_programs(prepared_schema, [
            {"name": "Пустая программа", "file": "empty.exe", "note": ""},
        ])[0]
        assert client.get(f"/api/programs/{empty}/export/pdf").status_code == 404

    def test_load_images(self, client, prepared_schema):
        program_id = seed_programs(prepared_schema, [
            {"name": "Программа пример", "file": "example.exe", "note": ""},
        ])[0]
        doc_id = add_doc(program_id, "overview", "Обзор системы", CONTENT)
        data = add_image(doc_id, "скрин")
        images = load_images(doc_id)
        assert images["скрин"] == ("Подпись", data)
