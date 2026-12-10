"""Тесты API программ на тестовой базе (шаг 2.1).

Критерии готовности шага: список соответствует `programs_type` вместе
с программами без документации, кириллица в Name и Note выводится
корректно, несуществующий ID даёт ответ 404.
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app import db as app_db
from app.server import create_app
from tests.conftest import make_test_config, seed_changes, seed_programs


@pytest.fixture
def client(prepared_schema):
    """Клиент API, подключённый к тестовой базе."""
    cfg = make_test_config()
    app_db.reset_engine(cfg)
    try:
        yield TestClient(create_app(cfg), base_url="http://127.0.0.1")
    finally:
        app_db.reset_engine(None)


def add_doc(program_id: int, slug: str = "overview", kind: str = "user") -> None:
    """Вставить статью, привязанную к программе (общую — при program_id=0)."""
    app_db.execute(
        "INSERT INTO `documentation` (`ProgramID`, `Kind`, `Section`, "
        "`Title`, `Slug`, `Content`) "
        "VALUES (:pid, :kind, 'Общее', 'Статья', :slug, 'Текст статьи')",
        pid=program_id, kind=kind, slug=slug,
    )


class TestProgramsList:
    def test_empty_list(self, client):
        response = client.get("/api/programs")
        assert response.status_code == 200
        assert response.json() == []

    def test_list_matches_programs_type_with_counts(self, client, prepared_schema):
        ids = seed_programs(
            prepared_schema,
            [
                {"name": "Редактор спецификаций", "file": "spec.exe", "note": "Чтение и правка"},
                {"name": "Анализ генераторов", "file": "gen.exe", "note": None},
            ],
        )
        add_doc(ids[0])
        add_doc(ids[0], slug="fields")
        add_doc(ids[1], kind="tech", slug="algorithms")
        seed_changes(prepared_schema, ids[0], ["Добавлен быстрый режим", "Исправлена печать"])

        response = client.get("/api/programs")
        assert response.status_code == 200
        programs = response.json()
        assert [p["Name"] for p in programs] == ["Анализ генераторов", "Редактор спецификаций"]

        spec = programs[1]
        assert spec["ID"] == ids[0]
        assert spec["File"] == "spec.exe"
        assert spec["Note"] == "Чтение и правка"
        assert spec["DocCount"] == 2
        assert spec["ChangeCount"] == 2

        gen = programs[0]
        assert gen["ID"] == ids[1]
        assert gen["Note"] is None
        assert gen["DocCount"] == 1
        assert gen["ChangeCount"] == 0

    def test_program_without_docs_and_changes_included(self, client, prepared_schema):
        (program_id,) = seed_programs(
            prepared_schema, [{"name": "Одинокая программа", "file": None, "note": None}]
        )
        response = client.get("/api/programs")
        assert response.status_code == 200
        programs = response.json()
        assert len(programs) == 1
        assert programs[0]["ID"] == program_id
        assert programs[0]["DocCount"] == 0
        assert programs[0]["ChangeCount"] == 0

    def test_general_docs_not_counted_for_programs(self, client, prepared_schema):
        (program_id,) = seed_programs(
            prepared_schema, [{"name": "Программа", "file": None, "note": None}]
        )
        add_doc(0, slug="general-article")  # общая статья: ProgramID = 0
        response = client.get("/api/programs")
        assert response.json()[0]["DocCount"] == 0

    def test_cyrillic_names_and_notes(self, client, prepared_schema):
        # Имя не длиннее 30 символов: столбец Name в рабочей базе — CHAR(30),
        # более длинное значение сервер строгого режима отклоняет (ошибка 1406).
        # В Note только символы cp1251: тире U+2212 в этой кодировке нет,
        # поэтому длинное тире U+2013 (раздел 7.5 плана).
        (program_id,) = seed_programs(
            prepared_schema,
            [{"name": "Редактор температурных точек", "file": None, "note": "Температурные точки «–30…60»"}],
        )
        data = client.get("/api/programs").json()[0]
        assert data["Name"] == "Редактор температурных точек"
        assert data["Note"] == "Температурные точки «–30…60»"
        assert data["ID"] == program_id

    @pytest.mark.parametrize("raw_name", ["", None, "   "])
    def test_missing_name_shown_as_program_number(self, client, prepared_schema, raw_name):
        with prepared_schema.connect() as conn:
            result = conn.execute(
                text("INSERT INTO `programs_type` (`Name`, `File`, `Note`) VALUES (:n, NULL, NULL)"),
                {"n": raw_name},
            )
            conn.commit()
            program_id = result.lastrowid
        programs = client.get("/api/programs").json()
        assert programs[0]["Name"] == f"Программа №{program_id}"

    def test_duplicate_names_both_listed(self, client, prepared_schema):
        ids = seed_programs(
            prepared_schema,
            [
                {"name": "Одно имя", "file": None, "note": None},
                {"name": "Одно имя", "file": None, "note": None},
            ],
        )
        programs = client.get("/api/programs").json()
        assert len(programs) == 2
        assert {p["ID"] for p in programs} == set(ids)
        assert all(p["Name"] == "Одно имя" for p in programs)


class TestProgramCard:
    def test_card_fields_and_history(self, client, prepared_schema):
        (program_id,) = seed_programs(
            prepared_schema, [{"name": "Редактор спецификаций", "file": "spec.exe", "note": "Заметка"}]
        )
        add_doc(program_id)
        seed_changes(prepared_schema, program_id, ["Запись истории"])
        with prepared_schema.connect() as conn:
            conn.execute(
                text("UPDATE `programs_type` SET `History` = :h WHERE `ID` = :i"),
                {"h": "История правок программы", "i": program_id},
            )
            conn.commit()

        response = client.get(f"/api/programs/{program_id}")
        assert response.status_code == 200
        card = response.json()
        assert card["ID"] == program_id
        assert card["Name"] == "Редактор спецификаций"
        assert card["File"] == "spec.exe"
        assert card["Note"] == "Заметка"
        assert card["History"] == "История правок программы"
        assert card["DocCount"] == 1
        assert card["ChangeCount"] == 1

    @pytest.mark.parametrize("program_id", [0, 99999, -1])
    def test_missing_program_returns_404(self, client, program_id):
        response = client.get(f"/api/programs/{program_id}")
        assert response.status_code == 404
        assert response.json()["detail"] == "Программа не найдена."

    def test_invalid_id_is_validation_error(self, client):
        response = client.get("/api/programs/not-a-number")
        assert response.status_code == 422
