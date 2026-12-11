"""API входа по паролю и управления пользователями (шаг 9.1).

Критерии готовности (plan.md, шаг 9.1):
    * с включённым входом запросы к API без сеанса получают 401;
    * в базе нет ни пароля, ни токена сеанса в открытом виде; истёкший
      сеанс и сеанс после выхода не действуют;
    * не администратор получает 403 на настройки, мастер подключения и
      управление пользователями; последнего администратора нельзя удалить
      или понизить; первый администратор создаётся только при пустой
      таблице пользователей;
    * проверка заголовка Host не мешает обращению к серверу по адресу
      локальной сети; проверка X-Requested-With сохраняется;
    * имя автора статьи, правок и решений — имя вошедшего пользователя;
    * запуск с внешним адресом и выключенным входом останавливается с
      сообщением; таблицы приложения создаются при первом запуске сервера.

Интеграционные тесты выполняются на тестовой базе (tests/conftest.py).
"""
from __future__ import annotations

import socket
import threading
import time
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

import main as main_module
from app import db as app_db
from app.config import Config, is_loopback_host, load_config, save_config
from app.server import create_app
from app.services import auth as auth_service
from app.services.auth import AuthError
from tests.conftest import APP_TABLES, make_test_config, seed_programs

XRW = {"X-Requested-With": "XMLHttpRequest"}
ADMIN = ("admin", "Пароль-админа-2026", "Анна Администраторова")
EDITOR = ("editor", "Пароль-редактора-2026", "Борис Редакторов")
ADMIN2 = ("admin2", "Пароль-второго-2026", "Вера Администраторова")


@pytest.fixture(autouse=True)
def reset_throttle():
    """Счётчик неудач входа общий на процесс — очищается до и после теста."""
    auth_service.LOGIN_THROTTLE.clear()
    yield
    auth_service.LOGIN_THROTTLE.clear()


def build(tmp_path: Path, **overrides) -> tuple[TestClient, Config]:
    """Приложение с config.ini в каталоге tmp_path и клиент с заголовком XRW."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    cfg = make_test_config(**overrides)
    cfg.source_path = tmp_path / "config.ini"
    save_config(cfg.source_path, cfg)
    app = create_app(cfg)
    return TestClient(app, base_url="http://127.0.0.1", headers=XRW), cfg


def login(client: TestClient, login: str, password: str):
    return client.post("/api/auth/login", json={"Login": login, "Password": password})


def seed_users(*users) -> dict[str, int]:
    """Создать пользователей напрямую в базе; возвращает ID по логину.

    Логин «admin» и «admin2» получают роль администратора, остальные —
    редактора.
    """
    ids = {}
    for user_login, password, name in users:
        role = "admin" if user_login in ("admin", "admin2") else "editor"
        created = auth_service.create_user(user_login, password, name, role)
        ids[user_login] = created["ID"]
    return ids


def read_config(path: Path) -> Config:
    cfg, _created = load_config(path, create_if_missing=False)
    return cfg


def table_names(engine) -> set[str]:
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT table_name AS name FROM information_schema.tables "
                "WHERE table_schema = DATABASE()"
            )
        ).mappings().all()
    return {row["name"] for row in rows}


# ----------------------------------------------------------------------
# Вход, выход, сеанс
# ----------------------------------------------------------------------
class TestLoginFlow:
    def test_me_reports_login_required(self, tmp_path):
        client, _cfg = build(tmp_path, auth_enabled=True)
        body = client.get("/api/auth/me").json()
        assert body == {
            "required": True,
            "user": None,
            "setup": True,  # пользователей нет: предложен первый администратор
            "database": "ок",
        }
        seed_users(ADMIN)
        body = client.get("/api/auth/me").json()
        assert body["required"] is True
        assert body["user"] is None
        assert body["setup"] is False

    def test_api_without_session_gets_401(self, tmp_path):
        client, _cfg = build(tmp_path, auth_enabled=True)
        seed_users(ADMIN)
        for method, url in (
            ("get", "/api/programs"),
            ("get", "/api/docs"),
            ("get", "/api/settings"),
            ("post", "/api/docs"),
            ("delete", "/api/users/1"),
        ):
            response = getattr(client, method)(url)
            assert response.status_code == 401, (method, url, response.text)
            assert "вход" in response.json()["detail"].lower()
        # служебные адреса доступны и без сеанса
        assert client.get("/api/health").status_code == 200
        assert client.get("/api/auth/me").status_code == 200

    def test_login_logout_and_stored_hash_only(self, tmp_path):
        client, _cfg = build(tmp_path, auth_enabled=True)
        ids = seed_users(ADMIN)
        response = login(client, ADMIN[0], ADMIN[1])
        assert response.status_code == 200, response.text
        assert response.json()["user"] == {
            "ID": ids[ADMIN[0]], "Login": ADMIN[0], "Name": ADMIN[2], "Role": "admin",
        }
        cookie = response.headers["set-cookie"].lower()
        assert "httponly" in cookie
        assert "samesite=strict" in cookie
        token = client.cookies.get(auth_service.COOKIE_NAME)
        assert token
        # в базе — только SHA-256 токена и срок действия, самого токена нет
        rows = app_db.fetchall("SELECT * FROM `app_session`")
        assert len(rows) == 1
        assert rows[0]["TokenHash"] == auth_service.token_hash(token)
        assert rows[0]["TokenHash"] != token
        # пароль в базе в открытом виде отсутствует
        user_row = app_db.fetchone(
            "SELECT * FROM `app_user` WHERE `ID` = :id", id=ids[ADMIN[0]]
        )
        assert user_row["PasswordHash"].startswith("scrypt$")
        assert ADMIN[1] not in user_row["PasswordHash"]

        # с сеансом API доступен
        assert client.get("/api/programs").status_code == 200
        assert client.get("/api/auth/me").json()["user"]["Login"] == ADMIN[0]

        # выход: сеанс удалён из базы, cookie стёрт
        assert client.post("/api/auth/logout").status_code == 200
        assert app_db.fetchall("SELECT `TokenHash` FROM `app_session`") == []
        assert client.get("/api/programs").status_code == 401

    def test_old_token_is_useless_after_logout(self, tmp_path):
        client, _cfg = build(tmp_path, auth_enabled=True)
        seed_users(ADMIN)
        login(client, ADMIN[0], ADMIN[1])
        old_token = client.cookies.get(auth_service.COOKIE_NAME)
        client.post("/api/auth/logout")
        client.cookies.set(auth_service.COOKIE_NAME, old_token, domain="127.0.0.1", path="/")
        assert client.get("/api/programs").status_code == 401

    def test_wrong_password_is_401(self, tmp_path):
        client, _cfg = build(tmp_path, auth_enabled=True)
        seed_users(ADMIN)
        response = login(client, ADMIN[0], "неверный-пароль")
        assert response.status_code == 401
        assert response.json()["detail"] == "Неверный логин или пароль."
        # неизвестный логин — тот же ответ
        assert login(client, "нет-такого", "неверный-пароль").status_code == 401
        assert login(client, ADMIN[0], ADMIN[1]).status_code == 200

    def test_expired_session_stops_working(self, tmp_path):
        client, _cfg = build(tmp_path, auth_enabled=True)
        seed_users(ADMIN)
        login(client, ADMIN[0], ADMIN[1])
        app_db.execute(
            "UPDATE `app_session` SET `ExpiresAt` = DATE_SUB(NOW(), INTERVAL 1 MINUTE)"
        )
        assert client.get("/api/programs").status_code == 401
        # истёкший сеанс удаляется из базы
        assert app_db.fetchall("SELECT `TokenHash` FROM `app_session`") == []

    def test_session_lifespan_from_config(self, tmp_path):
        client, _cfg = build(tmp_path, auth_enabled=True, auth_session_hours=3)
        seed_users(ADMIN)
        login(client, ADMIN[0], ADMIN[1])
        row = app_db.fetchone(
            "SELECT TIMESTAMPDIFF(MINUTE, `CreatedAt`, `ExpiresAt`) AS minutes "
            "FROM `app_session`"
        )
        assert row["minutes"] == 180

    def test_login_allowed_when_auth_disabled(self, tmp_path):
        """Вход при выключенном входе: сеанс нужен только для подписи автора."""
        client, _cfg = build(tmp_path)
        seed_users(EDITOR)
        assert login(client, EDITOR[0], EDITOR[1]).status_code == 200
        body = client.get("/api/auth/me").json()
        assert body["required"] is False
        assert body["user"]["Login"] == EDITOR[0]
        assert body["setup"] is False

    def test_login_throttle_429(self, tmp_path):
        client, _cfg = build(tmp_path, auth_enabled=True)
        seed_users(ADMIN)
        for _attempt in range(auth_service.LOGIN_MAX_FAILURES):
            assert login(client, ADMIN[0], "неверный-пароль").status_code == 401
        blocked = login(client, ADMIN[0], "неверный-пароль")
        assert blocked.status_code == 429
        assert "неудачных попыток" in blocked.json()["detail"]
        assert int(blocked.headers["Retry-After"]) >= 1
        # верный пароль не принимается, пока не прошло окно
        assert login(client, ADMIN[0], ADMIN[1]).status_code == 429

    def test_login_requires_xrw_header(self):
        """Проверка X-Requested-With сохраняется и для входа."""
        cfg = make_test_config(auth_enabled=True)
        client = TestClient(create_app(cfg), base_url="http://127.0.0.1")
        seed_users(ADMIN)
        response = client.post(
            "/api/auth/login", json={"Login": ADMIN[0], "Password": ADMIN[1]}
        )
        assert response.status_code == 403


# ----------------------------------------------------------------------
# Первый администратор
# ----------------------------------------------------------------------
class TestFirstAdminSetup:
    def test_setup_creates_admin_and_session(self, tmp_path):
        client, _cfg = build(tmp_path, auth_enabled=True)
        response = client.post("/api/auth/setup", json={
            "Login": "first", "Password": "Первый-пароль-2026", "Name": "Первый Админ"})
        assert response.status_code == 200, response.text
        assert response.json()["user"]["Role"] == "admin"
        # сеанс открывается сразу
        assert client.get("/api/programs").status_code == 200
        assert auth_service.admin_count() == 1

    def test_setup_rejects_existing_users(self, tmp_path):
        client, _cfg = build(tmp_path, auth_enabled=True)
        seed_users(ADMIN)
        response = client.post("/api/auth/setup", json={
            "Login": "second", "Password": "Второй-пароль-2026", "Name": "В"})
        assert response.status_code == 409
        assert auth_service.user_count() == 1

    def test_setup_name_defaults_to_login(self, tmp_path):
        client, _cfg = build(tmp_path, auth_enabled=True)
        response = client.post("/api/auth/setup", json={
            "Login": "first", "Password": "Первый-пароль-2026", "Name": ""})
        assert response.status_code == 200
        assert response.json()["user"]["Name"] == "first"

    def test_setup_validates_fields(self, tmp_path):
        client, _cfg = build(tmp_path, auth_enabled=True)
        response = client.post("/api/auth/setup", json={
            "Login": "и", "Password": "Первый-пароль-2026", "Name": "И"})
        assert response.status_code == 400
        assert "Логин" in response.json()["detail"]
        response = client.post("/api/auth/setup", json={
            "Login": "first", "Password": "коротко", "Name": "И"})
        assert response.status_code == 400
        assert "Пароль" in response.json()["detail"]
        assert auth_service.user_count() == 0


# ----------------------------------------------------------------------
# Права администратора
# ----------------------------------------------------------------------
class TestAdminRights:
    def test_editor_forbidden_on_admin_api(self, tmp_path):
        client, _cfg = build(tmp_path, auth_enabled=True)
        seed_users(ADMIN, EDITOR)
        login(client, EDITOR[0], EDITOR[1])
        for method, url in (
            ("get", "/api/settings"),
            ("get", "/api/users"),
            ("delete", "/api/users/1"),
        ):
            response = getattr(client, method)(url)
            assert response.status_code == 403, (method, url, response.text)
            assert "администратор" in response.json()["detail"].lower()
        setup_body = {"host": "127.0.0.1", "port": 3306, "name": "dashboard", "user": "doceditor"}
        new_user = {"Login": "new", "Password": "Новый-пароль-2026", "Name": "Новый"}
        for method, url, body in (
            ("put", "/api/settings", {"settings": {}}),
            ("post", "/api/users", new_user),
            ("put", "/api/users/1", {}),
            ("post", "/api/setup/check", setup_body),
            ("post", "/api/setup/save", setup_body),
        ):
            response = client.request(method, url, json=body)
            assert response.status_code == 403, (method, url, response.text)
        # документы и история редактору доступны
        assert client.get("/api/programs").status_code == 200
        assert client.get("/api/docs").status_code == 200

    def test_admin_can_use_settings_and_setup(self, tmp_path):
        client, cfg = build(tmp_path, auth_enabled=True)
        seed_users(ADMIN)
        login(client, ADMIN[0], ADMIN[1])
        assert client.get("/api/settings").status_code == 200
        response = client.put("/api/settings", json={"settings": {"user.name": "Иван"}})
        assert response.status_code == 200, response.text
        assert read_config(cfg.source_path).user_name == "Иван"

    def test_role_change_applies_at_once(self, tmp_path):
        """Понижение и повышение действуют сразу, без нового входа."""
        client, _cfg = build(tmp_path, auth_enabled=True)
        ids = seed_users(ADMIN, EDITOR)
        as_editor = TestClient(client.app, base_url="http://127.0.0.1", headers=XRW)
        login(as_editor, EDITOR[0], EDITOR[1])
        assert as_editor.get("/api/settings").status_code == 403
        login(client, ADMIN[0], ADMIN[1])
        assert client.put(f"/api/users/{ids[EDITOR[0]]}", json={"Role": "admin"}).status_code == 200
        assert as_editor.get("/api/settings").status_code == 200
        assert client.put(f"/api/users/{ids[EDITOR[0]]}", json={"Role": "editor"}).status_code == 200
        assert as_editor.get("/api/settings").status_code == 403

    def test_admin_manages_users(self, tmp_path):
        client, _cfg = build(tmp_path, auth_enabled=True)
        seed_users(ADMIN)
        login(client, ADMIN[0], ADMIN[1])
        listing = client.get("/api/users").json()
        assert listing["auth_enabled"] is True
        assert [user["Login"] for user in listing["users"]] == [ADMIN[0]]
        assert "PasswordHash" not in listing["users"][0]
        created = client.post("/api/users", json={
            "Login": "new.user", "Password": "Новый-пароль-2026",
            "Name": "Новый", "Role": "editor"})
        assert created.status_code == 200, created.text
        assert created.json()["user"]["Role"] == "editor"
        assert "PasswordHash" not in created.json()["user"]
        duplicate = client.post("/api/users", json={
            "Login": "new.user", "Password": "Новый-пароль-2026", "Name": "Дубль"})
        assert duplicate.status_code == 409
        for bad_payload, word in (
            ({"Login": "x", "Password": "Новый-пароль-2026", "Name": "И"}, "Логин"),
            ({"Login": "valid", "Password": "коротко", "Name": "И"}, "Пароль"),
            ({"Login": "valid", "Password": "Новый-пароль-2026", "Name": " "}, "Имя"),
            ({"Login": "valid", "Password": "Новый-пароль-2026", "Name": "И", "Role": "boss"}, "Роль"),
        ):
            response = client.post("/api/users", json=bad_payload)
            assert response.status_code == 400, bad_payload
            assert word in response.json()["detail"]
        assert client.put("/api/users/99999", json={"Name": "Нет"}).status_code == 404

    def test_admin_cannot_delete_or_demote_self(self, tmp_path):
        client, _cfg = build(tmp_path, auth_enabled=True)
        ids = seed_users(ADMIN)
        auth_service.create_user(*ADMIN2, "admin")
        login(client, ADMIN[0], ADMIN[1])
        own = ids[ADMIN[0]]
        assert client.delete(f"/api/users/{own}").status_code == 409
        assert client.put(f"/api/users/{own}", json={"Role": "editor"}).status_code == 409
        # другого администратора администратор может понизить, вернуть и удалить
        other = auth_service.find_user_by_login(ADMIN2[0])["ID"]
        assert client.put(f"/api/users/{other}", json={"Role": "editor"}).status_code == 200
        assert client.put(f"/api/users/{other}", json={"Role": "admin"}).status_code == 200
        assert client.put(f"/api/users/{other}", json={"Name": "Новое Имя"}).status_code == 200
        assert auth_service.find_user_by_login(ADMIN2[0])["Name"] == "Новое Имя"
        assert client.delete(f"/api/users/{other}").json() == {"deleted": True}
        assert auth_service.find_user_by_login(ADMIN2[0]) is None

    def test_password_change_ends_user_sessions(self, tmp_path):
        client, _cfg = build(tmp_path, auth_enabled=True)
        ids = seed_users(ADMIN, EDITOR)
        as_editor = TestClient(client.app, base_url="http://127.0.0.1", headers=XRW)
        login(as_editor, EDITOR[0], EDITOR[1])
        assert as_editor.get("/api/programs").status_code == 200
        login(client, ADMIN[0], ADMIN[1])
        response = client.put(f"/api/users/{ids[EDITOR[0]]}", json={"Password": "Новый-пароль-2026"})
        assert response.status_code == 200, response.text
        # сеанс редактора завершён: нужно войти с новым паролем
        assert as_editor.get("/api/programs").status_code == 401
        assert login(as_editor, EDITOR[0], EDITOR[1]).status_code == 401
        assert login(as_editor, EDITOR[0], "Новый-пароль-2026").status_code == 200

    def test_last_admin_guard_in_service(self):
        """Последнего администратора не может удалить или понизить никто.

        Проверка идёт в транзакции с блокировкой строк администраторов,
        поэтому две одновременные попытки не оставят базу без администратора.
        """
        seed_users(ADMIN)
        auth_service.create_user(*ADMIN2, "admin")
        first = auth_service.find_user_by_login(ADMIN[0])
        second = auth_service.find_user_by_login(ADMIN2[0])
        # администраторов двое: одного можно понизить
        auth_service.update_user(second["ID"], role="editor", actor_id=first["ID"])
        assert auth_service.admin_count() == 1
        # остался один — понизить и удалить его нельзя
        with pytest.raises(AuthError) as info:
            auth_service.update_user(first["ID"], role="editor", actor_id=second["ID"])
        assert info.value.status == 409
        with pytest.raises(AuthError) as info:
            auth_service.delete_user(first["ID"], actor_id=second["ID"])
        assert info.value.status == 409
        assert auth_service.admin_count() == 1
        # второго возвращают в администраторы и удаляют — первый остаётся
        auth_service.update_user(second["ID"], role="admin", actor_id=first["ID"])
        assert auth_service.admin_count() == 2
        auth_service.delete_user(second["ID"], actor_id=first["ID"])
        assert auth_service.admin_count() == 1


# ----------------------------------------------------------------------
# Общий сервер: заголовок Host
# ----------------------------------------------------------------------
class TestSharedServerHost:
    def test_lan_host_accepted_with_auth_enabled(self):
        cfg = make_test_config(auth_enabled=True)
        client = TestClient(
            create_app(cfg), base_url="http://192.168.1.10:8097", headers=XRW
        )
        seed_users(ADMIN)
        assert login(client, ADMIN[0], ADMIN[1]).status_code == 200
        assert client.get("/api/programs").status_code == 200
        assert client.get("/api/auth/me").json()["user"]["Login"] == ADMIN[0]
        assert client.get("/api/health").json()["user"] == ADMIN[2]

    def test_lan_host_rejected_when_auth_disabled(self):
        cfg = make_test_config()
        client = TestClient(create_app(cfg), base_url="http://192.168.1.10:8097", headers=XRW)
        response = client.get("/api/health")
        assert response.status_code == 403
        assert "только с этого компьютера" in response.json()["detail"]

    def test_xrw_check_kept_with_auth_enabled(self):
        cfg = make_test_config(auth_enabled=True)
        client = TestClient(create_app(cfg), base_url="http://127.0.0.1")
        seed_users(ADMIN)
        response = client.post(
            "/api/auth/login", json={"Login": ADMIN[0], "Password": ADMIN[1]}
        )
        assert response.status_code == 403


# ----------------------------------------------------------------------
# Подпись автора
# ----------------------------------------------------------------------
class TestAuthorName:
    def test_author_is_logged_in_user(self, tmp_path):
        client, _cfg = build(tmp_path, auth_enabled=True)
        seed_users(ADMIN, EDITOR)
        seed_programs(
            app_db.get_engine(), [{"name": "Программа", "file": "prog.exe", "note": ""}]
        )
        program_id = app_db.fetchone("SELECT `ID` FROM `programs_type`")["ID"]
        login(client, EDITOR[0], EDITOR[1])
        created = client.post("/api/docs", json={
            "ProgramID": program_id, "Title": "Статья", "Slug": "statya", "Content": "текст"})
        assert created.status_code == 200, created.text
        assert created.json()["CreatedBy"] == EDITOR[2]
        revision = app_db.fetchone(
            "SELECT `SavedBy` FROM `documentation_revision` WHERE `DocID` = :id",
            id=created.json()["ID"],
        )
        assert revision["SavedBy"] == EDITOR[2]
        # решение по записи — тоже именем вошедшего
        app_db.execute(
            "INSERT INTO `doc_change_entry` "
            "(`ProgramID`, `Text`, `TextHash`, `Origin`, `CreatedBy`) "
            "VALUES (:pid, :text, :hash, 'manual', :by)",
            pid=program_id, text="Изменение для решения", hash="f" * 32, by=EDITOR[2],
        )
        entry_id = app_db.fetchone(
            "SELECT `ID` FROM `doc_change_entry` WHERE `TextHash` = :h", h="f" * 32
        )["ID"]
        assert client.post(f"/api/change-drafts/{entry_id}/approve").status_code == 200
        decided = app_db.fetchone(
            "SELECT `DecidedBy` FROM `doc_change_entry` WHERE `ID` = :id", id=entry_id
        )
        assert decided["DecidedBy"] == EDITOR[2]

    def test_author_is_config_name_when_auth_disabled(self, tmp_path):
        client, _cfg = build(tmp_path, user_name="Автор из config")
        created = client.post("/api/docs", json={
            "Title": "Статья", "Slug": "statya", "Content": "текст"})
        assert created.status_code == 200, created.text
        assert created.json()["CreatedBy"] == "Автор из config"

    def test_author_is_logged_in_user_when_auth_disabled(self, tmp_path):
        """Вошедший при выключенном входе подписывается своим именем."""
        client, _cfg = build(tmp_path, user_name="Автор из config")
        seed_users(EDITOR)
        login(client, EDITOR[0], EDITOR[1])
        created = client.post("/api/docs", json={
            "Title": "Статья", "Slug": "statya", "Content": "текст"})
        assert created.status_code == 200, created.text
        assert created.json()["CreatedBy"] == EDITOR[2]


# ----------------------------------------------------------------------
# Правила сохранения настроек
# ----------------------------------------------------------------------
class TestSettingsRules:
    def test_cannot_enable_auth_without_users(self, tmp_path):
        client, cfg = build(tmp_path)
        response = client.put("/api/settings", json={"settings": {"auth.enabled": True}})
        assert response.status_code == 409
        assert "пользовател" in response.json()["detail"]
        assert read_config(cfg.source_path).auth_enabled is False

    def test_enable_auth_when_users_exist(self, tmp_path):
        client, cfg = build(tmp_path)
        seed_users(ADMIN)
        response = client.put("/api/settings", json={"settings": {"auth.enabled": True}})
        assert response.status_code == 200, response.text
        assert "вход" in response.json()["note"].lower()
        assert read_config(cfg.source_path).auth_enabled is True
        # теперь запросы без сеанса получают 401
        assert client.get("/api/programs").status_code == 401
        assert client.get("/api/auth/me").json()["required"] is True

    def test_external_host_requires_auth(self, tmp_path):
        client, cfg = build(tmp_path)
        response = client.put("/api/settings", json={"settings": {"server.host": "0.0.0.0"}})
        assert response.status_code == 409
        assert read_config(cfg.source_path).server_host == "127.0.0.1"
        # с включённым входом внешний адрес сохраняется
        seed_users(ADMIN)
        response = client.put("/api/settings", json={
            "settings": {"server.host": "0.0.0.0", "auth.enabled": True}})
        assert response.status_code == 200, response.text
        saved = read_config(cfg.source_path)
        assert saved.server_host == "0.0.0.0"
        assert saved.auth_enabled is True

    def test_values_are_converted_and_named(self, tmp_path):
        seed_users(ADMIN)
        for key, value, expected in (
            ("auth.session_hours", "abc", 400),
            ("auth.session_hours", "5", 200),
            ("server.open_browser", "может", 400),
            ("github.request_timeout", None, 400),
            ("auth.enabled", "ложь", 400),
            ("auth.enabled", "да", 200),
            ("server.open_browser", "нет", 200),
        ):
            client, cfg = build(tmp_path / key / str(value))
            response = client.put("/api/settings", json={"settings": {key: value}})
            assert response.status_code == expected, (key, value, response.text)
            if expected == 400:
                assert key in response.json()["detail"]
        client, cfg = build(tmp_path / "last")
        response = client.put("/api/settings", json={"settings": {"auth.enabled": "true"}})
        assert response.status_code == 200, response.text
        assert read_config(cfg.source_path).auth_enabled is True


# ----------------------------------------------------------------------
# Запуск сервера
# ----------------------------------------------------------------------
class TestStartupRules:
    def test_refuses_external_host_without_auth(self, tmp_path, capsys, monkeypatch):
        served = []
        monkeypatch.setattr(
            main_module, "serve_and_wait_for_enter", lambda *a, **k: served.append(a) or 0
        )
        config_path = tmp_path / "config.ini"
        cfg, _created = load_config(config_path)
        cfg.server_host = "0.0.0.0"
        cfg.server_open_browser = False
        cfg.db_port = 1
        save_config(config_path, cfg)
        waited = []
        monkeypatch.setattr(main_module, "wait_for_enter", lambda message: waited.append(message))
        code = main_module.run(config_path)
        output = capsys.readouterr().out
        assert code == 1
        assert "Сервер не запущен" in output
        assert "user-add" in output and "[auth] enabled = true" in output
        assert not served
        assert waited

    def test_external_host_allowed_with_auth(self, tmp_path, capsys, monkeypatch):
        served = []
        monkeypatch.setattr(
            main_module, "serve_and_wait_for_enter", lambda *a, **k: served.append(a) or 0
        )
        config_path = tmp_path / "config.ini"
        cfg, _created = load_config(config_path)
        cfg.server_host = "0.0.0.0"
        cfg.auth_enabled = True
        cfg.server_open_browser = False
        cfg.db_port = 1
        save_config(config_path, cfg)
        code = main_module.run(config_path)
        output = capsys.readouterr().out
        assert code == 0
        assert "Вход по паролю включён" in output
        assert "Сервер не запущен" not in output
        assert served
        # браузер открывает страницу этого компьютера, а не 0.0.0.0
        assert "Страница приложения: http://127.0.0.1:8097/" in output


def test_first_start_creates_tables(tmp_path, monkeypatch, prepared_schema):
    """Обещание README: таблицы приложения создаются при первом запуске сервера."""
    with prepared_schema.connect() as conn:
        conn.execute(text("SET FOREIGN_KEY_CHECKS = 0"))
        for table in APP_TABLES:
            conn.execute(text(f"DROP TABLE IF EXISTS `{table}`"))
        conn.execute(text("SET FOREIGN_KEY_CHECKS = 1"))
        conn.commit()
    assert not (set(APP_TABLES) & table_names(prepared_schema))

    cfg = make_test_config()
    config_path = tmp_path / "config.ini"
    cfg.server_open_browser = False
    save_config(config_path, cfg)
    served = []
    monkeypatch.setattr(
        main_module, "serve_and_wait_for_enter", lambda *a, **k: served.append(a) or 0
    )
    code = main_module.run(config_path)
    assert code == 0
    assert served
    assert set(APP_TABLES) <= table_names(prepared_schema)


def test_second_start_creates_nothing(tmp_path, monkeypatch, prepared_schema):
    """Повторный запуск не выполняет CREATE для готовых таблиц.

    Пользователь базы без права CREATE (права только на данные) должен
    работать с готовыми таблицами: MariaDB требует право CREATE даже для
    CREATE TABLE IF NOT EXISTS существующей таблицы.
    """
    cfg = make_test_config()
    config_path = tmp_path / "config.ini"
    cfg.server_open_browser = False
    save_config(config_path, cfg)

    from tools import db_init

    created_statements: list[str] = []
    original_text = db_init.text

    def spy(statement):
        rendered = str(statement)
        if rendered.lstrip().upper().startswith("CREATE"):
            created_statements.append(rendered[:60])
        return original_text(statement)

    monkeypatch.setattr(db_init, "text", spy)
    monkeypatch.setattr(main_module, "serve_and_wait_for_enter", lambda *a, **k: 0)
    assert main_module.run(config_path) == 0
    assert created_statements == []


# ----------------------------------------------------------------------
# Недоступная база при включённом входе
# ----------------------------------------------------------------------
class TestDatabaseDown:
    """Сеанс сверить нельзя: запрос считается анонимным.

    Всё, кроме состояния сервера, входа и мастера подключения, получает
    503. Мастером можно воспользоваться на самом сервере — там, где
    лежит config.ini; с другого компьютера он недоступен.
    """

    @pytest.fixture
    def broken_session(self, monkeypatch):
        def broken(*_args, **_kwargs):
            raise app_db.DatabaseError("(2003, «Can't connect to MySQL server»)")

        monkeypatch.setattr(auth_service, "resolve_session", broken)
        monkeypatch.setattr(auth_service, "user_count", broken)
        return broken

    @staticmethod
    def local_client(cfg: Config) -> TestClient:
        """Клиент с адреса соединения 127.0.0.1 — сам сервер."""
        return TestClient(
            create_app(cfg), base_url="http://127.0.0.1", headers=XRW,
            client=("127.0.0.1", 50000),
        )

    def test_only_public_api_answers(self, tmp_path, monkeypatch, broken_session):
        client, _cfg = build(tmp_path, auth_enabled=True)
        for name in ("authenticate", "delete_session"):
            monkeypatch.setattr(auth_service, name, broken_session)
        payload = {"Login": "admin", "Password": "Пароль-админа-2026"}
        for method, url, body in [
            ("GET", "/api/programs", None),
            ("GET", "/api/docs", None),
            ("GET", "/api/settings", None),
            ("GET", "/api/users", None),
            ("POST", "/api/auth/login", payload),
            ("POST", "/api/auth/logout", {}),
            ("POST", "/api/auth/setup", {**payload, "Name": "Анна"}),
        ]:
            response = client.request(method, url, json=body)
            assert response.status_code == 503, url
            assert "База данных недоступна" in response.json()["detail"], url
        health = client.get("/api/health")
        assert health.status_code == 200 and "database" in health.json()
        me = client.get("/api/auth/me").json()
        assert me["required"] is True and me["user"] is None
        assert me["database"] == "недоступна"
        assert "Can't connect" in me["detail"]

    def test_wizard_from_another_computer_is_refused(self, tmp_path, broken_session):
        client, _cfg = build(tmp_path, auth_enabled=True)
        params = {"host": "127.0.0.1", "port": 3307, "name": "docs", "user": "doceditor"}
        for url in ("/api/setup/check", "/api/setup/save"):
            response = client.post(url, json=params)
            assert response.status_code == 403, url
            assert "на самом сервере" in response.json()["detail"]
        # настройки и пользователи и с самого сервера остаются за входом
        local = self.local_client(_cfg)
        assert local.get("/api/settings").status_code == 503
        assert local.get("/api/users").status_code == 503

    def test_wizard_works_on_server_itself(self, tmp_path, broken_session):
        client, cfg = build(tmp_path, auth_enabled=True)
        local = self.local_client(cfg)
        params = {
            "host": cfg.db_host, "port": cfg.db_port, "name": cfg.db_name,
            "user": cfg.db_user, "password": cfg.db_password,
        }
        checked = local.post("/api/setup/check", json=params)
        assert checked.status_code == 200 and checked.json()["ok"] is True
        # адрес соединения ::ffff:127.0.0.1 (IPv6-запись IPv4) — тоже сервер
        v6 = TestClient(
            create_app(cfg), base_url="http://127.0.0.1", headers=XRW,
            client=("::ffff:127.0.0.1", 50000),
        )
        assert v6.post("/api/setup/check", json=params).status_code == 200

    def test_wizard_needs_session_when_database_is_up(self, tmp_path):
        """База на месте: адрес 127.0.0.1 сам по себе прав не даёт — нужен сеанс."""
        _client, cfg = build(tmp_path, auth_enabled=True)
        local = self.local_client(cfg)
        params = {"host": cfg.db_host, "port": cfg.db_port, "name": cfg.db_name, "user": cfg.db_user}
        assert local.post("/api/setup/check", json=params).status_code == 401

    def test_wizard_from_login_page_without_cookie(self, tmp_path):
        """Страница входа без cookie, база не отвечает (порт недоступен).

        Сеанс не сверялся, поэтому недоступность базы выясняет проба в
        app/server.py: мастер работает на самом сервере, с другого
        компьютера — отказ; база на месте — 401.
        """
        unreachable = _free_port()
        test = make_test_config()
        _client, _cfg = build(tmp_path, auth_enabled=True, db_port=unreachable)
        app_db.reset_engine(_cfg)  # как после запуска сервера с этой настройкой
        try:
            assert _client.get("/api/auth/me").json()["database"] == "недоступна"
            params = {
                "host": test.db_host, "port": test.db_port,
                "name": test.db_name, "user": test.db_user,
            }
            local = self.local_client(_cfg)
            checked = local.post("/api/setup/check", json=params)
            assert checked.status_code == 200 and checked.json()["ok"] is True
            refused = _client.post("/api/setup/check", json=params)
            assert refused.status_code == 403, refused.text
            assert "на самом сервере" in refused.json()["detail"]
            # прочие адреса без cookie — обычный анонимный запрос
            assert local.get("/api/settings").status_code == 401
        finally:
            app_db.reset_engine(None)


# ----------------------------------------------------------------------
# Общий сервер: настоящие запросы к адресам локальной сети
# ----------------------------------------------------------------------
def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _lan_addresses() -> list[str]:
    """Адреса интерфейсов локальной сети этого компьютера (без петлевых)."""
    found = set()
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        try:
            # connect(2) для UDP-сокета не отправляет пакет, а выбирает
            # интерфейс по таблице маршрутизации — так узнаётся основной
            # адрес сети; тот же приём используется в main.py (lan_address).
            sock.connect(("192.168.1.1", 9))
            found.add(sock.getsockname()[0])
        except OSError:
            pass
    try:
        infos = socket.getaddrinfo(socket.gethostname(), None, 0, socket.SOCK_STREAM)
    except (socket.gaierror, OSError, UnicodeError):
        infos = []
    for info in infos:
        address = info[4][0].split("%", 1)[0]
        if not is_loopback_host(address) and not address.lower().startswith("fe80:"):
            found.add(address)
    return sorted(found)


def _serve(cfg: Config, host: str, port: int) -> tuple[threading.Thread, list]:
    """uvicorn на (host, port) в фоновом потоке.

    Возвращает поток и список, в котором появится объект Server, — его
    ``should_exit`` останавливает сервер.
    """
    from uvicorn import Config as UvicornConfig
    from uvicorn import Server

    holder: list = []

    def serve() -> None:
        app_db.reset_engine(cfg)
        server = Server(
            UvicornConfig(create_app(cfg), host=host, port=port, log_level="error")
        )
        holder.append(server)
        server.run()

    thread = threading.Thread(target=serve, daemon=True, name=f"uvicorn-{port}")
    thread.start()
    return thread, holder


def test_server_answers_on_lan_addresses(prepared_schema, tmp_path):
    """Критерий шага 9.1: с включённым входом сервер отвечает на адресах
    локальной сети.

    Запросы настоящие (httpx к uvicorn, а не TestClient): по петлевому
    адресу и по адресам интерфейсов сети открыты страница входа и вход;
    без сеанса API закрыто; имя компьютера в заголовке Host не мешает.
    Без адреса сети проверка пропускается.
    """
    found = _lan_addresses()
    # IPv4-адрес сети — сервер на 0.0.0.0; только IPv6 — на «::» (адрес
    # приложения в config.ini — 0.0.0.0 или ::, как у main.py).
    has_ipv4 = any(":" not in address for address in found)
    bind_host = "0.0.0.0" if has_ipv4 else "::"
    loopback = "127.0.0.1" if has_ipv4 else "::1"
    addresses = [address for address in found if (":" not in address) == has_ipv4]
    if not addresses:
        pytest.skip("Нет адреса локальной сети: проверка общего сервера пропущена")
    seed_users(ADMIN)
    port = _free_port()
    cfg = make_test_config(
        auth_enabled=True, server_host=bind_host, source_path=tmp_path / "config.ini",
        server_open_browser=False, server_port=port,
    )
    thread, holder = _serve(cfg, bind_host, port)
    try:
        host_part = f"[{loopback}]" if ":" in loopback else loopback
        deadline = time.monotonic() + 30
        while True:
            try:
                if httpx.get(f"http://{host_part}:{port}/api/health", timeout=2).status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            assert time.monotonic() < deadline, "Сервер приложения не поднялся"
            time.sleep(0.25)

        for address in [loopback, *addresses]:
            host_part = f"[{address}]" if ":" in address else address
            with httpx.Client(
                base_url=f"http://{host_part}:{port}", headers=XRW, timeout=10
            ) as lan:
                assert lan.get("/login.html").status_code == 200, address
                assert lan.get("/").status_code == 200, address
                me = lan.get("/api/auth/me")
                assert me.status_code == 200 and me.json()["required"] is True, address
                # без сеанса API закрыто
                assert lan.get("/api/programs").status_code == 401, address
                # имя компьютера в заголовке Host вместо адреса — тот же ответ
                by_name = lan.get("/api/health", headers={"Host": f"server01:{port}"})
                assert by_name.status_code == 200, address
                # вход по адресу сети
                entered = lan.post(
                    "/api/auth/login", json={"Login": ADMIN[0], "Password": ADMIN[1]}
                )
                assert entered.status_code == 200, address
                assert lan.cookies.get(auth_service.COOKIE_NAME), address
                programs = lan.get("/api/programs")
                assert programs.status_code == 200 and isinstance(programs.json(), list), address
                # выход закрывает API снова
                assert lan.post("/api/auth/logout").status_code == 200, address
                assert lan.get("/api/programs").status_code == 401, address
    finally:
        for server in holder:
            server.should_exit = True
        thread.join(timeout=10)
        app_db.reset_engine(None)

