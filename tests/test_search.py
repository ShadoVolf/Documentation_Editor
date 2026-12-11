"""Полнотекстовый поиск по документации (шаг 10.1).

Все слова запроса должны встретиться в заголовке, разделе или тексте;
для слов от шести букв допускается совпадение по основе. Вхождение в
заголовок весит больше раздела, раздел — больше текста.
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app import db as app_db
from app.server import create_app
from app.services import search as search_service
from tests.conftest import make_test_config, seed_programs

XRW = {"X-Requested-With": "XMLHttpRequest"}


@pytest.fixture
def client(prepared_schema):
    cfg = make_test_config()
    app_db.reset_engine(cfg)
    try:
        yield TestClient(create_app(cfg), base_url="http://127.0.0.1", headers=XRW)
    finally:
        app_db.reset_engine(None)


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
def program_id(prepared_schema):
    return seed_programs(prepared_schema, [
        {"name": "Программа пример", "file": "example.exe", "note": ""},
    ])[0]


class TestSearchUnit:
    def test_stem_and_words(self):
        assert search_service._words("Привет, Мир!") == ["привет", "мир"]
        assert search_service._stem("запускать") == "запуска"
        assert search_service._stem("дом") == "дом"      # короткое не меняется
        # одинаковые основы слов от шести букв
        assert search_service._same_basis("настройка", "настройке")
        assert not search_service._same_basis("частота", "частот")
        assert not search_service._same_basis("дом", "дома")

    def test_snippet_highlights_position(self):
        text = "# Раздел\n\n" + "слово " * 20 + "ИСКОМОЕ " + "хвост " * 30
        snippet = search_service._snippet(text, ["искомое"])
        assert "ИСКОМОЕ" in snippet
        assert snippet.startswith("…") or snippet.endswith("…")


class TestSearchApi:
    def test_all_words_must_match(self, client, program_id):
        add_doc(program_id, "one", "Первая статья",
                "Настройка модема описана здесь. Подробно.")
        add_doc(program_id, "two", "Вторая статья",
                "Только настройка, остальное позже.")
        response = client.get("/api/search", params={"q": "настройка модема"})
        assert response.status_code == 200
        results = response.json()["results"]
        assert [item["Title"] for item in results] == ["Первая статья"]
        assert "Настройка модема" in results[0]["Snippet"]

    def test_ranking_title_over_text(self, client, program_id):
        add_doc(program_id, "in-title", "Сервер приложения",
                "Обычный текст статьи.")
        add_doc(program_id, "in-text", "Заметки инженера",
                "Поднят сервер приложения на новом стенде.")
        results = client.get("/api/search", params={"q": "сервер"}).json()["results"]
        assert [item["Title"] for item in results] == ["Сервер приложения", "Заметки инженера"]

    def test_stem_match_for_long_words(self, client, program_id):
        add_doc(program_id, "stem", "Измерения",
                "Прибор измеряет напряжение и ток.")
        # слово «измерениями» в статье отсутствует — совпадение по основе
        results = client.get("/api/search", params={"q": "измеряет"}).json()["results"]
        assert [item["Title"] for item in results] == ["Измерения"]

    def test_program_and_kind_filters(self, client, prepared_schema, program_id):
        other = seed_programs(prepared_schema, [
            {"name": "Другая программа", "file": "other.exe", "note": ""},
        ])[0]
        shared = add_doc(0, "common", "Общая заметка", "Общий привод прибора.")
        add_doc(program_id, "user-doc", "Пользовательская заметка", "Привод прибора.")
        add_doc(program_id, "tech-doc", "Техническая заметка", "Привод прибора.", kind="tech")
        add_doc(other, "other-doc", "Чужая заметка", "Привод прибора.")

        everything = client.get("/api/search", params={"q": "привод"}).json()["results"]
        assert len(everything) == 4

        by_program = client.get(
            "/api/search", params={"q": "привод", "program_id": program_id}
        ).json()["results"]
        # программа + общие статьи, как в дереве
        assert sorted(item["Title"] for item in by_program) == [
            "Общая заметка", "Пользовательская заметка", "Техническая заметка"]

        by_kind = client.get(
            "/api/search", params={"q": "привод", "program_id": program_id, "kind": "user"}
        ).json()["results"]
        assert sorted(item["Title"] for item in by_kind) == [
            "Общая заметка", "Пользовательская заметка"]

        shared_only = client.get(
            "/api/search", params={"q": "привод", "program_id": 0}
        ).json()["results"]
        assert [item["ID"] for item in shared_only] == [shared]

    def test_errors_and_empty(self, client, program_id):
        assert client.get("/api/search").json()["detail"] == "Введите слово для поиска."
        assert client.get("/api/search", params={"q": "прибор", "kind": "both"}).status_code == 400
        assert client.get("/api/search", params={"q": "ноутбук"}).json()["results"] == []

    def test_limit(self, client, program_id):
        for number in range(5):
            add_doc(program_id, f"doc{number}", f"Статья {number}",
                    "Содержит искомое слово.")
        results = client.get(
            "/api/search", params={"q": "искомое", "limit": 2}).json()["results"]
        assert len(results) == 2

    def test_marks_not_searched_in_text(self, client, program_id):
        """Разметка не мешает: слова ищутся по тексту без разметки."""
        add_doc(program_id, "markup", "Сборка стенда",
                "## Сборка\n\n- подготовить **фундамент**\n\n```bash\nmake all\n```")
        results = client.get("/api/search", params={"q": "фундамент"}).json()["results"]
        assert [item["Title"] for item in results] == ["Сборка стенда"]
        assert "фундамент" in results[0]["Snippet"]
