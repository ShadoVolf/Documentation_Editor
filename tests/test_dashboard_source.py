"""Модуль обмена Documentation Editor → DashBoard (шаг 10.2).

`DocumentationSource` (integrations/dashboard/documentation_source.py) —
те же функции, что Documentation/db.py в DashBoard (list_docs,
get_doc, get_image), но статьи выбираются по программе и виду. Проверка
идёт на тестовой базе; API by-file проверяется здесь же.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import db as app_db
from app.server import create_app
from tests.conftest import make_test_config, seed_programs

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from integrations.dashboard.documentation_source import DocumentationSource  # noqa: E402

XRW = {"X-Requested-With": "XMLHttpRequest"}


def add_doc(program_id: int, slug: str, title: str, content: str,
            kind: str = "user", section: str = "Общее") -> int:
    result = app_db.execute(
        "INSERT INTO `documentation` (`ProgramID`, `Kind`, `Section`, `Title`, "
        "`Slug`, `Content`, `CreatedBy`) "
        "VALUES (:pid, :kind, :section, :title, :slug, :content, 'Автор теста')",
        pid=program_id, kind=kind, section=section, title=title,
        slug=slug, content=content,
    )
    return int(result.lastrowid)


@pytest.fixture
def source(prepared_schema):
    cfg = make_test_config()
    module = DocumentationSource(
        cfg.db_host, cfg.db_port, cfg.db_name, cfg.db_user, cfg.db_password
    )
    yield module
    module.close()


class TestDocumentationSource:
    def test_find_program_by_file(self, source, prepared_schema):
        program_id, other_id = seed_programs(prepared_schema, [
            {"name": "Программа пример", "file": "example.exe", "note": ""},
            {"name": "Другая программа", "file": "other.exe", "note": ""},
        ])
        found = source.find_program_by_file("example.exe")
        assert found["ID"] == program_id
        assert found["Name"] == "Программа пример"
        assert source.find_program_by_file("nope.exe") is None

    def test_list_docs_does_not_mix_programs(self, source, prepared_schema):
        program_id, other_id = seed_programs(prepared_schema, [
            {"name": "Программа пример", "file": "example.exe", "note": ""},
            {"name": "Другая программа", "file": "other.exe", "note": ""},
        ])
        add_doc(0, "common", "Общая заметка", "Общий текст.")
        add_doc(program_id, "own", "Своя статья", "Текст программы.")
        add_doc(other_id, "other", "Чужая статья", "Чужой текст.")
        add_doc(program_id, "tech", "Техническая", "Текст.", kind="tech")

        # программа + общие статьи, только пользовательский вид
        titles = [row["Title"] for row in source.list_docs(program_id)]
        assert titles == ["Общая заметка", "Своя статья"]
        # вид задаётся параметром
        titles_tech = [row["Title"] for row in source.list_docs(program_id, kind="tech")]
        assert titles_tech == ["Техническая"]
        # поиск как в Documentation.db.list_docs
        found = [row["Title"] for row in source.list_docs(program_id, search="программ")]
        assert found == ["Своя статья"]
        # чужая программа не попадает в список
        assert "Чужая статья" not in titles

    def test_get_doc_and_slug_and_image(self, source, prepared_schema):
        program_id = seed_programs(prepared_schema, [
            {"name": "Программа пример", "file": "example.exe", "note": ""},
        ])[0]
        doc_id = add_doc(program_id, "guide", "Руководство", "Текст руководства.")
        app_db.execute(
            "INSERT INTO `documentation_image` (`DocID`, `Placeholder`, `MimeType`, "
            "`Caption`, `Data`) VALUES (:doc, 'рис', 'image/png', 'Подпись', :data)",
            doc=doc_id, data=b"\x89PNG\r\n\x1a\nimage-bytes",
        )
        doc = source.get_doc(doc_id)
        assert doc["Title"] == "Руководство"
        by_slug = source.get_doc_by_slug(program_id, "user", "guide")
        assert by_slug["ID"] == doc_id
        assert source.get_doc_by_slug(program_id, "tech", "guide") is None
        image = source.get_image(doc_id, "рис")
        assert image["Caption"] == "Подпись" and image["Data"] == b"\x89PNG\r\n\x1a\nimage-bytes"

    def test_urls(self, source):
        assert source.editor_url(5, "user", 12) == (
            "http://127.0.0.1:8097/#program=5&kind=user&doc=12")
        assert source.editor_url(5, "tech") == "http://127.0.0.1:8097/#program=5&kind=tech"
        assert source.embed_url(5, "user") == "http://127.0.0.1:8097/embed.html?program=5&kind=user"


class TestByFileApi:
    @pytest.fixture
    def client(self, prepared_schema):
        cfg = make_test_config()
        app_db.reset_engine(cfg)
        try:
            yield TestClient(create_app(cfg), base_url="http://127.0.0.1",
                             headers=XRW)
        finally:
            app_db.reset_engine(None)

    def test_program_by_file(self, client, prepared_schema):
        program_id = seed_programs(prepared_schema, [
            {"name": "Программа пример", "file": "example.exe", "note": "Заметка"},
        ])[0]
        response = client.get("/api/programs/by-file/example.exe")
        assert response.status_code == 200
        payload = response.json()
        assert payload["ID"] == program_id
        assert payload["Name"] == "Программа пример"
        assert payload["File"] == "example.exe"
        assert client.get("/api/programs/by-file/nope.exe").status_code == 404
        # существующий маршрут карточки не задет
        assert client.get(f"/api/programs/{program_id}").status_code == 200
