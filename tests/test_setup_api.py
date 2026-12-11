"""Тесты мастера первого запуска (шаг 6.2): app/api/setup.py и main.py.

Критерии готовности шага 6.2:
  * параметры сервера, базы данных и имя пользователя вводятся в мастере
    (разметка и контракты интерфейса — tests/test_web_ui.py);
  * мастер проверяет соединение и сохраняет параметры в config.ini;
  * после сохранения открывается документация (перезагрузка страницы);
  * повторный запуск не требует ввода параметров — файл прочитан,
    соединение восстановлено;
  * параметры, с которыми база недоступна, не сохраняются;
  * понятные ошибки: сервер недоступен, отказ в доступе, база не найдена.

Часть тестов не требует базы (маркер no_db), часть выполняется на
тестовой базе, как остальные интеграционные тесты.
"""
from __future__ import annotations

import configparser

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text as sql_text

from app import db as app_db
from app.api.setup import SetupPayload, make_candidate, probe_database
from app.config import Config, save_config
from app.server import create_app
from tests.conftest import make_test_config

XRW = {"X-Requested-With": "XMLHttpRequest"}


def _payload(**overrides) -> SetupPayload:
    values = dict(host="127.0.0.1", port=3306, name="dashboard", user="doceditor")
    values.update(overrides)
    return SetupPayload(**values)


def _db_params(cfg: Config, **overrides) -> dict:
    values = {
        "host": cfg.db_host,
        "port": cfg.db_port,
        "name": cfg.db_name,
        "user": cfg.db_user,
        "password": cfg.db_password,
    }
    values.update(overrides)
    return values


# ----------------------------------------------------------------------
# Чистая логика без базы
# ----------------------------------------------------------------------
@pytest.mark.no_db
class TestMakeCandidate:
    def test_empty_password_keeps_previous(self):
        cfg = Config()
        cfg.db_password = "старый_пароль"
        candidate = make_candidate(cfg, _payload(password=""))
        assert candidate.db_password == "старый_пароль"

    def test_new_password_replaces(self):
        cfg = Config()
        cfg.db_password = "старый_пароль"
        candidate = make_candidate(cfg, _payload(password="новый"))
        assert candidate.db_password == "новый"

    def test_empty_values_fall_back_to_defaults(self):
        """Пустые поля мастера не превращаются в пустые параметры настройки."""
        cfg = Config()
        candidate = make_candidate(cfg, _payload(host="  ", name="", user=" "))
        assert candidate.db_host == "127.0.0.1"
        assert candidate.db_name == "dashboard"
        assert candidate.db_user == "doceditor"

    def test_explicit_values_win(self):
        cfg = Config()
        candidate = make_candidate(
            cfg, _payload(host=" db.local ", port=3307, name="docs", user="admin")
        )
        assert candidate.db_host == "db.local"
        assert candidate.db_port == 3307
        assert candidate.db_name == "docs"
        assert candidate.db_user == "admin"

    def test_probe_database_unreachable(self):
        """Недоступный сервер: словарь с понятным сообщением, без трассировки."""
        cfg = Config()
        cfg.db_host = "127.0.0.1"
        cfg.db_port = 1
        result = probe_database(cfg)
        assert result["ok"] is False
        assert result["detail"]


# ----------------------------------------------------------------------
# API мастера без доступной базы
# ----------------------------------------------------------------------
@pytest.fixture
def unit_client(tmp_path):
    """Приложение с config.ini во временном каталоге и без движка базы."""
    app_db.set_engine(None)
    cfg = Config()
    cfg.source_path = tmp_path / "config.ini"
    save_config(cfg.source_path, cfg)
    return TestClient(create_app(cfg), base_url="http://127.0.0.1", headers=XRW)


@pytest.mark.no_db
class TestSetupWithoutDatabase:
    def test_check_rejects_invalid_params(self, unit_client):
        response = unit_client.post(
            "/api/setup/check", json={"host": "", "port": 0, "name": "x", "user": "y"}
        )
        assert response.status_code == 400
        assert "database.port" in response.json()["detail"]

    def test_check_reports_unreachable_database(self, unit_client):
        response = unit_client.post(
            "/api/setup/check",
            json={"host": "127.0.0.1", "port": 1, "name": "dashboard", "user": "doceditor"},
        )
        assert response.status_code == 200
        result = response.json()
        assert result["ok"] is False
        assert result["detail"]
        # Понятное сообщение вместо трассировки SQLAlchemy.
        assert "SELECT" not in result["detail"]

    def test_save_rejects_unreachable_database(self, unit_client, tmp_path):
        """Негодные параметры не сохраняются: config.ini остаётся прежним."""
        config_path = tmp_path / "config.ini"
        before = config_path.read_text(encoding="utf-8")
        response = unit_client.post(
            "/api/setup/save",
            json={"host": "127.0.0.1", "port": 1, "name": "dashboard",
                  "user": "doceditor", "user_name": "Автор"},
        )
        assert response.status_code == 400
        assert response.json()["detail"]
        assert config_path.read_text(encoding="utf-8") == before

    def test_check_and_save_use_the_same_rules(self, unit_client):
        """Одинаковые параметры дают одинаковый вердикт в check и save."""
        params = {"host": "127.0.0.1", "port": 1, "name": "dashboard", "user": "doceditor"}
        checked = unit_client.post("/api/setup/check", json=params).json()
        saved = unit_client.post("/api/setup/save", json=params)
        assert checked["ok"] is False
        assert saved.status_code == 400
        assert saved.json()["detail"] == checked["detail"]


# ----------------------------------------------------------------------
# API мастера на тестовой базе (CI: MySQL 8)
# ----------------------------------------------------------------------
@pytest.fixture
def db_client(tmp_path):
    cfg = make_test_config()
    cfg.source_path = tmp_path / "config.ini"
    save_config(cfg.source_path, cfg)
    app_db.reset_engine(cfg)
    try:
        yield TestClient(create_app(cfg), base_url="http://127.0.0.1", headers=XRW), cfg, tmp_path
    finally:
        app_db.reset_engine(None)


class TestSetupWithDatabase:
    def test_check_ok_on_test_database(self, db_client):
        client, cfg, _tmp = db_client
        response = client.post("/api/setup/check", json=_db_params(cfg))
        assert response.status_code == 200
        result = response.json()
        assert result["ok"] is True
        assert result["server_version"]
        assert any("Соединение установлено" in m for m in result["messages"])
        assert any("Право на создание таблиц есть" in m for m in result["messages"])
        assert any("Таблицы приложения и программы на месте" in m for m in result["messages"])

    def test_check_reports_missing_tables(self, db_client):
        """В пустой базе мастер подсказывает, что таблицы ещё не созданы."""
        client, cfg, _tmp = db_client
        scratch = "de_setup_scratch_db"
        with app_db.get_engine().connect() as conn:
            conn.execute(sql_text(
                f"CREATE DATABASE IF NOT EXISTS `{scratch}` CHARACTER SET utf8mb4"
            ))
            conn.commit()
        try:
            response = client.post("/api/setup/check", json=_db_params(cfg, name=scratch))
            assert response.status_code == 200
            result = response.json()
            assert result["ok"] is True
            joined = " ".join(result["messages"])
            assert "Таблицы приложения отсутствуют" in joined
            assert "programs_type" in joined
        finally:
            with app_db.get_engine().connect() as conn:
                conn.execute(sql_text(f"DROP DATABASE IF EXISTS `{scratch}`"))
                conn.commit()

    def test_check_wrong_password_message(self, db_client):
        client, cfg, _tmp = db_client
        response = client.post(
            "/api/setup/check", json=_db_params(cfg, password="wrong-password")
        )
        assert response.status_code == 200
        result = response.json()
        assert result["ok"] is False
        assert "отказал в доступе" in result["detail"]

    def test_check_cyrillic_password_message(self, db_client):
        """Кириллица в пароле не дойдёт до MySQL — понятное сообщение сразу."""
        client, cfg, _tmp = db_client
        response = client.post(
            "/api/setup/check", json=_db_params(cfg, password="неверный")
        )
        assert response.status_code == 200
        result = response.json()
        assert result["ok"] is False
        assert "Пароль базы содержит символы" in result["detail"]

    def test_check_unknown_database_message(self, db_client):
        client, cfg, _tmp = db_client
        response = client.post("/api/setup/check", json=_db_params(cfg, name="нет_такой_базы"))
        assert response.status_code == 200
        result = response.json()
        assert result["ok"] is False
        assert "База данных не найдена" in result["detail"]

    def test_save_writes_config_and_reconnects(self, db_client):
        client, cfg, tmp_path = db_client
        response = client.post(
            "/api/setup/save",
            json={**_db_params(cfg), "user_name": "Автор из мастера",
                  "server_port": cfg.server_port},
        )
        assert response.status_code == 200
        result = response.json()
        assert result["ok"] is True
        assert result["database"] == "ок"
        parser = configparser.ConfigParser()
        parser.read(tmp_path / "config.ini", encoding="utf-8")
        assert parser.get("database", "host") == cfg.db_host
        assert parser.get("database", "name") == cfg.db_name
        assert parser.get("user", "name") == "Автор из мастера"
        # Сохранение пересоздало соединение: приложение уже работает с базой.
        health = client.get("/api/health").json()
        assert health["database"] == "ок"
        # Повторный запуск не требует ввода параметров: конфигурация
        # приложения обновлена без перезапуска процесса.
        assert client.app.state.config.db_name == cfg.db_name

    def test_save_keeps_previous_password(self, db_client):
        """Пустое поле пароля при сохранении не затирает сохранённый пароль."""
        client, cfg, tmp_path = db_client
        response = client.post("/api/setup/save", json={**_db_params(cfg), "password": ""})
        assert response.status_code == 200
        parser = configparser.ConfigParser()
        parser.read(tmp_path / "config.ini", encoding="utf-8")
        assert parser.get("database", "password") == cfg.db_password

    def test_save_without_config_path(self, db_client):
        client, cfg, _tmp = db_client
        saved = client.app.state.config.source_path
        client.app.state.config.source_path = None
        try:
            response = client.post("/api/setup/save", json=_db_params(cfg))
            assert response.status_code == 500
            assert "не определён" in response.json()["detail"]
        finally:
            client.app.state.config.source_path = saved

    def test_check_reports_missing_create_rights(self, db_client):
        """Пользователь без права CREATE: мастер предупреждает об инициализации."""
        client, cfg, _tmp = db_client
        with app_db.get_engine().connect() as conn:
            conn.execute(sql_text("DROP USER IF EXISTS 'de_nocreate'@'%'"))
            conn.execute(sql_text(
                "CREATE USER 'de_nocreate'@'%' IDENTIFIED BY 'nocreate-pass'"
            ))
            conn.execute(sql_text(
                "GRANT SELECT, INSERT, UPDATE, DELETE ON `"
                f"{cfg.db_name}`.* TO 'de_nocreate'@'%'"
            ))
            conn.commit()
        try:
            response = client.post(
                "/api/setup/check",
                json=_db_params(cfg, user="de_nocreate", password="nocreate-pass"),
            )
            assert response.status_code == 200
            result = response.json()
            assert result["ok"] is True  # соединение есть, но право отсутствует
            assert any("Нет права на создание таблиц" in m for m in result["messages"])
        finally:
            with app_db.get_engine().connect() as conn:
                conn.execute(sql_text("DROP USER IF EXISTS 'de_nocreate'@'%'"))
                conn.commit()

    def test_save_rejects_invalid_params(self, db_client):
        client, cfg, _tmp = db_client
        response = client.post(
            "/api/setup/save", json=_db_params(cfg, port=0)
        )
        assert response.status_code == 400
        assert "database.port" in response.json()["detail"]

    def test_save_reports_write_error(self, db_client, tmp_path):
        client, cfg, _tmp = db_client
        saved = client.app.state.config.source_path
        client.app.state.config.source_path = tmp_path / "нет_такого_каталога" / "config.ini"
        try:
            response = client.post("/api/setup/save", json=_db_params(cfg))
            assert response.status_code == 500
            assert "Не удалось записать файл настройки" in response.json()["detail"]
        finally:
            client.app.state.config.source_path = saved

    def test_save_reports_reset_error_and_port_note(self, db_client, tmp_path, monkeypatch):
        """Сбой пересоздания соединения не теряется, а смене порта есть примечание."""

        from app.db import DatabaseError

        client, cfg, tmp_path = db_client

        def broken_reset(_cfg):
            raise DatabaseError("тест: сброс соединения не удался")

        monkeypatch.setattr("app.api.setup.reset_engine", broken_reset)
        new_port = cfg.server_port + 1
        response = client.post(
            "/api/setup/save",
            json={**_db_params(cfg), "server_port": new_port},
        )
        assert response.status_code == 200
        result = response.json()
        assert result["ok"] is True
        assert result["database"] == "тест: сброс соединения не удался"
        assert f"Порт сервера сменится на {new_port} после перезапуска" in result["note"]


# ----------------------------------------------------------------------
# main.py: мастер при первом запуске, документация при доступной базе
# ----------------------------------------------------------------------
class TestRunOpensWizard:
    def test_run_with_database_ok_opens_documentation(self, tmp_path, capsys, monkeypatch):
        """База доступна — открывается документация, а не мастер."""
        import main

        cfg = make_test_config()
        cfg.server_open_browser = False
        config_path = tmp_path / "config.ini"
        save_config(config_path, cfg)
        monkeypatch.setattr(main, "serve_and_wait_for_enter", lambda *a, **k: 0)
        previous = app_db._engine
        try:
            code = main.run(config_path)
        finally:
            app_db.set_engine(previous)
        assert code == 0
        output = capsys.readouterr().out
        assert "доступна" in output
        assert "#setup" not in output
