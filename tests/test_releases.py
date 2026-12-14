"""Описания релизов GitHub в истории обновлений (шаг 9.4).

Разбор описаний трёх видов, пометка известных записей, постановка
выбранных в очередь и запись в историю после подтверждения; обновление
таблицы doc_change_entry (столбец EntryDate и Origin = release).
Релизы берутся из репозитория в памяти (httpx.MockTransport).
"""
from __future__ import annotations

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app import db as app_db
from app.api import releases as releases_api
from app.server import create_app
from app.services.github import GitHubClient
from app.services.releases import parse_release
from tests.conftest import make_test_config, seed_programs

XRW = {"X-Requested-With": "XMLHttpRequest"}
OWNER, REPO = "example", "docs"

RELEASES = [
    {
        "tag": "v2.1.0", "name": "Второй релиз", "date": "2026-11-30T12:00:00Z",
        "body": "## Изменения\n\n### Ускорение\n\n- Пересчёт быстрее в 2 раза\n\n"
                "### Интерфейс\n\n- Тёмная тема\n",
    },
    {
        "tag": "v2.0.0", "name": "", "date": "2026-10-01T09:30:00Z",
        "body": "Обновлена база данных.\n\n**What's Changed**\n\n- Новый импорт\n",
    },
]


class FakeGitHub:
    """Ответы GitHub API о релизах."""

    def __init__(self, releases=None):
        self.releases = releases if releases is not None else RELEASES
        self.error = None

    def handler(self, request: httpx.Request) -> httpx.Response:
        if self.error:
            return httpx.Response(self.error, json={"message": "Nope"})
        path = request.url.raw_path.decode().split("?", 1)[0]
        if path == f"/repos/{OWNER}/{REPO}/releases":
            return httpx.Response(200, json=[
                {"tag_name": item["tag"], "name": item["name"],
                 "published_at": item["date"], "body": item["body"]}
                for item in self.releases
            ])
        return httpx.Response(404, json={"message": "Not Found"})

    def client(self) -> GitHubClient:
        return GitHubClient(transport=httpx.MockTransport(self.handler))


# ----------------------------------------------------------------------
# Разбор описаний
# ----------------------------------------------------------------------
class TestParseRelease:
    def test_list_with_common_heading(self):
        entries = parse_release("v3.0", "## What's Changed\n\n- Новое меню\n- Тёмная тема\n")
        assert entries == ["Версия v3.0: Новое меню", "Версия v3.0: Тёмная тема"]

    def test_headings_become_prefix(self):
        entries = parse_release(
            "v2.1.0",
            "### Ускорение\n\n- Пересчёт быстрее в 2 раза\n\n### Интерфейс\n\n- Тёмная тема\n",
        )
        assert entries == [
            "Версия v2.1.0: Ускорение: Пересчёт быстрее в 2 раза",
            "Версия v2.1.0: Интерфейс: Тёмная тема",
        ]

    def test_plain_lines(self):
        entries = parse_release("v2.0.0", "Обновлена база данных.\n\nДобавлен импорт.\n")
        assert entries == [
            "Версия v2.0.0: Обновлена база данных.",
            "Версия v2.0.0: Добавлен импорт.",
        ]

    def test_bold_heading_and_empty(self):
        assert parse_release("v4", "**Изменения**\n\n- Новое\n") == ["Версия v4: Новое"]
        assert parse_release("v4", "") == []
        assert parse_release("v4", "```python\nx = 1\n```") == []


# ----------------------------------------------------------------------
# API
# ----------------------------------------------------------------------
@pytest.fixture
def client(prepared_schema, monkeypatch):
    cfg = make_test_config()
    app_db.reset_engine(cfg)
    fake = FakeGitHub()
    monkeypatch.setattr(releases_api, "_github", lambda _request: fake.client())
    try:
        yield TestClient(create_app(cfg), base_url="http://127.0.0.1", headers=XRW)
    finally:
        app_db.reset_engine(None)


def add_source(program_id: int) -> int:
    result = app_db.execute(
        "INSERT INTO `program_repo` (`ProgramID`, `Owner`, `Repo`, `Branch`, "
        "`Path`, `Include`) VALUES (:pid, :owner, :repo, 'main', 'docs', '*.md')",
        pid=program_id, owner=OWNER, repo=REPO,
    )
    return int(result.lastrowid)


@pytest.fixture
def program_id(prepared_schema):
    return seed_programs(prepared_schema, [
        {"name": "Программа пример", "file": "example.exe", "note": ""},
    ])[0]


class TestReleasesApi:
    def test_list_after_sync_source_view_not_reapplied(self, client, program_id):
        """Источник с датой синхронизации: ответ API не рвётся с 500.

        Тот же двойной source_view(), что и в issues: после первой
        синхронизации GET /api/programs/{id}/releases падал с
        AttributeError (str.isoformat) на LastSyncAt.
        """
        from datetime import datetime

        source_id = add_source(program_id)
        app_db.execute(
            "UPDATE `program_repo` SET `LastSyncAt` = NOW() WHERE `ID` = :id",
            id=source_id,
        )
        response = client.get(f"/api/programs/{program_id}/releases")
        assert response.status_code == 200
        payload = response.json()
        assert isinstance(payload["source"]["LastSyncAt"], str)
        datetime.fromisoformat(payload["source"]["LastSyncAt"])
        datetime.fromisoformat(payload["sources"][0]["LastSyncAt"])

    def test_list_and_known(self, client, program_id):
        add_source(program_id)
        response = client.get(f"/api/programs/{program_id}/releases")
        assert response.status_code == 200
        payload = response.json()
        assert payload["source"]["RepoFull"] == f"{OWNER}/{REPO}"
        texts = [entry["text"] for entry in payload["releases"][0]["entries"]]
        assert texts == [
            "Версия v2.1.0: Ускорение: Пересчёт быстрее в 2 раза",
            "Версия v2.1.0: Интерфейс: Тёмная тема",
        ]
        assert all(entry["known"] is False for entry in payload["releases"][0]["entries"])

        # выбранные записи — в очередь подтверждения
        chosen = [
            {"Text": text, "Date": payload["releases"][0]["published_at"]}
            for text in texts
        ]
        proposed = client.post(f"/api/programs/{program_id}/releases",
                               json={"Entries": chosen})
        assert proposed.status_code == 200
        assert proposed.json() == {"proposed": 2, "duplicates": 0}

        # повторный список: предложенные уже помечены
        payload = client.get(f"/api/programs/{program_id}/releases").json()
        assert all(entry["known"] for entry in payload["releases"][0]["entries"])

        # черновики: Origin = release, дата — дата релиза
        drafts = client.get(f"/api/programs/{program_id}/change-drafts").json()
        assert len(drafts["drafts"]) == 2
        assert {draft["Origin"] for draft in drafts["drafts"]} == {"release"}
        assert drafts["drafts"][0]["Date"].startswith("2026-11-30")

    def test_approve_writes_history_with_release_date(self, client, program_id):
        add_source(program_id)
        payload = client.get(f"/api/programs/{program_id}/releases").json()
        entry = payload["releases"][1]["entries"][0]
        assert entry["text"] == "Версия v2.0.0: Обновлена база данных."
        client.post(f"/api/programs/{program_id}/releases",
                    json={"Entries": [{"Text": entry["text"],
                                       "Date": payload["releases"][1]["published_at"]}]})
        drafts = client.get(f"/api/programs/{program_id}/change-drafts").json()
        entry_id = drafts["drafts"][0]["ID"]
        approved = client.post(f"/api/change-drafts/{entry_id}/approve")
        assert approved.status_code == 200
        # строка истории с датой релиза и текстом «Версия …»
        history = client.get(f"/api/programs/{program_id}/changes").json()
        row = history["changes"][0]
        assert row["Text"] == "Версия v2.0.0: Обновлена база данных."
        assert row["Date"].startswith("2026-10-01")

    def test_duplicates_not_reproposed(self, client, program_id):
        add_source(program_id)
        payload = client.get(f"/api/programs/{program_id}/releases").json()
        entry = payload["releases"][0]["entries"][0]
        first = client.post(f"/api/programs/{program_id}/releases", json={
            "Entries": [{"Text": entry["text"], "Date": "2026-11-30T12:00:00Z"}]})
        second = client.post(f"/api/programs/{program_id}/releases", json={
            "Entries": [{"Text": entry["text"], "Date": "2026-11-30T12:00:00Z"}]})
        assert first.json() == {"proposed": 1, "duplicates": 0}
        assert second.json() == {"proposed": 0, "duplicates": 1}

    def test_no_sources_and_github_error(self, client, program_id, monkeypatch):
        response = client.get(f"/api/programs/{program_id}/releases")
        assert response.status_code == 404
        assert "источник" in response.json()["detail"].lower()
        add_source(program_id)
        broken = FakeGitHub()
        broken.error = 403
        monkeypatch.setattr(releases_api, "_github", lambda _request: broken.client())
        response = client.get(f"/api/programs/{program_id}/releases")
        assert response.status_code == 403
        assert response.json()["detail"]

    def test_unknown_source(self, client, program_id):
        add_source(program_id)
        response = client.get(
            f"/api/programs/{program_id}/releases", params={"source_id": 999})
        assert response.status_code == 404


# ----------------------------------------------------------------------
# Обновление таблицы (шаг 9.4)
# ----------------------------------------------------------------------
class TestSchemaUpgrade:
    def test_old_table_is_upgraded(self, prepared_schema):
        """Старая таблица (без EntryDate, без release) обновляется run_init."""
        from tools.db_init import run_init

        cfg = make_test_config()
        with prepared_schema.begin() as conn:
            conn.execute(text(
                "ALTER TABLE `doc_change_entry` "
                "MODIFY `Origin` ENUM('changelog','diff','manual') NOT NULL DEFAULT 'diff'"))
            conn.execute(text("ALTER TABLE `doc_change_entry` DROP COLUMN `EntryDate`"))
            conn.commit()
        created, actions = run_init(cfg)
        assert "doc_change_entry" in created
        assert any("doc_change_entry" in action for action in actions)
        with prepared_schema.connect() as conn:
            columns = conn.execute(text(
                "SELECT COLUMN_NAME, COLUMN_TYPE FROM information_schema.columns "
                "WHERE table_schema = DATABASE() AND table_name = 'doc_change_entry'"
            )).mappings().all()
        present = {row["COLUMN_NAME"]: row["COLUMN_TYPE"] for row in columns}
        assert "EntryDate" in present
        assert "release" in present["Origin"]
        # повторный запуск ничего не меняет
        _created, actions = run_init(cfg)
        assert not any("doc_change_entry" in action for action in actions)
