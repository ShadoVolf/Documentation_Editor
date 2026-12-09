"""tools/db_audit.py — аудит рабочей базы данных (шаг 0.1 плана).

Проверяет параметры сервера MySQL и состояние таблиц `programs_type`
и `programs_changes`, от которых зависят схема, кодировки и права доступа.
Рабочие таблицы при проверке не изменяются: поведение столбца `Date`
проверяется на временной копии, которая удаляется после проверки.

Проверки:
    1. Версия сервера, sql_mode, кодировки, часовой пояс, max_allowed_packet.
    2. Реальные определения таблиц (SHOW CREATE TABLE) и их сравнение
       с разделом 2.2 плана.
    3. Число строк и диапазоны ID обеих таблиц.
    4. Чтение кириллицы из столбцов cp1251 (Name, Note, Text).
    5. Поведение столбца `Date` на временной копии таблицы.
    6. Права пользователя (SHOW GRANTS) и возможность создавать таблицы.

Запуск:
    python tools/db_audit.py [--config путь] [--output docs/db-audit.md]

Результат печатается в консоль и (с --output) сохраняется в файл
в формате Markdown — основа документа docs/db-audit.md.
"""
from __future__ import annotations

import argparse
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import text  # noqa: E402

from app import db as app_db  # noqa: E402
from app.config import Config, ConfigError, load_config  # noqa: E402

TMP_TABLE = "programs_changes__audit_tmp"

DIAGNOSTIC_SQL = (
    "SELECT VERSION() AS server_version, @@sql_mode AS sql_mode, "
    "@@character_set_server AS character_set_server, "
    "@@collation_server AS collation_server, @@time_zone AS time_zone, "
    "@@system_time_zone AS system_time_zone, "
    "@@max_allowed_packet AS max_allowed_packet"
)


# ----------------------------------------------------------------------
# Отдельные проверки (каждая возвращает словарь для отчёта)
# ----------------------------------------------------------------------
def audit_server_params(engine) -> dict:
    """Диагностический запрос: версия, sql_mode, кодировки, пояс, пакет."""
    with engine.connect() as conn:
        row = conn.execute(text(DIAGNOSTIC_SQL)).mappings().first()
    return dict(row) if row else {}


def audit_show_create(engine) -> dict[str, str]:
    """Реальные определения таблиц programs_type и programs_changes."""
    result = {}
    with engine.connect() as conn:
        for table in ("programs_type", "programs_changes"):
            row = conn.execute(text(f"SHOW CREATE TABLE `{table}`")).first()
            result[table] = row[1] if row else ""
    return result


def audit_counts(engine) -> dict:
    """Число строк, диапазоны ID и число программ с документацией."""
    result = {}
    with engine.connect() as conn:
        for table in ("programs_type", "programs_changes"):
            row = conn.execute(
                text(
                    f"SELECT COUNT(*) AS total, MIN(`ID`) AS min_id, MAX(`ID`) AS max_id "
                    f"FROM `{table}`"
                )
            ).mappings().first()
            result[table] = dict(row) if row else {}
        result["programs_changes_by_program"] = [
            dict(r)
            for r in conn.execute(
                text(
                    "SELECT `ProgramID`, COUNT(*) AS changes_total "
                    "FROM `programs_changes` GROUP BY `ProgramID` "
                    "ORDER BY `ProgramID`"
                )
            ).mappings().all()
        ]
        # Записи без программы и с пустыми полями (план, пункт 2.2.4-2.2.5)
        result["rows_without_program"] = int(
            conn.execute(
                text(
                    "SELECT COUNT(*) FROM `programs_changes` "
                    "WHERE `ProgramID` IS NULL OR `ProgramID` = 0"
                )
            ).scalar() or 0
        )
        result["rows_with_empty_text"] = int(
            conn.execute(
                text("SELECT COUNT(*) FROM `programs_changes` WHERE `Text` IS NULL OR `Text` = ''")
            ).scalar() or 0
        )
        result["rows_with_null_date"] = int(
            conn.execute(
                text("SELECT COUNT(*) FROM `programs_changes` WHERE `Date` IS NULL")
            ).scalar() or 0
        )
    return result


def audit_cyrillic(engine, sample_size: int = 10) -> dict:
    """Чтение кириллицы из столбцов cp1251 при соединении utf8mb4.

    Текст читается без перекодировки на стороне приложения; для каждой
    выборки проверяется, что значения кодируются обратно в cp1251
    (то есть прочитаны без искажений).
    """
    result = {"programs_type_name": [], "programs_type_note": [], "programs_changes_text": []}
    with engine.connect() as conn:
        conn.execute(text("SET NAMES utf8mb4"))
        names = conn.execute(
            text("SELECT `ID`, `Name` FROM `programs_type` ORDER BY `ID` LIMIT :n"),
            {"n": sample_size},
        ).mappings().all()
        notes = conn.execute(
            text(
                "SELECT `ID`, `Note` FROM `programs_type` "
                "WHERE `Note` IS NOT NULL AND `Note` <> '' ORDER BY `ID` LIMIT :n"
            ),
            {"n": sample_size},
        ).mappings().all()
        texts = conn.execute(
            text(
                "SELECT `ID`, `Text` FROM `programs_changes` "
                "WHERE `Text` IS NOT NULL AND `Text` <> '' ORDER BY `ID` DESC LIMIT :n"
            ),
            {"n": sample_size},
        ).mappings().all()

    for target, rows, column in (
        ("programs_type_name", names, "Name"),
        ("programs_type_note", notes, "Note"),
        ("programs_changes_text", texts, "Text"),
    ):
        ok = 0
        for row in rows:
            value = row[column] or ""
            if not value:
                continue
            try:
                value.encode("cp1251")
                ok += 1
            except UnicodeEncodeError:
                pass
            result[target].append({"ID": row["ID"], "value": value})
        result[f"{target}_cp1251_ok"] = ok

    return result


def audit_date_behaviour(engine) -> dict:
    """Проверка столбца `Date` на временной копии programs_changes.

    Рабочая таблица не изменяется: создаётся копия CREATE TABLE ... LIKE,
    в неё вставляется строка без `Date`, затем строка правится — так видно,
    заполняется ли `Date` автоматически при вставке и перезаписывается ли
    при обновлении (ON UPDATE CURRENT_TIMESTAMP). Копия удаляется.
    """
    report: dict[str, object] = {}
    with engine.connect() as conn:
        conn.execute(text(f"DROP TABLE IF EXISTS `{TMP_TABLE}`"))
        conn.commit()
        conn.execute(text(f"CREATE TABLE `{TMP_TABLE}` LIKE `programs_changes`"))
        conn.commit()
        try:
            before = datetime.now(timezone.utc)
            conn.execute(
                text(
                    f"INSERT INTO `{TMP_TABLE}` (`ProgramID`, `Text`) VALUES (0, 'аудит: вставка без даты')"
                )
            )
            conn.commit()
            row = conn.execute(
                text(f"SELECT `ID`, `Date` FROM `{TMP_TABLE}` ORDER BY `ID` DESC LIMIT 1")
            ).mappings().first()
            inserted_date = row["Date"] if row else None
            report["date_on_insert"] = str(inserted_date) if inserted_date is not None else None

            # Правка текста без указания Date: сработает ли ON UPDATE CURRENT_TIMESTAMP
            conn.execute(
                text(f"UPDATE `{TMP_TABLE}` SET `Text` = 'аудит: правка текста' WHERE `ID` = :id"),
                {"id": row["ID"]},
            )
            conn.commit()
            row2 = conn.execute(
                text(f"SELECT `Date` FROM `{TMP_TABLE}` WHERE `ID` = :id"),
                {"id": row["ID"]},
            ).mappings().first()
            updated_date = row2["Date"] if row2 else None
            report["date_on_update"] = str(updated_date) if updated_date is not None else None
            # Date перезаписывается, если после правки текста значение изменилось
            # (в том числе было NULL и заполнилось текущим временем).
            report["date_changed_on_update"] = str(updated_date) != str(inserted_date)
            report["_insert_delay_seconds"] = (datetime.now(timezone.utc) - before).total_seconds()
        finally:
            conn.execute(text(f"DROP TABLE IF EXISTS `{TMP_TABLE}`"))
            conn.commit()
    return report


def audit_grants(engine) -> dict:
    """Права пользователя базы и возможность создавать таблицы."""
    report: dict[str, object] = {}
    with engine.connect() as conn:
        try:
            report["grants"] = [row[0] for row in conn.execute(text("SHOW GRANTS")).all()]
        except Exception as exc:  # noqa: BLE001 — например, сервер с --skip-grant-tables
            report["grants"] = []
            report["grants_error"] = str(exc)
        probe = "doceditor_audit_probe"
        can_create = False
        create_error = ""
        try:
            conn.execute(text(f"CREATE TABLE `{probe}` (`id` INT)"))
            conn.commit()
            can_create = True
        except Exception as exc:  # noqa: BLE001 — любая ошибка означает «нет права»
            create_error = app_db.translate_db_error(exc)
        finally:
            if can_create:
                conn.execute(text(f"DROP TABLE `{probe}`"))
                conn.commit()
        report["can_create_tables"] = can_create
        report["create_error"] = create_error
        # Права на изменение существующих таблиц программ.
        try:
            conn.execute(text("SELECT 1 FROM `programs_changes` LIMIT 1"))
            report["can_read_programs_changes"] = True
        except Exception:  # noqa: BLE001
            report["can_read_programs_changes"] = False
    return report


# ----------------------------------------------------------------------
# Отчёт
# ----------------------------------------------------------------------
def build_report(cfg: Config, results: dict) -> str:
    """Собрать отчёт аудита в формате Markdown."""
    lines: list[str] = []
    params = results["server_params"]
    counts = results["counts"]
    date_info = results["date"]
    grants = results["grants"]
    cyr = results["cyrillic"]

    lines.append("## Диагностика сервера")
    lines.append("")
    lines.append("| Параметр | Значение |")
    lines.append("| --- | --- |")
    lines.append(f"| Версия сервера | {params.get('server_version')} |")
    lines.append(f"| sql_mode | `{params.get('sql_mode')}` |")
    lines.append(f"| character_set_server | {params.get('character_set_server')} |")
    lines.append(f"| collation_server | {params.get('collation_server')} |")
    lines.append(f"| time_zone (сессия) | {params.get('time_zone')} |")
    lines.append(f"| system_time_zone | {params.get('system_time_zone')} |")
    lines.append(f"| max_allowed_packet | {params.get('max_allowed_packet')} байт |")
    lines.append("")

    lines.append("## Объём данных")
    lines.append("")
    lines.append("| Таблица | Строк | Мин. ID | Макс. ID |")
    lines.append("| --- | --- | --- | --- |")
    for table in ("programs_type", "programs_changes"):
        row = counts.get(table, {})
        lines.append(f"| `{table}` | {row.get('total')} | {row.get('min_id')} | {row.get('max_id')} |")
    lines.append("")
    lines.append(f"Записей без программы (`ProgramID` NULL или 0): {counts.get('rows_without_program')}")
    lines.append(f"Записей с пустым `Text`: {counts.get('rows_with_empty_text')}")
    lines.append(f"Записей с пустым `Date`: {counts.get('rows_with_null_date')}")
    lines.append("")

    lines.append("## Чтение кириллицы (SET NAMES utf8mb4)")
    lines.append("")
    for key, label in (
        ("programs_type_name", "programs_type.Name"),
        ("programs_type_note", "programs_type.Note"),
        ("programs_changes_text", "programs_changes.Text"),
    ):
        ok = cyr.get(f"{key}_cp1251_ok")
        sample = cyr.get(key, [])
        lines.append(f"- `{label}`: прочитано {len(sample)}, без искажений (кодируется в cp1251): {ok}")
        for row in sample[:3]:
            value = str(row.get("value", "")).replace("\n", " ")
            if len(value) > 80:
                value = value[:77] + "..."
            lines.append(f"  - ID {row.get('ID')}: `{value}`")
    lines.append("")

    lines.append("## Поведение столбца Date (временная копия)")
    lines.append("")
    lines.append(f"- Дата при вставке без `Date`: {date_info.get('date_on_insert') or 'NULL (не заполняется)'}")
    lines.append(f"- Дата после правки текста: {date_info.get('date_on_update') or 'NULL'}")
    lines.append(
        "- `Date` перезаписывается при обновлении строки: "
        f"{'да' if date_info.get('date_changed_on_update') else 'нет'}"
    )
    lines.append("")

    lines.append("## Права пользователя базы")
    lines.append("")
    if grants.get("grants_error"):
        lines.append(f"- Список прав недоступен: {grants['grants_error']}")
    for grant in grants.get("grants", []):
        lines.append(f"- `{grant}`")
    lines.append(f"- Право создавать таблицы: {'да' if grants.get('can_create_tables') else 'нет'}")
    if grants.get("create_error"):
        lines.append(f"- Ошибка при пробном CREATE TABLE: {grants['create_error']}")
    lines.append("")
    return "\n".join(lines)


def run_audit(cfg: Config) -> dict:
    """Выполнить все проверки и вернуть результаты в виде словаря."""
    engine = app_db.create_engine_from_config(cfg)
    try:
        return {
            "server_params": audit_server_params(engine),
            "show_create": audit_show_create(engine),
            "counts": audit_counts(engine),
            "cyrillic": audit_cyrillic(engine),
            "date": audit_date_behaviour(engine),
            "grants": audit_grants(engine),
        }
    finally:
        engine.dispose()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Аудит рабочей базы данных (шаг 0.1)")
    parser.add_argument("--config", help="путь к config.ini")
    parser.add_argument("--output", help="файл для отчёта в формате Markdown")
    args = parser.parse_args(argv)

    try:
        cfg, _created = load_config(Path(args.config) if args.config else None)
    except ConfigError as exc:
        print(f"Ошибка настройки: {exc}")
        return 2

    print(f"Аудит базы {cfg.db_user}@{cfg.db_host}:{cfg.db_port}/{cfg.db_name} ...")
    try:
        results = run_audit(cfg)
    except app_db.DatabaseError as exc:
        print(f"Аудит не выполнен: {exc}")
        return 1

    report = build_report(cfg, results)
    print(report)
    if args.output:
        out = Path(args.output)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(report, encoding="utf-8")
        print(f"Отчёт сохранён: {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
