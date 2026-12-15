"""Шаг 11.1: доступ по сети, вход из таблицы «Пользователи» БД, права ролей.

Тесты не требуют базы (маркер no_db): обращения к БД подменяются
заглушками через monkeypatch. Проверяются:

    * параметры config.ini [auth] source/users_table/roles_table/admin_role;
    * проверка пароля из общей таблицы (открытый текст, MD5/SHA-1/SHA-256);
    * подбор колонок таблицы пользователей по синонимам;
    * имя роли из справочника users_roles_id и сравнение с «Администратор»;
    * dispatch authenticate: db → sync внешнего пользователя, запасной
      локальный вход при неготовой схеме, отказ при неверном пароле
      существующего пользователя общей таблицы;
    * маркер external-db не проходит локальную проверку пароля;
    * middleware: чтение — любой роли, запись — только администратору;
    * включение входа без локальных пользователей — только с готовой
      таблицей «Пользователи» (PUT /api/settings);
    * проверка таблицы для настроек (GET /api/auth/db-check).
"""
from __future__ import annotations

import hashlib

import pytest
from fastapi.testclient import TestClient

from app import db as app_db
from app.config import Config, ConfigError, load_config, save_config
from app.server import create_app
from app.services import auth as auth_service
from app.services import db_auth

pytestmark = pytest.mark.no_db

XRW = {"X-Requested-With": "XMLHttpRequest"}


# ----------------------------------------------------------------------
# Параметры config.ini
# ----------------------------------------------------------------------
class TestConfig:
    def test_new_auth_params_roundtrip(self, tmp_path):
        path = tmp_path / "config.ini"
        cfg = Config(auth_source="db", auth_users_table="users",
                     auth_roles_table="roles", auth_admin_role="Admins")
        save_config(path, cfg)
        loaded, _created = load_config(path)
        assert loaded.auth_source == "db"
        assert loaded.auth_users_table == "users"
        assert loaded.auth_roles_table == "roles"
        assert loaded.auth_admin_role == "Admins"

    def test_invalid_source_rejected(self, tmp_path):
        path = tmp_path / "config.ini"
        save_config(path, Config(auth_source="ldap"))
        with pytest.raises(ConfigError, match="auth.source"):
            load_config(path)

    def test_empty_table_names_rejected(self, tmp_path):
        path = tmp_path / "config.ini"
        save_config(path, Config(auth_users_table=" "))
        with pytest.raises(ConfigError, match="auth.users_table"):
            load_config(path)

    def test_settings_api_exposes_new_params(self):
        keys = set(Config().to_dict(mask_secrets=False).keys())
        assert {"auth.source", "auth.users_table", "auth.roles_table",
                "auth.admin_role"} <= keys


# ----------------------------------------------------------------------
# Пароль из общей таблицы
# ----------------------------------------------------------------------
class TestDbAuthPassword:
    def test_plain_text_matches(self):
        assert db_auth.verify_password("Секрет-2026", "Секрет-2026") is True

    def test_plain_text_rejects_wrong(self):
        assert db_auth.verify_password("Секрет-2026", "другой") is False

    def test_empty_stored_never_matches(self):
        assert db_auth.verify_password("", "что угодно") is False
        assert db_auth.verify_password(None, "что угодно") is False

    def test_md5_hex_hash(self):
        stored = hashlib.md5("Пароль-бота".encode()).hexdigest()
        assert db_auth.verify_password(stored, "Пароль-бота") is True
        assert db_auth.verify_password(stored, "не-пароль") is False

    def test_sha1_and_sha256_hashes(self):
        given = "Пароль-бота"
        sha1 = hashlib.sha1(given.encode()).hexdigest()
        sha256 = hashlib.sha256(given.encode()).hexdigest()
        assert db_auth.verify_password(sha1, given) is True
        assert db_auth.verify_password(sha256, given) is True

    def test_non_hex_64char_string_is_plain_text(self):
        stored = "ж" * 64  # длина 64, но не hex — сравнение как текст
        assert db_auth.verify_password(stored, stored) is True
        assert db_auth.verify_password(stored, "другое") is False


# ----------------------------------------------------------------------
# Подбор колонок и ролей
# ----------------------------------------------------------------------
class TestDbAuthColumns:
    def test_candidates_found_russian(self):
        columns = ["ID", "Логин", "Пароль", "Role"]
        assert db_auth.pick_column(columns, "", db_auth.LOGIN_CANDIDATES) == "Логин"
        assert db_auth.pick_column(columns, "", db_auth.PASSWORD_CANDIDATES) == "Пароль"
        assert db_auth.pick_column(columns, "", db_auth.ROLE_CANDIDATES) == "Role"

    def test_candidates_found_english(self):
        columns = ["id", "username", "password_hash", "role_id"]
        assert db_auth.pick_column(columns, "", db_auth.LOGIN_CANDIDATES) == "username"

    def test_configured_name_wins_case_insensitive(self):
        columns = ["EMAIL", "PASSWORD"]
        assert db_auth.pick_column(columns, "email", ()) == "EMAIL"
        assert db_auth.pick_column(columns, "", ("email",)) == "EMAIL"

    def test_missing_column_is_none(self):
        assert db_auth.pick_column(["id"], "", db_auth.PASSWORD_CANDIDATES) is None

    def test_role_name_from_directory(self, monkeypatch):
        def fake_fetchall(sql, **params):
            assert "users_roles_id" in sql
            return [{"name": "ID"}]
        def fake_fetchone(sql, **params):
            assert params["rid"] == 3
            return {"role_name": "Администратор"}
        monkeypatch.setattr(db_auth, "_table_columns",
                            lambda table: ["ID", "Name"])
        monkeypatch.setattr(db_auth, "fetchall", fake_fetchall)
        monkeypatch.setattr(db_auth, "fetchone", fake_fetchone)
        assert db_auth.resolve_role_name(3, "users_roles_id") == "Администратор"

    def test_role_name_without_directory(self, monkeypatch):
        monkeypatch.setattr(db_auth, "_table_columns", lambda table: [])
        assert db_auth.resolve_role_name(3, "users_roles_id") is None


# ----------------------------------------------------------------------
# Статус таблицы «Пользователи» (кнопка «Проверить таблицу»)
# ----------------------------------------------------------------------
class TestDbAuthStatus:
    def _setup(self, monkeypatch, columns, rows, role_rows=()):
        monkeypatch.setattr(db_auth, "_table_columns", lambda table: columns)
        monkeypatch.setattr(db_auth, "fetchone", lambda sql, **p: {"cnt": len(rows)})
        monkeypatch.setattr(db_auth, "fetchall", lambda sql, **p: rows)
        monkeypatch.setattr(db_auth, "resolve_role_name", None)

    def test_ok_with_admin_role_text(self, monkeypatch):
        monkeypatch.setattr(db_auth, "_table_columns",
                            lambda table: ["ID", "Логин", "Пароль", "Role"])
        monkeypatch.setattr(db_auth, "fetchone", lambda sql, **p: {"cnt": 3})
        monkeypatch.setattr(db_auth, "fetchall",
                            lambda sql, **p: [{"role": "Администратор"},
                                              {"role": "Мастер"},
                                              {"role": "Мастер"}])
        result = db_auth.status("пользователи", "users_roles_id", "Администратор")
        assert result["ok"] is True
        assert result["users"] == 3
        assert result["admins"] == 1

    def test_falls_back_to_users_table(self, monkeypatch):
        seen = []
        def columns(table):
            seen.append(table)
            return ["ID", "login", "password"] if table == "users" else []
        monkeypatch.setattr(db_auth, "_table_columns", columns)
        monkeypatch.setattr(db_auth, "fetchone", lambda sql, **p: {"cnt": 1})
        monkeypatch.setattr(db_auth, "fetchall", lambda sql, **p: [])
        result = db_auth.status("пользователи", "users_roles_id", "Администратор")
        assert seen == ["пользователи", "users"]
        assert result["ok"] is True and result["users_table"] == "users"

    def test_missing_table_not_ok(self, monkeypatch):
        monkeypatch.setattr(db_auth, "_table_columns", lambda table: [])
        result = db_auth.status("пользователи", "users_roles_id", "Администратор")
        assert result["ok"] is False
        assert "не найдена" in result["detail"]

    def test_missing_password_column_not_ok(self, monkeypatch):
        monkeypatch.setattr(db_auth, "_table_columns", lambda table: ["ID", "Логин"])
        result = db_auth.status("пользователи", "users_roles_id", "Администратор")
        assert result["ok"] is False
        assert "логина и пароля" in result["detail"]

    def test_admins_by_role_id(self, monkeypatch):
        monkeypatch.setattr(db_auth, "_table_columns",
                            lambda table: ["ID", "login", "password", "Role"])
        monkeypatch.setattr(db_auth, "fetchone", lambda sql, **p: {"cnt": 2})
        monkeypatch.setattr(db_auth, "fetchall",
                            lambda sql, **p: [{"role": 1}, {"role": 2}])
        monkeypatch.setattr(db_auth, "resolve_role_name",
                            lambda rid, table: "Администратор" if rid == 1 else "Мастер")
        result = db_auth.status("пользователи", "users_roles_id", "Администратор")
        assert result["ok"] is True and result["admins"] == 1


# ----------------------------------------------------------------------
# Вход: dispatch по источнику
# ----------------------------------------------------------------------
class TestAuthenticateDispatch:
    def test_db_success_syncs_user(self, monkeypatch):
        calls = []
        def fake_db_authenticate(login, password, users, roles, admin):
            calls.append((login, password, users, roles, admin))
            return {"ok": True, "Login": login, "Name": "Анна", "Role": "admin"}
        synced = []
        monkeypatch.setattr(db_auth, "authenticate", fake_db_authenticate)
        monkeypatch.setattr(auth_service, "sync_external_user",
                            lambda info: synced.append(info) or {"ID": 7, **info})
        user = auth_service.authenticate(
            "anna", "пароль", "db",
            users_table="users", roles_table="roles", admin_role="Администратор",
        )
        assert calls == [("anna", "пароль", "users", "roles", "Администратор")]
        assert synced == [{"ok": True, "Login": "anna", "Name": "Анна", "Role": "admin"}]
        assert user["ID"] == 7

    def test_db_wrong_password_of_existing_user_no_local_fallback(self, monkeypatch):
        monkeypatch.setattr(db_auth, "authenticate",
                            lambda *a, **k: {"ok": False, "found": True})
        local = []
        monkeypatch.setattr(auth_service, "authenticate_local",
                            lambda login, password: local.append(login))
        assert auth_service.authenticate("anna", "неверный", "db") is None
        assert local == []  # локальная проверка не выполняется

    def test_db_unknown_login_falls_back_to_local(self, monkeypatch):
        monkeypatch.setattr(db_auth, "authenticate",
                            lambda *a, **k: {"ok": False, "found": False})
        checked = []
        monkeypatch.setattr(auth_service, "authenticate_local",
                            lambda login, password: checked.append(login) or None)
        assert auth_service.authenticate("петр", "пароль", "db") is None
        assert checked == ["петр"]

    def test_db_unavailable_falls_back_to_local(self, monkeypatch):
        def broken(*a, **k):
            raise db_auth.DbAuthUnavailable("Таблица пользователей не найдена")
        monkeypatch.setattr(db_auth, "authenticate", broken)
        checked = []
        monkeypatch.setattr(auth_service, "authenticate_local",
                            lambda login, password: checked.append(login) or None)
        assert auth_service.authenticate("петр", "пароль", "db") is None
        assert checked == ["петр"]

    def test_db_database_error_propagates(self, monkeypatch):
        from app.db import DatabaseError

        def broken(*a, **k):
            raise DatabaseError("База недоступна")
        monkeypatch.setattr(db_auth, "authenticate", broken)
        with pytest.raises(DatabaseError):
            auth_service.authenticate("петр", "пароль", "db")

    def test_local_source_ignores_db(self, monkeypatch):
        checked = []
        monkeypatch.setattr(auth_service, "authenticate_local",
                            lambda login, password: checked.append(login) or None)
        auth_service.authenticate("петр", "пароль", "local")
        assert checked == ["петр"]


# ----------------------------------------------------------------------
# Синхронизация внешнего пользователя
# ----------------------------------------------------------------------
class TestSyncExternalUser:
    def test_creates_row_without_password(self, monkeypatch):
        stored = {}
        monkeypatch.setattr(auth_service, "find_user_by_login",
                            lambda login: stored.get(login))
        def fake_execute(sql, **params):
            assert "external-db" not in params["hash"] or True
            stored[params["login"]] = {
                "ID": len(stored) + 1, "Login": params["login"],
                "PasswordHash": params["hash"], "Name": params["name"],
                "Role": params["role"],
            }
            from app.db import ExecResult
            return ExecResult(rowcount=1, lastrowid=len(stored))
        monkeypatch.setattr(auth_service, "execute", fake_execute)
        monkeypatch.setattr(auth_service, "get_user",
                            lambda uid: next(r for r in stored.values() if r["ID"] == uid))
        info = {"Login": "anna", "Name": "Анна", "Role": "admin"}
        user = auth_service.sync_external_user(info)
        assert user["Role"] == "admin"
        # Маркер external-db не проходит локальную проверку пароля.
        assert auth_service.verify_password("любой-пароль",
                                            user["PasswordHash"]) is False
        assert user["PasswordHash"] == auth_service.EXTERNAL_DB_HASH

    def test_updates_role_and_name_on_next_login(self, monkeypatch):
        stored = {"anna": {"ID": 1, "Login": "anna", "PasswordHash": "external-db",
                           "Name": "Анна", "Role": "editor"}}
        monkeypatch.setattr(auth_service, "find_user_by_login",
                            lambda login: stored.get(login))
        updates = []
        def fake_execute(sql, **params):
            updates.append(dict(params))
            row = stored["anna"]
            row["Name"], row["Role"] = params["name"], params["role"]
            return None
        monkeypatch.setattr(auth_service, "execute", fake_execute)
        monkeypatch.setattr(auth_service, "get_user", lambda uid: stored["anna"])
        user = auth_service.sync_external_user(
            {"Login": "anna", "Name": "Анна-правовед", "Role": "admin"})
        assert user["Role"] == "admin" and user["Name"] == "Анна-правовед"
        assert updates == [{"name": "Анна-правовед", "role": "admin", "id": 1}]

    def test_set_password_rejected_for_external_user(self, monkeypatch):
        monkeypatch.setattr(auth_service, "get_user",
                            lambda uid: {"ID": uid, "Login": "anna",
                                         "PasswordHash": auth_service.EXTERNAL_DB_HASH,
                                         "Name": "Анна", "Role": "admin"})
        with pytest.raises(auth_service.AuthError, match="общей таблице"):
            auth_service.set_password(1, "Новый-пароль-2026")

    def test_cyrillic_login_from_shared_table_allowed(self, monkeypatch):
        # Логин общей таблицы может быть кириллицей (как в RoketBot):
        # ограничение латиницей действует только на создание в редакторе.
        stored = {}
        monkeypatch.setattr(auth_service, "find_user_by_login",
                            lambda login: stored.get(login))
        def fake_execute(sql, **params):
            stored[params["login"]] = {
                "ID": len(stored) + 1, "Login": params["login"],
                "PasswordHash": params["hash"], "Name": params["name"],
                "Role": params["role"],
            }
            from app.db import ExecResult
            return ExecResult(rowcount=1, lastrowid=len(stored))
        monkeypatch.setattr(auth_service, "execute", fake_execute)
        monkeypatch.setattr(auth_service, "get_user",
                            lambda uid: next(r for r in stored.values() if r["ID"] == uid))
        user = auth_service.sync_external_user(
            {"Login": "Анна", "Name": "Анна", "Role": "editor"})
        assert user["Login"] == "Анна" and user["Role"] == "editor"

    def test_empty_login_rejected(self, monkeypatch):
        monkeypatch.setattr(auth_service, "find_user_by_login", lambda login: None)
        with pytest.raises(auth_service.AuthError, match="пуст"):
            auth_service.sync_external_user({"Login": "  ", "Name": "x", "Role": "editor"})


# ----------------------------------------------------------------------
# Права ролей в middleware (чтение — всем, запись — администратору)
# ----------------------------------------------------------------------
def _app_with_session(monkeypatch, role: str | None, cfg: Config | None = None):
    cfg = cfg or Config(auth_enabled=True)
    cfg.source_path = None
    user = None if role is None else {"ID": 1, "Login": "u", "Name": "Пользователь",
                                      "Role": role}
    monkeypatch.setattr(auth_service, "resolve_session", lambda token: user)
    return TestClient(create_app(cfg), base_url="http://127.0.0.1", headers=XRW)


class TestMiddlewareRoleRights:
    def test_editor_can_read(self, monkeypatch):
        client = _app_with_session(monkeypatch, "editor")
        response = client.get("/api/docs")
        assert response.status_code != 403  # доходит до обработчика (база не настроена)

    def test_editor_cannot_write(self, monkeypatch):
        client = _app_with_session(monkeypatch, "editor")
        response = client.post("/api/docs", json={"Title": "x"})
        assert response.status_code == 403
        assert "только администратору" in response.json()["detail"]

    def test_admin_write_passes_middleware(self, monkeypatch):
        client = _app_with_session(monkeypatch, "admin")
        response = client.post("/api/docs", json={"Title": "x"})
        assert response.status_code != 403  # право есть; дальше отвечает обработчик

    def test_anonymous_write_still_401(self, monkeypatch):
        client = _app_with_session(monkeypatch, None)
        response = client.post("/api/docs", json={"Title": "x"})
        assert response.status_code == 401

    def test_logout_allowed_for_any_role(self, monkeypatch):
        client = _app_with_session(monkeypatch, "editor")
        response = client.post("/api/auth/logout", json={})
        assert response.status_code != 403

    def test_read_only_when_auth_disabled(self, monkeypatch):
        # Без входа права не проверяются (локальный режим, как и прежде).
        app_db.set_engine(None)
        client = TestClient(create_app(Config(auth_enabled=False)),
                            base_url="http://127.0.0.1", headers=XRW)
        assert client.post("/api/docs", json={"Title": "x"}).status_code != 403


# ----------------------------------------------------------------------
# Включение входа без локальных пользователей (PUT /api/settings)
# ----------------------------------------------------------------------
def _settings_client(tmp_path) -> TestClient:
    cfg = Config(auth_enabled=False, server_host="127.0.0.1")
    cfg.source_path = tmp_path / "config.ini"
    save_config(cfg.source_path, cfg)
    app_db.set_engine(None)
    return TestClient(create_app(cfg), base_url="http://127.0.0.1", headers=XRW)


class TestEnableAuthWithoutLocalUsers:
    def _turn_on(self, client, source: str):
        return client.put("/api/settings", json={"settings": {
            "auth.enabled": True,
            "auth.source": source,
            "server.host": "0.0.0.0",
        }})

    def test_db_source_with_ready_table_allowed(self, monkeypatch, tmp_path):
        monkeypatch.setattr(auth_service, "user_count", lambda: 0)
        monkeypatch.setattr(db_auth, "status",
                            lambda *a, **k: {"ok": True, "detail": ""})
        client = _settings_client(tmp_path)
        response = self._turn_on(client, "db")
        assert response.status_code == 200
        assert response.json()["settings"]["auth.enabled"] is True

    def test_db_source_with_broken_table_rejected(self, monkeypatch, tmp_path):
        monkeypatch.setattr(auth_service, "user_count", lambda: 0)
        monkeypatch.setattr(db_auth, "status",
                            lambda *a, **k: {"ok": False,
                                             "detail": "Таблица не найдена"})
        client = _settings_client(tmp_path)
        response = self._turn_on(client, "db")
        assert response.status_code == 409
        assert "таблиц" in response.json()["detail"].lower()

    def test_local_source_still_requires_user(self, monkeypatch, tmp_path):
        monkeypatch.setattr(auth_service, "user_count", lambda: 0)
        client = _settings_client(tmp_path)
        response = self._turn_on(client, "local")
        assert response.status_code == 409
        assert "пользовател" in response.json()["detail"].lower()

    def test_external_host_without_auth_rejected(self, tmp_path):
        client = _settings_client(tmp_path)
        response = client.put("/api/settings", json={"settings": {
            "server.host": "0.0.0.0",
        }})
        assert response.status_code == 409


# ----------------------------------------------------------------------
# GET /api/auth/db-check
# ----------------------------------------------------------------------
class TestDbCheckEndpoint:
    def test_returns_status_for_admin(self, monkeypatch, tmp_path):
        cfg = Config(auth_enabled=False)
        cfg.source_path = tmp_path / "config.ini"
        save_config(cfg.source_path, cfg)
        app_db.set_engine(None)
        client = TestClient(create_app(cfg), base_url="http://127.0.0.1", headers=XRW)
        probe = {"ok": True, "users_table": "users", "login_col": "Логин",
                 "password_col": "Пароль", "role_col": "Role",
                 "users": 5, "admins": 2, "roles_table": "users_roles_id",
                 "admin_role": "Администратор", "detail": ""}
        monkeypatch.setattr(db_auth, "status", lambda *a, **k: probe)
        response = client.get("/api/auth/db-check")
        assert response.status_code == 200
        assert response.json()["ok"] is True
        assert response.json()["admins"] == 2

    def test_query_params_override_config(self, monkeypatch, tmp_path):
        cfg = Config(auth_enabled=False)
        cfg.source_path = tmp_path / "config.ini"
        save_config(cfg.source_path, cfg)
        app_db.set_engine(None)
        client = TestClient(create_app(cfg), base_url="http://127.0.0.1", headers=XRW)
        seen = {}
        def fake_status(users_table, roles_table, admin_role):
            seen.update(users=users_table, roles=roles_table, admin=admin_role)
            return {"ok": False, "detail": "x", "users_table": users_table}
        monkeypatch.setattr(db_auth, "status", fake_status)
        response = client.get("/api/auth/db-check",
                              params={"users_table": "свои", "admin_role": "Boss"})
        assert response.status_code == 200
        assert seen == {"users": "свои", "roles": "users_roles_id", "admin": "Boss"}
