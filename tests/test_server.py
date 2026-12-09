"""Тесты сервера app/server.py: защита, /api/health, статические файлы (шаг 1.5)."""
from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import db as app_db
from app.config import Config
from app.server import ALLOWED_HOSTS, MUTATING_METHODS, create_app, web_dir


@pytest.fixture
def app_no_db():
    """Приложение без настроенного соединения: /api/health сообщает о недоступной базе."""
    app_db.set_engine(None)
    return create_app(Config(user_name="Тестировщик"))


@pytest.fixture
def client(app_no_db):
    """Клиент с заголовком интерфейса: сервер принимает такие запросы."""
    return TestClient(app_no_db, base_url="http://127.0.0.1", headers={"X-Requested-With": "XMLHttpRequest"})


class TestHealth:
    def test_health_without_database(self, client):
        response = client.get("/api/health")
        assert response.status_code == 200
        data = response.json()
        assert data["app"] == "Documentation Editor"
        assert data["version"]
        assert data["database"] == "недоступна"
        assert data["server_version"] is None
        assert data["user"] == "Тестировщик"

    def test_health_with_database(self, prepared_schema):
        from tests.conftest import make_test_config

        cfg = make_test_config()
        app_db.reset_engine(cfg)
        try:
            app = create_app(cfg)
            client = TestClient(app, base_url="http://127.0.0.1")
            response = client.get("/api/health")
            assert response.status_code == 200
            data = response.json()
            assert data["database"] == "ок"
            assert data["server_version"]
        finally:
            app_db.reset_engine(None)


class TestHostProtection:
    """Запрос с посторонним заголовком Host получает 403."""

    @pytest.mark.parametrize("host", ["evil.example.com", "192.168.1.5", "localhost.local"])
    def test_foreign_host_rejected(self, app_no_db, host):
        client = TestClient(app_no_db, base_url="http://127.0.0.1")
        response = client.get("/api/health", headers={"Host": host})
        assert response.status_code == 403
        assert "только с этого компьютера" in response.json()["detail"]

    @pytest.mark.parametrize("host", ["127.0.0.1", "127.0.0.1:8097", "localhost", "localhost:9000", "[::1]:8097"])
    def test_local_hosts_accepted(self, app_no_db, host):
        client = TestClient(app_no_db, base_url="http://127.0.0.1")
        response = client.get("/api/health", headers={"Host": host})
        assert response.status_code == 200


class TestMutatingRequestsProtection:
    """Запросы POST/PUT/DELETE без X-Requested-With отклоняются."""

    @pytest.mark.parametrize("method", ["POST", "PUT", "DELETE", "PATCH"])
    def test_mutating_without_header_rejected(self, app_no_db, method):
        client = TestClient(app_no_db, base_url="http://127.0.0.1")
        response = client.request(method, "/api/settings", json={"settings": {}})
        assert response.status_code == 403
        assert "X-Requested-With" in response.json()["detail"]

    def test_get_does_not_require_header(self, app_no_db):
        client = TestClient(app_no_db, base_url="http://127.0.0.1")
        response = client.get("/api/settings")
        assert response.status_code == 200

    def test_mutating_with_wrong_header_rejected(self, app_no_db):
        client = TestClient(app_no_db, base_url="http://127.0.0.1", headers={"X-Requested-With": "fetch"})
        response = client.post("/api/settings", json={"settings": {}})
        assert response.status_code == 403

    def test_constants(self):
        assert MUTATING_METHODS == {"POST", "PUT", "DELETE", "PATCH"}
        assert "127.0.0.1" in ALLOWED_HOSTS


class TestStaticFiles:
    def test_index_served(self, client):
        response = client.get("/")
        assert response.status_code == 200
        assert "Документация" in response.text

    def test_css_served(self, client):
        response = client.get("/css/app.css")
        assert response.status_code == 200
        assert "COLOR_HEADER" in response.text or "--color-header" in response.text

    def test_vendor_served(self, client):
        response = client.get("/vendor/markdown-it.min.js")
        assert response.status_code == 200
        assert "markdown-it" in response.text[:100]

    def test_missing_static_returns_404(self, client):
        response = client.get("/no-such-file.html")
        assert response.status_code == 404


class TestWebDir:
    def test_web_dir_from_source(self):
        root = web_dir()
        assert (root / "index.html").exists()

    def test_web_dir_when_frozen(self, monkeypatch, tmp_path: Path):
        (tmp_path / "web").mkdir()
        monkeypatch.setattr("sys.frozen", True, raising=False)
        monkeypatch.setattr("sys._MEIPASS", str(tmp_path), raising=False)
        assert web_dir() == tmp_path / "web"


def test_project_root():
    from app.server import project_root

    assert (project_root() / "main.py").exists()
