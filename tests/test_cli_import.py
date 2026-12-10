"""Тесты командной строки tools/import_seed_docs.py (шаг 2.6)."""
from __future__ import annotations

import json
import tempfile
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text

from app import db as app_db
from tests.conftest import make_test_config, seed_programs
from tools.import_seed_docs import main as import_main


@pytest.fixture
def config_file(db_engine) -> str:
    """config.ini, указывающий на тестовую базу."""
    cfg = make_test_config()
    config_path = Path(tempfile.mkdtemp()) / "config.ini"
    with open(config_path, "w", encoding="utf-8") as fh:
        cfg.to_parser().write(fh)
    return str(config_path)


@pytest.fixture
def seed_dir(tmp_path) -> str:
    """Каталог с сидом из двух статей."""
    seed = tmp_path / "seed.py"
    seed.write_text(
        "DOCS = [\n"
        "    {'Section': 'Редактор спецификаций', 'Title': 'Обзор', "
        "'Slug': 'cli/overview', 'Content': 'Текст', 'SortOrder': 0},\n"
        "    {'Section': 'Общее', 'Title': 'Общая', 'Slug': 'cli/common'},\n"
        "]\n",
        encoding="utf-8",
    )
    return str(tmp_path)


@pytest.fixture
def section_map(tmp_path) -> str:
    path = tmp_path / "map.json"
    path.write_text(
        json.dumps({"Редактор спецификаций": "Редактор спецификаций"}, ensure_ascii=False),
        encoding="utf-8",
    )
    return str(path)


@pytest.fixture
def prepared(db_engine):
    seed_programs(db_engine, [{"name": "Редактор спецификаций", "file": None, "note": None}])
    cfg = make_test_config()
    app_db.reset_engine(cfg)
    yield cfg
    app_db.reset_engine(None)


class TestImportCLI:
    def test_no_source_is_usage_error(self, capsys):
        assert import_main([]) == 2

    def test_seed_dir_import_and_rerun(self, config_file, seed_dir, section_map, capsys):
        args = ["--config", config_file, "--seed-dir", seed_dir, "--section-map", section_map]
        code = import_main(args)
        assert code == 0
        out = capsys.readouterr().out
        assert "Перенесено статей: 2" in out
        assert "файлы сидов (2 статей)" in out
        # повторный запуск — без дубликатов
        code = import_main(args)
        assert code == 0
        out = capsys.readouterr().out
        assert "Перенесено статей: 0, пропущено (уже есть): 2" in out
        count = app_db.fetchone("SELECT COUNT(*) AS n FROM `documentation`")["n"]
        assert count == 2

    def test_dry_run_prints_plan(self, config_file, seed_dir, section_map, capsys):
        code = import_main(
            ["--config", config_file, "--seed-dir", seed_dir,
             "--section-map", section_map, "--dry-run"]
        )
        assert code == 0
        out = capsys.readouterr().out
        assert "Перенос не выполнялся (--dry-run)" in out
        assert "Будет перенесено: 2" in out
        assert "«Редактор спецификаций» → ProgramID" in out
        assert app_db.fetchone("SELECT COUNT(*) AS n FROM `documentation`")["n"] == 0

    def test_missing_section_map_fails(self, config_file, seed_dir, tmp_path, capsys):
        code = import_main(
            ["--config", config_file, "--seed-dir", seed_dir,
             "--section-map", str(tmp_path / "nope.json")]
        )
        assert code == 1
        assert "Файл соответствия не найден" in capsys.readouterr().err

    def test_empty_seed_dir_fails(self, config_file, tmp_path, section_map, capsys):
        empty = tmp_path / "empty"
        empty.mkdir()
        code = import_main(
            ["--config", config_file, "--seed-dir", str(empty), "--section-map", section_map]
        )
        assert code == 1
        assert "не найдено ни одной статьи" in capsys.readouterr().err

    def test_source_db_import(self, config_file, section_map, capsys, db_engine):
        # база-источник со схемой модуля и одной статьёй
        cfg = make_test_config()
        server_url = (
            f"mysql+pymysql://{cfg.db_user}:{cfg.db_password}@{cfg.db_host}:{cfg.db_port}"
        )
        name = f"{db_engine.url.database}_cli"
        server = create_engine(f"{server_url}/?charset=utf8mb4", pool_pre_ping=True)
        with server.connect() as conn:
            conn.execute(text(f"CREATE DATABASE IF NOT EXISTS `{name}` CHARACTER SET utf8mb4"))
            conn.commit()
        server.dispose()
        source = create_engine(f"{server_url}/{name}", pool_pre_ping=True)
        with source.connect() as conn:
            conn.execute(text("DROP TABLE IF EXISTS `documentation`"))
            conn.execute(text(
                "CREATE TABLE `documentation` ("
                "`ID` INT UNSIGNED NOT NULL AUTO_INCREMENT, "
                "`Section` VARCHAR(100), `Title` VARCHAR(255), `Slug` VARCHAR(150), "
                "`Content` MEDIUMTEXT, `SortOrder` INT DEFAULT 0, "
                "`CreatedAt` DATETIME DEFAULT CURRENT_TIMESTAMP, "
                "`UpdatedAt` DATETIME DEFAULT CURRENT_TIMESTAMP, "
                "`CreatedBy` VARCHAR(255), `UpdatedBy` VARCHAR(255), PRIMARY KEY (`ID`)"
                ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"
            ))
            conn.execute(text(
                "INSERT INTO `documentation` (`Section`, `Title`, `Slug`, `Content`) "
                "VALUES ('Редактор спецификаций', 'Из базы', 'db/one', 'Текст')"
            ))
            conn.commit()
        source.dispose()

        code = import_main(
            ["--config", config_file, "--source-url", f"{server_url}/{name}",
             "--section-map", section_map]
        )
        assert code == 0
        out = capsys.readouterr().out
        assert "база-источник (1 статей" in out
        assert "Перенесено статей: 1" in out

    def test_source_db_unreachable_fails(self, config_file, section_map, capsys):
        code = import_main(
            ["--config", config_file,
             "--source-url", "mysql+pymysql://root@127.0.0.1:1/nope", "--section-map", section_map]
        )
        assert code == 1
        assert "Ошибка" in capsys.readouterr().err
