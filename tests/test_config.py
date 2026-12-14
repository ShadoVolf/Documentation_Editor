"""Тесты конфигурации app/config.py (шаг 1.2)."""
from __future__ import annotations

import configparser
import sys
from pathlib import Path

import pytest

from app.config import (
    Config,
    ConfigError,
    get_default_config_path,
    load_config,
    save_config,
    validate_config,
)

pytestmark = pytest.mark.no_db


# ----------------------------------------------------------------------
# Создание файла со значениями по умолчанию
# ----------------------------------------------------------------------
def test_missing_file_creates_defaults(tmp_path: Path):
    path = tmp_path / "config.ini"
    cfg, created = load_config(path)
    assert created is True
    assert path.exists()
    assert cfg.server_port == 8097
    assert cfg.db_charset == "utf8mb4"
    assert cfg.changes_mode == "confirm"
    assert cfg.limits_max_image_mb == 4
    assert cfg.source_path == path


def test_existing_file_is_not_recreated(tmp_path: Path):
    path = tmp_path / "config.ini"
    first, created_first = load_config(path)
    assert created_first
    # Изменим значение и перечитаем
    first.user_name = "Тестировщик"
    save_config(path, first)
    second, created_second = load_config(path)
    assert created_second is False
    assert second.user_name == "Тестировщик"


def test_create_if_missing_false(tmp_path: Path):
    with pytest.raises(ConfigError, match="не найден"):
        load_config(tmp_path / "absent.ini", create_if_missing=False)


# ----------------------------------------------------------------------
# Чтение значений и ошибки с именем параметра
# ----------------------------------------------------------------------
def _write_config(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "config.ini"
    path.write_text(text, encoding="utf-8")
    return path


def test_reads_all_sections(tmp_path: Path):
    path = _write_config(
        tmp_path,
        """
[server]
host = 0.0.0.0
port = 9000
open_browser = no

[database]
host = db.local
port = 3307
name = mydocs
user = reader
password = secret
charset = utf8mb4
time_zone = +03:00
pool_size = 2

[user]
name = А. Автор

[github]
token = ghp_example
api_base = https://api.github.example
request_timeout = 30
verify_ssl = false

[changes]
mode = auto
max_text_length = 500

[limits]
max_image_mb = 8
""",
    )
    cfg, created = load_config(path)
    assert created is False
    assert cfg.server_host == "0.0.0.0"
    assert cfg.server_port == 9000
    assert cfg.server_open_browser is False
    assert cfg.db_host == "db.local"
    assert cfg.db_port == 3307
    assert cfg.db_name == "mydocs"
    assert cfg.db_user == "reader"
    assert cfg.db_password == "secret"
    assert cfg.db_time_zone == "+03:00"
    assert cfg.db_pool_size == 2
    assert cfg.user_name == "А. Автор"
    assert cfg.github_token == "ghp_example"
    assert cfg.github_request_timeout == 30
    assert cfg.github_verify_ssl is False
    assert cfg.changes_mode == "auto"
    assert cfg.changes_max_text_length == 500
    assert cfg.limits_max_image_mb == 8


def test_github_verify_ssl_default_is_on(tmp_path: Path):
    """По умолчанию проверка SSL включена; неверное значение — ошибка."""
    path = _write_config(tmp_path, "[github]\nverify_ssl = да\n")
    cfg, _created = load_config(path)
    assert cfg.github_verify_ssl is True

    bad_dir = tmp_path / "bad"
    bad_dir.mkdir()
    bad = _write_config(bad_dir, "[github]\nverify_ssl = включена\n")
    with pytest.raises(ConfigError) as exc_info:
        load_config(bad)
    assert "github.verify_ssl" in str(exc_info.value)


@pytest.mark.parametrize(
    ("content", "param"),
    [
        ("[server]\nport = abc\n", "server.port"),
        ("[server]\nport = 70000\n", "server.port"),
        ("[server]\nport = 0\n", "server.port"),
        ("[server]\nhost =\n", "server.host"),
        ("[database]\nport = 0\n", "database.port"),
        ("[database]\nname =\n", "database.name"),
        ("[database]\nuser =\n", "database.user"),
        ("[database]\ncharset = cp1251\n", "database.charset"),
        ("[database]\npool_size = 99\n", "database.pool_size"),
        ("[github]\nrequest_timeout = 0\n", "github.request_timeout"),
        ("[github]\napi_base = api.github.com\n", "github.api_base"),
        ("[changes]\nmode = always\n", "changes.mode"),
        ("[changes]\nmax_text_length = 0\n", "changes.max_text_length"),
        ("[limits]\nmax_image_mb = 0\n", "limits.max_image_mb"),
        ("[limits]\nmax_image_mb = четыре\n", "limits.max_image_mb"),
        ("[server]\nopen_browser = возможно\n", "server.open_browser"),
    ],
)
def test_invalid_values_report_param_name(tmp_path: Path, content: str, param: str):
    path = _write_config(tmp_path, content)
    with pytest.raises(ConfigError) as exc_info:
        load_config(path)
    assert param in str(exc_info.value)


def test_broken_file_reports_error(tmp_path: Path):
    path = tmp_path / "config.ini"
    path.write_text("[server\nhost = x", encoding="utf-8")
    with pytest.raises(ConfigError, match="Не удалось прочитать"):
        load_config(path)


def test_missing_section_uses_defaults(tmp_path: Path):
    path = _write_config(tmp_path, "[changes]\nmode = auto\n")
    cfg, _ = load_config(path)
    assert cfg.changes_mode == "auto"
    assert cfg.server_port == 8097  # раздела server нет — значение по умолчанию


# ----------------------------------------------------------------------
# Расположение файла
# ----------------------------------------------------------------------
def test_default_path_is_project_root():
    path = get_default_config_path()
    assert path.name == "config.ini"
    assert (path.parent / "app").is_dir()


def test_default_path_next_to_exe_when_frozen(monkeypatch):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", "/opt/DocEditor/DocumentationEditor.exe")
    monkeypatch.delenv("DOCUMENTATION_EDITOR_CONFIG", raising=False)
    path = get_default_config_path()
    assert str(path) == "/opt/DocEditor/config.ini"


def test_env_override(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("DOCUMENTATION_EDITOR_CONFIG", str(tmp_path / "custom.ini"))
    path = get_default_config_path()
    assert path == tmp_path / "custom.ini"


# ----------------------------------------------------------------------
# Сериализация и маскирование секретов
# ----------------------------------------------------------------------
def test_to_dict_masks_secrets():
    cfg = Config(db_password="p@ss", github_token="tok")
    data = cfg.to_dict()
    assert data["database.password"] == "***"
    assert data["github.token"] == "***"
    assert data["server.port"] == 8097


def test_to_dict_without_masking():
    cfg = Config(db_password="p@ss", github_token="")
    data = cfg.to_dict(mask_secrets=False)
    assert data["database.password"] == "p@ss"
    assert data["github.token"] == ""


def test_save_and_roundtrip(tmp_path: Path):
    path = tmp_path / "config.ini"
    cfg = Config()
    cfg.server_port = 8123
    cfg.user_name = "Инженер"
    cfg.db_time_zone = "+05:00"
    save_config(path, cfg)
    parser = configparser.ConfigParser()
    parser.read(path, encoding="utf-8")
    assert parser.get("server", "port") == "8123"
    loaded, _ = load_config(path)
    assert loaded.user_name == "Инженер"
    assert loaded.db_time_zone == "+05:00"


def test_validate_rejects_bad_mode():
    cfg = Config(changes_mode="wrong")
    with pytest.raises(ConfigError, match="changes.mode"):
        validate_config(cfg)


def test_inline_comments_are_stripped(tmp_path: Path):
    """Комментарий после значения не попадает в значение (шаг 7.2).

    config.example.ini поставляется с пояснениями рядом со значениями;
    при копировании в config.ini они не должны ломать имя пользователя,
    пароль и режим записей.
    """
    path = tmp_path / "config.ini"
    path.write_text(
        "[server]\n"
        "port = 8097      # порт приложения\n"
        "[database]\n"
        "host = 127.0.0.1\n"
        "port = 3306\n"
        "name = dashboard\n"
        "user = doceditor\n"
        "password = secret   # пароль — только здесь\n"
        "[user]\n"
        "name = Автор          # имя для подписи статей\n"
        "[changes]\n"
        "mode = confirm        # confirm или auto\n",
        encoding="utf-8",
    )
    cfg, _ = load_config(path)
    assert cfg.user_name == "Автор"
    assert cfg.db_password == "secret"
    assert cfg.changes_mode == "confirm"
    assert cfg.server_port == 8097
