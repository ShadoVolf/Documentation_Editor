"""Тесты клиента GitHub API на сохранённых ответах (шаг 5.2).

Ответы GitHub записаны в `tests/data/github_api_fixtures.json`
(структура по документации REST API) и подаются через
`httpx.MockTransport` — доступа в интернет тесты не требуют.

Проверяются: дерево репозитория, обрезанное дерево (дочитка папок
по sha), raw-содержимое файла, коммит ветки, список веток (подсказка
для диалога источника), заголовки запроса
(Authorization, User-Agent, версия API), лимит запросов (ожидание
до X-RateLimit-Reset и повтор не более трёх раз; без токена долгое
ожидание не выполняется — совет задать токен), ошибки сети,
коды 404/401/403/403+too_large и ветка с косой чертой.
"""
from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from app.services.github import (
    API_VERSION,
    MAX_FILE_SIZE,
    USER_AGENT,
    GitHubClient,
    GitHubError,
    client_for,
)

pytestmark = pytest.mark.no_db

FIXTURES = json.loads(
    (Path(__file__).parent / "data" / "github_api_fixtures.json").read_text(encoding="utf-8")
)

PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"image-data" * 40


class FakeGitHub:
    """Роутер запросов к GitHub на сохранённых ответах.

    `routes` — (метод, путь) -> список ответов; ответ — dict
    {"status", "json", "content", "headers"} или исключение.
    `calls` — список полученных запросов для проверок заголовков.
    """

    def __init__(self):
        self.routes: dict[tuple[str, str], list] = {}
        self.calls: list[httpx.Request] = []

    def on(self, method: str, path: str, *responses):
        self.routes[(method, path)] = list(responses)

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        # Маршрут — по закодированному пути (как его видит сервер):
        # httpx.url.path декодирует %2F, raw_path сохраняет кодирование.
        raw_path = request.url.raw_path.decode().split("?", 1)[0]
        key = (request.method, raw_path)
        queue = self.routes.get(key)
        if queue is None:
            return httpx.Response(404, json=FIXTURES["not_found_404"])
        response = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(response, Exception):
            raise response
        if isinstance(response, httpx.Response):
            return response
        return httpx.Response(
            response.get("status", 200),
            json=response.get("json"),
            content=response.get("content"),
            headers=response.get("headers", {}),
        )

    def client(self, **kwargs) -> GitHubClient:
        return GitHubClient(transport=httpx.MockTransport(self.handler), **kwargs)


@pytest.fixture
def fake():
    return FakeGitHub()


def _tree_route(fake):
    fake.on(
        "GET",
        "/repos/example/docs/git/trees/main",
        {"json": FIXTURES["tree"]},
    )


class TestTree:
    def test_tree_files_and_folders(self, fake):
        """Дерево разбирается в файлы и папки с sha и размером."""
        _tree_route(fake)
        with fake.client() as client:
            entries = client.get_tree("example", "docs", "main")
        files = [entry for entry in entries if not entry.is_dir]
        folders = [entry for entry in entries if entry.is_dir]
        assert [f.path for f in files] == [
            "README.md", "docs/overview.md", "docs/guide/install.md", "images/screenshot.png",
        ]
        assert {f.path: f.size for f in files}["docs/guide/install.md"] == 874
        assert {f.path: f.sha for f in files}["README.md"].startswith("d5ac")
        assert {folder.path for folder in folders} == {"docs", "docs/guide"}

    def test_truncated_tree_reads_folders_by_sha(self, fake):
        """Обрезанное дерево дочитывается по sha папок из частичного ответа."""
        fake.on(
            "GET", "/repos/example/docs/git/trees/main",
            {"json": FIXTURES["truncated_tree"]},
        )
        fake.on(
            "GET",
            "/repos/example/docs/git/trees/31ca9b7c7b1d1d0e1a5b3f0b2e2b9b4a6d5e7f80",
            {"json": FIXTURES["docs_subtree"]},
        )
        with fake.client() as client:
            entries = client.get_tree("example", "docs", "main")
        files = sorted(entry.path for entry in entries if not entry.is_dir)
        assert files == ["docs/guide/install.md", "docs/overview.md"]
        # запрос дерева папки идёт по sha, а не по пути
        paths = [request.url.path for request in fake.calls]
        assert "/repos/example/docs/git/trees/31ca9b7c7b1d1d0e1a5b3f0b2e2b9b4a6d5e7f80" in paths

    def test_branch_with_slash_is_encoded(self, fake):
        """Ветка с косой чертой кодируется в URL (%2F)."""
        fake.on("GET", "/repos/example/docs/git/trees/feature%2Fstage-5", {"json": FIXTURES["tree"]})
        with fake.client() as client:
            client.get_tree("example", "docs", "feature/stage-5")
        assert fake.calls[0].url.raw_path.decode().split("?")[0].endswith("feature%2Fstage-5")

    def test_404_message(self, fake):
        """404 — понятное сообщение о репозитории или ветке."""
        fake.on("GET", "/repos/example/missing/git/trees/main", {"status": 404, "json": FIXTURES["not_found_404"]})
        with fake.client() as client:
            with pytest.raises(GitHubError) as exc_info:
                client.get_tree("example", "missing", "main")
        assert exc_info.value.status == 404
        assert "не найдены" in str(exc_info.value)

    def test_404_message_names_repo_and_branch(self, fake):
        """404 называет репозиторий и ветку запроса — опечатку видно сразу."""
        fake.on(
            "GET", "/repos/example/docs/git/trees/main%2Ftypo",
            {"status": 404, "json": FIXTURES["not_found_404"]},
        )
        with fake.client() as client:
            with pytest.raises(GitHubError) as exc_info:
                client.get_tree("example", "docs", "main/typo")
        message = str(exc_info.value)
        assert "example/docs" in message
        assert "main/typo" in message
        assert "регистр" in message  # Main_test и main_test — разные ветки


class TestFileAndCommit:
    def test_raw_content_and_headers(self, fake):
        """Содержимое приходит байтами; заголовки Authorization, User-Agent, версия API."""
        fake.on(
            "GET", "/repos/example/docs/contents/docs/overview.md",
            {"content": "# Обзор\n\nТекст.", "headers": {"Content-Type": "application/octet-stream"}},
        )
        with fake.client(token="ghp_test_token_123") as client:
            data = client.get_file("example", "docs", "docs/overview.md", "main")
        assert data.startswith(b"# ")
        request = fake.calls[0]
        assert request.headers["authorization"] == "Bearer ghp_test_token_123"
        assert request.headers["user-agent"] == USER_AGENT
        assert request.headers["x-github-api-version"] == API_VERSION
        assert request.headers["accept"] == "application/vnd.github.raw+json"
        assert request.url.params["ref"] == "main"

    def test_public_repo_without_token(self, fake):
        """Без токена заголовок Authorization не ставится (публичные репозитории)."""
        fake.on("GET", "/repos/example/docs/contents/README.md", {"content": b"readme"})
        with fake.client() as client:
            client.get_file("example", "docs", "README.md", "main")
        assert "authorization" not in fake.calls[0].headers

    def test_branch_commit_sha(self, fake):
        """Коммит ветки возвращает sha (контрольная сумма источника, 5.5)."""
        fake.on("GET", "/repos/example/docs/commits/main", {"json": FIXTURES["commit"]})
        with fake.client() as client:
            sha = client.get_branch_commit("example", "docs", "main")
        assert sha == "7c8d9e0f1a2b3c4d5e6f7a8b9c0d1e2f3a4b5c6d"

    def test_commit_without_sha_is_error(self, fake):
        fake.on("GET", "/repos/example/docs/commits/main", {"json": {"message": "ok"}})
        with fake.client() as client:
            with pytest.raises(GitHubError) as exc_info:
                client.get_branch_commit("example", "docs", "main")
        assert exc_info.value.status == 502

    def test_too_large_file_skipped(self, fake):
        """Файл больше 100 МБ не запрашивается — ошибка со сообщением о пропуске."""
        fake.on("GET", "/repos/example/docs/contents/big.md", {"status": 403, "json": FIXTURES["too_large_403"]})
        with fake.client() as client:
            with pytest.raises(GitHubError) as exc_info:
                client.get_file("example", "docs", "big.md", "main", size_hint=MAX_FILE_SIZE + 1)
        assert exc_info.value.status == 413
        assert "100 МБ" in str(exc_info.value)
        assert fake.calls == []  # запрос не выполнялся

    def test_too_large_response_body(self, fake):
        """403 с кодом too_large в теле — сообщение о размере, не о правах."""
        fake.on("GET", "/repos/example/docs/contents/big.md", {"status": 403, "json": FIXTURES["too_large_403"]})
        with fake.client() as client:
            with pytest.raises(GitHubError) as exc_info:
                client.get_file("example", "docs", "big.md", "main")
        assert exc_info.value.status == 413

    def test_401_token_rejected(self, fake):
        fake.on("GET", "/repos/example/docs/contents/README.md", {"status": 401, "json": {"message": "Bad credentials"}})
        with fake.client(token="bad") as client:
            with pytest.raises(GitHubError) as exc_info:
                client.get_file("example", "docs", "README.md", "main")
        assert exc_info.value.status == 403
        assert "токен" in str(exc_info.value).lower()

    def test_403_no_access(self, fake):
        fake.on("GET", "/repos/example/private/contents/README.md", {"status": 403, "json": {"message": "Resource not accessible"}})
        with fake.client() as client:
            with pytest.raises(GitHubError) as exc_info:
                client.get_file("example", "private", "README.md", "main")
        assert exc_info.value.status == 403
        assert "приватного" in str(exc_info.value)


class TestRateLimit:
    def test_wait_until_reset_and_retry(self, fake):
        """403 с исчерпанным лимитом: ожидание до X-RateLimit-Reset и повтор."""
        fake.on(
            "GET", "/repos/example/docs/contents/README.md",
            {
                "status": 403,
                "json": FIXTURES["rate_limit_403"],
                "headers": {"x-ratelimit-remaining": "0", "x-ratelimit-reset": "1001"},
            },
            {"content": b"readme"},
        )
        sleeps: list[float] = []
        with fake.client(sleeper=sleeps.append, now=lambda: 1000.0) as client:
            data = client.get_file("example", "docs", "README.md", "main")
        assert data == b"readme"
        assert sleeps == [1.0]  # ждал ровно до сброса

    def test_429_gives_up_after_three_waits(self, fake):
        """429 трижды — третья попытка не выполняется, ошибка лимита."""
        rate = {
            "status": 429,
            "json": FIXTURES["rate_limit_403"],
            "headers": {"x-ratelimit-remaining": "0", "x-ratelimit-reset": "1001"},
        }
        fake.on("GET", "/repos/example/docs/contents/README.md", rate)
        sleeps: list[float] = []
        with fake.client(sleeper=sleeps.append, now=lambda: 1000.0) as client:
            with pytest.raises(GitHubError) as exc_info:
                client.get_file("example", "docs", "README.md", "main")
        assert exc_info.value.status == 429
        assert "лимит" in str(exc_info.value)
        assert len(sleeps) == 3
        # исходный запрос + три повтора после ожиданий
        assert len(fake.calls) == 4

    def test_reset_too_far_is_error(self, fake):
        """Повреждённый заголовок сброса (сброс через час) — ошибка без ожидания."""
        fake.on(
            "GET", "/repos/example/docs/contents/README.md",
            {
                "status": 429,
                "json": FIXTURES["rate_limit_403"],
                "headers": {"x-ratelimit-remaining": "0", "x-ratelimit-reset": "99999"},
            },
        )
        sleeps: list[float] = []
        with fake.client(sleeper=sleeps.append, now=lambda: 1000.0) as client:
            with pytest.raises(GitHubError) as exc_info:
                client.get_file("example", "docs", "README.md", "main")
        assert exc_info.value.status == 429
        assert sleeps == []

    def test_unauthenticated_long_wait_advises_token(self, fake):
        """Без токена долгое ожидание сброса не выполняется — совет задать токен.

        Лимит без токена — 60 запросов в час, сброс наступает не скоро:
        ждать в диалоге источника бессмысленно, ошибка подсказывает
        задать github.token (с ним лимит 5 000 запросов в час).
        """
        fake.on(
            "GET", "/repos/example/docs/contents/README.md",
            {
                "status": 403,
                "json": FIXTURES["rate_limit_403"],
                "headers": {"x-ratelimit-remaining": "0", "x-ratelimit-reset": "1600"},
            },
        )
        sleeps: list[float] = []
        with fake.client(sleeper=sleeps.append, now=lambda: 1000.0) as client:
            with pytest.raises(GitHubError) as exc_info:
                client.get_file("example", "docs", "README.md", "main")
        assert exc_info.value.status == 429
        assert "токен" in str(exc_info.value)
        assert sleeps == []  # долгого ожидания не было
        assert len(fake.calls) == 1


class TestBranches:
    def test_list_branches_names(self, fake):
        """Ветки репозитория — имена для подсказки в диалоге источника."""
        fake.on("GET", "/repos/example/docs/branches", {"json": [
            {"name": "main", "commit": {"sha": "a" * 40}},
            {"name": "feature/stage-5", "commit": {"sha": "b" * 40}},
            {"name": "Main_test", "commit": {"sha": "c" * 40}},
        ]})
        with fake.client() as client:
            names = client.list_branches("example", "docs")
        assert names == ["main", "feature/stage-5", "Main_test"]

    def test_list_branches_paginated(self, fake):
        """Ветки читаются постранично, пока страница не вернёт меньше ста."""
        first_page = [{"name": f"b{i:03d}", "commit": {}} for i in range(100)]
        last_page = [{"name": "main", "commit": {}}]
        fake.on(
            "GET", "/repos/example/docs/branches",
            {"json": first_page}, {"json": last_page},
        )
        with fake.client() as client:
            names = client.list_branches("example", "docs")
        assert len(names) == 101
        assert names[0] == "b000" and names[-1] == "main"

    def test_list_branches_bad_body(self, fake):
        """Тело без JSON или не список — понятная ошибка, а не падение."""
        fake.on("GET", "/repos/example/docs/branches", {"content": b"<html>proxy</html>"})
        with fake.client() as client:
            with pytest.raises(GitHubError) as exc_info:
                client.list_branches("example", "docs")
        assert exc_info.value.status == 502

    def test_list_branches_repo_not_found(self, fake):
        """Несуществующий репозиторий — 404 с именем репозитория."""
        fake.on("GET", "/repos/example/missing/branches", {"status": 404, "json": FIXTURES["not_found_404"]})
        with fake.client() as client:
            with pytest.raises(GitHubError) as exc_info:
                client.list_branches("example", "missing")
        assert exc_info.value.status == 404
        assert "example/missing" in str(exc_info.value)


class TestNetwork:
    def test_retry_on_network_error(self, fake):
        """Ошибка сети: два сбоя, затем успех — запрос повторяется."""
        fake.on(
            "GET", "/repos/example/docs/contents/README.md",
            httpx.ConnectError("connection refused"),
            httpx.ConnectError("connection refused"),
            {"content": b"ok"},
        )
        sleeps: list[float] = []
        with fake.client(sleeper=sleeps.append) as client:
            data = client.get_file("example", "docs", "README.md", "main")
        assert data == b"ok"
        assert len(fake.calls) == 3
        assert sleeps == [0.5, 1.0]

    def test_gives_up_after_three_network_errors(self, fake):
        fake.on("GET", "/repos/example/docs/contents/README.md", httpx.ConnectError("down"))
        with fake.client(sleeper=lambda _seconds: None) as client:
            with pytest.raises(GitHubError) as exc_info:
                client.get_file("example", "docs", "README.md", "main")
        assert exc_info.value.status == 502
        assert "Не удалось соединиться" in str(exc_info.value)

    def test_server_error_retried(self, fake):
        """502 от GitHub повторяется и завершается ошибкой после трёх попыток."""
        fake.on("GET", "/repos/example/docs/git/trees/main", {"status": 502, "json": {}})
        with fake.client(sleeper=lambda _seconds: None) as client:
            with pytest.raises(GitHubError) as exc_info:
                client.get_tree("example", "docs", "main")
        assert exc_info.value.status == 502


class TestParams:
    def test_empty_owner_rejected(self):
        with GitHubClient(transport=httpx.MockTransport(lambda _r: httpx.Response(200, json={}))) as client:
            with pytest.raises(GitHubError):
                client.get_tree("", "docs", "main")

    def test_client_for_uses_config(self):
        """Клиент берёт токен, адрес и тайм-аут из config.ini."""
        from app.config import Config

        cfg = Config(github_token="t", github_api_base="https://api.example.com", github_request_timeout=7)
        client = client_for(cfg)
        assert client._client.base_url == "https://api.example.com"
        assert client._client.timeout.connect == 7.0
        assert client._client.headers["authorization"] == "Bearer t"
        client.close()

    def test_client_for_verify_ssl_true_by_default(self):
        """По умолчанию проверка SSL-сертификата включена."""
        from app.config import Config

        client = client_for(Config(github_token="t"))
        assert client.verify_ssl is True
        client.close()

    def test_client_for_verify_ssl_disabled_by_config(self):
        """github.verify_ssl = false — клиент не проверяет сертификат.

        Режим для сетей с подменённым сертификатом (корпоративный прокси,
        антивирус): без него соединение падает с CERTIFICATE_VERIFY_FAILED.
        """
        from app.config import Config

        cfg = Config(github_token="t", github_verify_ssl=False)
        assert cfg.github_verify_ssl is False
        client = client_for(cfg)
        assert client.verify_ssl is False
        # проверка дошла и до httpx: контекст сертификатов не требует его
        import ssl as _ssl
        assert client._client._transport._pool._ssl_context.verify_mode == _ssl.CERT_NONE
        client.close()

    def test_ssl_error_hint_mentions_verify_ssl(self, fake):
        """Ошибка сертификата подсказывает отключение github.verify_ssl."""
        fake.on(
            "GET", "/repos/example/docs/contents/README.md",
            httpx.ConnectError(
                "[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: "
                "unable to get local issuer certificate (_ssl.c:1147)"
            ),
        )
        with fake.client(sleeper=lambda _seconds: None) as client:
            with pytest.raises(GitHubError) as exc_info:
                client.get_file("example", "docs", "README.md", "main")
        message = str(exc_info.value)
        assert "Не удалось соединиться" in message
        assert "CERTIFICATE_VERIFY_FAILED" in message
        assert "github.verify_ssl = false" in message


class TestRemainingBranches:
    def test_rate_limit_reset_in_past_waits_one_second(self, fake):
        """Сброс уже прошёл — короткое ожидание в 1 секунду и повтор."""
        fake.on(
            "GET", "/repos/example/docs/contents/README.md",
            {
                "status": 403,
                "json": FIXTURES["rate_limit_403"],
                "headers": {"x-ratelimit-remaining": "0", "x-ratelimit-reset": "999"},
            },
            {"content": b"ok"},
        )
        sleeps: list[float] = []
        with fake.client(sleeper=sleeps.append, now=lambda: 1000.0) as client:
            data = client.get_file("example", "docs", "README.md", "main")
        assert data == b"ok"
        assert sleeps == [1.0]

    def test_truncated_subtree_recurses_deeper(self, fake):
        """Дерево папки тоже обрезано — спуск в подпапки по их sha."""
        fake.on(
            "GET", "/repos/example/docs/git/trees/main",
            {"json": FIXTURES["truncated_tree"]},
        )
        # дерево папки docs обрезано: видна только подпапка guide
        fake.on(
            "GET", "/repos/example/docs/git/trees/31ca9b7c7b1d1d0e1a5b3f0b2e2b9b4a6d5e7f80",
            {
                "json": {
                    "sha": "31ca9b7c7b1d1d0e1a5b3f0b2e2b9b4a6d5e7f80",
                    "tree": [{
                        "path": "docs/guide", "mode": "040000", "type": "tree",
                        "sha": "6a7b8c9d0e1f2a3b4c5d6e7f8a9b0c1d2e3f4a5b",
                    }],
                    "truncated": True,
                }
            },
        )
        fake.on(
            "GET", "/repos/example/docs/git/trees/6a7b8c9d0e1f2a3b4c5d6e7f8a9b0c1d2e3f4a5b",
            {"json": FIXTURES["docs_subtree"]},
        )
        with fake.client() as client:
            entries = client.get_tree("example", "docs", "main")
        files = sorted(entry.path for entry in entries if not entry.is_dir)
        assert files == ["docs/guide/install.md", "docs/overview.md"]

    def test_tree_skips_submodules(self, fake):
        """Объекты-подмодули (type commit) в дереве не участвуют в импорте."""
        payload = {
            "sha": "t" * 40,
            "tree": [
                {"path": "submodule", "mode": "160000", "type": "commit", "sha": "b" * 40},
                {"path": "real.md", "mode": "100644", "type": "blob", "sha": "c" * 40, "size": 2},
            ],
            "truncated": False,
        }
        fake.on("GET", "/repos/example/docs/git/trees/main", {"json": payload})
        with fake.client() as client:
            entries = client.get_tree("example", "docs", "main")
        assert [entry.path for entry in entries] == ["real.md"]

    def test_empty_repo_rejected(self):
        with GitHubClient(transport=httpx.MockTransport(lambda _r: httpx.Response(200, json={}))) as client:
            with pytest.raises(GitHubError) as exc_info:
                client.get_tree("example", "", "main")
        assert exc_info.value.status == 400

    def test_empty_branch_rejected(self):
        with GitHubClient(transport=httpx.MockTransport(lambda _r: httpx.Response(200, json={}))) as client:
            with pytest.raises(GitHubError) as exc_info:
                client.get_branch_commit("example", "docs", "  ")
        assert exc_info.value.status == 400

    def test_subtree_depth_capped(self, fake):
        """Глубина обхода обрезанных поддеревьев ограничена."""
        deep_tree = {
            "sha": "d" * 40,
            "tree": [
                {"path": "docs/very/deep/file.md", "mode": "100644", "type": "blob",
                 "sha": "c" * 40, "size": 2},
                {"path": "docs/very", "mode": "040000", "type": "tree", "sha": "d" * 40},
            ],
            "truncated": True,
        }
        fake.on("GET", "/repos/example/docs/git/trees/main", {"json": FIXTURES["truncated_tree"]})
        # дерево папки зациклено само на себе: обход останавливается по глубине
        fake.on("GET", "/repos/example/docs/git/trees/31ca9b7c7b1d1d0e1a5b3f0b2e2b9b4a6d5e7f80",
                {"json": deep_tree})
        fake.on("GET", "/repos/example/docs/git/trees/" + "d" * 40, {"json": deep_tree})
        with fake.client(sleeper=lambda _s: None) as client:
            entries = client.get_tree("example", "docs", "main")
        # файлы из зацикленного поддерева вошли, рекурсия завершилась
        assert any(not entry.is_dir for entry in entries)
