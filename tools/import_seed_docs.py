"""Перенос статей из модуля Documentation в базу приложения (шаг 2.6).

Источник — один из двух:

    --source-url URL   рабочая база DashBoard с заполненными таблицами
                       `documentation` и `documentation_image`;
    --seed-dir DIR     каталог с файлами сидов модуля (seed.py,
                       seed_assistant.py, seed_phasenoise.py): каждый
                       модуль содержит список DOCS из словарей с ключами
                       Section, Title, Slug, Content, SortOrder.

Раздел статьи сопоставляется программе через файл соответствия
`tools/section_map.json` (ключ — раздел, значение — имя программы
из `programs_type` или её ID). Разделы без соответствия становятся
общими статьями (ProgramID = 0). Статьи переносятся как пользовательская
документация (Kind = user); вместе с каждой статьёй создаётся ревизия 1
с комментарием «Перенос из модуля Documentation».

Повторный запуск не создаёт дубликатов: совпадение по набору
(ProgramID, Kind, Slug) пропускается.

Примеры:

    python tools/import_seed_docs.py --source-url \
        "mysql+pymysql://user:pass@host:3306/dashboard?charset=utf8mb4"

    python tools/import_seed_docs.py --seed-dir /path/to/DashBoard/ui
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from sqlalchemy import create_engine, text
from sqlalchemy.exc import SQLAlchemyError

from app.config import load_config
from app.db import DatabaseError, execute, fetchone, init_engine
from app.services.docs import (
    COMMENT_MIGRATION,
    KINDS,
    get_doc_by_slug,
    save_revision,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_SECTION_MAP = REPO_ROOT / "tools" / "section_map.json"

# Столбцы таблицы documentation модуля (без ProgramID, Kind и источника).
_SOURCE_DOC_COLUMNS = "ID, Section, Title, Slug, Content, SortOrder, CreatedBy"


class ImportError_(Exception):
    """Ошибка переноса с понятным сообщением."""


def load_section_map(path: Path | str) -> dict[str, str | int]:
    """Прочитать файл соответствия «раздел → программа».

    Ключ — название раздела статьи, значение — имя программы
    (строка) или её ID (число) из `programs_type`.
    """
    path = Path(path)
    if not path.exists():
        raise ImportError_(
            f"Файл соответствия не найден: {path}. Создайте его по образцу "
            "tools/section_map.json (ключ — раздел, значение — программа)."
        )
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ImportError_(f"Файл соответствия {path} не читается как JSON: {exc}") from exc
    if not isinstance(raw, dict):
        raise ImportError_(
            f"Файл соответствия {path} должен содержать объект "
            '{"раздел": "программа" или ID}.'
        )
    # Ключи с подчёркиванием в начале — комментарии образца, не разделы.
    return {key: value for key, value in raw.items() if not key.startswith("_")}


def read_source_db(url: str) -> tuple[list[dict], list[dict]]:
    """Прочитать статьи и изображения из таблиц модуля в базе-источнике.

    Возвращает (статьи, изображения); у статьи ключи ID, Section, Title,
    Slug, Content, SortOrder, CreatedBy; у изображения — DocID,
    Placeholder, MimeType, Data, Caption. Ошибки соединения превращаются
    в ImportError_ с понятным сообщением.
    """
    try:
        engine = create_engine(url, pool_pre_ping=True)
        try:
            with engine.connect() as conn:
                docs = [
                    dict(row)
                    for row in conn.execute(text(
                        f"SELECT {_SOURCE_DOC_COLUMNS} FROM `documentation` ORDER BY `ID`"
                    )).mappings()
                ]
                # Таблица изображений в источнике не обязательна (план 2.6:
                # «если в рабочей базе заполнена таблица documentation_image»).
                images = []
                has_image_table = conn.execute(text(
                    "SELECT COUNT(*) AS n FROM information_schema.TABLES "
                    "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'documentation_image'"
                )).scalar()
                if has_image_table:
                    images = [
                        dict(row)
                        for row in conn.execute(text(
                            "SELECT `DocID`, `Placeholder`, `MimeType`, `Data`, `Caption` "
                            "FROM `documentation_image` ORDER BY `DocID`, `Placeholder`"
                        )).mappings()
                    ]
        finally:
            engine.dispose()
    except SQLAlchemyError as exc:
        raise ImportError_(
            f"Не удалось прочитать базу-источник {url}: {getattr(exc, 'orig', exc)}"
        ) from exc
    return docs, images


def read_seed_dir(seed_dir: Path | str) -> tuple[list[dict], list[dict]]:
    """Прочитать статьи из файлов сидов модуля Documentation.

    Каждый модуль (*.py) содержит список DOCS из словарей с ключами
    Section, Title, Slug, Content, SortOrder. Изображений в сидах нет —
    они переносятся только из базы-источника.
    """
    seed_dir = Path(seed_dir)
    if not seed_dir.is_dir():
        raise ImportError_(f"Каталог сидов не найден: {seed_dir}")
    docs: list[dict] = []
    for module_path in sorted(seed_dir.glob("*.py")):
        namespace: dict = {}
        try:
            code = compile(module_path.read_text(encoding="utf-8"), str(module_path), "exec")
            exec(code, namespace)  # noqa: S102 — файлы сидов своего проекта
        except (SyntaxError, UnicodeDecodeError) as exc:
            raise ImportError_(f"Не удалось прочитать файл сидов {module_path}: {exc}") from exc
        module_docs = namespace.get("DOCS")
        if module_docs is None:
            continue
        if not isinstance(module_docs, list):
            raise ImportError_(
                f"В {module_path} объект DOCS должен быть списком словарей."
            )
        for entry in module_docs:
            if not {"Section", "Title", "Slug"} <= set(entry):
                raise ImportError_(
                    f"В {module_path} статья без обязательных полей: {entry!r}"
                )
            docs.append(
                {
                    "ID": None,
                    "Section": entry.get("Section") or "Общее",
                    "Title": entry["Title"],
                    "Slug": entry["Slug"],
                    "Content": entry.get("Content") or "",
                    "SortOrder": entry.get("SortOrder") or 0,
                    "CreatedBy": entry.get("CreatedBy"),
                }
            )
    if not docs:
        raise ImportError_(
            f"В {seed_dir} не найдено ни одной статьи (список DOCS в *.py)."
        )
    return docs, []


def resolve_program(section: str, section_map: dict) -> int:
    """ID программы по разделу; 0 — раздел без соответствия."""
    value = section_map.get(section)
    if value is None:
        return 0
    if isinstance(value, int):
        return value
    row = fetchone(
        "SELECT `ID` FROM `programs_type` WHERE `Name` = :name ORDER BY `ID` LIMIT 1",
        name=value,
    )
    if row is None:
        return 0
    return row["ID"]


def run_import(
    docs: list[dict],
    images: list[dict],
    section_map: dict,
    *,
    user: str,
    kind: str = "user",
    dry_run: bool = False,
) -> dict:
    """Перенести статьи и изображения; вернуть счётчики.

    Повторный запуск не создаёт дубликатов: совпадение по
    (ProgramID, Kind, Slug) пропускается со счётчиком skipped.
    Отсутствующие изображения уже перенесённых статей дозаносятся.
    """
    imported = skipped = images_imported = 0
    doc_id_map: dict[int | None, int] = {}  # ID статьи источника → ID приложения
    for doc in docs:
        program_id = resolve_program(doc["Section"], section_map)
        existing = get_doc_by_slug(program_id, kind, doc["Slug"])
        if existing is not None:
            skipped += 1
            # Статья уже перенесена: её ID остаётся в карте, чтобы при
            # повторном запуске дозанести отсутствующие изображения.
            if doc.get("ID") is not None:
                doc_id_map[doc["ID"]] = existing["ID"]
            continue
        if dry_run:
            imported += 1
            continue
        result = execute(
            "INSERT INTO `documentation` "
            "(`ProgramID`, `Kind`, `Section`, `Title`, `Slug`, `Content`, `SortOrder`, "
            "`CreatedBy`, `UpdatedBy`) "
            "VALUES (:pid, :kind, :section, :title, :slug, :content, :sort, :by, :by)",
            pid=program_id, kind=kind, section=doc["Section"], title=doc["Title"],
            slug=doc["Slug"], content=doc["Content"], sort=doc["SortOrder"],
            by=doc.get("CreatedBy") or user,
        )
        new_id = result.lastrowid
        doc_id_map[doc.get("ID")] = new_id
        save_revision(
            new_id,
            title=doc["Title"],
            section=doc["Section"],
            content=doc["Content"],
            comment=COMMENT_MIGRATION,
            origin="edit",
            saved_by=user,
        )
        imported += 1

    if not dry_run:
        for image in images:
            new_doc_id = doc_id_map.get(image["DocID"])
            if new_doc_id is None:
                continue  # статья уже была перенесена раньше или пропущена
            existing = fetchone(
                "SELECT `ID` FROM `documentation_image` "
                "WHERE `DocID` = :doc AND `Placeholder` = :ph",
                doc=new_doc_id, ph=image["Placeholder"],
            )
            if existing is not None:
                continue
            execute(
                "INSERT INTO `documentation_image` "
                "(`DocID`, `Placeholder`, `MimeType`, `Data`, `Caption`) "
                "VALUES (:doc, :ph, :mime, :data, :caption)",
                doc=new_doc_id, ph=image["Placeholder"], mime=image["MimeType"],
                data=image["Data"], caption=image["Caption"],
            )
            images_imported += 1

    return {
        "imported": imported,
        "skipped": skipped,
        "images": images_imported,
        "sections": {
            section: resolve_program(section, section_map) for section in section_map
        } if dry_run else {},
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Перенос статей модуля Documentation в базу приложения (шаг 2.6)"
    )
    parser.add_argument("--config", help="путь к config.ini приложения (цель переноса)")
    parser.add_argument("--source-url", help="SQLAlchemy URL базы DashBoard с таблицами модуля")
    parser.add_argument("--seed-dir", help="каталог с файлами сидов модуля (seed.py и др.)")
    parser.add_argument(
        "--section-map", default=str(DEFAULT_SECTION_MAP),
        help="файл соответствия «раздел → программа» (JSON)",
    )
    parser.add_argument("--kind", default="user", choices=KINDS,
                        help="вид документации для переноса (по умолчанию user)")
    parser.add_argument("--dry-run", action="store_true", help="только показать, что перенесётся")
    args = parser.parse_args(argv)

    if not args.source_url and not args.seed_dir:
        print("Ошибка: укажите источник: --source-url или --seed-dir", file=sys.stderr)
        return 2

    try:
        cfg, _ = load_config(Path(args.config) if args.config else None)
        section_map = load_section_map(args.section_map)
        if args.source_url:
            docs, images = read_source_db(args.source_url)
            source_note = f"база-источник ({len(docs)} статей, {len(images)} изображений)"
        else:
            docs, images = read_seed_dir(args.seed_dir)
            source_note = f"файлы сидов ({len(docs)} статей)"
        init_engine(cfg)
        counts = run_import(
            docs, images, section_map, user=cfg.user_name, kind=args.kind,
            dry_run=args.dry_run,
        )
    except (ImportError_, DatabaseError) as exc:
        print(f"Ошибка: {exc}", file=sys.stderr)
        return 1

    if args.dry_run:
        print(f"Источник: {source_note}. Перенос не выполнялся (--dry-run).")
        print(f"Будет перенесено: {counts['imported']}, пропущено (уже есть): {counts['skipped']}.")
        if counts["sections"]:
            print("Соответствие разделов:")
            for section, program_id in counts["sections"].items():
                print(f"  «{section}» → ProgramID {program_id}")
    else:
        print(f"Источник: {source_note}.")
        print(
            f"Перенесено статей: {counts['imported']}, "
            f"пропущено (уже есть): {counts['skipped']}, "
            f"изображений: {counts['images']}."
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
