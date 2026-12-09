"""Тесты tools/db_audit.py — инструмента аудита базы (шаг 0.1).

Модульные: сборка отчёта. Интеграционные: все проверки на тестовой базе,
которая создана по DDL раздела 2.2 плана.
"""
from __future__ import annotations

import pytest
from sqlalchemy import text

from app.config import Config
from tools import db_audit
from tools.db_audit import (
    audit_counts,
    audit_cyrillic,
    audit_date_behaviour,
    audit_grants,
    audit_server_params,
    audit_show_create,
    build_report,
    run_audit,
)


# ----------------------------------------------------------------------
# Модульные: сборка отчёта
# ----------------------------------------------------------------------
@pytest.mark.no_db
def test_build_report_contains_all_sections():
    cfg = Config(db_name="testdb", db_user="tester", db_host="127.0.0.1", db_port=3306)
    results = {
        "server_params": {
            "server_version": "8.0.36",
            "sql_mode": "STRICT_TRANS_TABLES",
            "character_set_server": "utf8mb4",
            "collation_server": "utf8mb4_unicode_ci",
            "time_zone": "SYSTEM",
            "system_time_zone": "MSK",
            "max_allowed_packet": 67108864,
        },
        "show_create": {"programs_type": "CREATE TABLE ...", "programs_changes": "CREATE TABLE ..."},
        "counts": {
            "programs_type": {"total": 24, "min_id": 1, "max_id": 24},
            "programs_changes": {"total": 109, "min_id": 1, "max_id": 109},
            "programs_changes_by_program": [{"ProgramID": 1, "changes_total": 5}],
            "rows_without_program": 2,
            "rows_with_empty_text": 1,
            "rows_with_null_date": 3,
        },
        "cyrillic": {
            "programs_type_name": [{"ID": 1, "value": "Тест"}],
            "programs_type_note": [],
            "programs_changes_text": [{"ID": 109, "value": "Запись"}],
            "programs_type_name_cp1251_ok": 1,
            "programs_type_note_cp1251_ok": 0,
            "programs_changes_text_cp1251_ok": 1,
        },
        "date": {
            "date_on_insert": None,
            "date_on_update": "2026-12-09 12:00:00",
            "date_changed_on_update": False,
        },
        "grants": {"grants": ["GRANT ALL ..."], "can_create_tables": True, "create_error": ""},
    }
    report = build_report(cfg, results)
    assert "8.0.36" in report
    assert "STRICT_TRANS_TABLES" in report
    assert "| `programs_type` | 24 | 1 | 24 |" in report
    assert "67108864" in report
    assert "NULL (не заполняется)" in report
    assert "да" in report  # право создавать таблицы
    assert "GRANT ALL" in report
    assert "Записей без программы" in report


# ======================================================================
# Интеграционные проверки на тестовой базе
# ======================================================================
def _seed(engine):
    with engine.connect() as conn:
        conn.execute(
            text(
                "INSERT INTO `programs_type` (`Name`, `Note`) "
                "VALUES ('Редактор спецификаций', 'Основная программа'), ('Фазовые шумы', NULL)"
            )
        )
        conn.execute(
            text(
                "INSERT INTO `programs_changes` (`ProgramID`, `Text`, `Date`) "
                "VALUES (1, 'Добавлен экспорт в Excel', NOW()), "
                "(1, 'Исправлена ошибка сохранения', NOW()), (NULL, NULL, NULL)"
            )
        )
        conn.commit()


def test_server_params(prepared_schema):
    params = audit_server_params(prepared_schema)
    assert params["server_version"]
    assert params["character_set_server"]
    assert int(params["max_allowed_packet"]) > 0
    assert "sql_mode" in params


def test_show_create(prepared_schema):
    definitions = audit_show_create(prepared_schema)
    assert "programs_type" in definitions
    assert "MyISAM" in definitions["programs_type"]
    assert "cp1251" in definitions["programs_changes"].lower()


def test_counts(prepared_schema):
    _seed(prepared_schema)
    counts = audit_counts(prepared_schema)
    assert counts["programs_type"]["total"] == 2
    assert counts["programs_changes"]["total"] == 3
    assert counts["rows_without_program"] == 1
    assert counts["rows_with_empty_text"] == 1
    assert counts["rows_with_null_date"] == 1
    by_program = {row["ProgramID"]: row["changes_total"] for row in counts["programs_changes_by_program"]}
    assert by_program.get(1) == 2


def test_cyrillic_reading(prepared_schema):
    _seed(prepared_schema)
    result = audit_cyrillic(prepared_schema)
    assert result["programs_type_name_cp1251_ok"] == 2
    names = [row["value"] for row in result["programs_type_name"]]
    assert "Редактор спецификаций" in names
    texts = [row["value"] for row in result["programs_changes_text"]]
    assert "Добавлен экспорт в Excel" in texts


def test_date_behaviour_on_temp_copy(prepared_schema):
    """Вставка без Date не заполняет её; поведение при правке фиксируется отчётом."""
    info = audit_date_behaviour(prepared_schema)
    assert info["date_on_insert"] is None  # DEFAULT CURRENT_TIMESTAMP нет
    # Поведение при правке (ON UPDATE CURRENT_TIMESTAMP) фиксируется в отчёте:
    assert {"date_on_update", "date_changed_on_update"} <= set(info)
    assert isinstance(info["date_changed_on_update"], bool)
    # Временная копия удалена
    with prepared_schema.connect() as conn:
        count = conn.execute(
            text(
                "SELECT COUNT(*) FROM information_schema.tables "
                "WHERE table_schema = DATABASE() AND table_name = :name"
            ),
            {"name": db_audit.TMP_TABLE},
        ).scalar()
    assert count == 0


def test_grants_probe(prepared_schema):
    report = audit_grants(prepared_schema)
    assert report["can_create_tables"] is True
    assert report["create_error"] == ""
    assert report["can_read_programs_changes"] is True
    with prepared_schema.connect() as conn:
        exists = conn.execute(
            text(
                "SELECT COUNT(*) FROM information_schema.tables "
                "WHERE table_schema = DATABASE() AND table_name = 'doceditor_audit_probe'"
            )
        ).scalar()
    assert exists == 0  # пробная таблица удалена


def test_run_audit_full(prepared_schema):
    _seed(prepared_schema)
    from tests.conftest import make_test_config

    results = run_audit(make_test_config())
    assert set(results) == {"server_params", "show_create", "counts", "cyrillic", "date", "grants"}
    report = build_report(make_test_config(), results)
    assert "Диагностика сервера" in report
    assert "Редактор спецификаций" in report
