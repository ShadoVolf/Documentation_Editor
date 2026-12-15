"""Тесты документов ТУ из PDF-файлов на сервере (сервис и API).

Сервис работает с файлами папки из config.ini ([pdf] folder) напрямую,
без базы данных: модуль помечен no_db. Фикстуры создают PDF двумя видами:
с текстовым слоем (текст вставляется шрифтом DejaVu из репозитория —
стандартный шрифт Helvetica кириллицу не несёт) и сканоподобный
(страница-картинка без текста).
"""
from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Config
from app.server import create_app
from app.services import pdfdocs

pytestmark = pytest.mark.no_db

FONT_FILE = Path(__file__).resolve().parent.parent / "assets" / "fonts" / "DejaVuSans.ttf"
TEXT_NAME = "ТУ с текстом.pdf"
SCAN_NAME = "Скан прибора.pdf"


def _write_text_pdf(path: Path, pages: int = 3, word: str = "надёжность") -> None:
    import pymupdf

    doc = pymupdf.open()
    for index in range(pages):
        page = doc.new_page()
        page.insert_text(
            (72, 100),
            f"Технические условия страница {index + 1}",
            fontfile=str(FONT_FILE),
            fontname="DejaVu",
        )
        page.insert_text(
            (72, 130),
            f"{word} прибора на странице {index + 1}",
            fontfile=str(FONT_FILE),
            fontname="DejaVu",
        )
    doc.save(str(path))
    doc.close()


def _write_scan_pdf(path: Path, pages: int = 2) -> None:
    import pymupdf

    doc = pymupdf.open()
    for _index in range(pages):
        page = doc.new_page(width=595, height=842)
        pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 120, 60))
        pix.clear_with(160)
        page.insert_image(pymupdf.Rect(100, 100, 400, 250), pixmap=pix)
    doc.save(str(path))
    doc.close()


@pytest.fixture
def pdf_folder(tmp_path: Path) -> Path:
    """Папка с двумя PDF: с текстовым слоем и сканоподобный."""
    _write_text_pdf(tmp_path / TEXT_NAME)
    _write_scan_pdf(tmp_path / SCAN_NAME)
    return tmp_path


@pytest.fixture
def cfg(pdf_folder: Path) -> Config:
    config = Config()
    config.pdf_folder = str(pdf_folder)
    return config


def make_config(folder: Path, **overrides) -> Config:
    config = Config()
    config.pdf_folder = str(folder)
    for key, value in overrides.items():
        setattr(config, key, value)
    return config


# ----------------------------------------------------------------------
# Список файлов
# ----------------------------------------------------------------------
class TestListFiles:
    def test_lists_pdf_files_with_flags(self, cfg):
        listing = pdfdocs.list_files(cfg)
        names = [item["Name"] for item in listing["files"]]
        assert names == sorted([SCAN_NAME, TEXT_NAME], key=str.lower)
        by_name = {item["Name"]: item for item in listing["files"]}
        assert by_name[TEXT_NAME]["Pages"] == 3
        assert by_name[TEXT_NAME]["HasText"] is True
        assert by_name[TEXT_NAME]["Searchable"] is True
        assert by_name[SCAN_NAME]["Pages"] == 2
        assert by_name[SCAN_NAME]["HasText"] is False
        assert by_name[SCAN_NAME]["Searchable"] is False
        assert by_name[TEXT_NAME]["Size"] > 0
        assert by_name[TEXT_NAME]["Error"] == ""

    def test_disabled_text_search_marks_not_searchable(self, pdf_folder):
        cfg = make_config(pdf_folder, pdf_text_search=False)
        listing = pdfdocs.list_files(cfg)
        assert listing["text_search"] is False
        by_name = {item["Name"]: item for item in listing["files"]}
        # Текстовый слой у файла остался, но поиск выключен настройкой.
        assert by_name[TEXT_NAME]["HasText"] is True
        assert by_name[TEXT_NAME]["Searchable"] is False

    def test_folder_not_set_gives_hint(self):
        listing = pdfdocs.list_files(Config())
        assert listing["files"] == []
        assert listing["folder"] == ""
        assert "не задана" in listing["hint"]

    def test_missing_folder_gives_hint(self, tmp_path):
        cfg = make_config(tmp_path / "нет такой папки")
        listing = pdfdocs.list_files(cfg)
        assert listing["files"] == []
        assert "не найдена" in listing["hint"]

    def test_only_pdf_and_top_level(self, cfg, pdf_folder):
        (pdf_folder / "заметка.txt").write_text("не pdf", encoding="utf-8")
        sub = pdf_folder / "вложенная"
        sub.mkdir()
        _write_text_pdf(sub / "вложенный.pdf", pages=1)
        listing = pdfdocs.list_files(cfg)
        names = [item["Name"] for item in listing["files"]]
        assert names == sorted([SCAN_NAME, TEXT_NAME], key=str.lower)


# ----------------------------------------------------------------------
# Пути и имена
# ----------------------------------------------------------------------
class TestResolve:
    def test_traversal_rejected(self, cfg):
        with pytest.raises(pdfdocs.PdfDocsError):
            pdfdocs.page_text(cfg, "../секрет.pdf", 1)

    def test_path_separators_rejected(self, cfg):
        with pytest.raises(pdfdocs.PdfDocsError):
            pdfdocs.page_text(cfg, f"под/{TEXT_NAME}", 1)

    def test_non_pdf_rejected(self, cfg):
        with pytest.raises(pdfdocs.PdfDocsError):
            pdfdocs.page_text(cfg, "файл.txt", 1)

    def test_folder_not_set(self):
        with pytest.raises(pdfdocs.PdfDocsError) as excinfo:
            pdfdocs.page_text(Config(), TEXT_NAME, 1)
        assert "не задана" in str(excinfo.value)

    def test_missing_file(self, cfg):
        with pytest.raises(pdfdocs.PdfDocsError):
            pdfdocs.page_text(cfg, "нет файла.pdf", 1)


# ----------------------------------------------------------------------
# Текст страниц и файла
# ----------------------------------------------------------------------
class TestTexts:
    def test_page_text(self, cfg):
        text = pdfdocs.page_text(cfg, TEXT_NAME, 2)
        assert "страница 2" in text
        assert "надёжность" in text

    def test_scan_page_text_rejected(self, cfg):
        with pytest.raises(pdfdocs.PdfDocsError) as excinfo:
            pdfdocs.page_text(cfg, SCAN_NAME, 1)
        assert excinfo.value.status == 409
        assert "нет текстового слоя" in str(excinfo.value)

    def test_text_disabled_rejected(self, pdf_folder):
        cfg = make_config(pdf_folder, pdf_text_search=False)
        with pytest.raises(pdfdocs.PdfDocsError) as excinfo:
            pdfdocs.page_text(cfg, TEXT_NAME, 1)
        assert excinfo.value.status == 409
        assert "отключено" in str(excinfo.value)

    def test_file_text_joins_pages(self, cfg):
        text = pdfdocs.file_text(cfg, TEXT_NAME)
        assert "страница 1" in text and "страница 3" in text

    def test_page_out_of_range(self, cfg):
        with pytest.raises(pdfdocs.PdfDocsError):
            pdfdocs.page_text(cfg, TEXT_NAME, 0)
        with pytest.raises(pdfdocs.PdfDocsError):
            pdfdocs.page_text(cfg, TEXT_NAME, 99)

    def test_cache_updates_after_file_rewritten(self, cfg, pdf_folder):
        assert "надёжность" in pdfdocs.page_text(cfg, TEXT_NAME, 1)
        _write_text_pdf(pdf_folder / TEXT_NAME, pages=3, word="комплектность")
        text = pdfdocs.page_text(cfg, TEXT_NAME, 1)
        assert "комплектность" in text
        assert "надёжность" not in text


# ----------------------------------------------------------------------
# Поиск
# ----------------------------------------------------------------------
class TestSearch:
    def test_finds_pages_of_file_with_text(self, cfg):
        result = pdfdocs.search(cfg, "надёжность")
        assert result["query"] == "надёжность"
        assert len(result["results"]) == 1
        match = result["results"][0]
        assert match["Name"] == TEXT_NAME
        assert match["Page"] == 1
        assert match["Pages"] == 3
        assert "надёжность" in match["Snippet"]

    def test_scan_files_not_searched(self, cfg):
        # Слово «скан» встречается только в имени скана — по тексту не ищется.
        result = pdfdocs.search(cfg, "скан")
        assert result["results"] == []

    def test_all_words_required(self, cfg):
        assert pdfdocs.search(cfg, "надёжность отсутствующееслово")["results"] == []
        result = pdfdocs.search(cfg, "надёжность прибора")
        assert len(result["results"]) == 1

    def test_stem_match(self, cfg):
        # «страницы» (основа «страни») совпадает по основе со «страница»
        # и «странице» на страницах файла.
        result = pdfdocs.search(cfg, "страницы")
        assert len(result["results"]) == 1

    def test_disabled_rejected(self, pdf_folder):
        cfg = make_config(pdf_folder, pdf_text_search=False)
        with pytest.raises(pdfdocs.PdfDocsError) as excinfo:
            pdfdocs.search(cfg, "надёжность")
        assert excinfo.value.status == 409
        assert "отключён" in str(excinfo.value)

    def test_empty_query_rejected(self, cfg):
        with pytest.raises(pdfdocs.PdfDocsError):
            pdfdocs.search(cfg, "   ")
        with pytest.raises(pdfdocs.PdfDocsError):
            pdfdocs.search(cfg, "!!!")


# ----------------------------------------------------------------------
# Изображение страницы
# ----------------------------------------------------------------------
class TestPageImage:
    def test_render_png(self, cfg):
        data, pages = pdfdocs.page_image(cfg, SCAN_NAME, 2)
        assert data.startswith(b"\x89PNG\r\n\x1a\n")
        assert pages == 2

    def test_scale_changes_size(self, cfg):
        small, _ = pdfdocs.page_image(cfg, SCAN_NAME, 1, scale=1)
        large, _ = pdfdocs.page_image(cfg, SCAN_NAME, 1, scale=3)
        assert len(large) > len(small)

    def test_text_file_also_rendered(self, cfg):
        # Файл с текстовым слоем тоже показывается картинкой.
        data, pages = pdfdocs.page_image(cfg, TEXT_NAME, 1)
        assert data.startswith(b"\x89PNG\r\n\x1a\n")
        assert pages == 3

    def test_page_out_of_range(self, cfg):
        with pytest.raises(pdfdocs.PdfDocsError):
            pdfdocs.page_image(cfg, SCAN_NAME, 5)

    def test_configured_scale_used_by_default(self, pdf_folder):
        cfg = make_config(pdf_folder, pdf_render_scale=3)
        data, _ = pdfdocs.page_image(cfg, SCAN_NAME, 1)
        default, _ = pdfdocs.page_image(cfg, SCAN_NAME, 1, scale=3)
        assert data == default


# ----------------------------------------------------------------------
# API
# ----------------------------------------------------------------------
@pytest.fixture
def client(cfg):
    app = create_app(cfg)
    return TestClient(app, base_url="http://127.0.0.1")


@pytest.fixture
def headers():
    return {"X-Requested-With": "XMLHttpRequest"}


class TestApi:
    def test_list_endpoint(self, client):
        response = client.get("/api/pdfdocs")
        assert response.status_code == 200
        data = response.json()
        assert data["text_search"] is True
        names = {item["Name"] for item in data["files"]}
        assert names == {SCAN_NAME, TEXT_NAME}

    def test_list_endpoint_folder_not_set(self):
        app = create_app(Config())
        client = TestClient(app, base_url="http://127.0.0.1")
        response = client.get("/api/pdfdocs")
        assert response.status_code == 200
        assert "не задана" in response.json()["hint"]

    def test_search_endpoint(self, client):
        response = client.get("/api/pdfdocs/search", params={"q": "надёжность"})
        assert response.status_code == 200
        results = response.json()["results"]
        assert len(results) == 1 and results[0]["Name"] == TEXT_NAME

    def test_search_endpoint_disabled(self, pdf_folder):
        cfg = make_config(pdf_folder, pdf_text_search=False)
        client = TestClient(create_app(cfg), base_url="http://127.0.0.1")
        response = client.get("/api/pdfdocs/search", params={"q": "надёжность"})
        assert response.status_code == 409
        assert "отключён" in response.json()["detail"]

    def test_search_endpoint_empty_query(self, client):
        response = client.get("/api/pdfdocs/search", params={"q": "***"})
        assert response.status_code == 400

    def test_info_endpoint(self, client):
        response = client.get(f"/api/pdfdocs/{TEXT_NAME}/info")
        assert response.status_code == 200
        data = response.json()
        assert data["Pages"] == 3 and data["HasText"] is True

    def test_page_text_endpoint(self, client):
        response = client.get(f"/api/pdfdocs/{TEXT_NAME}/pages/3/text")
        assert response.status_code == 200
        assert "страница 3" in response.json()["text"]

    def test_page_text_endpoint_scan_conflict(self, client):
        response = client.get(f"/api/pdfdocs/{SCAN_NAME}/pages/1/text")
        assert response.status_code == 409

    def test_file_text_endpoint(self, client):
        response = client.get(f"/api/pdfdocs/{TEXT_NAME}/text")
        assert response.status_code == 200
        assert "страница 1" in response.json()["text"]

    def test_image_endpoint_png_and_etag(self, client):
        response = client.get(f"/api/pdfdocs/{SCAN_NAME}/pages/1/image")
        assert response.status_code == 200
        assert response.headers["content-type"] == "image/png"
        assert response.content.startswith(b"\x89PNG")
        etag = response.headers["ETag"]
        cached = client.get(
            f"/api/pdfdocs/{SCAN_NAME}/pages/1/image",
            headers={"If-None-Match": etag},
        )
        assert cached.status_code == 304

    def test_image_endpoint_cyrillic_name(self, client):
        # Имя с точками, пробелом и кириллицей — как у реальных ТУ.
        name = "АДКШ.433530.003 ТУ.pdf"
        import pymupdf

        doc = pymupdf.open()
        page = doc.new_page()
        page.insert_text((72, 100), "ТУ", fontfile=str(FONT_FILE), fontname="DejaVu")
        doc.save(str(Path(client.app.state.config.pdf_folder) / name))
        doc.close()
        response = client.get(f"/api/pdfdocs/{name}/pages/1/image")
        assert response.status_code == 200
        assert response.headers["content-type"] == "image/png"

    def test_unknown_file_rejected(self, client):
        response = client.get("/api/pdfdocs/нет файла.pdf/pages/1/image")
        assert response.status_code == 400

    def test_traversal_rejected(self, client):
        # Слэш в имени («..%2F…») режется маршрутизацией ещё до сервиса
        # (404), имена с «..» отклоняет сервис (400) — проверяется
        # в TestResolve::test_traversal_rejected.
        response = client.get("/api/pdfdocs/..%2Fсекрет.pdf/pages/1/image")
        assert response.status_code in (400, 404)

    def test_page_out_of_range_rejected(self, client):
        response = client.get(f"/api/pdfdocs/{TEXT_NAME}/pages/99/image")
        assert response.status_code == 400

    def test_settings_roundtrip_pdf_section(self, tmp_path):
        """Раздел [pdf] сохраняется через PUT /api/settings и читается."""
        config_path = tmp_path / "config.ini"
        from app.config import load_config

        loaded, _created = load_config(config_path)
        app = create_app(loaded)
        client = TestClient(
            app, base_url="http://127.0.0.1",
            headers={"X-Requested-With": "XMLHttpRequest"},
        )
        response = client.put("/api/settings", json={"settings": {
            "pdf.folder": str(tmp_path / "ТУ"),
            "pdf.text_search": False,
        }})
        assert response.status_code == 200
        settings = response.json()["settings"]
        assert settings["pdf.folder"] == str(tmp_path / "ТУ")
        assert settings["pdf.text_search"] is False
        saved, _ = load_config(config_path)
        assert saved.pdf_folder == str(tmp_path / "ТУ")
        assert saved.pdf_text_search is False

    def test_settings_rejects_bad_scale(self, tmp_path):
        from app.config import load_config

        loaded, _ = load_config(tmp_path / "config.ini")
        app = create_app(loaded)
        client = TestClient(
            app, base_url="http://127.0.0.1",
            headers={"X-Requested-With": "XMLHttpRequest"},
        )
        response = client.put("/api/settings", json={"settings": {
            "pdf.render_scale": 99,
        }})
        assert response.status_code == 400
        assert "render_scale" in response.json()["detail"]
