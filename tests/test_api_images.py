"""Тесты API изображений на тестовой базе (шаг 2.5).

Критерии готовности: загруженный скриншот отображается по маркеру
[[img:...]], файл другого расширения или сверх лимита отклоняется
с понятным сообщением, повторная загрузка с тем же именем не
перезаписывает первый скриншот.
"""
from __future__ import annotations

import io

import pytest
from fastapi.testclient import TestClient

from app import db as app_db
from app.server import create_app
from tests.conftest import make_test_config

XRW = {"X-Requested-With": "XMLHttpRequest"}

# Минимальный корректный PNG (сигнатура + заголовок IHDR).
PNG_1PX = (
    b"\x89PNG\r\n\x1a\n"
    b"\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00"
    b"\x1f\x15\xc4\x89"
)
# JPEG-заголовок с сигнатурой.
JPEG_MIN = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
# Заголовок BMP.
BMP_MIN = b"BM\x36\x00\x00\x00\x00\x00\x00\x00\x28\x00\x00\x00"


@pytest.fixture
def client(prepared_schema):
    cfg = make_test_config()
    app_db.reset_engine(cfg)
    try:
        yield TestClient(create_app(cfg), base_url="http://127.0.0.1")
    finally:
        app_db.reset_engine(None)


@pytest.fixture
def doc(client) -> dict:
    response = client.post("/api/docs", headers=XRW, json={
        "ProgramID": 1, "Kind": "user", "Section": "Обзор",
        "Title": "Статья со скриншотами", "Slug": "img/one",
        "Content": "# Статья\n\nТекст до загрузки.",
    })
    assert response.status_code == 200
    return response.json()


def upload(client, doc_id: int, filename: str, data: bytes, placeholder: str | None = None):
    files = {"file": (filename, io.BytesIO(data), "application/octet-stream")}
    form = {}
    if placeholder is not None:
        form["placeholder"] = placeholder
    return client.post(f"/api/docs/{doc_id}/images", headers=XRW, files=files, data=form)


class TestUpload:
    def test_png_upload_and_marker(self, client, doc):
        response = upload(client, doc["ID"], "shot.png", PNG_1PX)
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["placeholder"] == "shot"
        assert body["mime_type"] == "image/png"
        assert body["size"] == len(PNG_1PX)
        card = client.get(f"/api/docs/{doc['ID']}").json()
        assert "[[img:shot]]" in card["Content"]
        assert [img["Placeholder"] for img in card["Images"]] == ["shot"]

    @pytest.mark.parametrize("filename,data,mime", [
        ("a.jpg", JPEG_MIN, "image/jpeg"),
        ("a.jpeg", JPEG_MIN, "image/jpeg"),
        ("a.bmp", BMP_MIN, "image/bmp"),
        ("UPPER.PNG", PNG_1PX, "image/png"),  # расширение без учёта регистра
    ])
    def test_other_formats(self, client, doc, filename, data, mime):
        response = upload(client, doc["ID"], filename, data)
        assert response.status_code == 200
        assert response.json()["mime_type"] == mime

    def test_wrong_extension_rejected(self, client, doc):
        response = upload(client, doc["ID"], "notes.txt", b"text notes")
        assert response.status_code == 400
        assert "PNG, JPG, JPEG и BMP" in response.json()["detail"]

    def test_content_is_not_image_rejected(self, client, doc):
        response = upload(client, doc["ID"], "fake.png", "это не картинка".encode("utf-8"))
        assert response.status_code == 400
        assert "не является изображением" in response.json()["detail"]

    def test_too_large_rejected(self, client, doc):
        # лимит 4 МБ по умолчанию: файл 4 МБ + 1 байт отклоняется
        big = PNG_1PX + b"\x00" * (4 * 1024 * 1024)
        response = upload(client, doc["ID"], "big.png", big)
        assert response.status_code == 413
        assert "лимита" in response.json()["detail"]
        # статья не изменилась и изображение не создано
        assert client.get(f"/api/docs/{doc['ID']}/images").json()["images"] == []

    def test_placeholder_from_form(self, client, doc):
        response = upload(client, doc["ID"], "shot.png", PNG_1PX, placeholder="main-screen")
        assert response.status_code == 200
        assert response.json()["placeholder"] == "main-screen"

    def test_invalid_placeholder_rejected(self, client, doc):
        response = upload(client, doc["ID"], "shot.png", PNG_1PX, placeholder="мое имя")
        assert response.status_code == 400
        assert "плейсхолдера" in response.json()["detail"]

    def test_placeholder_from_filename_normalized(self, client, doc):
        """Имя из файла с пробелами и скобками (типовой скриншот Windows
        «Снимок экрана (1).png») нормализуется, а не отклоняется: поле
        «Плейсхолдер» при загрузке чаще всего не заполнено.
        """
        response = upload(client, doc["ID"], "Снимок экрана (1).png", PNG_1PX)
        assert response.status_code == 200, response.text
        assert response.json()["placeholder"] == "Снимок_экрана_1"
        card = client.get(f"/api/docs/{doc['ID']}").json()
        assert "[[img:Снимок_экрана_1]]" in card["Content"]

    @pytest.mark.parametrize("filename,expected", [
        ("Screenshot 2026-12-15 at 10.00.00.png", "Screenshot_2026-12-15_at_10.00.00"),
        ("figure 2.png", "figure_2"),
        ("IMG 20251215 123456.png", "IMG_20251215_123456"),
        ("изображение №5.png", "изображение_5"),
        ("###.png", "image"),  # имя целиком из недопустимых символов
    ])
    def test_filename_placeholder_variants(self, client, doc, filename, expected):
        response = upload(client, doc["ID"], filename, PNG_1PX)
        assert response.status_code == 200, response.text
        assert response.json()["placeholder"] == expected

    def test_whitespace_typed_placeholder_falls_back(self, client, doc):
        """Поле из одних пробелов считается незаполненным: имя берётся
        из файла, а не отклоняется ошибкой про имя плейсхолдера.
        """
        response = upload(client, doc["ID"], "shot one.png", PNG_1PX, placeholder="   ")
        assert response.status_code == 200, response.text
        assert response.json()["placeholder"] == "shot_one"

    def test_cyrillic_placeholder_accepted(self, client, doc):
        """План, шаг 2.5: правило плейсхолдера `^[\\w\\-.]+$` допускает кириллицу.

        Кириллические плейсхолдеры встречаются в данных модуля; маркер в
        тексте статьи и файл изображения работают с ними одинаково.
        """
        response = upload(client, doc["ID"], "shot.png", PNG_1PX, placeholder="главный-экран")
        assert response.status_code == 200
        assert response.json()["placeholder"] == "главный-экран"
        card = client.get(f"/api/docs/{doc['ID']}").json()
        assert "[[img:главный-экран]]" in card["Content"]
        file = client.get(f"/api/docs/{doc['ID']}/images/главный-экран")
        assert file.status_code == 200
        assert file.content == PNG_1PX

    def test_same_name_gets_suffix(self, client, doc):
        first = upload(client, doc["ID"], "shot.png", PNG_1PX)
        second = upload(client, doc["ID"], "shot.png", PNG_1PX)
        third = upload(client, doc["ID"], "shot.png", PNG_1PX, placeholder="shot")
        assert first.json()["placeholder"] == "shot"
        assert second.json()["placeholder"] == "shot_2"
        assert third.json()["placeholder"] == "shot_3"
        images = client.get(f"/api/docs/{doc['ID']}/images").json()["images"]
        assert [i["Placeholder"] for i in images] == ["shot", "shot_2", "shot_3"]

    def test_marker_not_duplicated_on_reupload(self, client, doc):
        upload(client, doc["ID"], "shot.png", PNG_1PX)
        upload(client, doc["ID"], "shot.png", PNG_1PX)  # shot_2 — свой маркер
        card = client.get(f"/api/docs/{doc['ID']}").json()
        assert card["Content"].count("[[img:shot]]") == 1
        assert card["Content"].count("[[img:shot_2]]") == 1

    def test_upload_to_missing_doc_404(self, client):
        response = upload(client, 999, "shot.png", PNG_1PX)
        assert response.status_code == 404


class TestListAndGet:
    def test_list_fields(self, client, doc):
        upload(client, doc["ID"], "shot.png", PNG_1PX)
        images = client.get(f"/api/docs/{doc['ID']}/images").json()["images"]
        assert images == [{
            "Placeholder": "shot", "MimeType": "image/png",
            "Caption": None, "Size": len(PNG_1PX),
        }]

    def test_get_file_with_cache_headers(self, client, doc):
        upload(client, doc["ID"], "shot.png", PNG_1PX)
        response = client.get(f"/api/docs/{doc['ID']}/images/shot")
        assert response.status_code == 200
        assert response.content == PNG_1PX
        assert response.headers["content-type"].startswith("image/png")
        assert response.headers["cache-control"] == "private, max-age=86400"
        etag = response.headers["etag"]
        # повторный запрос с ETag — 304 без данных
        again = client.get(
            f"/api/docs/{doc['ID']}/images/shot", headers={"If-None-Match": etag}
        )
        assert again.status_code == 304
        assert again.content == b""

    def test_missing_image_404(self, client, doc):
        assert client.get(f"/api/docs/{doc['ID']}/images/nope").status_code == 404
        assert client.get("/api/docs/999/images/nope").status_code == 404


class TestDelete:
    def test_delete_image(self, client, doc):
        upload(client, doc["ID"], "shot.png", PNG_1PX)
        response = client.delete(f"/api/docs/{doc['ID']}/images/shot", headers=XRW)
        assert response.status_code == 200
        assert client.get(f"/api/docs/{doc['ID']}/images/shot").status_code == 404
        # маркер в тексте остаётся (модуль Documentation behaves так же)
        assert "[[img:shot]]" in client.get(f"/api/docs/{doc['ID']}").json()["Content"]

    def test_delete_missing_404(self, client, doc):
        assert client.delete(f"/api/docs/{doc['ID']}/images/nope", headers=XRW).status_code == 404


class TestMaxAllowedPacket:
    def test_warning_when_limit_exceeds_packet(self, prepared_schema, monkeypatch):
        """Лимит больше @@max_allowed_packet — предупреждение в журнале."""
        import logging

        cfg = make_test_config()
        app_db.reset_engine(cfg)
        records: list[str] = []

        class Capture(logging.Handler):
            def emit(self, record):
                records.append(record.getMessage())

        handler = Capture()
        logger = logging.getLogger("uvicorn.error")
        logger.addHandler(handler)
        try:

            row = app_db.fetchone("SELECT @@max_allowed_packet AS packet")
            # подмена: лимит больше пакета сервера
            monkeypatch.setattr(cfg, "limits_max_image_mb", (row["packet"] // (1024 * 1024)) + 1)
            client = TestClient(create_app(cfg), base_url="http://127.0.0.1")  # запуск startup
            with client:
                pass
            assert any("max_allowed_packet" in message for message in records)
        finally:
            logger.removeHandler(handler)
            app_db.reset_engine(None)


class TestMarkerRules:
    def test_marker_already_present_not_duplicated(self, client, doc):
        """Маркер уже есть в тексте — повторная загрузка его не дублирует."""
        marker_doc = client.put(
            f"/api/docs/{doc['ID']}", headers=XRW,
            json={
                "Kind": "user", "Section": "Обзор", "Title": "Статья со скриншотами",
                "Content": "# Статья\n\nТекст с [[img:shot]].", "SortOrder": 0,
                "BaseRevID": doc["Revision"]["ID"],
            },
        ).json()
        assert marker_doc["Revision"]["RevNo"] == 2
        response = upload(client, doc["ID"], "shot.png", PNG_1PX)
        assert response.status_code == 200
        content = client.get(f"/api/docs/{doc['ID']}").json()["Content"]
        assert content.count("[[img:shot]]") == 1

    def test_marker_in_empty_content(self, client):
        """Пустой текст статьи: маркер становится всем содержимым."""
        response = client.post("/api/docs", headers=XRW, json={
            "ProgramID": 1, "Kind": "user", "Section": "Обзор",
            "Title": "Пустая статья", "Slug": "img/empty", "Content": "",
        })
        doc_id = response.json()["ID"]
        upload(client, doc_id, "shot.png", PNG_1PX)
        assert client.get(f"/api/docs/{doc_id}").json()["Content"] == "[[img:shot]]"

    def test_append_marker_for_missing_doc(self, prepared_schema):
        """Дописывание маркера в несуществующую статью — тихо без ошибки."""
        from app.api.images import _append_marker

        _append_marker(999, "shot")  # не поднимает исключение


class TestGetImageEdgeCases:
    def test_str_data_encoded(self, client, doc, monkeypatch):
        """Данные изображения строкой — перекодируются в байты."""
        from app.api import images as images_api

        upload(client, doc["ID"], "shot.png", PNG_1PX)
        row = {"MimeType": "image/png", "Data": PNG_1PX.decode("latin-1")}
        monkeypatch.setattr(images_api, "fetchone", lambda *a, **k: row)
        response = client.get(f"/api/docs/{doc['ID']}/images/shot")
        assert response.status_code == 200
        assert response.content == PNG_1PX

    def test_list_missing_doc_404(self, client):
        assert client.get("/api/docs/999/images").status_code == 404


class TestCheckImageLimitBranches:
    def test_unavailable_database_is_silent(self):
        """База недоступна — проверка пропускается без предупреждения."""
        from app.server import _check_image_limit

        app_db.reset_engine(None)  # движок не инициализирован
        _check_image_limit(make_test_config())  # не поднимает исключение

    def test_no_packet_row_is_silent(self, prepared_schema, monkeypatch):
        from app import server as server_module
        from app.server import _check_image_limit

        monkeypatch.setattr(server_module, "fetchone", lambda *a, **k: None)
        _check_image_limit(make_test_config())  # не поднимает исключение
