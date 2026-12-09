"""Тесты API настроек app/api/settings.py и точки входа main.py (шаг 1.2, 1.5)."""
from __future__ import annotations

import configparser
import socket
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import db as app_db
from app.config import load_config
from app.server import create_app
from main import find_free_port, open_browser_later, run

pytestmark = pytest.mark.no_db


@pytest.fixture
def app_with_config(tmp_path: Path):
    """Приложение с конфигурацией во временном файле."""
    app_db.set_engine(None)
    cfg, _created = load_config(tmp_path / "config.ini")
    app = create_app(cfg)
    return app, tmp_path / "config.ini"


@pytest.fixture
def client(app_with_config):
    app, _ = app_with_config
    return TestClient(app, base_url="http://127.0.0.1", headers={"X-Requested-With": "XMLHttpRequest"})


class TestGetSettings:
    def test_masks_secrets(self, client):
        response = client.get("/api/settings")
        assert response.status_code == 200
        data = response.json()
        settings = data["settings"]
        assert settings["server.port"] == 8097
        assert settings["database.password"] == ""  # пустой пароль не маскируется
        assert settings["github.token"] == ""


class TestPutSettings:
    def test_updates_values_and_saves_file(self, app_with_config, client):
        _, config_path = app_with_config
        response = client.put(
            "/api/settings",
            json={"settings": {"server.port": 8123, "user.name": "Новый автор"}},
        )
        assert response.status_code == 200
        data = response.json()
        assert data["settings"]["server.port"] == 8123
        assert data["settings"]["user.name"] == "Новый автор"
        parser = configparser.ConfigParser()
        parser.read(config_path, encoding="utf-8")
        assert parser.get("server", "port") == "8123"
        assert parser.get("user", "name") == "Новый автор"

    def test_unknown_parameter_rejected(self, client):
        response = client.put(
            "/api/settings", json={"settings": {"unknown.param": 1}}
        )
        assert response.status_code == 400
        assert "unknown.param" in response.json()["detail"]

    def test_invalid_port_rejected(self, client):
        response = client.put("/api/settings", json={"settings": {"server.port": 0}})
        assert response.status_code == 400
        assert "server.port" in response.json()["detail"]

    def test_empty_secret_keeps_previous(self, app_with_config, client):
        _, config_path = app_with_config
        # Сначала задать пароль.
        response = client.put(
            "/api/settings", json={"settings": {"database.password": "секрет"}}
        )
        assert response.status_code == 200
        parser = configparser.ConfigParser()
        parser.read(config_path, encoding="utf-8")
        assert parser.get("database", "password") == "секрет"
        # Затем сохранить настройку с пустым паролем — прежнее значение сохраняется.
        response = client.put(
            "/api/settings", json={"settings": {"server.port": 8098, "database.password": ""}}
        )
        assert response.status_code == 200
        parser.read(config_path, encoding="utf-8")
        assert parser.get("database", "password") == "секрет"
        assert parser.get("server", "port") == "8098"

    def test_masked_secret_is_ignored(self, app_with_config, client):
        """Ответ GET можно вернуть в PUT: *** не затирает значение."""
        _, config_path = app_with_config
        client.put("/api/settings", json={"settings": {"database.password": "пароль123"}})
        response = client.put(
            "/api/settings", json={"settings": {"database.password": "***"}}
        )
        assert response.status_code == 200
        parser = configparser.ConfigParser()
        parser.read(config_path, encoding="utf-8")
        assert parser.get("database", "password") == "пароль123"


# ======================================================================
# main.py
# ======================================================================
class TestFindFreePort:
    def test_free_port_returned_as_is(self):
        port = find_free_port(58000)
        assert 58000 <= port < 58020

    def test_busy_port_skipped(self):
        # Занять порт явно и проверить, что find_free_port его обходит.
        blocker = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        blocker.bind(("127.0.0.1", 0))
        busy_port = blocker.getsockname()[1]
        blocker.listen(1)
        try:
            chosen = find_free_port(busy_port)
            assert chosen != busy_port
            assert busy_port + 1 <= chosen < busy_port + 20
        finally:
            blocker.close()

    def test_all_busy_returns_start(self, monkeypatch):
        def always_busy(address, port):
            raise OSError("занят")

        class BusySocket:
            def __init__(self, *args, **kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def bind(self, address):
                raise OSError("занят")

        monkeypatch.setattr(socket, "socket", lambda *a, **k: BusySocket())
        assert find_free_port(8097) == 8097


class TestBrowserAndRun:
    def test_open_browser_later_starts_timer(self, monkeypatch):
        opened = []
        monkeypatch.setattr("webbrowser.open", lambda url: opened.append(url))
        timer = open_browser_later("http://127.0.0.1:8097/", delay=0.01)
        timer.join(2)
        assert opened == ["http://127.0.0.1:8097/"]

    def test_run_with_unreachable_database_prints_warning(self, tmp_path: Path, capsys, monkeypatch):
        """При недоступной базе сервер всё равно запускается (шаг 1.5)."""
        config_path = tmp_path / "config.ini"
        cfg, _created = load_config(config_path)
        cfg.server_port = 8097
        cfg.db_port = 1  # заведомо закрытый порт
        cfg.db_host = "127.0.0.1"
        cfg.server_open_browser = False
        from app.config import save_config

        save_config(config_path, cfg)

        import uvicorn

        monkeypatch.setattr(uvicorn, "run", lambda *args, **kwargs: None)
        code = run(config_path)
        output = capsys.readouterr().out
        assert code == 0
        assert "недоступна" in output
        assert "Страница приложения: http://127.0.0.1:8097/" in output
        assert "Documentation Editor" in output

    def test_run_creates_default_config(self, tmp_path: Path, capsys, monkeypatch):
        import uvicorn

        monkeypatch.setattr(uvicorn, "run", lambda *args, **kwargs: None)
        config_path = tmp_path / "config.ini"
        code = run(config_path)
        assert code == 0
        assert config_path.exists()
        assert "Создан файл настройки" in capsys.readouterr().out
