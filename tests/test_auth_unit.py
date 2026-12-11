"""Модульные тесты шага 9.1: хеш пароля, токен сеанса, ограничение входа.

Критерии готовности (plan.md, шаг 9.1):
    * пароль хранится только в виде хеша scrypt с солью;
    * в базе нет токена сеанса в открытом виде — только его SHA-256;
    * не более 10 неудачных попыток входа за 10 минут, затем 429;
    * сервер не запускается с внешним адресом без входа по паролю;
    * мастер подключения сохраняет остальные настройки (исправление шага 6.2).

Тесты не требуют базы (маркер no_db).
"""
from __future__ import annotations

import base64
import hashlib
import re
from pathlib import Path

import pytest

from app.config import (
    SECTIONS,
    Config,
    ConfigError,
    is_loopback_host,
    load_config,
    param_to_field,
)
from app.services import auth as auth_service
from app.services.auth import AuthError, LoginThrottle

pytestmark = pytest.mark.no_db

REPO_ROOT = Path(__file__).resolve().parent.parent


# ----------------------------------------------------------------------
# Хеш пароля
# ----------------------------------------------------------------------
class TestPasswordHash:
    def test_hash_contains_scheme_salt_and_digest(self):
        stored = auth_service.hash_password("Мой-пароль-2026")
        scheme, n, r, p, _salt, _digest = stored.split("$")
        assert scheme == "scrypt"
        assert int(n) == auth_service.SCRYPT_N
        assert int(r) == auth_service.SCRYPT_R
        assert int(p) == auth_service.SCRYPT_P
        assert "Мой-пароль-2026" not in stored

    def test_same_password_gets_different_salts(self):
        first = auth_service.hash_password("один-пароль")
        second = auth_service.hash_password("один-пароль")
        assert first != second
        assert first.split("$")[4] != second.split("$")[4]

    def test_verify_accepts_own_hash(self):
        stored = auth_service.hash_password("Правильный-пароль")
        assert auth_service.verify_password("Правильный-пароль", stored) is True

    def test_verify_rejects_wrong_password(self):
        stored = auth_service.hash_password("Правильный-пароль")
        assert auth_service.verify_password("Неправильный-пароль", stored) is False

    def test_verify_rejects_garbage_and_empty(self):
        stored = auth_service.hash_password("Правильный-пароль")
        assert auth_service.verify_password("Правильный-пароль", "не-хеш") is False
        assert auth_service.verify_password("Правильный-пароль", "scrypt$1$2$3$?$?") is False
        assert auth_service.verify_password("", stored) is False
        assert auth_service.verify_password("Правильный-пароль", "") is False
        assert auth_service.verify_password("Правильный-пароль", None) is False  # type: ignore[arg-type]

    def test_fallback_to_pbkdf2_without_scrypt(self, monkeypatch):
        """В сборке без scrypt пароль хранится хешем PBKDF2-HMAC-SHA256."""
        monkeypatch.delattr(hashlib, "scrypt")
        stored = auth_service.hash_password("Пароль-без-scrypt")
        assert stored.startswith("pbkdf2$")
        assert auth_service.verify_password("Пароль-без-scrypt", stored) is True
        assert auth_service.verify_password("Другой-пароль", stored) is False

    def test_pbkdf2_hash_is_verified_in_scrypt_build(self):
        """Хеш, созданный сборкой без scrypt, проверяется и в обычной."""
        salt = bytes(16)
        digest = hashlib.pbkdf2_hmac(
            "sha256", "Старый-пароль".encode("utf-8"), salt, 1000
        )
        stored = (
            f"pbkdf2$1000${base64.b64encode(salt).decode()}"
            f"${base64.b64encode(digest).decode()}"
        )
        assert auth_service.verify_password("Старый-пароль", stored) is True
        assert auth_service.verify_password("Новый-пароль", stored) is False


# ----------------------------------------------------------------------
# Токен сеанса
# ----------------------------------------------------------------------
class TestSessionToken:
    def test_tokens_are_random_and_long(self):
        first = auth_service.new_session_token()
        second = auth_service.new_session_token()
        assert first != second
        assert len(first) >= 40
        assert re.fullmatch(r"[A-Za-z0-9_-]+", first)

    def test_token_hash_is_sha256_hex(self):
        token = auth_service.new_session_token()
        digest = auth_service.token_hash(token)
        assert re.fullmatch(r"[0-9a-f]{64}", digest)
        assert digest == hashlib.sha256(token.encode("utf-8")).hexdigest()
        assert token not in digest


# ----------------------------------------------------------------------
# Проверка полей
# ----------------------------------------------------------------------
class TestValidation:
    def test_login_rules(self):
        assert auth_service.validate_login("  ivan.petrov_1@firma.ru ") == "ivan.petrov_1@firma.ru"
        for bad in ("", "a", "и ван", "логин", "a" * 65, "user name", "user;--"):
            with pytest.raises(AuthError) as info:
                auth_service.validate_login(bad)
            assert info.value.status == 400

    def test_password_rules(self):
        good = auth_service.validate_password("abcdefgh")
        assert good == "abcdefgh"
        for bad in ("", "abcdefg", "x" * (auth_service.PASSWORD_MAX_LENGTH + 1)):
            with pytest.raises(AuthError, match="Пароль"):
                auth_service.validate_password(bad)

    def test_name_and_role_rules(self):
        assert auth_service.validate_name("  Иван  ") == "Иван"
        with pytest.raises(AuthError, match="Имя"):
            auth_service.validate_name("   ")
        with pytest.raises(AuthError, match="Имя"):
            auth_service.validate_name("я" * 256)
        assert auth_service.validate_role("admin") == "admin"
        assert auth_service.validate_role("editor") == "editor"
        with pytest.raises(AuthError, match="Роль"):
            auth_service.validate_role("boss")


# ----------------------------------------------------------------------
# Ограничение частоты входа
# ----------------------------------------------------------------------
class TestLoginThrottle:
    def test_blocks_after_limit_and_reopens(self):
        now = [1000.0]
        throttle = LoginThrottle(limit=3, window=600, clock=lambda: now[0])
        for _ in range(2):
            throttle.record_failure("10.0.0.5")
        assert throttle.blocked_for("10.0.0.5") == 0
        throttle.record_failure("10.0.0.5")
        wait = throttle.blocked_for("10.0.0.5")
        assert 1 <= wait <= 601
        # другой адрес не затронут
        assert throttle.blocked_for("10.0.0.6") == 0
        # окно истекло — адрес разблокирован
        now[0] += 601
        assert throttle.blocked_for("10.0.0.5") == 0

    def test_reset_after_successful_login(self):
        throttle = LoginThrottle(limit=2, window=600)
        throttle.record_failure("a")
        throttle.record_failure("a")
        assert throttle.blocked_for("a") > 0
        throttle.reset("a")
        assert throttle.blocked_for("a") == 0

    def test_stale_entries_do_not_grow_forever(self):
        now = [0.0]
        throttle = LoginThrottle(limit=5, window=60, clock=lambda: now[0], max_keys=3)
        for index in range(10):
            throttle.record_failure(f"10.0.{index}.1")
            now[0] += 100  # записи предыдущих адресов устарели
        assert len(throttle._failures) <= 3

    def test_module_defaults(self):
        """Не более 10 неудачных попыток за 10 минут (критерий шага 9.1)."""
        assert auth_service.LOGIN_MAX_FAILURES == 10
        assert auth_service.LOGIN_WINDOW_SECONDS == 600
        assert auth_service.LOGIN_THROTTLE.limit == 10
        assert auth_service.LOGIN_THROTTLE.window == 600


# ----------------------------------------------------------------------
# Адрес сервера
# ----------------------------------------------------------------------
def test_is_loopback_host():
    assert is_loopback_host("127.0.0.1")
    assert is_loopback_host("127.5.6.7")
    assert is_loopback_host("localhost")
    assert is_loopback_host("::1")
    assert is_loopback_host("[::1]")
    assert is_loopback_host(" 127.0.0.1 ")
    assert not is_loopback_host("0.0.0.0")
    assert not is_loopback_host("192.168.1.10")
    assert not is_loopback_host("server01")
    assert not is_loopback_host("")


# ----------------------------------------------------------------------
# Настройка [auth]
# ----------------------------------------------------------------------
def _write(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "config.ini"
    path.write_text(body, encoding="utf-8")
    return path


class TestAuthConfig:
    def test_defaults_are_off(self):
        assert Config().auth_enabled is False
        assert Config().auth_session_hours == 12
        assert "auth" in SECTIONS

    def test_read_auth_section(self, tmp_path):
        path = _write(tmp_path, "[auth]\nenabled = true\nsession_hours = 24\n")
        cfg, _created = load_config(path, create_if_missing=False)
        assert cfg.auth_enabled is True
        assert cfg.auth_session_hours == 24
        assert cfg.to_dict()["auth.enabled"] is True
        assert cfg.to_dict()["auth.session_hours"] == 24

    def test_auth_params_in_example_and_saved_file(self, tmp_path):
        """config.example.ini и сохраняемый файл содержат [auth]."""
        example, _created = load_config(
            REPO_ROOT / "config.example.ini", create_if_missing=False
        )
        assert example.auth_enabled is False
        assert example.auth_session_hours == 12
        path = tmp_path / "saved.ini"
        cfg, _created = load_config(path)
        assert cfg.source_path == path
        assert "[auth]" in path.read_text(encoding="utf-8")

    def test_bad_auth_values_are_named(self, tmp_path):
        path = _write(tmp_path, "[auth]\nenabled = может-быть\n")
        with pytest.raises(ConfigError, match="auth.enabled"):
            load_config(path, create_if_missing=False)
        path = _write(tmp_path, "[auth]\nsession_hours = 0\n")
        with pytest.raises(ConfigError, match="auth.session_hours"):
            load_config(path, create_if_missing=False)
        path = _write(tmp_path, "[auth]\nsession_hours = 8761\n")
        with pytest.raises(ConfigError, match="auth.session_hours"):
            load_config(path, create_if_missing=False)

    def test_param_to_field_matches_config(self):
        mapping = param_to_field()
        assert mapping["auth.enabled"] == "auth_enabled"
        assert mapping["auth.session_hours"] == "auth_session_hours"
        assert set(mapping) == set(Config().to_dict(mask_secrets=False))


# ----------------------------------------------------------------------
# Исправление мастера подключения (по итогам проверки шага 6.2)
# ----------------------------------------------------------------------
class TestMakeCandidateKeepsSettings:
    def _payload(self):
        from app.api.setup import SetupPayload

        return SetupPayload(host="db.local", port=3307, name="docs", user="admin")

    def test_other_settings_are_kept(self):
        from app.api.setup import make_candidate

        cfg = Config()
        cfg.source_path = Path("/tmp/config.ini")
        cfg.github_token = "ghp_токен"
        cfg.github_api_base = "https://github.example/api/v3"
        cfg.changes_mode = "auto"
        cfg.changes_max_text_length = 500
        cfg.limits_max_image_mb = 8
        cfg.user_name = "Иван"
        cfg.server_host = "0.0.0.0"
        cfg.server_port = 9000
        cfg.auth_enabled = True
        cfg.auth_session_hours = 6
        candidate = make_candidate(cfg, self._payload())
        assert candidate.github_token == "ghp_токен"
        assert candidate.github_api_base == "https://github.example/api/v3"
        assert candidate.changes_mode == "auto"
        assert candidate.changes_max_text_length == 500
        assert candidate.limits_max_image_mb == 8
        assert candidate.server_host == "0.0.0.0"
        assert candidate.server_port == 9000
        assert candidate.auth_enabled is True
        assert candidate.auth_session_hours == 6
        assert candidate.source_path == cfg.source_path
        # параметры подключения — из мастера
        assert (candidate.db_host, candidate.db_port, candidate.db_name) == ("db.local", 3307, "docs")

    def test_candidate_is_a_copy(self):
        from app.api.setup import make_candidate

        cfg = Config()
        original_db_host = cfg.db_host
        candidate = make_candidate(cfg, self._payload())
        candidate.changes_mode = "auto"
        assert cfg.changes_mode == "confirm"
        assert cfg.db_host == original_db_host
