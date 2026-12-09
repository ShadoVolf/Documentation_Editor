"""Тесты веток ошибок конфигурации, API настроек и сервера (дополнение)."""
from __future__ import annotations

import configparser
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import db as app_db
from app.config import Config, ConfigError, load_config, save_config, validate_config
from app.server import create_app

pytestmark = pytest.mark.no_db


# ----------------------------------------------------------------------
# config.py: редкие ветки
# ----------------------------------------------------------------------
class TestConfigEdgeBranches:
    def test_load_config_broken_encoding(self, tmp_path: Path):
        """Файл в недопустимой кодировке не читается — понятная ошибка."""
        path = tmp_path / "config.ini"
        path.write_bytes(b"[server]\nhost = \xff\xfe\x00\n")
        with pytest.raises(ConfigError, match="UTF-8"):
            load_config(path)

    def test_save_config_without_path_uses_default(self, tmp_path: Path, monkeypatch):

        target = tmp_path / "default.ini"
        monkeypatch.setenv("DOCUMENTATION_EDITOR_CONFIG", str(target))
        cfg = Config()
        save_config(None, cfg)
        assert target.exists()

    def test_validate_empty_db_fields(self):
        for field, message in (
            ("db_host", "database.host"),
            ("db_name", "database.name"),
            ("db_user", "database.user"),
        ):
            cfg = Config(**{field: ""})
            with pytest.raises(ConfigError, match=message):
                validate_config(cfg)


# ----------------------------------------------------------------------
# settings API: ветки преобразования значений и ошибок записи
# ----------------------------------------------------------------------
@pytest.fixture
def app_cfg(tmp_path: Path):
    app_db.set_engine(None)
    cfg, _ = load_config(tmp_path / "config.ini")
    return create_app(cfg), tmp_path / "config.ini"


@pytest.fixture
def api_client(app_cfg):
    app, _ = app_cfg
    return TestClient(app, base_url="http://127.0.0.1", headers={"X-Requested-With": "XMLHttpRequest"})


class TestApplyUpdatesBranches:
    def test_non_numeric_port_rejected(self, api_client):
        response = api_client.put(
            "/api/settings", json={"settings": {"server.port": "abc"}}
        )
        assert response.status_code == 400
        assert "ожидается целое число" in response.json()["detail"]

    def test_open_browser_string_accepted(self, app_cfg, api_client):
        response = api_client.put(
            "/api/settings", json={"settings": {"server.open_browser": "нет"}}
        )
        assert response.status_code == 200
        assert response.json()["settings"]["server.open_browser"] is False
        parser = configparser.ConfigParser()
        parser.read(app_cfg[1], encoding="utf-8")
        assert parser.get("server", "open_browser") == "False"


class TestSaveErrorBranches:
    def test_unwritable_config_file(self, app_cfg, api_client, monkeypatch):
        app, config_path = app_cfg
        # Сделать запись в файл невозможной: config.ini — каталог.
        config_path.unlink()
        config_path.mkdir()
        response = api_client.put("/api/settings", json={"settings": {"user.name": "X"}})
        assert response.status_code == 500
        assert "Не удалось записать файл настройки" in response.json()["detail"]
        config_path.rmdir()


class TestDbStateAfterSave:
    def test_save_reports_database_state(self, app_cfg, api_client):
        response = api_client.put(
            "/api/settings", json={"settings": {"database.name": "no_such_db"}}
        )
        assert response.status_code == 200
        assert "database" in response.json()


# ----------------------------------------------------------------------
# server.py: ветка отсутствующего каталога интерфейса и обработчик ошибок БД
# ----------------------------------------------------------------------
class TestServerBranches:
    def test_missing_web_dir_mounts_nothing(self, monkeypatch, tmp_path: Path):
        client = TestClient(
            create_app(Config()), base_url="http://127.0.0.1"
        )  # базовый вариант: каталог есть
        assert client.get("/css/app.css").status_code == 200

        monkeypatch.setattr("app.server.web_dir", lambda: tmp_path / "absent")
        app = create_app(Config())
        client2 = TestClient(app, base_url="http://127.0.0.1")
        # Статические файлы не смонтированы — страница не отдаётся.
        assert client2.get("/").status_code in (404, 405)

    def test_database_error_handler(self, app_cfg, api_client, monkeypatch):
        """Ошибка базы в обработчике превращается в ответ с сообщением."""
        app, _ = app_cfg

        def broken_check():
            raise app_db.DatabaseError("Проверка не удалась: нет соединения")

        monkeypatch.setattr("app.server.check_connection", broken_check)
        response = api_client.get("/api/health")
        # Необработанная ошибка базы даёт единый ответ 500 с понятным сообщением.
        assert response.status_code == 500
        assert "нет соединения" in response.json()["detail"]
