"""Тесты командной строки tools/db_init.py и tools/db_audit.py."""
from __future__ import annotations

import pytest

from tools import db_audit, db_init
from tools.db_audit import main as audit_main
from tools.db_init import InitError
from tools.db_init import main as init_main

pytestmark = pytest.mark.no_db


class TestDbInitCLI:
    def test_invalid_config_fails_with_message(self, tmp_path, capsys):
        config_path = tmp_path / "config.ini"
        config_path.write_text("[server]\nport = abc\n", encoding="utf-8")
        code = init_main(["--config", str(config_path)])
        assert code == 2
        assert "Ошибка настройки" in capsys.readouterr().out

    def test_unreachable_database_reports_clearly(self, tmp_path, capsys):
        """Недоступная база даёт понятное сообщение, а не трассировку."""
        config_path = tmp_path / "config.ini"
        config_path.write_text(
            "[database]\nhost = 127.0.0.1\nport = 1\nname = nope\nuser = root\n",
            encoding="utf-8",
        )
        code = init_main(["--config", str(config_path)])
        assert code == 1
        assert "Не удалось подключиться" in capsys.readouterr().out

    def test_init_error_printed(self, tmp_path, capsys, monkeypatch):
        from app.config import load_config

        config_path = tmp_path / "config.ini"
        load_config(config_path)

        def failing(cfg):
            raise InitError("Таблица `programs_type` не найдена")

        monkeypatch.setattr(db_init, "run_init", failing)
        code = init_main(["--config", str(config_path)])
        assert code == 1
        assert "Инициализация не выполнена" in capsys.readouterr().out

    def test_database_error_printed(self, tmp_path, capsys, monkeypatch):
        from app import db as app_db
        from app.config import load_config

        config_path = tmp_path / "config.ini"
        load_config(config_path)

        def failing(cfg):
            raise app_db.DatabaseError("Не удалось подключиться к серверу MySQL")

        monkeypatch.setattr(db_init, "run_init", failing)
        code = init_main(["--config", str(config_path)])
        assert code == 1
        assert "Ошибка базы данных" in capsys.readouterr().out

    def test_success_output(self, tmp_path, capsys, monkeypatch):
        from app.config import load_config

        config_path = tmp_path / "config.ini"
        load_config(config_path)
        monkeypatch.setattr(
            db_init,
            "run_init",
            lambda cfg: (list(db_init.NEW_TABLES), ["добавлен столбец documentation.Kind"]),
        )
        code = init_main(["--config", str(config_path)])
        assert code == 0
        out = capsys.readouterr().out
        assert "Готово." in out
        assert "Обновление схемы: добавлен столбец documentation.Kind" in out
        assert "program_repo" in out


class TestDbAuditCLI:
    def test_invalid_config_fails(self, tmp_path, capsys):
        config_path = tmp_path / "config.ini"
        config_path.write_text("[changes]\nmode = wrong\n", encoding="utf-8")
        code = audit_main(["--config", str(config_path)])
        assert code == 2
        assert "Ошибка настройки" in capsys.readouterr().out

    def test_database_error_fails(self, tmp_path, capsys, monkeypatch):
        from app import db as app_db
        from app.config import load_config

        config_path = tmp_path / "config.ini"
        load_config(config_path)

        def failing(cfg):
            raise app_db.DatabaseError("Нет соединения")

        monkeypatch.setattr(db_audit, "run_audit", failing)
        code = audit_main(["--config", str(config_path)])
        assert code == 1
        assert "Аудит не выполнен" in capsys.readouterr().out

    def test_report_written_to_file(self, tmp_path, capsys, monkeypatch):
        from app.config import load_config

        config_path = tmp_path / "config.ini"
        load_config(config_path)
        output_path = tmp_path / "report.md"

        results = {
            "server_params": {"server_version": "8.0", "sql_mode": "", "character_set_server": "utf8mb4",
                              "collation_server": "utf8mb4_unicode_ci", "time_zone": "SYSTEM",
                              "system_time_zone": "UTC", "max_allowed_packet": 67108864},
            "show_create": {"programs_type": "", "programs_changes": ""},
            "counts": {"programs_type": {"total": 1, "min_id": 1, "max_id": 1},
                       "programs_changes": {"total": 1, "min_id": 1, "max_id": 1},
                       "programs_changes_by_program": [], "rows_without_program": 0,
                       "rows_with_empty_text": 0, "rows_with_null_date": 0},
            "cyrillic": {"programs_type_name": [], "programs_type_note": [], "programs_changes_text": [],
                         "programs_type_name_cp1251_ok": 0, "programs_type_note_cp1251_ok": 0,
                         "programs_changes_text_cp1251_ok": 0},
            "date": {"date_on_insert": None, "date_on_update": None, "date_changed_on_update": False},
            "grants": {"grants": [], "can_create_tables": False, "create_error": ""},
        }
        monkeypatch.setattr(db_audit, "run_audit", lambda cfg: results)
        code = audit_main(["--config", str(config_path), "--output", str(output_path)])
        assert code == 0
        assert output_path.exists()
        assert "Диагностика сервера" in output_path.read_text(encoding="utf-8")
        assert "Отчёт сохранён" in capsys.readouterr().out
