"""Тесты API статей на тестовой базе (шаги 2.2 и 2.4).

Критерии готовности шага 2.2: дерево строится по ответу GET /api/docs,
поиск находит статью по слову из текста, несуществующий ID — 404.
Критерии шага 2.4: повтор Slug — 409, конфликт ревизии — 409 без
перезаписи текста, тесты покрывают создание, изменение и удаление.
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app import db as app_db
from app.server import create_app
from app.services import docs as docs_service
from app.services.docs import DocConflictError
from tests.conftest import make_test_config

XRW = {"X-Requested-With": "XMLHttpRequest"}


@pytest.fixture
def client(prepared_schema):
    """Клиент API, подключённый к тестовой базе."""
    cfg = make_test_config()
    app_db.reset_engine(cfg)
    try:
        yield TestClient(create_app(cfg), base_url="http://127.0.0.1")
    finally:
        app_db.reset_engine(None)
        docs_service.on_doc_saved.clear()


def create_doc(client, **overrides) -> dict:
    """Создать статью через API и вернуть ответ."""
    payload = {
        "ProgramID": 1,
        "Kind": "user",
        "Section": "Редактор спецификаций",
        "Title": "Обзор и запуск",
        "Slug": "spec_editor/overview",
        "Content": "# Обзор и запуск\n\nКак открыть программу.",
        "SortOrder": 0,
    }
    payload.update(overrides)
    response = client.post("/api/docs", headers=XRW, json=payload)
    assert response.status_code == 200, response.text
    return response.json()


class TestListDocs:
    def test_fields_and_sorting(self, client):
        create_doc(client, Slug="b", Section="Второй", SortOrder=1, Title="Б")
        create_doc(client, Slug="a", Section="Первый", SortOrder=2, Title="А")
        create_doc(client, Slug="z", Section="Первый", SortOrder=1, Title="В")
        response = client.get("/api/docs")
        assert response.status_code == 200
        docs = response.json()["docs"]
        assert [(d["Section"], d["SortOrder"], d["Title"]) for d in docs] == [
            ("Второй", 1, "Б"),
            ("Первый", 1, "В"),
            ("Первый", 2, "А"),
        ]
        for doc in docs:
            assert set(doc) == {
                "ID", "ProgramID", "Kind", "Section", "Title",
                "Slug", "SortOrder", "UpdatedAt",
            }

    def test_program_filter_includes_common_docs(self, client):
        create_doc(client, ProgramID=1, Slug="p1")
        create_doc(client, ProgramID=2, Slug="p2")
        create_doc(client, ProgramID=0, Slug="common")
        docs = client.get("/api/docs?program_id=1").json()["docs"]
        assert sorted(d["Slug"] for d in docs) == ["common", "p1"]
        # program_id=0 — только общие статьи
        docs = client.get("/api/docs?program_id=0").json()["docs"]
        assert [d["Slug"] for d in docs] == ["common"]
        # без параметра — все статьи
        docs = client.get("/api/docs").json()["docs"]
        assert len(docs) == 3

    def test_kind_filter(self, client):
        create_doc(client, Kind="user", Slug="u")
        create_doc(client, Kind="tech", Slug="t")
        docs = client.get("/api/docs?kind=tech").json()["docs"]
        assert [d["Slug"] for d in docs] == ["t"]
        response = client.get("/api/docs?kind=other")
        assert response.status_code == 400

    def test_search_by_content_and_section(self, client):
        create_doc(client, Title="Обзор", Slug="a", Content="Резонатор держит частоту")
        create_doc(client, Title="Печать", Slug="b", Content="Печатаем спецификацию")
        create_doc(client, Title="Настройки", Slug="c", Content="Обзор параметров", Section="Обзор")
        # слово из текста
        docs = client.get("/api/docs?q=резонатор").json()["docs"]
        assert [d["Slug"] for d in docs] == ["a"]
        # слово из названия
        docs = client.get("/api/docs?q=печать").json()["docs"]
        assert [d["Slug"] for d in docs] == ["b"]
        # слово из раздела
        docs = client.get("/api/docs?q=обзор").json()["docs"]
        assert sorted(d["Slug"] for d in docs) == ["a", "c"]

    def test_search_escapes_like_wildcards(self, client):
        create_doc(client, Slug="w", Title="Скидка 100%", Content="Итог: 100_процентов")
        create_doc(client, Slug="x", Title="Другая статья", Content="Другой текст")
        docs = client.get("/api/docs?q=100%25").json()["docs"]  # % в query-строке
        assert [d["Slug"] for d in docs] == ["w"]
        docs = client.get("/api/docs?q=100_п").json()["docs"]
        assert [d["Slug"] for d in docs] == ["w"]

    def test_empty_list(self, client):
        assert client.get("/api/docs").json() == {"docs": []}


class TestGetDoc:
    def test_card_with_revision_and_images(self, client):
        created = create_doc(client)
        doc_id = created["ID"]
        response = client.get(f"/api/docs/{doc_id}")
        assert response.status_code == 200
        card = response.json()
        assert card["Title"] == "Обзор и запуск"
        assert card["Slug"] == "spec_editor/overview"
        assert card["CreatedBy"] == "unknown"
        assert card["Images"] == []
        assert card["Revision"]["RevNo"] == 1
        assert card["Source"] is None

    def test_missing_doc_returns_404(self, client):
        for bad in (0, 99999, -1):
            response = client.get(f"/api/docs/{bad}")
            assert response.status_code == 404


class TestCreateDoc:
    def test_first_revision_created(self, client):
        created = create_doc(client)
        revisions = client.get(f"/api/docs/{created['ID']}/revisions").json()["revisions"]
        assert [r["RevNo"] for r in revisions] == [1]
        assert revisions[0]["Comment"] == "Создание статьи"

    def test_duplicate_slug_same_program_and_kind_409(self, client):
        create_doc(client)
        response = client.post("/api/docs", headers=XRW, json={
            "ProgramID": 1, "Kind": "user", "Section": "Общее",
            "Title": "Другая", "Slug": "spec_editor/overview",
        })
        assert response.status_code == 409

    def test_same_slug_other_program_or_kind_ok(self, client):
        create_doc(client)
        other_program = create_doc(client, ProgramID=2)
        other_kind = create_doc(client, Kind="tech")
        assert other_program["ID"] != other_kind["ID"]
        assert len(client.get("/api/docs").json()["docs"]) == 3

    @pytest.mark.parametrize("field,payload,message_part", [
        ("Title", {"Title": "  "}, "Заголовок"),
        ("Title", {"Title": None}, "Заголовок"),
        ("Slug", {"Slug": ""}, "Slug"),
        ("Slug", {"Slug": "Путь/Кириллицей"}, "Slug"),
        ("Slug", {"Slug": "Upper_Case"}, "Slug"),
        ("Kind", {"Kind": "other"}, "Вид"),
    ])
    def test_validation_400_with_field(self, client, field, payload, message_part):
        body = {
            "ProgramID": 1, "Kind": "user", "Section": "Общее",
            "Title": "Заголовок", "Slug": "ok_slug", "Content": "текст",
        }
        body.update(payload)
        response = client.post("/api/docs", headers=XRW, json=body)
        assert response.status_code == 400
        assert response.json()["field"] == field
        assert message_part in response.json()["detail"]

    def test_default_section_and_kind(self, client):
        created = create_doc(client, Section="  ", Kind="user")
        assert created["Section"] == "Общее"

    def test_user_from_config(self, client):
        created = create_doc(client)
        assert created["CreatedBy"] == "unknown"
        assert created["UpdatedBy"] == "unknown"


class TestUpdateDoc:
    def test_save_creates_next_revision(self, client):
        created = create_doc(client)
        doc_id = created["ID"]
        base = created["Revision"]["ID"]
        response = client.put(f"/api/docs/{doc_id}", headers=XRW, json={
            "Kind": "user", "Section": "Новый раздел", "Title": "Новое название",
            "Content": "новый текст", "SortOrder": 5, "BaseRevID": base,
        })
        assert response.status_code == 200
        assert response.json()["Revision"]["RevNo"] == 2
        revisions = client.get(f"/api/docs/{doc_id}/revisions").json()["revisions"]
        assert [r["RevNo"] for r in revisions] == [2, 1]

    def test_conflict_does_not_overwrite(self, client):
        created = create_doc(client)
        doc_id = created["ID"]
        # другой пользователь сохранил новую ревизию
        client.put(f"/api/docs/{doc_id}", headers=XRW, json={
            "Kind": "user", "Section": "Общее", "Title": "Чужая правка",
            "Content": "чужой текст", "SortOrder": 0, "BaseRevID": created["Revision"]["ID"],
        })
        # пользователь сохраняет со своей устаревшей базой
        response = client.put(f"/api/docs/{doc_id}", headers=XRW, json={
            "Kind": "user", "Section": "Общее", "Title": "Моя правка",
            "Content": "мой текст", "SortOrder": 0, "BaseRevID": created["Revision"]["ID"],
        })
        assert response.status_code == 409
        body = response.json()
        assert "изменена другим" in body["detail"]
        # данные для сравнения версий
        assert body["conflict"]["current"]["RevNo"] == 2
        assert body["conflict"]["current"]["Content"] == "чужой текст"
        assert body["conflict"]["base"]["RevNo"] == 1
        # текст не перезаписан
        assert client.get(f"/api/docs/{doc_id}").json()["Title"] == "Чужая правка"

    def test_save_over_current_after_conflict(self, client):
        # «Сохранить мою версию поверх текущей»: base_rev_id — текущая ревизия
        created = create_doc(client)
        doc_id = created["ID"]
        first = created["Revision"]["ID"]
        other = client.put(f"/api/docs/{doc_id}", headers=XRW, json={
            "Kind": "user", "Section": "Общее", "Title": "Чужая правка",
            "Content": "чужой текст", "SortOrder": 0, "BaseRevID": first,
        }).json()["Revision"]["ID"]
        mine = client.put(f"/api/docs/{doc_id}", headers=XRW, json={
            "Kind": "user", "Section": "Общее", "Title": "Моя правка",
            "Content": "мой текст", "SortOrder": 0, "BaseRevID": other,
        })
        assert mine.status_code == 200
        assert mine.json()["Revision"]["RevNo"] == 3
        assert client.get(f"/api/docs/{doc_id}").json()["Title"] == "Моя правка"

    def test_slug_change_rejected(self, client):
        created = create_doc(client)
        response = client.put(f"/api/docs/{created['ID']}", headers=XRW, json={
            "Kind": "user", "Section": "Общее", "Title": "Название",
            "Slug": "other/slug", "Content": "текст", "SortOrder": 0,
            "BaseRevID": created["Revision"]["ID"],
        })
        assert response.status_code == 400
        assert response.json()["field"] == "Slug"

    def test_missing_doc_404(self, client):
        response = client.put("/api/docs/999", headers=XRW, json={
            "Kind": "user", "Section": "Общее", "Title": "Название",
            "Content": "текст", "SortOrder": 0, "BaseRevID": 1,
        })
        assert response.status_code == 404

    def test_on_doc_saved_notified(self, client):
        events: list[tuple[int, dict | None, dict]] = []
        docs_service.on_doc_saved.append(
            lambda doc_id, prev, new: events.append((doc_id, prev, new))
        )
        created = create_doc(client)
        assert len(events) == 1
        assert events[0][0] == created["ID"]
        assert events[0][1] is None  # новая статья
        assert events[0][2]["RevNo"] == 1
        client.put(f"/api/docs/{created['ID']}", headers=XRW, json={
            "Kind": "user", "Section": "Общее", "Title": "Правка",
            "Content": "текст", "SortOrder": 0, "BaseRevID": created["Revision"]["ID"],
        })
        assert len(events) == 2
        assert events[1][1]["RevNo"] == 1
        assert events[1][2]["RevNo"] == 2


class TestDeleteDoc:
    def test_delete_cascades_revisions_and_images(self, client):
        created = create_doc(client, Content="текст с [[img:shot]]")
        doc_id = created["ID"]
        app_db.execute(
            "INSERT INTO `documentation_image` (`DocID`, `Placeholder`, `Data`) "
            "VALUES (:doc, 'shot', :data)",
            doc=doc_id, data=b"\x89PNG\r\n\x1a\n",
        )
        assert client.delete(f"/api/docs/{doc_id}", headers=XRW).status_code == 200
        assert client.get(f"/api/docs/{doc_id}").status_code == 404
        assert docs_service.list_revisions(doc_id) == []
        assert docs_service.list_images(doc_id) == []

    def test_delete_missing_404(self, client):
        assert client.delete("/api/docs/999", headers=XRW).status_code == 404


class TestSecurity:
    def test_write_without_header_403(self, client):
        response = client.post("/api/docs", json={
            "ProgramID": 1, "Kind": "user", "Title": "Заголовок", "Slug": "x",
        })
        assert response.status_code == 403

    def test_read_without_header_ok(self, client):
        assert client.get("/api/docs").status_code == 200


class TestExtraCoverage:
    """Дополнительные ветви: источник GitHub, длины полей, конфликты."""

    def test_card_with_github_source(self, client):
        """Источник GitHub показывается в карточке, если статья импортирована."""
        created = create_doc(client, Content="статья из GitHub")
        app_db.execute(
            "UPDATE `documentation` SET `SourceRepo` = :repo, `SourcePath` = :path, "
            "`SourceSha` = :sha WHERE `ID` = :id",
            repo="owner/repo", path="docs/one.md", sha="a" * 40, id=created["ID"],
        )
        card = client.get(f"/api/docs/{created['ID']}").json()
        assert card["Source"] == {
            "Repo": "owner/repo", "Path": "docs/one.md",
            "Sha": "a" * 40, "SyncedAt": None,
        }

    def test_put_with_unknown_base_revision(self, client):
        """base_rev_id указывает на несуществующую ревизию: конфликт без base."""
        created = create_doc(client)
        response = client.put(f"/api/docs/{created['ID']}", headers=XRW, json={
            "Kind": "user", "Section": "Общее", "Title": "Правка",
            "Content": "текст", "SortOrder": 0, "BaseRevID": 999,
        })
        assert response.status_code == 409
        assert response.json()["conflict"]["base"] is None
        assert response.json()["conflict"]["current"]["RevNo"] == 1

    def test_put_conflict_without_conflict_data(self, client, monkeypatch):
        """DocConflictError без данных сравнения — 409 без поля conflict."""
        from app.services.docs import DocConflictError

        created = create_doc(client)

        def failing(*args, **kwargs):
            raise DocConflictError("Статья не найдена.")

        monkeypatch.setattr(docs_service, "update_doc", failing)
        response = client.put(f"/api/docs/{created['ID']}", headers=XRW, json={
            "Kind": "user", "Section": "Общее", "Title": "Правка",
            "Content": "текст", "SortOrder": 0, "BaseRevID": created["Revision"]["ID"],
        })
        assert response.status_code == 409
        assert response.json()["conflict"] is None

    def test_move_between_kinds(self, client):
        """Перенос статьи в другой вид: PUT с другим Kind переносит
        статью (кнопка «Перенести…»), ревизия записывается в историю."""
        created = create_doc(client, Slug="move/me", Kind="tech", Title="Переносимая")
        response = client.put(f"/api/docs/{created['ID']}", headers=XRW, json={
            "Kind": "user", "Section": "Общее", "Title": "Переносимая",
            "Content": "текст", "SortOrder": 0, "BaseRevID": created["Revision"]["ID"],
        })
        assert response.status_code == 200, response.text
        card = response.json()
        assert card["Kind"] == "user"
        assert card["Revision"]["RevNo"] == 2          # перенос — в истории
        # статья одна и теперь пользовательская
        kinds = [doc["Kind"] for doc in client.get("/api/docs").json()["docs"]
                 if doc["Slug"] == "move/me"]
        assert kinds == ["user"]

    def test_kind_change_conflict_409(self, client):
        """Смена вида документации на занятый Slug — 409, текст не меняется."""
        create_doc(client, Slug="dup/slug", Kind="user", Title="Пользовательская")
        tech = create_doc(client, Slug="dup/slug", Kind="tech", Title="Техническая")
        response = client.put(f"/api/docs/{tech['ID']}", headers=XRW, json={
            "Kind": "user", "Section": "Общее", "Title": "Конфликт вида",
            "Content": "текст", "SortOrder": 0, "BaseRevID": tech["Revision"]["ID"],
        })
        assert response.status_code == 409
        assert "уже существует" in response.json()["detail"]
        assert client.get(f"/api/docs/{tech['ID']}").json()["Kind"] == "tech"

    @pytest.mark.parametrize("field,payload", [
        ("Title", {"Title": "д" * 256}),
        ("Slug", {"Slug": "a" * 151}),
        ("Section", {"Section": "с" * 101}),
        ("ProgramID", {"ProgramID": -1}),
    ])
    def test_length_and_range_validation(self, client, field, payload):
        body = {
            "ProgramID": 1, "Kind": "user", "Section": "Общее",
            "Title": "Заголовок", "Slug": "ok_slug",
        }
        body.update(payload)
        response = client.post("/api/docs", headers=XRW, json=body)
        assert response.status_code == 400
        assert response.json()["field"] == field

    def test_service_update_missing_doc_conflict(self):
        """Сервисный слой: правка несуществующей статьи — конфликт без данных."""
        with pytest.raises(DocConflictError) as info:
            docs_service.update_doc(
                999, kind="user", section="Общее", title="T",
                content=None, sort_order=0, user="u",
            )
        assert info.value.conflict is None

    def test_service_restore_missing_revision(self):
        with pytest.raises(DocConflictError, match="Ревизия не найдена"):
            docs_service.restore_revision(999, user="u")

    def test_put_validation_400(self, client):
        """Проверка полей работает и при сохранении существующей статьи."""
        created = create_doc(client)
        response = client.put(f"/api/docs/{created['ID']}", headers=XRW, json={
            "Kind": "user", "Section": "Общее", "Title": "  ",
            "Content": "текст", "SortOrder": 0, "BaseRevID": created["Revision"]["ID"],
        })
        assert response.status_code == 400
        assert response.json()["field"] == "Title"
