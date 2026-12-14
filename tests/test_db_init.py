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
        assert db_init.REQUIRED_COLUMNS["programs_type"] == {"ID", "Name", "File", "Note", "History"}
        # определения обязательных столбцов для авто-добавления — на каждую
        # обязательную колонку есть ALTER TABLE ADD COLUMN определение
        for table, required in db_init.REQUIRED_COLUMNS.items():
            assert required <= set(db_init.ESSENTIAL_COLUMN_SQL[table]), table
        # таблицы приложения: статьи, изображения, ревизии, записи изменений,
        # источники и таблицы входа по паролю (шаг 9.1)
        assert len(db_init.NEW_TABLES) == 7
        assert {"app_user", "app_session"} <= set(db_init.NEW_TABLES)

    def test_reference_columns_matches_schema(self):
        """Эталонные столбцы из sql/001_init.sql содержат ключевые поля таблиц."""
        reference = db_init.reference_columns()
        assert set(reference) == set(db_init.NEW_TABLES)
        doc_columns = {name for name, _ in reference["documentation"]}
        assert {"ProgramID", "Kind", "SourceRepo", "SourcePath", "SourceSha",
                "SourceSyncedAt"} <= doc_columns
        change_columns = {name for name, _ in reference["doc_change_entry"]}
        assert {"EntryDate", "Origin", "TextHash", "Status"} <= change_columns
        session_columns = {name for name, _ in reference["app_session"]}
        assert {"TokenHash", "UserID", "ExpiresAt"} <= session_columns

    def test_reference_columns_skips_indexes_and_empty_lines(self, tmp_path, monkeypatch):
        """Парсер эталона пропускает ключи, пустые строки и строки без «`имя`»."""
        sql = tmp_path / "reference.sql"
        sql.write_text(
            "-- комментарий\n"
            "CREATE TABLE `t1` (\n"
            "  `ID` INT NOT NULL AUTO_INCREMENT,\n"
            "  `Name` VARCHAR(30) DEFAULT NULL,\n"
            "  PRIMARY KEY (`ID`),\n"
            "  UNIQUE KEY `uq` (`Name`),\n"
            "  KEY `idx` (`Name`)\n"
            ");\n"
            "\n"
            "CREATE TABLE `t2` (`ID` INT);\n"
            "ALTER TABLE `t2` ADD COLUMN `X` INT;\n",
            encoding="utf-8",
        )
        monkeypatch.setattr(db_init, "INIT_SQL", sql)
        reference = db_init.reference_columns()
        assert [name for name, _ in reference["t1"]] == ["ID", "Name"]
        assert reference["t1"][1] == ("Name", "VARCHAR(30) DEFAULT NULL")
        assert [name for name, _ in reference["t2"]] == ["ID"]
        # строка «) ENGINE=…» после скобок не разбирается как столбец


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


def test_missing_required_column_added_automatically(db_engine):
    """Отсутствие обязательного столбца в таблице программ — столбец
    добавляется автоматически, без ошибки и без потери данных.

    Раньше отсутствие столбца завершало инициализацию ошибкой; теперь
    init сам добавляет недостающие колонки (запрос пользователя:
    «если в БД в таблице не хватает каких-то колонок для работы программы,
    она должна их туда добавить»).
    """
    from tests.conftest import make_test_config, seed_changes, seed_programs

    program_id = seed_programs(
        db_engine, [{"name": "Программа", "file": "prog.exe", "note": "заметка"}]
    )[0]
    seed_changes(db_engine, program_id, ["запись до удаления столбца"])

    with db_engine.connect() as conn:
        conn.execute(text("ALTER TABLE `programs_changes` DROP COLUMN `Date`"))
        conn.execute(text("ALTER TABLE `programs_type` DROP COLUMN `History`"))
        conn.commit()

    created, actions = run_init(make_test_config())
    assert set(created) >= set(db_init.NEW_TABLES)
    assert "добавлен столбец programs_changes.Date" in actions
    assert "добавлен столбец programs_type.History" in actions

    with db_engine.connect() as conn:
        date_present = conn.execute(
            text("SHOW COLUMNS FROM `programs_changes` LIKE 'Date'")).all()
        history_present = conn.execute(
            text("SHOW COLUMNS FROM `programs_type` LIKE 'History'")).all()
        text_rows = conn.execute(
            text("SELECT `Text` FROM `programs_changes`")).scalars().all()
    assert date_present, "столбец programs_changes.Date не добавлен"
    assert history_present, "столбец programs_type.History не добавлен"
    assert text_rows == ["запись до удаления столбца"]  # данные не потеряны

    # Повторный запуск — больше ничего не меняется.
    _created2, actions2 = run_init(make_test_config())
    assert actions2 == []


def test_missing_app_table_column_added_automatically(prepared_schema):
    """Недостающий столбец в таблице приложения добавляется автоматически.

    Имитация базы, созданной до текущей схемы: в `program_repo` нет
    `Include`, в `app_user` нет `Name`, в `doc_change_entry` нет `EntryDate`
    и значения `release` перечисления `Origin`.
    """
    from tests.conftest import make_test_config

    with prepared_schema.connect() as conn:
        conn.execute(text("ALTER TABLE `program_repo` DROP COLUMN `Include`"))
        conn.execute(text("ALTER TABLE `app_user` DROP COLUMN `Name`"))
        conn.execute(text("ALTER TABLE `doc_change_entry` DROP COLUMN `EntryDate`"))
        conn.execute(
            text("ALTER TABLE `doc_change_entry` MODIFY `Origin` "
                 "ENUM('changelog','diff','manual') NOT NULL DEFAULT 'diff'"))
        conn.commit()

    created, actions = run_init(make_test_config())
    assert set(created) >= set(db_init.NEW_TABLES)
    assert "добавлен столбец program_repo.Include" in actions
    assert "добавлен столбец app_user.Name" in actions
    assert any("EntryDate" in action for action in actions)
    assert any("release" in action for action in actions)

    with prepared_schema.connect() as conn:
        include_present = conn.execute(
            text("SHOW COLUMNS FROM `program_repo` LIKE 'Include'")).all()
        name_present = conn.execute(
            text("SHOW COLUMNS FROM `app_user` LIKE 'Name'")).all()
        origin = conn.execute(
            text(
                "SELECT COLUMN_TYPE FROM information_schema.columns "
                "WHERE table_schema = DATABASE() AND table_name = 'doc_change_entry' "
                "AND column_name = 'Origin'")).scalar()
    assert include_present, "столбец program_repo.Include не добавлен"
    assert name_present, "столбец app_user.Name не добавлен"
    assert "release" in origin

    # Повторный запуск — больше ничего не меняется.
    _created2, actions2 = run_init(make_test_config())
    assert actions2 == []


def test_missing_programs_column_without_alter_privilege(prepared_schema, monkeypatch):
    """Нет права ALTER на таблицы программ — понятная ошибка с SQL для админа.

    Отказ права имитируется на уровне соединения: ALTER поднимает
    PyMySQL 1142, остальные запросы выполняются. Ошибка содержит имя
    таблицы, имя столбца и готовую команду ALTER TABLE.
    """
    from tests.conftest import make_test_config

    with prepared_schema.connect() as conn:
        conn.execute(text("ALTER TABLE `programs_changes` DROP COLUMN `Date`"))
        conn.commit()

    denied = SAOperationalError(
        "statement", {}, PyMySQLOperationalError(1142, "ALTER command denied")
    )
    denied.orig = PyMySQLOperationalError(1142, "ALTER command denied")

    class _DenyAlterConnection:
        """Прокси соединения: ALTER-запросы поднимают отказ права 1142."""

        def __init__(self, conn):
            self._conn = conn

        def execute(self, statement, *args, **kwargs):
            if str(statement).lstrip().upper().startswith("ALTER"):
                raise denied
            return self._conn.execute(statement, *args, **kwargs)

        def __getattr__(self, item):
            return getattr(self._conn, item)

        def __enter__(self):
            self._conn.__enter__()
            return self

        def __exit__(self, *exc):
            return self._conn.__exit__(*exc)

    real_create_engine = db_init.app_db.create_engine_from_config

    class _DenyAlterEngine:
        """Движок-обёртка: отдаёт соединения с отказывающим ALTER."""

        def __init__(self, engine):
            self._engine = engine

        def connect(self):
            inner = self._engine.connect()
            return _DenyAlterConnection(inner)

        def dispose(self):
            self._engine.dispose()

    def fake_create_engine(cfg):
        return _DenyAlterEngine(real_create_engine(cfg))

    monkeypatch.setattr(db_init.app_db, "create_engine_from_config", fake_create_engine)
    try:
        with pytest.raises(InitError) as exc_info:
            run_init(make_test_config())
        message = str(exc_info.value)
        assert "programs_changes" in message
        assert "ALTER TABLE `programs_changes` ADD COLUMN `Date`" in message
    finally:
        monkeypatch.undo()
        with prepared_schema.connect() as conn:
            conn.execute(
                text(
                    "ALTER TABLE `programs_changes` "
                    "ADD COLUMN `Date` TIMESTAMP NULL DEFAULT NULL "
                    "ON UPDATE CURRENT_TIMESTAMP"
                )
            )
            conn.commit()


def test_missing_app_column_without_alter_privilege(prepared_schema, monkeypatch):
    """Нет права ALTER на таблицу приложения — понятная ошибка с SQL.

    Таблица `program_repo` без столбца `Include`: ALTER поднимает отказ
    права 1142, ошибка содержит имя таблицы, столбца и команду ALTER.
    """
    from tests.conftest import make_test_config

    with prepared_schema.connect() as conn:
        conn.execute(text("ALTER TABLE `program_repo` DROP COLUMN `Include`"))
        conn.commit()

    denied = SAOperationalError(
        "statement", {}, PyMySQLOperationalError(1142, "ALTER command denied")
    )
    denied.orig = PyMySQLOperationalError(1142, "ALTER command denied")

    class _DenyAlterConnection:
        def __init__(self, conn):
            self._conn = conn

        def execute(self, statement, *args, **kwargs):
            if str(statement).lstrip().upper().startswith("ALTER"):
                raise denied
            return self._conn.execute(statement, *args, **kwargs)

        def __getattr__(self, item):
            return getattr(self._conn, item)

        def __enter__(self):
            self._conn.__enter__()
            return self

        def __exit__(self, *exc):
            return self._conn.__exit__(*exc)

    real_create_engine = db_init.app_db.create_engine_from_config

    class _DenyAlterEngine:
        def __init__(self, engine):
            self._engine = engine

        def connect(self):
            return _DenyAlterConnection(self._engine.connect())

        def dispose(self):
            self._engine.dispose()

    def fake_create_engine(cfg):
        return _DenyAlterEngine(real_create_engine(cfg))

    monkeypatch.setattr(db_init.app_db, "create_engine_from_config", fake_create_engine)
    try:
        with pytest.raises(InitError) as exc_info:
            run_init(make_test_config())
        message = str(exc_info.value)
        assert "program_repo" in message
        assert "Include" in message
        assert "ALTER TABLE `program_repo` ADD COLUMN `Include`" in message
    finally:
        monkeypatch.undo()
        # столбец вернёт повторный запуск run_init без прокси
        run_init(make_test_config())
        with prepared_schema.connect() as conn:
            present = conn.execute(
                text("SHOW COLUMNS FROM `program_repo` LIKE 'Include'")).all()
        assert present, "столбец program_repo.Include не восстановлен"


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
