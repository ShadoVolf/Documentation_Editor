"""Тесты tools/db_init.py: разбор SQL, создание таблиц, обновление старой схемы."""
from __future__ import annotations

from pathlib import Path

import pytest
from pymysql.err import OperationalError as PyMySQLOperationalError
from sqlalchemy import text
from sqlalchemy.exc import OperationalError as SAOperationalError

from tools import db_init
from tools.db_init import (
    InitError,
    read_statements,
    run_init,
)

# ----------------------------------------------------------------------
# Модульные: разбор SQL-файла
# ----------------------------------------------------------------------
pytestmark_db = None


class TestReadStatements:
    @pytest.mark.no_db
    def test_single_statements(self, tmp_path: Path):
        path = tmp_path / "x.sql"
        path.write_text("CREATE TABLE a (`id` INT);\nCREATE TABLE b (`id` INT);\n")
        statements = read_statements(path)
        assert len(statements) == 2
        assert statements[0].startswith("CREATE TABLE a")
        assert statements[1].startswith("CREATE TABLE b")

    @pytest.mark.no_db
    def test_multiline_with_comments(self, tmp_path: Path):
        path = tmp_path / "x.sql"
        path.write_text(
            "-- комментарий\n"
            "CREATE TABLE a (\n"
            "  `id` INT, -- внутренний комментарий\n"
            "  `name` VARCHAR(10)\n"
            ");\n"
        )
        statements = read_statements(path)
        assert len(statements) == 1
        assert "`name` VARCHAR(10)" in statements[0]
        # самостоятельная строка-комментарий удалена, встроенный комментарий сохранён
        assert not statements[0].startswith("--")

    @pytest.mark.no_db
    def test_trailing_statement_without_semicolon(self, tmp_path: Path):
        path = tmp_path / "x.sql"
        path.write_text("CREATE TABLE a (`id` INT);\nALTER TABLE a ADD `x` INT")
        statements = read_statements(path)
        assert len(statements) == 2
        assert statements[1].startswith("ALTER TABLE")

    @pytest.mark.no_db
    def test_missing_file(self, tmp_path: Path):
        with pytest.raises(InitError, match="не найден"):
            read_statements(tmp_path / "absent.sql")


@pytest.mark.no_db
class TestRequiredColumns:
    def test_required_columns_constant(self):
        assert db_init.REQUIRED_COLUMNS["programs_changes"] == {"ID", "ProgramID", "Text", "Date"}
        assert "ID" in db_init.REQUIRED_COLUMNS["programs_type"]
        # таблицы приложения: статьи, изображения, ревизии, записи изменений,
        # источники и таблицы входа по паролю (шаг 9.1)
        assert len(db_init.NEW_TABLES) == 7
        assert {"app_user", "app_session"} <= set(db_init.NEW_TABLES)


# ======================================================================
# Интеграционные: создание и обновление таблиц на реальной базе
# ======================================================================
def test_fresh_creation_and_idempotency(prepared_schema):
    """Создание с нуля и повторный запуск без ошибок и без изменений данных."""
    from tests.conftest import make_test_config, seed_changes, seed_programs

    engine = prepared_schema
    cfg = make_test_config()
    program_id = seed_programs(engine, [{"name": "Программа", "file": "prog.exe", "note": "заметка"}])[0]
    seed_changes(engine, program_id, ["запись до инициализации"])

    created, _ = run_init(cfg)
    assert set(created) == set(db_init.NEW_TABLES)

    # Повторный запуск — данные не изменяются, ошибки нет
    created2, _ = run_init(cfg)
    assert created2 == created
    from app import db as app_db

    rows = app_db.fetchall("SELECT `Text` FROM `programs_changes`")
    assert len(rows) == 1
    programs = app_db.fetchall("SELECT `Name` FROM `programs_type`")
    assert len(programs) == 1


def test_new_tables_engine_and_charset(prepared_schema):
    """Новые таблицы — InnoDB и utf8mb4 (критерий шага 1.4)."""
    with prepared_schema.connect() as conn:
        rows = conn.execute(
            text(
                # Алиасы нужны, потому что MySQL 8 отдаёт имена колонок
                # information_schema в верхнем регистре, MariaDB — в нижнем.
                "SELECT TABLE_NAME AS table_name, ENGINE AS engine, TABLE_COLLATION AS table_collation "
                "FROM information_schema.tables WHERE table_schema = DATABASE()"
            )
        ).mappings().all()
    info = {row["table_name"]: row for row in rows}
    for table in db_init.NEW_TABLES:
        assert info[table]["engine"] == "InnoDB", table
        assert info[table]["table_collation"].startswith("utf8mb4"), table


def test_existing_programs_tables_untouched(prepared_schema):
    """Существующие таблицы программ не изменяются (движок и кодировка)."""
    with prepared_schema.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT TABLE_NAME AS table_name, ENGINE AS engine, TABLE_COLLATION AS table_collation "
                "FROM information_schema.tables "
                "WHERE table_schema = DATABASE() AND TABLE_NAME IN ('programs_type', 'programs_changes')"
            )
        ).mappings().all()
    assert len(rows) == 2
    for row in rows:
        assert row["engine"] == "MyISAM"
        assert row["table_collation"].startswith("cp1251")


def test_upgrade_from_module_schema(prepared_schema):
    """Таблица documentation старого формата модуля DashBoard обновляется без потери данных."""
    from app import db as app_db
    from tests.conftest import make_test_config

    engine = prepared_schema
    cfg = make_test_config()
    with engine.connect() as conn:
        conn.execute(text("SET FOREIGN_KEY_CHECKS = 0"))
        conn.execute(text("DROP TABLE IF EXISTS `documentation`"))
        conn.execute(text("SET FOREIGN_KEY_CHECKS = 1"))
        conn.commit()
        # Схема модуля Documentation из DashBoard: уникальный ключ только по Slug,
        # столбцов ProgramID/Kind и источника GitHub нет.
        conn.execute(
            text(
                "CREATE TABLE `documentation` ("
                "`ID` INT UNSIGNED NOT NULL AUTO_INCREMENT,"
                "`Section` VARCHAR(100) NOT NULL DEFAULT 'Общее',"
                "`Title` VARCHAR(255) NOT NULL,"
                "`Slug` VARCHAR(150) NOT NULL,"
                "`Content` MEDIUMTEXT,"
                "`SortOrder` INT NOT NULL DEFAULT 0,"
                "`CreatedAt` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,"
                "`UpdatedAt` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,"
                "`CreatedBy` VARCHAR(255),"
                "`UpdatedBy` VARCHAR(255),"
                "PRIMARY KEY (`ID`),"
                "UNIQUE KEY `uq_doc_slug` (`Slug`),"
                "KEY `idx_doc_section` (`Section`),"
                "KEY `idx_doc_order` (`SortOrder`)"
                ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"
            )
        )
        conn.execute(
            text(
                "INSERT INTO `documentation` (`Slug`, `Section`, `Title`, `Content`) "
                "VALUES ('old/slug', 'Общее', 'Старая статья', 'текст')"
            )
        )
        conn.commit()

    created, actions = run_init(cfg)
    assert set(created) == set(db_init.NEW_TABLES)
    assert any("ProgramID" in action for action in actions)
    assert any("Kind" in action for action in actions)
    assert any("uq_doc_slug" in action for action in actions)

    # Данные сохранились, столбцы добавлены, ключ заменён.
    row = app_db.fetchone("SELECT `Slug`, `ProgramID`, `Kind` FROM `documentation`")
    assert row["Slug"] == "old/slug"
    assert row["ProgramID"] == 0
    assert row["Kind"] == "user"

    with engine.connect() as conn:
        indexes = conn.execute(text("SHOW INDEX FROM `documentation`")).mappings().all()
        uq_columns = {i["Column_name"] for i in indexes if i["Key_name"] == "uq_doc_slug"}
        assert uq_columns == {"ProgramID", "Kind", "Slug"}

    # Повторный запуск больше ничего не меняет.
    created2, actions2 = run_init(cfg)
    assert created2 == created
    assert actions2 == []


def test_missing_programs_tables_raises_clear_error(db_engine):
    """Если таблицы программ нет — понятная ошибка, а не трассировка."""
    from tests.conftest import APP_TABLES, EXISTING_TABLES, make_test_config

    with db_engine.connect() as conn:
        conn.execute(text("SET FOREIGN_KEY_CHECKS = 0"))
        conn.execute(text("DROP TABLE IF EXISTS `programs_changes`"))
        conn.execute(text("SET FOREIGN_KEY_CHECKS = 1"))
        conn.commit()
    try:
        with pytest.raises(InitError) as exc_info:
            run_init(make_test_config())
        assert "programs_changes" in str(exc_info.value)
        assert "config.ini" in str(exc_info.value)
    finally:
        # восстановить таблицу для остальных тестов
        ddl = (
            Path(db_init.__file__).parent.parent / "sql" / "002_existing_tables_test.sql"
        ).read_text(encoding="utf-8")
        with db_engine.connect() as conn:
            conn.execute(text("SET FOREIGN_KEY_CHECKS = 0"))
            for table in APP_TABLES + EXISTING_TABLES:
                conn.execute(text(f"DROP TABLE IF EXISTS `{table}`"))
            conn.execute(text("SET FOREIGN_KEY_CHECKS = 1"))
            conn.commit()
            for statement in ddl.split(";"):
                if statement.strip():
                    conn.execute(text(statement))
            conn.commit()
        run_init(make_test_config())


def test_missing_required_column_raises(db_engine):
    """Отсутствие обязательного столбца даёт ошибку с именем столбца."""
    from tests.conftest import make_test_config

    with db_engine.connect() as conn:
        conn.execute(text("ALTER TABLE `programs_changes` DROP COLUMN `Date`"))
        conn.commit()
    try:
        with pytest.raises(InitError) as exc_info:
            run_init(make_test_config())
        assert "Date" in str(exc_info.value)
    finally:
        with db_engine.connect() as conn:
            conn.execute(
                text(
                    "ALTER TABLE `programs_changes` "
                    "ADD COLUMN `Date` TIMESTAMP NULL DEFAULT NULL "
                    "ON UPDATE CURRENT_TIMESTAMP"
                )
            )
            conn.commit()


def test_no_create_privilege_prints_admin_instruction(prepared_schema, monkeypatch, capsys):
    """Нет права создавать таблицы — печатается инструкция для администратора."""
    from tests.conftest import make_test_config

    denied = SAOperationalError("statement", {}, PyMySQLOperationalError(1142, "CREATE command denied"))
    denied.orig = PyMySQLOperationalError(1142, "CREATE command denied")

    def deny_create(conn):
        raise denied

    monkeypatch.setattr(db_init, "create_new_tables", deny_create)
    with pytest.raises(InitError, match="Нет права создавать таблицы"):
        run_init(make_test_config())
    output = capsys.readouterr().out
    assert "001_init.sql" in output
    assert "администратора" in output
