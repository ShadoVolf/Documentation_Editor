"""Дополнительные тесты редких веток для максимального покрытия."""
from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pymysql.err import OperationalError as PyMySQLOperationalError
from sqlalchemy import text
from sqlalchemy.exc import OperationalError as SAOperationalError

from app import db as app_db
from app.config import Config, ConfigError
from app.server import create_app
from tools import db_audit


# ----------------------------------------------------------------------
# API настроек: сбой пересоздания соединения
# ----------------------------------------------------------------------
@pytest.mark.no_db
class TestResetEngineFailure:
    def test_save_reports_database_error(self, tmp_path: Path, monkeypatch):
        from app.config import load_config

        app_db.set_engine(None)
        cfg, _ = load_config(tmp_path / "config.ini")
        app = create_app(cfg)
        client = TestClient(app, base_url="http://127.0.0.1", headers={"X-Requested-With": "XMLHttpRequest"})

        def failing_reset(new_cfg):
            raise app_db.DatabaseError("Не удалось подключиться к серверу MySQL")

        monkeypatch.setattr("app.api.settings.reset_engine", failing_reset)
        response = client.put("/api/settings", json={"settings": {"user.name": "Автор"}})
        assert response.status_code == 200
        assert "Не удалось подключиться" in response.json()["database"]


# ----------------------------------------------------------------------
# config.py: файл-пустышка и пустой результат чтения
# ----------------------------------------------------------------------
@pytest.mark.no_db
class TestConfigReader:
    def test_empty_file_is_valid(self, tmp_path: Path):
        from app.config import load_config

        path = tmp_path / "config.ini"
        path.write_text("", encoding="utf-8")
        cfg, created = load_config(path)
        assert created is False  # файл есть — значения по умолчанию

    def test_directory_instead_of_file(self, tmp_path: Path):
        from app.config import load_config

        path = tmp_path / "config.ini"
        path.mkdir()
        with pytest.raises(ConfigError, match="Не удалось прочитать"):
            load_config(path, create_if_missing=False)


# ----------------------------------------------------------------------
# db_audit: ветки отчёта и отказа в правах
# ----------------------------------------------------------------------
class TestAuditBranches:
    @pytest.mark.no_db
    def test_report_with_grants_error_and_long_sample(self):
        cfg = Config(db_name="db", db_user="u", db_host="h", db_port=1)
        results = {
            "server_params": {"server_version": "5.7", "sql_mode": "x", "character_set_server": "utf8",
                              "collation_server": "c", "time_zone": "SYSTEM", "system_time_zone": "UTC",
                              "max_allowed_packet": 1},
            "show_create": {"programs_type": "", "programs_changes": ""},
            "counts": {"programs_type": {"total": 0, "min_id": None, "max_id": None},
                       "programs_changes": {"total": 0, "min_id": None, "max_id": None},
                       "programs_changes_by_program": [], "rows_without_program": 0,
                       "rows_with_empty_text": 0, "rows_with_null_date": 0},
            "cyrillic": {"programs_type_name": [{"ID": 1, "value": "А" * 100}],
                         "programs_type_note": [], "programs_changes_text": [],
                         "programs_type_name_cp1251_ok": 0, "programs_type_note_cp1251_ok": 0,
                         "programs_changes_text_cp1251_ok": 0},
            "date": {"date_on_insert": None, "date_on_update": None, "date_changed_on_update": False},
            "grants": {"grants": [], "grants_error": "SHOW GRANTS отклонено",
                       "can_create_tables": False, "create_error": "Отказ в доступе"},
        }
        report = db_audit.build_report(cfg, results)
        assert "Ошибка при пробном CREATE TABLE" in report
        assert "..." in report  # длинный образец обрезан
        assert "Право создавать таблицы: нет" in report

    def test_cyrillic_skips_empty_values(self, prepared_schema):
        """Пустые значения не учитываются при проверке кодировки."""

        with prepared_schema.connect() as conn:
            conn.execute(text("INSERT INTO `programs_type` (`Name`, `Note`) VALUES ('', NULL)"))
            conn.commit()
        result = db_audit.audit_cyrillic(prepared_schema, sample_size=10)
        assert all(row["value"] for row in result["programs_type_name"])


class TestAuditGrantsDenied:
    def test_probe_table_conflict_reports_denied(self, prepared_schema):
        """Если пробная таблица создать не может — отчёт фиксирует отказ."""

        with prepared_schema.connect() as conn:
            conn.execute(text("CREATE TABLE `doceditor_audit_probe` (`id` INT)"))
            conn.commit()
        try:
            report = db_audit.audit_grants(prepared_schema)
            assert report["can_create_tables"] is False
            assert report["create_error"]
        finally:
            with prepared_schema.connect() as conn:
                conn.execute(text("DROP TABLE `doceditor_audit_probe`"))
                conn.commit()

    def test_unreadable_programs_changes_reported(self, prepared_schema, monkeypatch):
        """Ошибка чтения programs_changes фиксируется как False."""
        with prepared_schema.connect() as conn:
            conn.execute(text("DROP TABLE `programs_changes`"))
            conn.commit()
        try:
            report = db_audit.audit_grants(prepared_schema)
            assert report["can_read_programs_changes"] is False
        finally:
            from tests.conftest import APP_TABLES, EXISTING_TABLES, make_test_config
            ddl = (Path(db_audit.__file__).parent.parent / "sql" / "002_existing_tables_test.sql").read_text(encoding="utf-8")
            with prepared_schema.connect() as conn:
                conn.execute(text("SET FOREIGN_KEY_CHECKS = 0"))
                for table in APP_TABLES + EXISTING_TABLES:
                    conn.execute(text(f"DROP TABLE IF EXISTS `{table}`"))
                conn.execute(text("SET FOREIGN_KEY_CHECKS = 1"))
                conn.commit()
                for statement in ddl.split(";"):
                    if statement.strip():
                        conn.execute(text(statement))
                conn.commit()
            from tools.db_init import run_init

            run_init(make_test_config())


# ----------------------------------------------------------------------
# db_audit: ветки на fake-движке (символ вне cp1251, отказ SHOW GRANTS)
# ----------------------------------------------------------------------
class _FakeResult:
    def __init__(self, rows):
        self._rows = rows

    def mappings(self):
        return self

    def all(self):
        return self._rows


class _FakeEngine:
    """Заглушка движка: только методы, которые использует db_audit."""

    def __init__(self, conn):
        self._conn = conn

    def connect(self):
        return self._conn


class TestAuditFakeEngines:
    @pytest.mark.no_db
    def test_cyrillic_value_outside_cp1251_not_counted(self):
        """Значение, которое нельзя закодировать в cp1251, попадает в список,
        но не учитывается как «без искажений»."""

        class _Conn:
            DATA = {
                "SELECT `ID`, `Name` FROM `programs_type`": [{"ID": 1, "Name": "Программа"}],
                "SELECT `ID`, `Note` FROM `programs_type`": [],
                "FROM `programs_changes`": [{"ID": 7, "Text": "Текст с эмодзи 🙂"}],
            }

            def execute(self, stmt, params=None):
                sql = str(stmt)
                if sql.startswith("SET NAMES"):
                    return None
                for key, rows in self.DATA.items():
                    if key in sql:
                        return _FakeResult(rows)
                raise AssertionError(f"неожиданный запрос: {sql}")

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        result = db_audit.audit_cyrillic(_FakeEngine(_Conn()))
        assert result["programs_type_name_cp1251_ok"] == 1
        assert result["programs_type_note_cp1251_ok"] == 0
        # Эмодзи не входит в cp1251: в списке есть, в счётчик «без искажений» — нет.
        assert result["programs_changes_text"] == [{"ID": 7, "value": "Текст с эмодзи 🙂"}]
        assert result["programs_changes_text_cp1251_ok"] == 0

    @pytest.mark.no_db
    def test_grants_show_grants_error_recorded(self):
        """Сбой SHOW GRANTS фиксируется в отчёте, остальной аудит продолжается."""

        class _Conn:
            def execute(self, stmt, params=None):
                if "SHOW GRANTS" in str(stmt):
                    raise SAOperationalError(
                        "SHOW GRANTS", {}, PyMySQLOperationalError(1227, "Access denied")
                    )
                return _FakeResult([])

            def commit(self):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        report = db_audit.audit_grants(_FakeEngine(_Conn()))
        assert report["grants"] == []
        assert report["grants_error"]
        assert report["can_create_tables"] is True
        assert report["create_error"] == ""
        assert report["can_read_programs_changes"] is True


# ----------------------------------------------------------------------
# db_init.main: создание config.ini по умолчанию при первом запуске
# ----------------------------------------------------------------------
class TestDbInitFirstRun:
    def test_main_creates_default_config(self, tmp_path, monkeypatch, capsys):
        config_path = tmp_path / "config.ini"
        monkeypatch.setenv("DOCUMENTATION_EDITOR_CONFIG", str(config_path))
        monkeypatch.setattr(
            "tools.db_init.run_init",
            lambda cfg: (list(db_init.NEW_TABLES), []),
        )
        from tools import db_init
        from tools.db_init import main

        code = main([])
        assert code == 0
        assert "Создан файл настройки" in capsys.readouterr().out
        assert config_path.exists()
