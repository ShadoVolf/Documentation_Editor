"""Тесты документов ТУ из PDF-файлов на сервере (сервис и API).

Папки задаются в config.ini на машине запуска: единичная — [pdf] folder
(ключ «default»), остальные — секции [pdf_docs.<ключ>] с path и alias.
Сервис работает с файлами напрямую, без базы данных: модуль помечен no_db.
Фикстуры создают PDF двумя видами: с текстовым слоем (текст вставляется
шрифтом DejaVu из репозитория — стандартный шрифт Helvetica кириллицу
не несёт) и сканоподобный (страница-картинка без текста).
"""
from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import (
    Config,
    load_config,
    load_pdf_folders,
    new_folder_key,
    save_config,
    save_pdf_folder,
)
from app.server import create_app
from app.services import pdfdocs

pytestmark = pytest.mark.no_db

FONT_FILE = Path(__file__).resolve().parent.parent / "assets" / "fonts" / "DejaVuSans.ttf"
TEXT_NAME = "ТУ с текстом.pdf"
SCAN_NAME = "Скан прибора.pdf"
PAREN_NAME = "ТУ (изм.3).pdf"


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
def two_folders(tmp_path: Path) -> tuple[Path, Path]:
    """Две папки с PDF: у второй — файл со скобками в имени, скан и .PDF."""
    first = tmp_path / "первая"
    first.mkdir()
    second = tmp_path / "вторая"
    second.mkdir()
    _write_text_pdf(first / TEXT_NAME)
    _write_text_pdf(second / PAREN_NAME, pages=2)
    _write_scan_pdf(second / SCAN_NAME)
    (second / "ТУ.PDF").write_bytes(b"")  # регистр суффикса не важен
    return first, second


@pytest.fixture
def cfg(two_folders: tuple[Path, Path], tmp_path: Path) -> Config:
    """Конфигурация: единичная папка (в кавычках) + секция [pdf_docs.f1]."""
    first, second = two_folders
    config_path = tmp_path / "config.ini"
    config = Config()
    config.pdf_folder = f'"{first}"'  # кавычки из проводника — чистятся
    config.source_path = config_path
    save_pdf_folder(config_path, "f1", str(second), "аЦ0.206.066 ТУ")
    return config


def make_config(folder: Path, config_path: Path | None = None, **overrides) -> Config:
    config = Config()
    config.pdf_folder = str(folder)
    if config_path is not None:
        config.source_path = config_path
    for key, value in overrides.items():
        setattr(config, key, value)
    return config


# ----------------------------------------------------------------------
# Конфигурация: секции [pdf_docs.*]
# ----------------------------------------------------------------------
class TestFolderConfig:
    def test_sections_roundtrip(self, tmp_path):
        path = tmp_path / "config.ini"
        save_pdf_folder(path, "f1", r"C:\ТУ\АДКШ", "АДКШ.433530.003")
        save_pdf_folder(path, "f2", "/srv/tu", "")
        folders = load_pdf_folders(path)
        assert [(item["Id"], item["Path"], item["Alias"]) for item in folders] == [
            ("f1", r"C:\ТУ\АДКШ", "АДКШ.433530.003"),
            ("f2", "/srv/tu", ""),
        ]

    def test_section_update_keeps_single_section(self, tmp_path):
        path = tmp_path / "config.ini"
        save_pdf_folder(path, "f1", "/srv/tu", "Общие")
        save_pdf_folder(path, "f1", "/srv/tu2", "Общие ТУ")  # обновление пути
        assert load_pdf_folders(path) == [
            {"Id": "f1", "Path": "/srv/tu2", "Alias": "Общие ТУ"},
        ]

    def test_save_config_preserves_folder_sections(self, two_folders, tmp_path):
        """PUT /api/settings не должен стирать секции [pdf_docs.*]."""
        first, _second = two_folders
        path = tmp_path / "config.ini"
        cfg = make_config(first, path)
        save_pdf_folder(path, "f1", "/srv/tu", "Общие ТУ")
        save_config(path, cfg)
        folders = load_pdf_folders(path)
        assert len(folders) == 1 and folders[0]["Alias"] == "Общие ТУ"
        saved, _created = load_config(path)
        assert saved.pdf_folder == str(first)

    def test_new_folder_key_skips_taken(self, tmp_path):
        path = tmp_path / "config.ini"
        save_pdf_folder(path, "f1", "/srv/1", "")
        save_pdf_folder(path, "f2", "/srv/2", "")
        assert new_folder_key(path) == "f3"
        assert new_folder_key(tmp_path / "другой.ini") == "f1"

    def test_invalid_keys_rejected(self, tmp_path):
        path = tmp_path / "config.ini"
        with pytest.raises(Exception, match="default"):
            save_pdf_folder(path, "default", "/srv", "")
        with pytest.raises(Exception, match="Ключ папки"):
            save_pdf_folder(path, "../путь", "/srv", "")

    def test_quoted_path_cleaned(self, tmp_path):
        """Кавычки из адресной строки проводника не ломают путь."""
        cfg = Config()
        cfg.pdf_folder = f'"{tmp_path}"'
        entries = pdfdocs.folder_entries(cfg)
        assert entries[0]["Path"] == str(tmp_path)


# ----------------------------------------------------------------------
# Список папок и файлов (без открытия PDF)
# ----------------------------------------------------------------------
class TestListFolders:
    def test_lists_legacy_and_sections(self, cfg, two_folders):
        first, _second = two_folders
        listing = pdfdocs.list_folders(cfg)
        assert listing["text_search"] is True
        assert [item["Id"] for item in listing["folders"]] == ["default", "f1"]
        assert listing["folders"][0]["Alias"] == first.name
        assert listing["folders"][1]["Alias"] == "аЦ0.206.066 ТУ"

    def test_files_listed_without_opening_pdf(self, two_folders):
        """Листинг мгновенный: только имена и размер, без страниц и текста."""
        first, _second = two_folders
        cfg = make_config(first)
        listing = pdfdocs.list_folders(cfg)
        files = listing["folders"][0]["Files"]
        assert [item["Name"] for item in files] == [TEXT_NAME]
        assert files[0]["Size"] > 0
        assert "Pages" not in files[0] and "HasText" not in files[0]

    def test_pdf_suffix_case_insensitive(self, cfg):
        listing = pdfdocs.list_folders(cfg)
        names = {item["Name"] for item in listing["folders"][1]["Files"]}
        assert names == {PAREN_NAME, SCAN_NAME, "ТУ.PDF"}

    def test_no_folders_hint(self):
        listing = pdfdocs.list_folders(Config())
        assert listing["folders"] == []
        assert "не заданы" in listing["hint"]

    def test_missing_folder_reports_hint(self, tmp_path):
        cfg = make_config(tmp_path / "нет такой папки")
        listing = pdfdocs.list_folders(cfg)
        assert listing["folders"][0]["Exists"] is False
        assert "не найдена" in listing["folders"][0]["Hint"]

    def test_empty_folder_hint(self, tmp_path):
        empty = tmp_path / "пустая"
        empty.mkdir()
        cfg = make_config(empty)
        listing = pdfdocs.list_folders(cfg)
        assert listing["folders"][0]["Files"] == []
        assert "нет PDF-файлов" in listing["folders"][0]["Hint"]

    def test_section_without_path_skipped(self, two_folders, tmp_path):
        first, _second = two_folders
        config_path = tmp_path / "config.ini"
        save_pdf_folder(config_path, "f1", "", "")  # путь стёрли
        cfg = make_config(first, config_path)
        entries = pdfdocs.folder_entries(cfg)
        assert [item["Id"] for item in entries] == ["default"]


# ----------------------------------------------------------------------
# Пути и имена файлов
# ----------------------------------------------------------------------
class TestResolve:
    def test_unknown_folder_rejected(self, cfg):
        with pytest.raises(pdfdocs.PdfDocsError) as excinfo:
            pdfdocs.file_info(cfg, "нет-папки", TEXT_NAME)
        assert excinfo.value.status == 404

    def test_traversal_rejected(self, cfg):
        with pytest.raises(pdfdocs.PdfDocsError):
            pdfdocs.page_text(cfg, "default", "../секрет.pdf", 1)

    def test_path_separators_rejected(self, cfg):
        with pytest.raises(pdfdocs.PdfDocsError):
            pdfdocs.page_text(cfg, "default", f"под/{TEXT_NAME}", 1)

    def test_non_pdf_rejected(self, cfg, two_folders):
        first, _second = two_folders
        (first / "файл.txt").write_text("не pdf", encoding="utf-8")
        with pytest.raises(pdfdocs.PdfDocsError):
            pdfdocs.page_text(cfg, "default", "файл.txt", 1)

    def test_parentheses_in_name_accepted(self, cfg):
        """Имена реальных ТУ со скобками и точками открываются."""
        info = pdfdocs.file_info(cfg, "f1", PAREN_NAME)
        assert info["Pages"] == 2 and info["HasText"] is True

    def test_folder_not_set(self):
        with pytest.raises(pdfdocs.PdfDocsError) as excinfo:
            pdfdocs.page_text(Config(), "default", TEXT_NAME, 1)
        assert "не найдена" in str(excinfo.value)

    def test_missing_file(self, cfg):
        with pytest.raises(pdfdocs.PdfDocsError):
            pdfdocs.page_text(cfg, "default", "нет файла.pdf", 1)


# ----------------------------------------------------------------------
# Сведения о файле, текст страниц и файла
# ----------------------------------------------------------------------
class TestFileInfoAndTexts:
    def test_file_info_lazy(self, cfg):
        info = pdfdocs.file_info(cfg, "default", TEXT_NAME)
        assert info["FolderId"] == "default"
        assert info["Pages"] == 3
        assert info["HasText"] is True and info["Searchable"] is True
        scan = pdfdocs.file_info(cfg, "f1", SCAN_NAME)
        assert scan["HasText"] is False and scan["Searchable"] is False

    def test_disabled_text_search_marks_not_searchable(self, two_folders, tmp_path):
        first, _second = two_folders
        cfg = make_config(first, tmp_path / "config.ini", pdf_text_search=False)
        info = pdfdocs.file_info(cfg, "default", TEXT_NAME)
        assert info["HasText"] is True and info["Searchable"] is False

    def test_page_text(self, cfg):
        text = pdfdocs.page_text(cfg, "default", TEXT_NAME, 2)
        assert "страница 2" in text and "надёжность" in text

    def test_scan_page_text_rejected(self, cfg):
        with pytest.raises(pdfdocs.PdfDocsError) as excinfo:
            pdfdocs.page_text(cfg, "f1", SCAN_NAME, 1)
        assert excinfo.value.status == 409
        assert "нет текстового слоя" in str(excinfo.value)

    def test_text_disabled_rejected(self, two_folders, tmp_path):
        first, _second = two_folders
        cfg = make_config(first, tmp_path / "config.ini", pdf_text_search=False)
        with pytest.raises(pdfdocs.PdfDocsError) as excinfo:
            pdfdocs.page_text(cfg, "default", TEXT_NAME, 1)
        assert excinfo.value.status == 409
        assert "отключено" in str(excinfo.value)

    def test_file_text_joins_pages(self, cfg):
        text = pdfdocs.file_text(cfg, "default", TEXT_NAME)
        assert "страница 1" in text and "страница 3" in text

    def test_page_out_of_range(self, cfg):
        with pytest.raises(pdfdocs.PdfDocsError):
            pdfdocs.page_text(cfg, "default", TEXT_NAME, 0)
        with pytest.raises(pdfdocs.PdfDocsError):
            pdfdocs.page_text(cfg, "default", TEXT_NAME, 99)

    def test_cache_updates_after_file_rewritten(self, cfg, two_folders):
        first, _second = two_folders
        assert "надёжность" in pdfdocs.page_text(cfg, "default", TEXT_NAME, 1)
        _write_text_pdf(first / TEXT_NAME, pages=3, word="комплектность")
        text = pdfdocs.page_text(cfg, "default", TEXT_NAME, 1)
        assert "комплектность" in text and "надёжность" not in text


# ----------------------------------------------------------------------
# Поиск по всем папкам
# ----------------------------------------------------------------------
class TestSearch:
    def test_search_across_folders_with_alias(self, cfg):
        result = pdfdocs.search(cfg, "надёжность")
        assert result["query"] == "надёжность"
        assert len(result["results"]) == 2
        by_folder = {item["FolderId"]: item for item in result["results"]}
        assert by_folder["default"]["Name"] == TEXT_NAME
        assert by_folder["default"]["Alias"] == "первая"
        assert by_folder["f1"]["Alias"] == "аЦ0.206.066 ТУ"
        assert by_folder["f1"]["Name"] == PAREN_NAME
        assert by_folder["f1"]["Page"] == 1

    def test_scan_files_not_searched(self, cfg):
        result = pdfdocs.search(cfg, "скан")
        assert result["results"] == []

    def test_all_words_required(self, cfg):
        assert pdfdocs.search(cfg, "надёжность отсутствующееслово")["results"] == []
        result = pdfdocs.search(cfg, "надёжность прибора")
        assert len(result["results"]) == 2

    def test_stem_match(self, cfg):
        # «страницы» (основа «страни») совпадает по основе со «страница».
        result = pdfdocs.search(cfg, "страницы")
        assert len(result["results"]) == 2

    def test_disabled_rejected(self, two_folders, tmp_path):
        first, _second = two_folders
        cfg = make_config(first, tmp_path / "config.ini", pdf_text_search=False)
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
        data, pages = pdfdocs.page_image(cfg, "f1", SCAN_NAME, 2)
        assert data.startswith(b"\x89PNG\r\n\x1a\n")
        assert pages == 2

    def test_scale_changes_size(self, cfg):
        small, _ = pdfdocs.page_image(cfg, "f1", SCAN_NAME, 1, scale=1)
        large, _ = pdfdocs.page_image(cfg, "f1", SCAN_NAME, 1, scale=3)
        assert len(large) > len(small)

    def test_text_file_also_rendered(self, cfg):
        data, pages = pdfdocs.page_image(cfg, "default", TEXT_NAME, 1)
        assert data.startswith(b"\x89PNG\r\n\x1a\n")
        assert pages == 3

    def test_page_out_of_range(self, cfg):
        with pytest.raises(pdfdocs.PdfDocsError):
            pdfdocs.page_image(cfg, "f1", SCAN_NAME, 5)

    def test_configured_scale_used_by_default(self, two_folders, tmp_path):
        _first, second = two_folders
        cfg = make_config(second, tmp_path / "config.ini", pdf_render_scale=3)
        data, _ = pdfdocs.page_image(cfg, "default", SCAN_NAME, 1)
        default, _ = pdfdocs.page_image(cfg, "default", SCAN_NAME, 1, scale=3)
        assert data == default


# ----------------------------------------------------------------------
# API
# ----------------------------------------------------------------------
@pytest.fixture
def client(cfg):
    app = create_app(cfg)
    return TestClient(app, base_url="http://127.0.0.1")


@pytest.fixture
def api_client(cfg):
    """Клиент с заголовком интерфейса: разрешает запросы, изменяющие данные."""
    app = create_app(cfg)
    return TestClient(
        app, base_url="http://127.0.0.1",
        headers={"X-Requested-With": "XMLHttpRequest"},
    )


class TestApi:
    def test_list_endpoint(self, client):
        response = client.get("/api/pdfdocs")
        assert response.status_code == 200
        data = response.json()
        assert data["text_search"] is True
        assert [item["Id"] for item in data["folders"]] == ["default", "f1"]
        names = {item["Name"] for item in data["folders"][1]["Files"]}
        assert PAREN_NAME in names

    def test_list_endpoint_folder_not_set(self):
        app = create_app(Config())
        client = TestClient(app, base_url="http://127.0.0.1")
        response = client.get("/api/pdfdocs")
        assert response.status_code == 200
        assert "не заданы" in response.json()["hint"]

    def test_search_endpoint(self, client):
        response = client.get("/api/pdfdocs/search", params={"q": "надёжность"})
        assert response.status_code == 200
        results = response.json()["results"]
        assert {item["FolderId"] for item in results} == {"default", "f1"}

    def test_search_endpoint_disabled(self, two_folders, tmp_path):
        first, _second = two_folders
        cfg = make_config(first, tmp_path / "config.ini", pdf_text_search=False)
        client = TestClient(create_app(cfg), base_url="http://127.0.0.1")
        response = client.get("/api/pdfdocs/search", params={"q": "надёжность"})
        assert response.status_code == 409
        assert "отключён" in response.json()["detail"]

    def test_search_endpoint_empty_query(self, client):
        response = client.get("/api/pdfdocs/search", params={"q": "***"})
        assert response.status_code == 400

    def test_info_endpoint(self, client):
        response = client.get(f"/api/pdfdocs/default/info/{TEXT_NAME}")
        assert response.status_code == 200
        data = response.json()
        assert data["Pages"] == 3 and data["HasText"] is True

    def test_page_text_endpoint(self, client):
        response = client.get(f"/api/pdfdocs/default/pages/{TEXT_NAME}/3/text")
        assert response.status_code == 200
        assert "страница 3" in response.json()["text"]

    def test_page_text_endpoint_scan_conflict(self, client):
        response = client.get(f"/api/pdfdocs/f1/pages/{SCAN_NAME}/1/text")
        assert response.status_code == 409

    def test_file_text_endpoint(self, client):
        response = client.get(f"/api/pdfdocs/default/text/{TEXT_NAME}")
        assert response.status_code == 200
        assert "страница 1" in response.json()["text"]

    def test_image_endpoint_png_and_etag(self, client):
        response = client.get(f"/api/pdfdocs/f1/pages/{SCAN_NAME}/1/image")
        assert response.status_code == 200
        assert response.headers["content-type"] == "image/png"
        assert response.content.startswith(b"\x89PNG")
        etag = response.headers["ETag"]
        cached = client.get(
            f"/api/pdfdocs/f1/pages/{SCAN_NAME}/1/image",
            headers={"If-None-Match": etag},
        )
        assert cached.status_code == 304

    def test_unknown_folder_404(self, client):
        response = client.get("/api/pdfdocs/нет-папки/info/файл.pdf")
        assert response.status_code == 404

    def test_unknown_file_rejected(self, client):
        response = client.get("/api/pdfdocs/default/info/нет файла.pdf")
        assert response.status_code == 400

    def test_traversal_rejected(self, client):
        # Слэш в имени («..%2F…») режется маршрутизацией ещё до сервиса
        # (404), имена с «..» отклоняет сервис (400) — проверяется
        # в TestResolve::test_traversal_rejected.
        response = client.get("/api/pdfdocs/default/info/..%2Fсекрет.pdf")
        assert response.status_code in (400, 404)

    def test_page_out_of_range_rejected(self, client):
        response = client.get(f"/api/pdfdocs/default/pages/{TEXT_NAME}/99/image")
        assert response.status_code == 400


class TestFolderCrudApi:
    def test_add_update_delete_roundtrip(self, api_client, tmp_path):
        config_path = api_client.app.state.config.source_path
        new_folder = tmp_path / "новая"
        new_folder.mkdir()
        expected_key = new_folder_key(config_path)
        # Добавление: ключ — первый свободный, алиас сохраняется.
        response = api_client.post(
            "/api/pdfdocs/folders", json={"path": str(new_folder), "alias": "Мои ТУ"},
        )
        assert response.status_code == 200
        added = response.json()
        assert added["Id"] == expected_key and added["Alias"] == "Мои ТУ"
        # Изменение алиаса.
        response = api_client.put(
            f"/api/pdfdocs/folders/{expected_key}",
            json={"path": str(new_folder), "alias": "Переименованные"},
        )
        assert response.status_code == 200
        assert response.json()["Alias"] == "Переименованные"
        # В config.ini на сервере — секция с алиасом.
        assert load_pdf_folders(config_path)[-1]["Alias"] == "Переименованные"
        # Удаление.
        response = api_client.delete(f"/api/pdfdocs/folders/{expected_key}")
        assert response.status_code == 200
        assert expected_key not in {item["Id"] for item in load_pdf_folders(config_path)}

    def test_add_folder_rejects_missing_directory(self, api_client):
        response = api_client.post(
            "/api/pdfdocs/folders",
            json={"path": "/нет такой папки на сервере", "alias": ""},
        )
        assert response.status_code == 400
        assert "не найдена" in response.json()["detail"]

    def test_add_folder_requires_request_header(self, cfg):
        client = TestClient(create_app(cfg), base_url="http://127.0.0.1")
        response = client.post(
            "/api/pdfdocs/folders",
            json={"path": str(Path(cfg.source_path).parent), "alias": ""},
        )
        assert response.status_code == 403

    def test_legacy_folder_not_editable_via_crud(self, api_client):
        response = api_client.delete("/api/pdfdocs/folders/default")
        assert response.status_code == 400
        assert "Настройки" in response.json()["detail"]

    def test_unknown_folder_key_404(self, api_client):
        response = api_client.put(
            "/api/pdfdocs/folders/f99", json={"path": "/srv", "alias": ""},
        )
        assert response.status_code == 404


class TestSettingsRoundtrip:
    def test_pdf_section_and_scale(self, tmp_path):
        """Раздел [pdf] сохраняется через PUT /api/settings и читается."""
        config_path = tmp_path / "config.ini"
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
