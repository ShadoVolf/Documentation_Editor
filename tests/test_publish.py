"""Публикация статей в GitHub (шаг 9.3).

Репозиторий — в памяти через httpx.MockTransport: обращений к настоящему
GitHub нет. Проверяются: сведения для диалога, создание и обновление
файла с изображениями, защита от перезаписи (409 с текстами), ошибки.
"""
from __future__ import annotations

import base64
import hashlib
import json
import struct
import zlib
from urllib.parse import unquote

import httpx
import pytest
from fastapi.testclient import TestClient

from app import db as app_db
from app.api import publish as publish_api
from app.config import Config
from app.server import create_app
from app.services.github import GitHubClient
from tests.conftest import make_test_config, seed_programs

XRW = {"X-Requested-With": "XMLHttpRequest"}
OWNER, REPO = "example", "docs"


class FakeRepo:
    """Репозиторий GitHub в памяти: чтение сведений и запись файлов."""

    def __init__(self):
        self.files: dict[str, bytes] = {}
        self.put_calls: list[dict] = []
        self.forbidden = False  # отвечать 403 на запись

    def set(self, path: str, data: bytes) -> None:
        self.files[path] = data

    def sha(self, path: str) -> str:
        return hashlib.sha1(self.files[path]).hexdigest()

    def handler(self, request: httpx.Request) -> httpx.Response:
        raw_path = request.url.raw_path.decode().split("?", 1)[0]
        prefix = f"/repos/{OWNER}/{REPO}/contents/"
        if not raw_path.startswith(prefix):
            return httpx.Response(404, json={"message": "Not Found"})
        path = unquote(raw_path[len(prefix):])
        if request.method == "GET":
            if path not in self.files:
                return httpx.Response(404, json={"message": "Not Found"})
            if "raw" in request.headers.get("accept", ""):
                return httpx.Response(200, content=self.files[path])
            return httpx.Response(200, json={
                "sha": self.sha(path), "size": len(self.files[path]),
                "content": base64.b64encode(self.files[path]).decode("ascii"),
            })
        if request.method == "PUT":
            if self.forbidden:
                return httpx.Response(403, json={"message": "Resource not accessible"})
            body = json.loads(request.content)
            given_sha = body.get("sha")
            if path in self.files:
                if given_sha != self.sha(path):
                    return httpx.Response(409, json={"message": "sha does not match"})
            elif given_sha:
                return httpx.Response(409, json={"message": "sha does not match"})
            data = base64.b64decode(body["content"])
            self.files[path] = data
            self.put_calls.append(
                {"path": path, "message": body["message"], "branch": body.get("branch")})
            return httpx.Response(200, json={
                "content": {"sha": self.sha(path)},
                "commit": {"sha": "c" * 40},
            })
        return httpx.Response(405)

    def client(self) -> GitHubClient:
        return GitHubClient(transport=httpx.MockTransport(self.handler))


def make_png(rgb=(200, 30, 40)) -> bytes:
    def chunk(kind, data):
        return (struct.pack(">I", len(data)) + kind + data
                + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF))

    raw = b"".join(b"\x00" + bytes(rgb) * 2 for _ in range(2))
    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", 2, 2, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw))
            + chunk(b"IEND", b""))


@pytest.fixture
def repo():
    fake = FakeRepo()
    fake.set("docs/readme.md", "# Существующий файл\n".encode("utf-8"))
    return fake


@pytest.fixture
def client(prepared_schema, repo, monkeypatch):
    cfg = make_test_config()
    app_db.reset_engine(cfg)
    monkeypatch.setattr(publish_api, "_github", lambda _request: repo.client())
    try:
        yield TestClient(create_app(cfg), base_url="http://127.0.0.1", headers=XRW)
    finally:
        app_db.reset_engine(None)


def add_doc(program_id: int, slug: str, title: str, content: str) -> int:
    result = app_db.execute(
        "INSERT INTO `documentation` (`ProgramID`, `Kind`, `Section`, `Title`, "
        "`Slug`, `Content`, `CreatedBy`) "
        "VALUES (:pid, 'tech', 'Общее', :title, :slug, :content, 'Автор теста')",
        pid=program_id, title=title, slug=slug, content=content,
    )
    return int(result.lastrowid)


def add_source(program_id: int, branch: str = "main", path: str = "docs") -> int:
    result = app_db.execute(
        "INSERT INTO `program_repo` (`ProgramID`, `Owner`, `Repo`, `Branch`, "
        "`Path`, `Include`) VALUES (:pid, :owner, :repo, :branch, :path, '*.md')",
        pid=program_id, owner=OWNER, repo=REPO, branch=branch, path=path,
    )
    return int(result.lastrowid)


def add_image(doc_id: int, placeholder: str) -> None:
    app_db.execute(
        "INSERT INTO `documentation_image` (`DocID`, `Placeholder`, `MimeType`, "
        "`Caption`, `Data`) VALUES (:doc, :ph, 'image/png', :caption, :data)",
        doc=doc_id, ph=placeholder, caption="Подпись рисунка", data=make_png(),
    )


CONTENT = (
    "# Заголовок статьи\n\n"
    "Текст статьи с рисунком:\n\n[[img:скрин]]\n\n"
    "И маркером без рисунка: [[img:потерян]]\n"
)


@pytest.fixture
def program_id(prepared_schema):
    return seed_programs(prepared_schema, [
        {"name": "Программа пример", "file": "example.exe", "note": ""},
    ])[0]


class TestPublishInfo:
    def test_defaults_from_source(self, client, program_id, repo):
        source_id = add_source(program_id, branch="release", path="docs")
        doc_id = add_doc(program_id, "overview", "Обзор системы", CONTENT)
        response = client.get(f"/api/docs/{doc_id}/publish-info")
        assert response.status_code == 200
        payload = response.json()
        assert payload["default"] == {
            "path": "docs/overview.md", "branch": "release",
            "message": "Статья «Обзор системы» из редактора документации",
        }
        assert payload["sources"][0]["ID"] == source_id
        assert payload["remote"] is None       # файла ещё нет
        assert payload["token"] is False       # токен не введён — интерфейс предупредит

    def test_info_after_sync_source_view_not_reapplied(self, client, program_id, repo):
        """Источник с датой синхронизации: publish-info не рвётся с 500.

        Тот же двойной source_view(), что и в issues/releases: после
        первой синхронизации источника диалог публикации падал с
        AttributeError (str.isoformat) на LastSyncAt.
        """
        from datetime import datetime

        source_id = add_source(program_id)
        app_db.execute(
            "UPDATE `program_repo` SET `LastSyncAt` = NOW() WHERE `ID` = :id",
            id=source_id,
        )
        doc_id = add_doc(program_id, "overview", "Обзор системы", CONTENT)
        response = client.get(f"/api/docs/{doc_id}/publish-info")
        assert response.status_code == 200
        payload = response.json()
        assert payload["sources"][0]["ID"] == source_id
        assert isinstance(payload["sources"][0]["LastSyncAt"], str)
        datetime.fromisoformat(payload["sources"][0]["LastSyncAt"])

    def test_remote_and_same_after_publish(self, client, program_id, repo):
        add_source(program_id)
        doc_id = add_doc(program_id, "overview", "Обзор системы", CONTENT)
        assert client.post(f"/api/docs/{doc_id}/publish", json={}).status_code == 200
        payload = client.get(f"/api/docs/{doc_id}/publish-info").json()
        assert payload["remote"]["same"] is True
        assert payload["doc"]["SourceRepo"] == f"{OWNER}/{REPO}"

    def test_doc_not_found(self, client):
        assert client.get("/api/docs/999999/publish-info").status_code == 404


class TestPublish:
    def test_publish_creates_file_with_images(self, client, program_id, repo):
        add_source(program_id)
        doc_id = add_doc(program_id, "overview", "Обзор системы", CONTENT)
        add_image(doc_id, "скрин")
        response = client.post(f"/api/docs/{doc_id}/publish", json={
            "Message": "Обзор из редактора",
        })
        assert response.status_code == 200, response.text
        result = response.json()
        assert result["repo"] == f"{OWNER}/{REPO}"
        assert result["path"] == "docs/overview.md"
        assert result["uploaded_images"] == ["docs/images/скрин.png"]
        assert result["missing_images"] == ["потерян"]
        text = repo.files["docs/overview.md"].decode("utf-8")
        assert "![Подпись рисунка](images/скрин.png)" in text
        assert "[Скриншот потерян еще не добавлен]" in text
        assert "## История" not in text
        # сообщение коммита — из запроса
        assert repo.put_calls[0]["message"] == "Обзор из редактора"
        # статья связана с источником: sha запомнен
        assert result["sha"] == repo.sha("docs/overview.md")

    def test_second_publish_updates_without_conflict(self, client, program_id, repo):
        add_source(program_id)
        doc_id = add_doc(program_id, "overview", "Обзор системы", CONTENT)
        first = client.post(f"/api/docs/{doc_id}/publish", json={})
        assert first.status_code == 200
        second = client.post(f"/api/docs/{doc_id}/publish", json={})
        assert second.status_code == 200, second.text

    def test_changed_remote_file_gives_409_with_texts(self, client, program_id, repo):
        add_source(program_id)
        doc_id = add_doc(program_id, "readme", "Обзор системы", CONTENT)
        # файл уже лежит в репозитории: первая публикация — с явной перезаписью
        first = client.post(f"/api/docs/{doc_id}/publish", json={
            "Path": "docs/readme.md", "Overwrite": True,
        })
        assert first.status_code == 200
        # файл изменили в репозитории напрямую
        repo.set("docs/readme.md", "# Изменён изнутри\n".encode("utf-8"))
        conflict = client.post(f"/api/docs/{doc_id}/publish", json={
            "Path": "docs/readme.md",
        })
        assert conflict.status_code == 409
        payload = conflict.json()
        assert "отличается" in payload["detail"]
        assert "Изменён изнутри" in payload["remote"]
        assert "[[img:скрин]]" in payload["article"] or "потерян" in payload["article"]
        # с явным флажком — перезапись
        forced = client.post(f"/api/docs/{doc_id}/publish", json={
            "Path": "docs/readme.md", "Overwrite": True,
        })
        assert forced.status_code == 200

    def test_foreign_file_requires_overwrite(self, client, program_id, repo):
        add_source(program_id)
        doc_id = add_doc(program_id, "readme", "Обзор системы", CONTENT)
        # файл в репозитории уже есть, статья о нём ничего не знает
        response = client.post(f"/api/docs/{doc_id}/publish", json={
            "Path": "docs/readme.md",
        })
        assert response.status_code == 409
        assert "Перезаписать" in response.json()["detail"]

    def test_errors(self, client, program_id, repo):
        doc_id = add_doc(program_id, "overview", "Обзор системы", CONTENT)
        # нет источника и статья не связана с репозиторием
        response = client.post(f"/api/docs/{doc_id}/publish", json={})
        assert response.status_code == 400
        assert "источник" in response.json()["detail"].lower() or "GitHub" in response.json()["detail"]
        add_source(program_id)
        # путь без .md
        assert client.post(
            f"/api/docs/{doc_id}/publish", json={"Path": "docs/file.txt"},
        ).status_code == 400
        # пустой путь — путь по умолчанию из источника (docs/overview.md)
        blank = client.post(f"/api/docs/{doc_id}/publish", json={"Path": "   "})
        assert blank.status_code == 200
        assert blank.json()["path"] == "docs/overview.md"
        # статья не найдена
        assert client.post("/api/docs/999999/publish", json={}).status_code == 404

    def test_github_forbidden_is_russian(self, client, program_id, repo):
        add_source(program_id)
        doc_id = add_doc(program_id, "overview", "Обзор системы", CONTENT)
        repo.forbidden = True
        response = client.post(f"/api/docs/{doc_id}/publish", json={})
        assert response.status_code == 403
        assert response.json()["detail"]  # сообщение на русском от клиента GitHub

    def test_branch_and_path_override(self, client, program_id, repo):
        add_source(program_id, branch="main", path="docs")
        doc_id = add_doc(program_id, "overview", "Обзор системы", CONTENT)
        response = client.post(f"/api/docs/{doc_id}/publish", json={
            "Path": "manual/overview.md", "Branch": "release",
        })
        assert response.status_code == 200
        assert "manual/overview.md" in repo.files
        assert repo.put_calls[0]["branch"] == "release"


class TestPublishUnit:
    """Сервис напрямую: пути изображений в подпапке папки файла."""

    def test_image_folder_follows_file_path(self, client, program_id, repo):
        add_source(program_id, path="docs")
        doc_id = add_doc(program_id, "deep", "Глубокая статья", CONTENT)
        add_image(doc_id, "скрин")
        response = client.post(f"/api/docs/{doc_id}/publish", json={
            "Path": "docs/guide/deep.md",
        })
        assert response.status_code == 200
        assert repo.files["docs/guide/images/скрин.png"]
        text = repo.files["docs/guide/deep.md"].decode("utf-8")
        assert "](images/скрин.png)" in text


class TestClientConfig:
    def test_github_client_from_config(self):
        """_github строит клиент из config.ini (токен, адрес, тайм-аут)."""
        from app.services.github import client_for

        cfg = Config(github_token="secret", github_api_base="https://api.example.com")
        with client_for(cfg) as gh:
            assert str(gh._client.base_url).rstrip("/") == "https://api.example.com"
