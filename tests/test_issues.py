"""Задачи GitHub (issues) в истории обновлений.

Клиент отбирает открытые и закрытые задачи (state=all), отфильтровывая
запросы на слияние; API возвращает список с записями «Задача #N: …» и
помечает уже предложенные; выбранные задачи ставятся в очередь
(Origin = issue, дата — закрытие или создание) и после подтверждения
попадают в историю. Задачи берутся из репозитория в памяти
(httpx.MockTransport), обновление перечисления Origin — через run_init.
"""
from __future__ import annotations

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app import db as app_db
from app.api import issues as issues_api
from app.server import create_app
from app.services.github import GitHubClient, GitHubError
from app.services.issues import issue_entry_text
from tests.conftest import make_test_config, seed_programs

XRW = {"X-Requested-With": "XMLHttpRequest"}
OWNER, REPO = "example", "docs"

ISSUES = [
    {
        "number": 12, "title": "Открытая задача", "state": "open",
        "created_at": "2026-12-05T10:00:00Z", "closed_at": None,
        "labels": [{"name": "docs"}], "user": {"login": "dev"},
        "html_url": f"https://github.com/{OWNER}/{REPO}/issues/12",
    },
    {
        "number": 11, "title": "Закрытая задача", "state": "closed",
        "created_at": "2026-12-01T09:00:00Z", "closed_at": "2026-12-03T18:30:00Z",
        "labels": [], "user": {"login": "dev"},
        "html_url": f"https://github.com/{OWNER}/{REPO}/issues/11",
    },
]

# Запрос на слияние: API issues отдаёт его вместе с задачами.
PULL_REQUEST = {
    "number": 10, "title": "Pull request", "state": "closed",
    "created_at": "2026-11-30T08:00:00Z", "closed_at": "2026-11-30T09:00:00Z",
    "labels": [], "user": {"login": "dev"},
    "pull_request": {"url": "https://api.github.com/repos/x/pulls/10"},
}


class FakeGitHub:
    """Ответы GitHub API о задачах источника."""

    def __init__(self, issues=None):
        self.issues = issues if issues is not None else ISSUES + [PULL_REQUEST]
        self.error = None

    def handler(self, request: httpx.Request) -> httpx.Response:
        if self.error:
            return httpx.Response(self.error, json={"message": "Nope"})
        path = request.url.raw_path.decode().split("?", 1)[0]
        query = request.url.params
        if path == f"/repos/{OWNER}/{REPO}/issues":
            state = query.get("state", "all")
            page = int(query.get("page", "1"))
            items = [
                item for item in self.issues
                if state == "all" or item["state"] == state
            ]
            if page > 1:
                return httpx.Response(200, json=[])
            return httpx.Response(200, json=items)
        return httpx.Response(404, json={"message": "Not Found"})

    def client(self) -> GitHubClient:
        return GitHubClient(transport=httpx.MockTransport(self.handler))


# ----------------------------------------------------------------------
# Клиент GitHub
# ----------------------------------------------------------------------
@pytest.mark.no_db
class TestGitHubClient:
    def test_list_issues_all_open_closed_no_pulls(self):
        client = FakeGitHub().client()
        issues = client.list_issues(OWNER, REPO)
        assert [item["number"] for item in issues] == [12, 11]
        assert {item["state"] for item in issues} == {"open", "closed"}

    def test_list_issues_state_filter(self):
        client = FakeGitHub().client()
        assert [i["number"] for i in client.list_issues(OWNER, REPO, "open")] == [12]
        assert [i["number"] for i in client.list_issues(OWNER, REPO, "closed")] == [11]

    def test_entry_fields(self):
        client = FakeGitHub().client()
        issue = client.list_issues(OWNER, REPO)[0]
        assert issue["title"] == "Открытая задача"
        assert issue["labels"] == ["docs"]
        assert issue["user"] == "dev"
        assert issue["html_url"].endswith("/issues/12")
        assert issue["closed_at"] is None

    def test_pagination_reads_second_page(self):
        """Страница ровно в 100 элементов заставляет читать следующую."""

        def make_page(page: int) -> list[dict]:
            offset = (page - 1) * 100
            return [
                {"number": offset + i, "title": f"Задача {offset + i}",
                 "state": "open", "created_at": "2026-12-01T00:00:00Z",
                 "closed_at": None, "labels": [], "user": {"login": "dev"},
                 "html_url": f"https://github.com/{OWNER}/{REPO}/issues/{offset + i}"}
                for i in range(1, 101)
            ]

        def handler(request: httpx.Request) -> httpx.Response:
            page = int(request.url.params.get("page", "1"))
            return httpx.Response(200, json=[] if page > 2 else make_page(page))

        client = GitHubClient(transport=httpx.MockTransport(handler))
        issues = client.list_issues(OWNER, REPO)
        assert len(issues) == 200
        assert issues[0]["number"] == 1
        assert issues[99]["number"] == 100
        assert issues[100]["number"] == 101
        assert issues[199]["number"] == 200

    def test_non_json_body_raises_github_error(self):
        """Тело без JSON (страница прокси) — GitHubError, а не падение 500."""

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200, text="<html><body>Blocked by proxy</body></html>",
                headers={"content-type": "text/html"},
            )

        client = GitHubClient(transport=httpx.MockTransport(handler))
        with pytest.raises(GitHubError) as exc_info:
            client.list_issues(OWNER, REPO)
        assert exc_info.value.status == 502
        assert "формате" in str(exc_info.value)

    def test_object_body_raises_github_error(self):
        """JSON-объект вместо списка задач — GitHubError со статусом 502."""

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"message": "Unexpected"})

        client = GitHubClient(transport=httpx.MockTransport(handler))
        with pytest.raises(GitHubError) as exc_info:
            client.list_issues(OWNER, REPO)
        assert exc_info.value.status == 502

    def test_non_dict_items_are_skipped(self):
        """Неожиданные элементы списка (строки, null) не роняют разбор."""

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json=[ISSUES[0], None, "мусор", ISSUES[1]])

        client = GitHubClient(transport=httpx.MockTransport(handler))
        issues = client.list_issues(OWNER, REPO)
        assert [item["number"] for item in issues] == [12, 11]


# ----------------------------------------------------------------------
# Разбор и постановка в очередь
# ----------------------------------------------------------------------
@pytest.mark.no_db
def test_issue_entry_text():
    assert issue_entry_text({"number": 5, "title": "Обновить текст"}) == \
        "Задача #5: Обновить текст"
    assert issue_entry_text({"number": 6, "title": "  "}) == "Задача #6:"


# ----------------------------------------------------------------------
# API
# ----------------------------------------------------------------------
@pytest.fixture
def client(prepared_schema, monkeypatch):
    cfg = make_test_config()
    app_db.reset_engine(cfg)
    fake = FakeGitHub()
    monkeypatch.setattr(issues_api, "_github", lambda _request: fake.client())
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


class TestIssuesApi:
    def test_list_open_and_closed(self, client, program_id):
        add_source(program_id)
        response = client.get(f"/api/programs/{program_id}/issues")
        assert response.status_code == 200
        payload = response.json()
        assert payload["source"]["RepoFull"] == f"{OWNER}/{REPO}"
        assert payload["state"] == "all"
        # запрос на слияние отфильтрован, открытые и закрытые на месте
        numbers = [item["number"] for item in payload["issues"]]
        assert numbers == [12, 11]
        assert [item["state"] for item in payload["issues"]] == ["open", "closed"]
        texts = [item["text"] for item in payload["issues"]]
        assert texts == ["Задача #12: Открытая задача", "Задача #11: Закрытая задача"]
        assert all(item["known"] is False for item in payload["issues"])
        # дата записи: у открытой — создание, у закрытой — закрытие
        assert payload["issues"][0]["date"] == "2026-12-05T10:00:00Z"
        assert payload["issues"][1]["date"] == "2026-12-03T18:30:00Z"

    def test_list_after_sync_source_view_not_reapplied(self, client, program_id):
        """Источник с датой синхронизации: ответ API не рвётся с 500.

        Воспроизводит ошибку пользователя: list_sources() уже возвращает
        view (LastSyncAt — ISO-строка), а ответ вызывал source_view()
        повторно и падал с AttributeError (str.isoformat) сразу после
        первой синхронизации источника. До синхронизации LastSyncAt
        равен None и двойной view случайно проходил.
        """
        from datetime import datetime

        source_id = add_source(program_id)
        app_db.execute(
            "UPDATE `program_repo` SET `LastSyncAt` = NOW(), "
            "`LastCommitSha` = :sha WHERE `ID` = :id",
            sha="abc123def", id=source_id,
        )
        response = client.get(f"/api/programs/{program_id}/issues")
        assert response.status_code == 200
        payload = response.json()
        assert payload["source"]["LastCommitSha"] == "abc123def"
        assert isinstance(payload["source"]["LastSyncAt"], str)
        datetime.fromisoformat(payload["source"]["LastSyncAt"])
        datetime.fromisoformat(payload["sources"][0]["LastSyncAt"])
        numbers = [item["number"] for item in payload["issues"]]
        assert numbers == [12, 11]

    def test_state_filter_open_closed(self, client, program_id):
        add_source(program_id)
        open_only = client.get(
            f"/api/programs/{program_id}/issues", params={"state": "open"}).json()
        assert [item["number"] for item in open_only["issues"]] == [12]
        closed_only = client.get(
            f"/api/programs/{program_id}/issues", params={"state": "closed"}).json()
        assert [item["number"] for item in closed_only["issues"]] == [11]
        bad = client.get(
            f"/api/programs/{program_id}/issues", params={"state": "gone"})
        assert bad.status_code == 400

    def test_propose_and_known(self, client, program_id):
        add_source(program_id)
        payload = client.get(f"/api/programs/{program_id}/issues").json()
        chosen = [
            {"Text": item["text"], "Date": item["date"]}
            for item in payload["issues"]
        ]
        proposed = client.post(f"/api/programs/{program_id}/issues",
                               json={"Entries": chosen})
        assert proposed.status_code == 200
        assert proposed.json() == {"proposed": 2, "duplicates": 0}

        # повторный список: предложенные уже помечены
        payload = client.get(f"/api/programs/{program_id}/issues").json()
        assert all(item["known"] for item in payload["issues"])

        # повторная постановка — не дублируется
        second = client.post(f"/api/programs/{program_id}/issues",
                             json={"Entries": chosen})
        assert second.json() == {"proposed": 0, "duplicates": 2}

        # черновики: Origin = issue, дата — закрытие/создание задачи
        drafts = client.get(f"/api/programs/{program_id}/change-drafts").json()
        assert len(drafts["drafts"]) == 2
        assert {draft["Origin"] for draft in drafts["drafts"]} == {"issue"}
        dates = {draft["Text"]: draft["Date"] for draft in drafts["drafts"]}
        assert dates["Задача #11: Закрытая задача"].startswith("2026-12-03")
        assert dates["Задача #12: Открытая задача"].startswith("2026-12-05")

    def test_approve_writes_history_with_issue_date(self, client, program_id):
        add_source(program_id)
        payload = client.get(f"/api/programs/{program_id}/issues").json()
        issue = payload["issues"][1]   # закрытая: дата закрытия
        assert issue["text"] == "Задача #11: Закрытая задача"
        client.post(f"/api/programs/{program_id}/issues", json={
            "Entries": [{"Text": issue["text"], "Date": issue["date"]}]})
        drafts = client.get(f"/api/programs/{program_id}/change-drafts").json()
        entry_id = drafts["drafts"][0]["ID"]
        approved = client.post(f"/api/change-drafts/{entry_id}/approve")
        assert approved.status_code == 200
        history = client.get(f"/api/programs/{program_id}/changes").json()
        row = history["changes"][0]
        assert row["Text"] == "Задача #11: Закрытая задача"
        assert row["Date"].startswith("2026-12-03")

    def test_no_sources_and_github_error(self, client, program_id, monkeypatch):
        response = client.get(f"/api/programs/{program_id}/issues")
        assert response.status_code == 404
        assert "источник" in response.json()["detail"].lower()
        add_source(program_id)
        broken = FakeGitHub()
        broken.error = 403
        monkeypatch.setattr(issues_api, "_github", lambda _request: broken.client())
        response = client.get(f"/api/programs/{program_id}/issues")
        assert response.status_code == 403
        assert response.json()["detail"]

    def test_unknown_source(self, client, program_id):
        add_source(program_id)
        response = client.get(
            f"/api/programs/{program_id}/issues", params={"source_id": 999})
        assert response.status_code == 404

    def test_propose_without_issue_enum_gives_clear_error(
        self, client, program_id, prepared_schema,
    ):
        """База без значения issue перечисления Origin: понятное сообщение.

        Воспроизведение ошибки пользователя: у пользователя базы нет
        права ALTER, миграция при запуске не выполнилась, POST падал
        с ошибкой «Data truncated». Теперь — 500 с готовой командой
        ALTER для администратора базы.
        """
        from tools.db_init import run_init

        add_source(program_id)
        with prepared_schema.begin() as conn:
            conn.execute(text(
                "ALTER TABLE `doc_change_entry` MODIFY `Origin` "
                "ENUM('changelog','diff','manual','release') "
                "NOT NULL DEFAULT 'diff'"))
            conn.commit()
        try:
            response = client.post(f"/api/programs/{program_id}/issues", json={
                "Entries": [{"Text": "Задача #11: Закрытая задача",
                             "Date": "2026-12-03T18:30:00Z"}]})
            assert response.status_code == 500
            detail = response.json()["detail"]
            assert "issue" in detail and "ALTER TABLE" in detail
        finally:
            # восстановить перечисление для остальных тестов сессии
            run_init(make_test_config())


# ----------------------------------------------------------------------
# Обновление таблицы (значение issue перечисления Origin)
# ----------------------------------------------------------------------
class TestSchemaUpgrade:
    def test_old_enum_is_extended(self, prepared_schema):
        """Таблица со старым перечислением (без issue) обновляется run_init."""
        from tools.db_init import run_init

        cfg = make_test_config()
        with prepared_schema.begin() as conn:
            conn.execute(text(
                "ALTER TABLE `doc_change_entry` "
                "MODIFY `Origin` ENUM('changelog','diff','manual','release') "
                "NOT NULL DEFAULT 'diff'"))
            conn.commit()
        created, actions = run_init(cfg)
        assert "doc_change_entry" in created
        assert any("doc_change_entry" in action for action in actions)
        with prepared_schema.connect() as conn:
            column = conn.execute(text(
                "SELECT COLUMN_TYPE FROM information_schema.columns "
                "WHERE table_schema = DATABASE() AND table_name = 'doc_change_entry' "
                "AND column_name = 'Origin'"
            )).scalar()
        assert "issue" in column and "release" in column
        # повторный запуск ничего не меняет
        _created, actions = run_init(cfg)
        assert not any("doc_change_entry" in action for action in actions)
