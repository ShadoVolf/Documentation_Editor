"""Тесты API настроек (шаг 1.2) и точки входа main.py (шаги 1.5, 6.2)."""
from __future__ import annotations

import configparser
import socket
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import main as main_module
from app import db as app_db
from app.config import load_config
from app.server import create_app
from main import find_free_port, open_browser_later, run, serve_and_wait_for_enter, wait_for_enter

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
        assert data["github_token_hint"] == ""  # токен не задан — маски нет

    def test_saved_token_visible_by_mask(self, client):
        """Сохранённый токен виден маской: первые и последние символы.

        По маске в диалоге настроек видно, что токен сохранён и какой
        именно; целиком токен не возвращается.
        """
        client.put(
            "/api/settings",
            json={"settings": {"github.token": "ghp_PFyy0000000000000Dly"}},
        )
        response = client.get("/api/settings")
        data = response.json()
        assert data["settings"]["github.token"] == "***"
        assert data["github_token_hint"] == "ghp_••••••0Dly"

    def test_short_token_has_no_mask(self, client):
        """Короткое значение не показывается даже маской."""
        client.put("/api/settings", json={"settings": {"github.token": "short"}})
        data = client.get("/api/settings").json()
        assert data["settings"]["github.token"] == "***"
        assert data["github_token_hint"] == ""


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


class TestDeleteToken:
    def test_removes_saved_token(self, app_with_config, client):
        """DELETE /api/settings/token стирает токен сразу, без перезапуска."""
        _, config_path = app_with_config
        client.put(
            "/api/settings",
            json={"settings": {"github.token": "ghp_PFyy0000000000000Dly"}},
        )
        assert client.get("/api/settings").json()["github_token_hint"] == "ghp_••••••0Dly"

        response = client.delete("/api/settings/token")
        assert response.status_code == 200
        data = response.json()
        assert data["settings"]["github.token"] == ""
        assert data["github_token_hint"] == ""

        # Токена больше нет ни на диске, ни в настройках приложения.
        parser = configparser.ConfigParser()
        parser.read(config_path, encoding="utf-8")
        assert parser.get("github", "token") == ""
        after = client.get("/api/settings").json()
        assert after["settings"]["github.token"] == ""
        assert after["github_token_hint"] == ""

    def test_delete_without_token_conflict(self, client):
        response = client.delete("/api/settings/token")
        assert response.status_code == 409
        assert "не задан" in response.json()["detail"]


# ======================================================================
# main.py
# ======================================================================
class TestConfigureConsole:
    def test_reconfigures_stdout_and_stderr_to_utf8(self, monkeypatch):
        """Шаг 6.2: печать русских сообщений не падает на cp1252 (Windows)."""
        import main as main_module

        reconfigured = {}

        class FakeStream:
            def reconfigure(self, **kwargs):
                reconfigured.update(kwargs)

        monkeypatch.setattr(main_module.sys, "stdout", FakeStream())
        monkeypatch.setattr(main_module.sys, "stderr", FakeStream())
        main_module.configure_console()
        assert reconfigured["encoding"] == "utf-8"
        assert reconfigured["errors"] == "replace"

    def test_tolerates_streams_without_reconfigure(self, monkeypatch):
        import main as main_module

        monkeypatch.setattr(main_module.sys, "stdout", object())
        monkeypatch.setattr(main_module.sys, "stderr", None)
        main_module.configure_console()  # не поднимает исключений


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
        """При недоступной базе открывается мастер подключения (шаг 6.2)."""
        config_path = tmp_path / "config.ini"
        cfg, _created = load_config(config_path)
        cfg.server_port = 8097
        cfg.db_port = 1  # заведомо закрытый порт
        cfg.db_host = "127.0.0.1"
        cfg.server_open_browser = False
        from app.config import save_config

        save_config(config_path, cfg)

        monkeypatch.setattr(main_module, "serve_and_wait_for_enter", lambda *a, **k: 0)
        code = run(config_path)
        output = capsys.readouterr().out
        assert code == 0
        assert "недоступна" in output
        assert "Откроется мастер подключения" in output
        assert "Страница приложения: http://127.0.0.1:8097/#setup" in output
        assert "Documentation Editor" in output

    def test_run_creates_default_config(self, tmp_path: Path, capsys, monkeypatch):
        """Первый запуск: файл создан, в браузере откроется мастер (шаг 6.2)."""
        monkeypatch.setattr(main_module, "serve_and_wait_for_enter", lambda *a, **k: 0)
        config_path = tmp_path / "config.ini"
        code = run(config_path)
        assert code == 0
        assert config_path.exists()
        output = capsys.readouterr().out
        assert "Создан файл настройки" in output
        assert "#setup" in output

    def test_run_with_broken_config_prints_error(self, tmp_path: Path, capsys, monkeypatch):
        """Ошибка в файле настройки — понятное сообщение и код возврата 1."""
        config_path = tmp_path / "config.ini"
        config_path.write_text(
            "[server]\nport = не_число\n", encoding="utf-8"
        )
        waited = []
        monkeypatch.setattr(main_module, "wait_for_enter", lambda message: waited.append(message))
        code = run(config_path)
        output = capsys.readouterr().out
        assert code == 1
        assert "Ошибка в файле настройки" in output
        assert "server.port" in output
        assert waited and "Enter для выхода" in waited[0]

    def test_wait_for_enter_handles_closed_input(self, monkeypatch, capsys):
        """Закрытый ввод (EOF) не считается ошибкой: окно exe не виснет."""

        def raise_eof(_prompt=""):
            print(_prompt)
            raise EOFError

        monkeypatch.setattr("builtins.input", raise_eof)
        wait_for_enter("Нажмите Enter")  # не поднимает исключений
        assert "Нажмите Enter" in capsys.readouterr().out

    def test_server_serves_until_enter(self, monkeypatch):
        """Шаг 6.2: сервер отвечает на /api/health и останавливается по Enter."""
        import threading
        import time as time_module
        import urllib.request

        from app import db as app_db
        from app.config import Config as AppConfig
        from app.server import create_app as build_app

        released = threading.Event()

        def fake_input(_prompt=""):
            released.wait(30)
            return ""

        monkeypatch.setattr("builtins.input", fake_input)
        app_db.set_engine(None)
        cfg = AppConfig()
        cfg.server_open_browser = False
        app = build_app(cfg)
        port = find_free_port(58100)
        url = f"http://127.0.0.1:{port}/"
        result: dict = {}
        thread = threading.Thread(
            target=lambda: result.setdefault(
                "code", serve_and_wait_for_enter(app, cfg, port, url)
            ),
            daemon=True,
        )
        thread.start()
        deadline = time_module.monotonic() + 30
        last_error: Exception | None = None
        while time_module.monotonic() < deadline:
            try:
                with urllib.request.urlopen(f"{url}api/health", timeout=2) as response:
                    assert response.status == 200
                    break
            except Exception as exc:  # noqa: BLE001 — сервер ещё поднимается
                last_error = exc
                time_module.sleep(0.1)
        else:
            raise AssertionError(f"сервер не ответил на /api/health: {last_error}")
        released.set()
        thread.join(30)
        assert not thread.is_alive()
        assert result.get("code") == 0
