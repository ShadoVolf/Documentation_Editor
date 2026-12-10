"""Тесты переноса статей из модуля Documentation (шаг 2.6).

Критерии готовности: после переноса число статей в базе приложения
не меньше числа статей источника; повторный запуск не создаёт
дубликатов; статьи разделов из файла соответствия привязаны
к нужным программам; изображения переносятся вместе со статьями.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text

from app import db as app_db
from app.services import docs as docs_service
from tests.conftest import make_test_config, seed_programs
from tools.import_seed_docs import (
    load_section_map,
    read_seed_dir,
    read_source_db,
    run_import,
)

PNG = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"

# Схема таблиц модуля Documentation в базе-источнике (раздел 4.2 плана:
# столбцы модуля без ProgramID, Kind и источника GitHub).
_SOURCE_DDL = """
CREATE TABLE `documentation` (
  `ID` INT UNSIGNED NOT NULL AUTO_INCREMENT,
  `Section` VARCHAR(100) NOT NULL DEFAULT 'Общее',
  `Title` VARCHAR(255) NOT NULL,
  `Slug` VARCHAR(150) NOT NULL,
  `Content` MEDIUMTEXT,
  `SortOrder` INT NOT NULL DEFAULT 0,
  `CreatedAt` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  `UpdatedAt` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  `CreatedBy` VARCHAR(255),
  `UpdatedBy` VARCHAR(255),
  PRIMARY KEY (`ID`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
"""

_SOURCE_IMAGE_DDL = """
CREATE TABLE `documentation_image` (
  `ID` INT UNSIGNED NOT NULL AUTO_INCREMENT,
  `DocID` INT UNSIGNED NOT NULL,
  `Placeholder` VARCHAR(100) NOT NULL,
  `MimeType` VARCHAR(50) DEFAULT 'image/png',
  `Data` LONGBLOB NOT NULL,
  `Caption` VARCHAR(255),
  `CreatedAt` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`ID`),
  UNIQUE KEY `uq_doc_img` (`DocID`, `Placeholder`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
"""


@pytest.fixture
def source_url(db_engine) -> str:
    """База-источник со схемой модуля и тремя статьями; возвращает URL.

    URL собирается из конфигурации: str(engine.url) маскирует пароль.
    """
    cfg = make_test_config()
    server_url = (
        f"mysql+pymysql://{cfg.db_user}:{cfg.db_password}@{cfg.db_host}:{cfg.db_port}"
    )
    source_name = f"{db_engine.url.database}_src"
    server_engine = create_engine(f"{server_url}/?charset=utf8mb4", pool_pre_ping=True)
    with server_engine.connect() as conn:
        conn.execute(text(f"CREATE DATABASE IF NOT EXISTS `{source_name}` CHARACTER SET utf8mb4"))
        conn.commit()
    server_engine.dispose()
    source_engine = create_engine(f"{server_url}/{source_name}", pool_pre_ping=True)
    try:
        with source_engine.connect() as conn:
            conn.execute(text("SET FOREIGN_KEY_CHECKS = 0"))
            conn.execute(text("DROP TABLE IF EXISTS `documentation_image`"))
            conn.execute(text("DROP TABLE IF EXISTS `documentation`"))
            conn.execute(text("SET FOREIGN_KEY_CHECKS = 1"))
            conn.execute(text(_SOURCE_DDL))
            conn.execute(text(_SOURCE_IMAGE_DDL))
            conn.execute(text(
                "INSERT INTO `documentation` (`Section`, `Title`, `Slug`, `Content`, `SortOrder`) "
                "VALUES ('Редактор спецификаций', 'Обзор', 'spec/overview', 'Текст обзора', 0), "
                "('Редактор спецификаций', 'Поля', 'spec/fields', 'Описание полей', 1), "
                "('Без программы', 'Общие слова', 'common/words', 'Общий текст', 2)"
            ))
            conn.execute(text(
                "INSERT INTO `documentation_image` (`DocID`, `Placeholder`, `Data`, `Caption`) "
                "VALUES (1, 'screen1', :data, 'Главный экран'), (1, 'screen2', :data, NULL)"
            ), {"data": PNG})
            conn.commit()
    finally:
        source_engine.dispose()
    return f"{server_url}/{source_name}?charset=utf8mb4"


@pytest.fixture
def section_map_file(tmp_path) -> Path:
    """Файл соответствия: один раздел привязан к программе по имени."""
    path = tmp_path / "section_map.json"
    path.write_text(
        json.dumps(
            {
                "_comment": "тестовый файл соответствия",
                "Редактор спецификаций": "Редактор спецификаций",
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return path


@pytest.fixture
def prepared(db_engine):
    """Программа в programs_type и движок приложения на тестовой базе."""
    seed_programs(db_engine, [{"name": "Редактор спецификаций", "file": "spec.exe", "note": None}])
    cfg = make_test_config()
    app_db.reset_engine(cfg)
    yield cfg
    app_db.reset_engine(None)


class TestSectionMap:
    def test_load_and_comment_skipped(self, section_map_file):
        mapping = load_section_map(section_map_file)
        assert mapping == {"Редактор спецификаций": "Редактор спецификаций"}

    def test_missing_file_error(self, tmp_path):
        from tools.import_seed_docs import ImportError_

        with pytest.raises(ImportError_, match="не найден"):
            load_section_map(tmp_path / "nope.json")


class TestReadSourceDb:
    def test_reads_docs_and_images(self, source_url):
        docs, images = read_source_db(source_url)
        assert [d["Slug"] for d in docs] == ["spec/overview", "spec/fields", "common/words"]
        assert len(images) == 2
        assert images[0]["Placeholder"] == "screen1"
        assert images[0]["Data"] == PNG


class TestReadSeedDir:
    def test_reads_docs_list(self, tmp_path):
        (tmp_path / "seed.py").write_text(
            "DOCS = [\n"
            "    {'Section': 'Редактор спецификаций', 'Title': 'Обзор', "
            "'Slug': 'spec/seed', 'Content': 'Текст', 'SortOrder': 3},\n"
            "    {'Section': 'Общее', 'Title': 'Ещё', 'Slug': 'extra/seed'},\n"
            "]\n",
            encoding="utf-8",
        )
        (tmp_path / "not_seed.py").write_text("OTHER = 1\n", encoding="utf-8")
        docs, images = read_seed_dir(tmp_path)
        assert [d["Slug"] for d in docs] == ["spec/seed", "extra/seed"]
        assert images == []
        assert docs[1]["SortOrder"] == 0  # значение по умолчанию
        assert docs[1]["Content"] == ""

    def test_missing_dir_error(self, tmp_path):
        from tools.import_seed_docs import ImportError_

        with pytest.raises(ImportError_, match="Каталог сидов"):
            read_seed_dir(tmp_path / "nope")

    def test_doc_without_required_fields_error(self, tmp_path):
        from tools.import_seed_docs import ImportError_

        (tmp_path / "seed.py").write_text(
            "DOCS = [{'Title': 'без Slug'}]\n", encoding="utf-8"
        )
        with pytest.raises(ImportError_, match="обязательных полей"):
            read_seed_dir(tmp_path)


class TestRunImport:
    def test_import_binds_sections_and_images(self, source_url, section_map_file, prepared):
        docs, images = read_source_db(source_url)
        mapping = load_section_map(section_map_file)
        counts = run_import(docs, images, mapping, user="Переносчик")
        assert counts["imported"] == 3
        assert counts["skipped"] == 0
        assert counts["images"] == 2

        program_id = app_db.fetchone(
            "SELECT `ID` FROM `programs_type` WHERE `Name` = :n", n="Редактор спецификаций"
        )["ID"]
        overview = docs_service.get_doc_by_slug(program_id, "user", "spec/overview")
        assert overview is not None
        assert overview["Section"] == "Редактор спецификаций"
        assert overview["CreatedBy"] == "Переносчик"
        # раздел без соответствия — общая статья
        common = docs_service.get_doc_by_slug(0, "user", "common/words")
        assert common is not None
        assert common["ProgramID"] == 0
        # ревизия переноса создана
        revision = docs_service.get_current_revision(overview["ID"])
        assert revision["RevNo"] == 1
        assert revision["Comment"] == "Перенос из модуля Documentation"
        # изображения перенесены к нужной статье
        placeholders = [i["Placeholder"] for i in docs_service.list_images(overview["ID"])]
        assert placeholders == ["screen1", "screen2"]

    def test_rerun_creates_no_duplicates(self, source_url, section_map_file, prepared):
        docs, images = read_source_db(source_url)
        mapping = load_section_map(section_map_file)
        first = run_import(docs, images, mapping, user="Переносчик")
        second = run_import(docs, images, mapping, user="Переносчик")
        assert first["imported"] == 3
        assert second["imported"] == 0
        assert second["skipped"] == 3
        assert second["images"] == 0
        total = app_db.fetchone("SELECT COUNT(*) AS n FROM `documentation`")["n"]
        assert total == 3

    def test_dry_run_changes_nothing(self, source_url, section_map_file, prepared):
        docs, images = read_source_db(source_url)
        mapping = load_section_map(section_map_file)
        counts = run_import(docs, images, mapping, user="Переносчик", dry_run=True)
        assert counts["imported"] == 3
        assert counts["sections"] == {"Редактор спецификаций": 1}
        assert app_db.fetchone("SELECT COUNT(*) AS n FROM `documentation`")["n"] == 0

    def test_section_map_by_program_id(self, source_url, prepared, tmp_path):
        program_id = app_db.fetchone(
            "SELECT `ID` FROM `programs_type` WHERE `Name` = :n", n="Редактор спецификаций"
        )["ID"]
        mapping = {"Редактор спецификаций": program_id}
        docs, _images = read_source_db(source_url)
        run_import(docs, [], mapping, user="Переносчик")
        assert docs_service.get_doc_by_slug(program_id, "user", "spec/overview") is not None

    def test_unknown_program_name_becomes_common(self, source_url, prepared):
        docs, _images = read_source_db(source_url)
        run_import(docs, [], {"Редактор спецификаций": "Несуществующая программа"}, user="u")
        assert docs_service.get_doc_by_slug(0, "user", "spec/overview") is not None


class TestExtraCoverage:
    def test_missing_image_reimported_after_delete(self, source_url, section_map_file, prepared):
        """Удалённое изображение дозаносится повторным запуском."""
        docs, images = read_source_db(source_url)
        mapping = load_section_map(section_map_file)
        run_import(docs, images, mapping, user="Переносчик")
        overview = docs_service.get_doc_by_slug(1, "user", "spec/overview")
        app_db.execute(
            "DELETE FROM `documentation_image` WHERE `Placeholder` = 'screen1'"
        )
        assert len(docs_service.list_images(overview["ID"])) == 1
        second = run_import(docs, images, mapping, user="Переносчик")
        assert second["imported"] == 0
        assert second["images"] == 1
        placeholders = [i["Placeholder"] for i in docs_service.list_images(overview["ID"])]
        assert placeholders == ["screen1", "screen2"]

    def test_invalid_json_section_map(self, tmp_path):
        from tools.import_seed_docs import ImportError_

        path = tmp_path / "map.json"
        path.write_text("{не json", encoding="utf-8")
        with pytest.raises(ImportError_, match="не читается как JSON"):
            load_section_map(path)

    def test_non_dict_section_map(self, tmp_path):
        from tools.import_seed_docs import ImportError_

        path = tmp_path / "map.json"
        path.write_text("[1, 2]", encoding="utf-8")
        with pytest.raises(ImportError_, match="объект"):
            load_section_map(path)

    def test_broken_seed_file(self, tmp_path):
        from tools.import_seed_docs import ImportError_

        (tmp_path / "seed.py").write_text("DOCS = [", encoding="utf-8")
        with pytest.raises(ImportError_, match="Не удалось прочитать файл сидов"):
            read_seed_dir(tmp_path)

    def test_docs_not_a_list(self, tmp_path):
        from tools.import_seed_docs import ImportError_

        (tmp_path / "seed.py").write_text("DOCS = {'a': 1}\n", encoding="utf-8")
        with pytest.raises(ImportError_, match="должен быть списком"):
            read_seed_dir(tmp_path)

    def test_orphan_image_skipped(self, source_url, section_map_file, prepared):
        """Изображение с несуществующим DocID пропускается."""
        docs, images = read_source_db(source_url)
        mapping = load_section_map(section_map_file)
        counts = run_import(docs, [{**images[0], "DocID": 999}], mapping, user="u")
        assert counts["imported"] == 3
        assert counts["images"] == 0
