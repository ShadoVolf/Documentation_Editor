"""Проверка образцов формата блока изменений (шаг 0.3).

Образцы из docs/change_format.md хранятся в машиночитаемом виде
(tests/data/change_examples.json) и станут тестовыми данными шагов 4.3
и 4.4. Пока этап 4 не реализован, проверяется целостность данных:
структура, уникальность имён, соответствие описанным правилам.
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import pytest

DATA_PATH = Path(__file__).resolve().parent / "data" / "change_examples.json"


@pytest.fixture
def examples() -> dict:
    return json.loads(DATA_PATH.read_text(encoding="utf-8"))


def test_examples_file_valid(examples):
    assert examples["comment"].startswith("Образцы")
    assert len(examples["examples"]) >= 5  # план: от 5 до 10 пар


def test_example_names_unique(examples):
    names = [item["name"] for item in examples["examples"]]
    assert len(names) == len(set(names))


def test_every_example_has_required_fields(examples):
    for item in examples["examples"]:
        assert {"name", "before", "after", "expected"} <= set(item)
        for record in item["expected"]:
            assert {"text", "date", "origin"} <= set(record)
            assert record["origin"] in ("changelog", "diff")
            assert record["text"]
            if record["date"] is not None:
                # дата в формате ДД.ММ.ГГГГ
                datetime.strptime(record["date"], "%d.%m.%Y")


def test_example_02_normalization_matches_plan(examples):
    """Пример плана 7.8: стрелка, знак и галочка заменяются в записи."""
    example = next(item for item in examples["examples"] if item["name"].startswith("02"))
    record = example["expected"][0]
    assert record["text"] == "Добавлен быстрый режим расчёта -> кнопка «Быстро» (>= 2 ГГц) +"
    assert record["date"] == "05.12.2026"


def test_noise_examples_expect_no_records(examples):
    """Опечатки и оформление не дают записей (примеры 08, 10)."""
    for prefix in ("08", "10"):
        example = next(item for item in examples["examples"] if item["name"].startswith(prefix))
        assert example["expected"] == []


def test_changelog_block_present_in_examples(examples):
    """В примерах из блока изменений есть распознаваемый заголовок."""
    headers = ("История изменений", "Изменения", "Что нового", "Changelog")
    changelog_examples = [item for item in examples["examples"]
                          if any(record["origin"] == "changelog" for record in item["expected"])]
    assert changelog_examples, "должны быть примеры из блока изменений"
    for item in changelog_examples:
        assert any(header.lower() in item["after"].lower() for header in headers)


def test_docs_examples_count_matches_file(examples):
    """Число примеров в документе совпадает с числом в файле данных."""
    doc = (Path(__file__).resolve().parent.parent / "docs" / "change-format.md").read_text(encoding="utf-8")
    count = sum(1 for prefix in [f"### Пример {i} " for i in range(1, 11)] if prefix in doc)
    assert count == len(examples["examples"]) == 10
