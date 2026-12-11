"""tools/db_init.py — создание таблиц приложения и проверка существующих.

Выполняется при первом запуске сервера и повторно при обновлении версии.
Повторный запуск не изменяет данные и не завершается ошибкой.

Что делает:
    1. Проверяет, что таблицы программ `programs_type` и `programs_changes`
       существуют и содержат нужные столбцы (ID, ProgramID, Text, Date).
    2. Создаёт семь новых таблиц из sql/001_init.sql.
    3. Если таблица `documentation` уже создана модулем Documentation из
       DashBoard (старая схема: уникальный ключ только по Slug) — добавляет
       недостающие столбцы и заменяет уникальный ключ на (ProgramID, Kind, Slug).
    4. Если у пользователя базы нет права создавать таблицы — печатает
       инструкцию для администратора базы с путём к sql/001_init.sql.

Существующие таблицы программ скрипт не изменяет.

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

# Обязательные столбцы существующих таблиц программ.
REQUIRED_COLUMNS = {
    "programs_type": {"ID", "Name"},
    "programs_changes": {"ID", "ProgramID", "Text", "Date"},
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


def check_existing_tables(conn) -> None:
    """Проверить таблицы программ: существуют и содержат нужные столбцы."""
    for table, required in REQUIRED_COLUMNS.items():
        if not table_exists(conn, table):
            raise InitError(
                f"Таблица `{table}` не найдена в базе {conn.execute(text('SELECT DATABASE()')).scalar()!r}. "
                "Приложение работает поверх существующих таблиц программ; "
                "проверьте параметры подключения в config.ini."
            )
        columns = show_columns(conn, table)
        missing = required - columns
        if missing:
            raise InitError(
                f"В таблице `{table}` нет ожидаемых столбцов: "
                + ", ".join(sorted(missing))
                + ". Проверьте, что база рабочая (раздел 2.2 плана)."
            )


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

    Добавляет столбец `EntryDate` (дата записи — дата релиза GitHub) и
    значение `release` перечисления `Origin` для таблиц, созданных до
    шага 9.4. Уже обновлённая таблица не меняется. Без права ALTER —
    понятная инструкция администратору базы.
    """
    columns = conn.execute(
        text(
            "SELECT COLUMN_NAME, COLUMN_TYPE FROM information_schema.columns "
            "WHERE table_schema = DATABASE() AND table_name = 'doc_change_entry'"
        )
    ).mappings().all()
    if not columns:
        return []  # таблицы ещё нет — её создаст create_new_tables
    present = {row["COLUMN_NAME"]: (row["COLUMN_TYPE"] or "") for row in columns}
    statements = []
    if "EntryDate" not in present:
        statements.append(
            "ALTER TABLE `doc_change_entry` "
            "ADD COLUMN `EntryDate` DATETIME NULL AFTER `Replaced`")
    if "release" not in present.get("Origin", ""):
        statements.append(
            "ALTER TABLE `doc_change_entry` MODIFY `Origin` "
            "ENUM('changelog','diff','manual','release') NOT NULL DEFAULT 'diff'")
    if not statements:
        return []
    for statement in statements:
        try:
            conn.execute(text(statement))
        except SQLAlchemyError as exc:
            code, _ = app_db._extract_code(getattr(exc, "orig", None) or exc)
            if code == 1142:
                raise InitError(
                    "У пользователя базы нет права ALTER для обновления таблицы "
                    "doc_change_entry (шаг 9.4: столбец EntryDate и Origin = "
                    "release). Попросите администратора базы выполнить:\n"
                    + ";\n".join(statements)
                ) from exc
            raise
    conn.commit()
    return ["doc_change_entry: " + "; ".join(statements)]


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
            check_existing_tables(conn)
            actions = upgrade_documentation_table(conn)
            created = create_new_tables(conn)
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
        print(f"Обновление таблицы documentation: {action}")
    print(f"Таблицы приложения на месте: {', '.join(created_tables)}")
    print("Готово.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
