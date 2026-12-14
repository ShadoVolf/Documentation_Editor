"""tools/db_init.py — создание таблиц приложения и выравнивание схемы.

Выполняется при первом запуске сервера и повторно при обновлении версии.
Повторный запуск не изменяет данные и не завершается ошибкой.

Что делает:
    1. Проверяет, что таблицы программ `programs_type` и `programs_changes`
       существуют; недостающие столбцы добавляет автоматически (ALTER TABLE
       ADD COLUMN с определением из эталонной схемы).
    2. Создаёт семь новых таблиц из sql/001_init.sql.
    3. Если таблица `documentation` уже создана модулем Documentation из
       DashBoard (старая схема: уникальный ключ только по Slug) — добавляет
       недостающие столбцы и заменяет уникальный ключ на (ProgramID, Kind, Slug).
    4. Доводит все таблицы приложения до эталонной схемы: недостающие
       столбцы добавляются автоматически (например, `EntryDate` и значение
       `release` перечисления `Origin` в `doc_change_entry` для баз до шага 9.4).
    5. Если у пользователя базы нет права создавать таблицы — печатает
       инструкцию для администратора базы с путём к sql/001_init.sql.

Данные существующих таблиц не удаляются и не переименовываются: добавляются
только отсутствующие столбцы (и расширяется перечисление `Origin`).

Запуск:
    python tools/db_init.py [--config путь/к/config.ini]
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError  # noqa: E402

from app import db as app_db  # noqa: E402
from app.config import Config, ConfigError, load_config  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent
INIT_SQL = REPO_ROOT / "sql" / "001_init.sql"

# Обязательные столбцы существующих таблиц программ. Если таблица есть,
# а какого-то столбца нет — он добавляется автоматически (REQUIRED_COLUMNS
# описывает минимум для работы приложения, ESSENTIAL_COLUMN_SQL — определения
# для ALTER TABLE ADD COLUMN).
REQUIRED_COLUMNS = {
    "programs_type": {"ID", "Name", "File", "Note", "History"},
    "programs_changes": {"ID", "ProgramID", "Text", "Date"},
}

# Определения обязательных столбцов существующих таблиц программ для
# авто-добавления. Совпадают с sql/002_existing_tables_test.sql (раздел 2.2
# плана): таблицы в рабочей базе те же, но столбец может отсутствовать.
ESSENTIAL_COLUMN_SQL = {
    "programs_type": {
        "ID": "INTEGER(11) UNSIGNED NOT NULL AUTO_INCREMENT",
        "Name": "CHAR(30) COLLATE cp1251_general_ci DEFAULT NULL",
        "File": "CHAR(30) COLLATE cp1251_general_ci DEFAULT NULL",
        "Note": "CHAR(50) COLLATE cp1251_general_ci DEFAULT NULL",
        "History": "LONGTEXT COLLATE cp1251_general_ci",
    },
    "programs_changes": {
        "ID": "INTEGER(10) UNSIGNED NOT NULL AUTO_INCREMENT",
        "ProgramID": "INTEGER(11) DEFAULT NULL",
        "Text": "TEXT COLLATE cp1251_general_ci",
        "Date": "TIMESTAMP NULL DEFAULT NULL ON UPDATE CURRENT_TIMESTAMP",
    },
}

# Столбцы, добавляемые в `documentation` старого формата (модуль DashBoard).
DOC_UPGRADE_COLUMNS = [
    ("ProgramID", "INT UNSIGNED NOT NULL DEFAULT 0"),
    ("Kind", "ENUM('user','tech') NOT NULL DEFAULT 'user'"),
    ("SourceRepo", "VARCHAR(200) NULL"),
    ("SourcePath", "VARCHAR(500) NULL"),
    ("SourceSha", "CHAR(40) NULL"),
    ("SourceSyncedAt", "DATETIME NULL"),
]

# Значения ENUM `Origin`, отсутствующие в таблицах, созданных до шагов
# 9.4 (release) и добавления задач GitHub (issue).
ORIGIN_RELEASE_EXTENSION = "ALTER TABLE `doc_change_entry` MODIFY `Origin` " \
    "ENUM('changelog','diff','manual','release','issue') NOT NULL DEFAULT 'diff'"

NEW_TABLES = (
    "documentation",
    "documentation_image",
    "documentation_revision",
    "doc_change_entry",
    "program_repo",
    "app_user",
    "app_session",
)

# Имя таблицы в начале оператора CREATE из sql/001_init.sql.
_TABLE_NAME_RE = re.compile(
    r"^\s*CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?`?(\w+)`?", re.IGNORECASE
)


class InitError(Exception):
    """Ошибка инициализации базы с понятным сообщением."""


def read_statements(sql_path: Path) -> list[str]:
    """Разобрать SQL-файл на отдельные операторы (разделитель «;»).

    Строки комментариев ``--`` удаляются.
    """
    if not sql_path.exists():
        raise InitError(f"Файл SQL-схемы не найден: {sql_path}")
    text_sql = sql_path.read_text(encoding="utf-8")
    lines = [
        line for line in text_sql.splitlines()
        if not line.strip().startswith("--")
    ]
    statements = []
    current: list[str] = []
    for line in lines:
        current.append(line)
        if line.rstrip().endswith(";"):
            statement = "\n".join(current).strip().rstrip(";").strip()
            if statement:
                statements.append(statement)
            current = []
    tail = "\n".join(current).strip()
    if tail:
        statements.append(tail)
    return statements


def show_columns(conn, table: str) -> set[str]:
    """Множество имён столбцов таблицы; пустое множество, если таблицы нет."""
    rows = conn.execute(text(f"SHOW COLUMNS FROM `{table}`")).mappings().all()
    return {row["Field"] for row in rows}


def table_exists(conn, table: str) -> bool:
    rows = conn.execute(
        text(
            "SELECT COUNT(*) AS cnt FROM information_schema.tables "
            "WHERE table_schema = DATABASE() AND table_name = :name"
        ),
        {"name": table},
    ).mappings().first()
    return bool(rows and rows["cnt"])


def check_existing_tables(conn) -> list[str]:
    """Проверить таблицы программ; недостающие столбцы добавить автоматически.

    Таблицы программ уже существуют в рабочей базе (приложение работает
    поверх них). Если какого-то обязательного столбца нет — он добавляется
    ALTER TABLE ADD COLUMN с определением из ESSENTIAL_COLUMN_SQL; данные
    существующих строк не затрагиваются. Отсутствующая сама таблица —
    по-прежнему ошибка: база выбрана неверно.
    Возвращает список действий (строки «добавлен столбец …») для журнала.
    """
    actions: list[str] = []
    for table, required in REQUIRED_COLUMNS.items():
        if not table_exists(conn, table):
            raise InitError(
                f"Таблица `{table}` не найдена в базе {conn.execute(text('SELECT DATABASE()')).scalar()!r}. "
                "Приложение работает поверх существующих таблиц программ; "
                "проверьте параметры подключения в config.ini."
            )
        columns = show_columns(conn, table)
        missing = required - columns
        if not missing:
            continue
        try:
            for name in sorted(missing):
                definition = ESSENTIAL_COLUMN_SQL[table][name]
                conn.execute(
                    text(f"ALTER TABLE `{table}` ADD COLUMN `{name}` {definition}")
                )
                actions.append(f"добавлен столбец {table}.{name}")
            conn.commit()
        except SQLAlchemyError as exc:
            code, _ = app_db._extract_code(getattr(exc, "orig", None) or exc)
            if code == 1142:
                raise InitError(
                    f"В таблице `{table}` нет столбцов: "
                    + ", ".join(sorted(missing))
                    + ". Добавить их автоматически не вышло: у пользователя "
                    "базы нет права ALTER. Попросите администратора базы "
                    "выполнить:\n"
                    + ";\n".join(
                        f"ALTER TABLE `{table}` ADD COLUMN `{name}` "
                        f"{ESSENTIAL_COLUMN_SQL[table][name]}"
                        for name in sorted(missing)
                    )
                ) from exc
            raise
    return actions


def upgrade_app_table_columns(conn) -> list[str]:
    """Добавить в таблицы приложения недостающие столбцы (авто-миграция).

    Для каждой таблицы приложения, которая уже существует, сравниваются
    фактические столбцы с эталонной схемой sql/001_init.sql; отсутствующие
    столбцы добавляются ALTER TABLE ADD COLUMN с тем же определением, что
    в эталоне. Данные не изменяются; типы существующих столбцов и ключи
    не трогаются (уникальный ключ uq_doc_slug заменяется отдельно —
    upgrade_documentation_table).

    Возвращает список действий для журнала; пустой список — база уже
    соответствует схеме.
    """
    actions: list[str] = []
    reference = reference_columns()
    for table, columns_sql in reference.items():
        if not table_exists(conn, table):
            continue  # таблицы нет — её создаст create_new_tables
        present = show_columns(conn, table)
        missing = [
            (name, definition)
            for name, definition in columns_sql
            if name not in present
        ]
        if not missing:
            continue
        statements = [
            f"ALTER TABLE `{table}` ADD COLUMN `{name}` {definition}"
            for name, definition in missing
        ]
        try:
            for statement in statements:
                conn.execute(text(statement))
        except SQLAlchemyError as exc:
            code, _ = app_db._extract_code(getattr(exc, "orig", None) or exc)
            if code == 1142:
                raise InitError(
                    f"Таблица `{table}` не соответствует схеме: нет столбцов "
                    + ", ".join(name for name, _ in missing)
                    + ". Добавить их автоматически не вышло: у пользователя "
                    "базы нет права ALTER. Попросите администратора базы "
                    "выполнить:\n" + ";\n".join(statements)
                ) from exc
            raise
        for name, _definition in missing:
            actions.append(f"добавлен столбец {table}.{name}")
    conn.commit()
    return actions


def _extend_doc_change_entry_origin(conn) -> list[str]:
    """Расширить перечисление Origin значениями release и issue.

    release — описания релизов GitHub (шаг 9.4), issue — задачи GitHub
    (issues, открытые и закрытые). Проверяются оба значения: таблица,
    у которой есть release, но нет issue, тоже обновляется.
    """
    column = conn.execute(
        text(
            "SELECT COLUMN_TYPE AS column_type FROM information_schema.columns "
            "WHERE table_schema = DATABASE() "
            "AND table_name = 'doc_change_entry' AND column_name = 'Origin'"
        )
    ).mappings().first()
    column_type = (column or {}).get("column_type") or ""
    if "release" in column_type and "issue" in column_type:
        return []
    missing = [
        name for name in ("release", "issue") if name not in column_type
    ]
    try:
        conn.execute(text(ORIGIN_RELEASE_EXTENSION))
    except SQLAlchemyError as exc:
        code, _ = app_db._extract_code(getattr(exc, "orig", None) or exc)
        if code == 1142:
            raise InitError(
                "У пользователя базы нет права ALTER для обновления таблицы "
                "doc_change_entry (значения "
                + ", ".join(missing)
                + " перечисления Origin). Попросите администратора базы выполнить:\n"
                + ORIGIN_RELEASE_EXTENSION
            ) from exc
        raise
    return ["doc_change_entry: расширен перечислением Origin "
            + ("значения " + " и ".join(missing) if len(missing) == 2
               else "значение " + missing[0])]


# Разбор CREATE TABLE из sql/001_init.sql в столбцы «имя — определение».
_COLUMN_RE = re.compile(r"^\s*`(\w+)`\s+(.+?)\s*$")


def reference_columns() -> dict[str, list[tuple[str, str]]]:
    """Эталонные столбцы таблиц приложения из sql/001_init.sql.

    Возвращает {таблица: [(имя, определение-без-имени), …]} в порядке
    определения. Разбираются только операторы CREATE TABLE: строка «столбец»
    внутри скобок — начинается с `имя`, продолжается до запятой на верхнем
    уровне (ключи PRIMARY/UNIQUE/KEY/CONSTRAINT пропускаются).
    """
    result: dict[str, list[tuple[str, str]]] = {}
    current_table: str | None = None
    depth = 0
    for statement in read_statements(INIT_SQL):
        match = _TABLE_NAME_RE.match(statement)
        if not match:
            continue
        current_table = match.group(1)
        result.setdefault(current_table, [])
        body_start = statement.find("(")
        if body_start < 0:
            continue
        for line in statement[body_start + 1:].splitlines():
            stripped = line.strip().rstrip(",")
            if not stripped or stripped.startswith(")"):
                continue
            upper = stripped.upper()
            if upper.startswith(("PRIMARY", "UNIQUE", "KEY", "CONSTRAINT", ")")):
                continue
            depth = line.count("(") - line.count(")")
            if depth > 0 and not stripped.startswith("`"):
                continue
            column = _COLUMN_RE.match(stripped)
            if column:
                result[current_table].append((column.group(1), column.group(2)))
    return result


def upgrade_documentation_table(conn) -> list[str]:
    """Довести `documentation` старого формата до новой схемы.

    Модуль Documentation из DashBoard создаёт таблицу с уникальным
    ключом только по `Slug` и без столбцов ProgramID и Kind. Добавляем
    недостающие столбцы и заменяем ключ, ничего не удаляя.
    Возвращает список выполненных действий.
    """
    actions: list[str] = []
    if not table_exists(conn, "documentation"):
        return actions
    columns = show_columns(conn, "documentation")
    for name, definition in DOC_UPGRADE_COLUMNS:
        if name not in columns:
            conn.execute(text(f"ALTER TABLE `documentation` ADD COLUMN `{name}` {definition}"))
            actions.append(f"добавлен столбец documentation.{name}")
    if not actions:
        return actions
    # Заменить уникальный ключ: был только Slug, нужен (ProgramID, Kind, Slug).
    indexes = conn.execute(text("SHOW INDEX FROM `documentation`")).mappings().all()
    for index in indexes:
        if index["Key_name"] == "uq_doc_slug" and index["Column_name"] != "ProgramID":
            conn.execute(text("ALTER TABLE `documentation` DROP INDEX `uq_doc_slug`"))
            actions.append("удалён уникальный ключ uq_doc_slug (только Slug)")
            break
    conn.execute(
        text(
            "ALTER TABLE `documentation` "
            "ADD UNIQUE KEY `uq_doc_slug` (`ProgramID`, `Kind`, `Slug`)"
        )
    )
    actions.append("добавлен уникальный ключ uq_doc_slug (ProgramID, Kind, Slug)")
    conn.commit()
    return actions


def upgrade_doc_change_entry(conn) -> list[str]:
    """Обновить `doc_change_entry` до текущей схемы (шаг 9.4).

    Столбцы, включая `EntryDate` (дата записи — дата релиза GitHub),
    добавляет общий механизм upgrade_app_table_columns. Здесь остаётся
    расширение значения `release` перечисления `Origin` (ALTER MODIFY,
    а не ADD COLUMN) для таблиц, созданных до шага 9.4. Уже обновлённая
    таблица не меняется. Без права ALTER — понятная инструкция
    администратору базы.
    """
    return _extend_doc_change_entry_origin(conn)


def create_new_tables(conn) -> list[str]:
    """Создать недостающие таблицы приложения.

    Возвращает таблицы из NEW_TABLES, существующие после выполнения
    (созданные сейчас и имевшиеся раньше).

    Операторы CREATE пропускаются для таблиц, которые уже есть: сервер
    вызывает инициализацию при каждом запуске, а повторный CREATE (даже с
    IF NOT EXISTS) требует права CREATE — у пользователя базы без этого
    права сервер с готовыми таблицами должен работать.
    """
    created: list[str] = []
    statements = read_statements(INIT_SQL)
    for statement in statements:
        match = _TABLE_NAME_RE.match(statement)
        if match and table_exists(conn, match.group(1)):
            continue
        conn.execute(text(statement))
    conn.commit()
    for table in NEW_TABLES:
        if table_exists(conn, table):
            created.append(table)
    return created


ADMIN_INSTRUCTION = """\
У пользователя базы нет права создавать таблицы.
Попросите администратора базы выполнить скрипт:

    {sql_path}

Для пользователя базы достаточно команды вида:

    GRANT CREATE ON {database}.* TO '{user}'@'{host}';

После выполнения скрипта запустите инициализацию снова.
"""


def run_init(cfg: Config) -> tuple[list[str], list[str]]:
    """Выполнить инициализацию. Возвращает (созданные таблицы, действия обновления).

    Все ошибки базы преобразуются в InitError с понятным сообщением.
    """
    engine = app_db.create_engine_from_config(cfg)
    try:
        with engine.connect() as conn:
            actions = check_existing_tables(conn)
            actions += upgrade_documentation_table(conn)
            created = create_new_tables(conn)
            actions += upgrade_app_table_columns(conn)
            actions += upgrade_doc_change_entry(conn)
    except InitError:
        raise
    except (app_db.DatabaseError, SQLAlchemyError) as exc:
        code, _ = app_db._extract_code(getattr(exc, "orig", None) or exc)
        if code in (1044, 1142):
            print(
                ADMIN_INSTRUCTION.format(
                    sql_path=INIT_SQL,
                    database=cfg.db_name,
                    user=cfg.db_user,
                    host=cfg.db_host,
                )
            )
            raise InitError(
                "Нет права создавать таблицы. Выполните sql/001_init.sql "
                "от имени администратора базы."
            ) from exc
        raise InitError(app_db.translate_db_error(exc)) from exc
    finally:
        engine.dispose()
    return created, actions


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Инициализация базы Documentation Editor")
    parser.add_argument("--config", help="путь к config.ini (по умолчанию — рядом с проектом)")
    args = parser.parse_args(argv)

    try:
        cfg, created = load_config(Path(args.config) if args.config else None)
    except ConfigError as exc:
        print(f"Ошибка настройки: {exc}")
        return 2
    if created:
        print("Создан файл настройки со значениями по умолчанию: config.ini")
    try:
        created_tables, actions = run_init(cfg)
    except InitError as exc:
        print(f"Инициализация не выполнена: {exc}")
        return 1
    except app_db.DatabaseError as exc:
        print(f"Ошибка базы данных: {exc}")
        return 1

    print(f"База: {cfg.db_user}@{cfg.db_host}:{cfg.db_port}/{cfg.db_name}")
    for action in actions:
        print(f"Обновление схемы: {action}")
    print(f"Таблицы приложения на месте: {', '.join(created_tables)}")
    print("Готово.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
