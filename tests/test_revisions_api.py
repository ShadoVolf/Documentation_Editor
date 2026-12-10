"""Тесты API ревизий на тестовой базе (шаг 2.3).

Критерии готовности: у новой статьи ровно одна ревизия; каждое
сохранение добавляет одну; сравнение возвращает только изменившиеся
блоки; восстановление создаёт новую ревизию и не меняет старые.
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app import db as app_db
from app.server import create_app
from app.services import docs as docs_service
from tests.conftest import make_test_config

XRW = {"X-Requested-With": "XMLHttpRequest"}


@pytest.fixture
def client(prepared_schema):
    cfg = make_test_config()
    app_db.reset_engine(cfg)
    try:
        yield TestClient(create_app(cfg), base_url="http://127.0.0.1")
    finally:
        app_db.reset_engine(None)
        docs_service.on_doc_saved.clear()


@pytest.fixture
def doc(client) -> dict:
    response = client.post("/api/docs", headers=XRW, json={
        "ProgramID": 1, "Kind": "user", "Section": "Обзор",
        "Title": "Статья", "Slug": "rev/one",
        "Content": "# Статья\n\nПервый абзац.\n\n- пункт один",
    })
    assert response.status_code == 200
    return response.json()


def save(client, doc_id: int, content: str, title: str = "Статья") -> dict:
    """Сохранить новую ревизию с текущей базой."""
    current = client.get(f"/api/docs/{doc_id}").json()["Revision"]["ID"]
    response = client.put(f"/api/docs/{doc_id}", headers=XRW, json={
        "Kind": "user", "Section": "Обзор", "Title": title,
        "Content": content, "SortOrder": 0, "BaseRevID": current,
    })
    assert response.status_code == 200, response.text
    return response.json()


class TestRevisionList:
    def test_new_doc_has_single_revision(self, client, doc):
        revisions = client.get(f"/api/docs/{doc['ID']}/revisions").json()["revisions"]
        assert [r["RevNo"] for r in revisions] == [1]
        assert revisions[0]["Origin"] == "edit"
        assert "Content" not in revisions[0]

    def test_saves_append_revisions(self, client, doc):
        save(client, doc["ID"], "вторая")
        save(client, doc["ID"], "третья")
        revisions = client.get(f"/api/docs/{doc['ID']}/revisions").json()["revisions"]
        assert [r["RevNo"] for r in revisions] == [3, 2, 1]

    def test_missing_doc_404(self, client):
        assert client.get("/api/docs/999/revisions").status_code == 404


class TestGetRevision:
    def test_revision_content(self, client, doc):
        revision_id = doc["Revision"]["ID"]
        response = client.get(f"/api/revisions/{revision_id}")
        assert response.status_code == 200
        assert response.json()["Content"] == "# Статья\n\nПервый абзац.\n\n- пункт один"
        assert response.json()["DocID"] == doc["ID"]

    def test_missing_revision_404(self, client):
        assert client.get("/api/revisions/999").status_code == 404


class TestDiff:
    def test_only_changed_blocks(self, client, doc):
        save(client, doc["ID"], "# Статья\n\nПервый абзац (исправлен).\n\n- пункт один\n\n- пункт два")
        response = client.get(f"/api/docs/{doc['ID']}/diff?from_rev=1&to_rev=2")
        assert response.status_code == 200
        body = response.json()
        assert (body["from"]["RevNo"], body["to"]["RevNo"]) == (1, 2)
        statuses = [(b["status"], b["kind"]) for b in body["blocks"]]
        assert ("changed", "paragraph") in statuses
        assert ("added", "list") in statuses
        # блоки «# Статья» и «- пункт один» не изменились — их нет в ответе
        texts = [b.get("old_text") or b.get("new_text") for b in body["blocks"]]
        assert "# Статья" not in texts
        assert "- пункт один" not in texts

    def test_missing_revision_404(self, client, doc):
        assert client.get(f"/api/docs/{doc['ID']}/diff?from_rev=1&to_rev=9").status_code == 404
        assert client.get("/api/docs/999/diff?from_rev=1&to_rev=2").status_code == 404


class TestRestore:
    def test_restore_creates_new_revision(self, client, doc):
        first_rev_id = doc["Revision"]["ID"]
        save(client, doc["ID"], "потерянный текст", title="Плохое название")
        response = client.post(f"/api/revisions/{first_rev_id}/restore", headers=XRW)
        assert response.status_code == 200
        new_rev = response.json()["revision"]
        assert new_rev["RevNo"] == 3
        assert new_rev["Origin"] == "restore"
        assert new_rev["Comment"] == "Восстановление ревизии №1"
        # статья вернулась к первой версии
        card = client.get(f"/api/docs/{doc['ID']}").json()
        assert card["Title"] == "Статья"
        assert card["Content"] == "# Статья\n\nПервый абзац.\n\n- пункт один"
        # старые ревизии не изменились
        revisions = client.get(f"/api/docs/{doc['ID']}/revisions").json()["revisions"]
        assert [r["RevNo"] for r in revisions] == [3, 2, 1]
        assert client.get("/api/revisions/2").json()["Content"] == "потерянный текст"

    def test_restore_missing_revision_404(self, client, doc):
        assert client.post("/api/revisions/999/restore", headers=XRW).status_code == 404

    def test_restore_notifies_on_doc_saved(self, client, doc):
        events: list[tuple[int, dict | None, dict]] = []
        docs_service.on_doc_saved.append(
            lambda doc_id, prev, new: events.append((doc_id, prev, new))
        )
        first_rev_id = doc["Revision"]["ID"]
        save(client, doc["ID"], "вторая")
        client.post(f"/api/revisions/{first_rev_id}/restore", headers=XRW)
        # статья создалась в фикстуре до подписки: правка и восстановление
        assert len(events) == 2
        assert events[1][2]["Origin"] == "restore"
