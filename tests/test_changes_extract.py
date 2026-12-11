"""Тесты извлечения записей об обновлениях (шаги 4.3 и 4.4).

Данные — 10 согласованных образцов «статья до → статья после → записи»
из docs/change-format.md (tests/data/change_examples.json), плюс
тесты правил разделов 7.3 и 7.4 плана, которые образцами не покрыты.
"""
from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest

from app.services.changes import (
    CHANGE_BLOCK_HEADERS,
    date_for_changelog_item,
    extract_changelog_items,
    extract_from_changelog,
    extract_from_diff,
    extract_records,
    strip_changelog,
)

pytestmark = pytest.mark.no_db

DATA_PATH = Path(__file__).resolve().parent / "data" / "change_examples.json"


@pytest.fixture(scope="module")
def examples() -> list[dict]:
    data = json.loads(DATA_PATH.read_text(encoding="utf-8"))
    return data["examples"]


def record_tuples(records):
    """Список записей в виде (текст, дата ISO, источник) для сравнения."""
    return [
        (record.text, record.date.isoformat() if record.date else None, record.origin)
        for record in records
    ]


def expected_tuples(expected: list[dict]) -> list[tuple]:
    """Ожидаемые записи из файла образцов (дата ДД.ММ.ГГГГ → ISO)."""
    from datetime import datetime as _dt

    result = []
    for item in expected:
        day = _dt.strptime(item["date"], "%d.%m.%Y").date().isoformat() if item["date"] else None
        result.append((item["text"], day, item["origin"]))
    return result


# ----------------------------------------------------------------------
# Образцы из docs/change-format.md (шаг 0.3)
# ----------------------------------------------------------------------
class TestChangeExamples:
    """Все 10 образцов проходят через полный конвейер extract_records."""

    @staticmethod
    def _title(example: dict) -> str:
        # заголовок статьи для записей «Добавлена статья…» и «Обновлены
        # изображения в статье…» — из первого заголовка новой версии
        return "Обзор и запуск" if example["name"][:2] in ("04", "09") else "Статья"

    def test_all_examples_match_expected(self, examples):
        for example in examples:
            records = extract_records(
                example["before"], example["after"], self._title(example)
            )
            assert record_tuples(records) == expected_tuples(example["expected"]), (
                example["name"]
            )

    def test_example_01_known_item_not_reproposed(self, examples):
        """Известный пункт 1.3 повторно не предлагается (критерий 4.3)."""
        example = next(e for e in examples if e["name"].startswith("01"))
        records = extract_from_changelog(example["before"], example["after"])
        assert record_tuples(records) == [
            ("Добавлен быстрый режим расчёта", "2026-12-02", "changelog")
        ]

    def test_example_04_new_article_single_record(self, examples):
        """Новая статья — одна запись, не по записи на каждый абзац."""
        example = next(e for e in examples if e["name"].startswith("04"))
        records = extract_from_diff(example["before"], example["after"], "Обзор и запуск")
        assert record_tuples(records) == [
            ("Добавлена статья «Обзор и запуск»", None, "diff")
        ]

    def test_example_08_typo_no_record(self, examples):
        example = next(e for e in examples if e["name"].startswith("08"))
        records = extract_from_diff(example["before"], example["after"], "Статья")
        assert records == []

    def test_example_09_images_single_record(self, examples):
        example = next(e for e in examples if e["name"].startswith("09"))
        records = extract_from_diff(example["before"], example["after"], "Обзор и запуск")
        assert record_tuples(records) == [
            ("Обновлены изображения в статье «Обзор и запуск»", None, "diff")
        ]

    def test_example_10_formatting_no_record(self, examples):
        example = next(e for e in examples if e["name"].startswith("10"))
        records = extract_from_diff(example["before"], example["after"], "Статья")
        assert records == []

    def test_example_02_no_diff_duplicate_of_changelog(self, examples):
        """Записи из блока изменений не повторяются в сравнении версий."""
        example = next(e for e in examples if e["name"].startswith("02"))
        records = extract_records(example["before"], example["after"], "Статья")
        texts = [record.text for record in records]
        assert len(texts) == len(set(texts))
        assert texts == [
            "Добавлен быстрый режим расчёта -> кнопка «Быстро» (>= 2 ГГц) +"
        ]


# ----------------------------------------------------------------------
# Блок изменений (шаг 4.3, раздел 7.3)
# ----------------------------------------------------------------------
class TestChangelogBlock:
    def test_headers_case_insensitive(self):
        for header in ("История изменений", "ИСТОРИЯ ИЗМЕНЕНИЙ", "что нового", "Changelog",
                       "ИЗМЕНЕНИЯ"):
            assert header.lower() in CHANGE_BLOCK_HEADERS
        items = extract_changelog_items("## WHAT'S NEW\n\n- Пункт один")
        assert items == []  # английский вариант без «Changelog» не распознаётся

    def test_block_ends_at_same_or_higher_heading(self):
        text = (
            "# Статья\n\n## Изменения\n\n- пункт блока\n\n## Описание\n\n"
            "Абзац вне блока\n"
        )
        items = extract_changelog_items(text)
        assert [item.text for item in items] == ["пункт блока"]

    def test_deeper_subheading_stays_in_block(self):
        text = (
            "## История изменений\n\n### Версия 1.4 (02.12.2026)\n\n- пункт один\n\n"
            "#### Вложенный\n\n- пункт два\n\n## Описание\n\nВне блока\n"
        )
        items = extract_changelog_items(text)
        assert [item.text for item in items] == ["пункт один", "пункт два"]
        assert [item.date for item in items] == [date(2026, 12, 2)] * 2

    def test_date_from_block_heading(self):
        text = "## Что нового (05.12.2026)\n\n- пункт без подзаголовка"
        items = extract_changelog_items(text)
        assert items[0].date == date(2026, 12, 5)

    def test_each_version_gets_its_date(self):
        text = (
            "## История изменений\n\n"
            "### Версия 1.4 (02.12.2026)\n- новый пункт\n\n"
            "### Версия 1.3 (18.11.2026)\n- старый пункт\n"
        )
        items = {item.text: item.date for item in extract_changelog_items(text)}
        assert items["новый пункт"] == date(2026, 12, 2)
        assert items["старый пункт"] == date(2026, 11, 18)

    def test_paragraph_is_one_item(self):
        text = "## Изменения\n\nАбзац из двух\nстрок — одна запись."
        items = extract_changelog_items(text)
        assert [item.text for item in items] == ["Абзац из двух строк — одна запись."]

    def test_markup_removed_in_items(self):
        text = "## Изменения\n\n- **Жирный** пункт с `кодом` и → стрелкой"
        items = extract_changelog_items(text)
        assert items[0].text == "Жирный пункт с кодом и -> стрелкой"

    def test_no_block_returns_empty(self):
        assert extract_changelog_items("# Статья без блока\n\nАбзац.") == []
        assert extract_changelog_items(None) == []
        assert extract_changelog_items("") == []

    def test_resave_without_new_items(self):
        """Критерий 4.3: повторное сохранение без изменений блока — пусто."""
        before = "## История изменений\n\n### Версия 1.4 (02.12.2026)\n- пункт"
        after = "## История изменений\n\n### Версия 1.4 (02.12.2026)\n- пункт"
        assert extract_from_changelog(before, after) == []

    def test_edited_known_item_not_reproposed(self):
        """Правка оформления известного пункта не предлагает его снова."""
        before = "## Изменения\n- пункт с **жирным**"
        after = "## Изменения\n- пункт с *жирным*"
        assert extract_from_changelog(before, after) == []

    def test_strip_changelog_removes_block_only(self):
        text = "# Заголовок\n\n## Изменения\n\n- пункт\n\n## Описание\n\nАбзац"
        assert strip_changelog(text) == "# Заголовок\n\n## Описание\n\nАбзац"

    def test_strip_changelog_no_block(self):
        text = "# Заголовок\n\n## Описание\n\nАбзац"
        assert strip_changelog(text) == text
        assert strip_changelog(None) == ""


class TestDateDerivation:
    """Дата записи заново извлекается из ревизии (для утверждения)."""

    def test_exact_text_match(self):
        content = "## История изменений\n\n### Версия 1.4 (02.12.2026)\n- новый пункт"
        assert date_for_changelog_item(content, "новый пункт") == date(2026, 12, 2)

    def test_edited_text_single_version(self):
        content = "## История изменений\n\n### Версия 1.4 (02.12.2026)\n- новый пункт"
        assert date_for_changelog_item(content, "исправленный текст") == date(2026, 12, 2)

    def test_edited_text_multiple_versions_no_date(self):
        content = (
            "## История изменений\n\n### Версия 1.4 (02.12.2026)\n- пункт А\n\n"
            "### Версия 1.3 (18.11.2026)\n- пункт Б"
        )
        assert date_for_changelog_item(content, "исправленный текст") is None

    def test_no_changelog_no_date(self):
        assert date_for_changelog_item("# Без блока\n\nАбзац", "текст") is None


# ----------------------------------------------------------------------
# Сравнение ревизий (шаг 4.4, раздел 7.4)
# ----------------------------------------------------------------------
class TestDiffRules:
    def test_added_section_one_record(self):
        before = "# Обзор\n\nАбзац.\n"
        after = before + "\n## Быстрый расчёт\n\nКнопка «Быстро» считает.\n\n- пункт\n"
        records = extract_from_diff(before, after, "Статья")
        assert [record.text for record in records] == ["Добавлен раздел «Быстрый расчёт»"]

    def test_added_two_sections_two_records(self):
        before = "# Обзор\n\nАбзац.\n"
        after = before + "\n## Первый\n\nТекст.\n\n## Второй\n\nТекст.\n"
        records = extract_from_diff(before, after, "Статья")
        assert [record.text for record in records] == [
            "Добавлен раздел «Первый»", "Добавлен раздел «Второй»"
        ]

    def test_subsection_part_of_section(self):
        before = "# Обзор\n\nАбзац.\n"
        after = before + "\n## Раздел\n\nТекст.\n\n### Подраздел\n\nЕщё текст.\n"
        records = extract_from_diff(before, after, "Статья")
        assert [record.text for record in records] == ["Добавлен раздел «Раздел»"]

    def test_added_list_item_own_record(self):
        before = "# Журнал\n\n- пункт один\n"
        after = "# Журнал\n\n- пункт один\n- пункт два\n"
        records = extract_from_diff(before, after, "Статья")
        assert [record.text for record in records] == ["пункт два"]

    def test_added_paragraph_own_record(self):
        before = "# Раздел\n\nПервый абзац.\n"
        after = "# Раздел\n\nПервый абзац.\n\nВторой абзац.\n"
        records = extract_from_diff(before, after, "Статья")
        assert [record.text for record in records] == ["Второй абзац."]

    def test_removed_section(self):
        before = "# Обзор\n\nАбзац.\n\n## Лишнее\n\nУдалённый текст.\n"
        after = "# Обзор\n\nАбзац.\n"
        records = extract_from_diff(before, after, "Статья")
        assert [record.text for record in records] == ["Удалён раздел «Лишнее»"]

    def test_removed_paragraph(self):
        before = "# Параметры\n\nУстаревший параметр.\n\nОстаётся.\n"
        after = "# Параметры\n\nОстаётся.\n"
        records = extract_from_diff(before, after, "Статья")
        assert [record.text for record in records] == ["Удалено: Устаревший параметр."]

    def test_changed_paragraph_new_text(self):
        before = "# Сохранение\n\nКнопка записывает статью в базу.\n"
        after = "# Сохранение\n\nКнопка записывает статью и создаёт ревизию.\n"
        records = extract_from_diff(before, after, "Статья")
        assert [record.text for record in records] == [
            "Кнопка записывает статью и создаёт ревизию."
        ]

    def test_changed_heading_record(self):
        """Изменённый заголовок — переименование раздела (не в таблице
        7.4, принято: одна запись «Изменён раздел»)."""
        before = "# Обзор\n\n## Старое имя\n\nТекст.\n"
        after = "# Обзор\n\n## Новое имя\n\nТекст.\n"
        records = extract_from_diff(before, after, "Статья")
        assert [record.text for record in records] == ["Изменён раздел «Новое имя»"]

    def test_punctuation_only_change_no_record(self):
        before = "# Режимы\n\nКнопка Сохранить записывает статью\n"
        after = "# Режимы\n\nКнопка Сохранить, записывает статью!\n"
        assert extract_from_diff(before, after, "Статья") == []

    def test_whitespace_only_change_no_record(self):
        before = "# Режимы\n\nКнопка  Сохранить\nзаписывает\n"
        after = "# Режимы\n\nКнопка Сохранить записывает\n"
        assert extract_from_diff(before, after, "Статья") == []

    def test_typo_three_chars_no_record(self):
        before = "# Режимы\n\nРезультат для пользвателя.\n"
        after = "# Режимы\n\nРезультат для пользователя.\n"
        assert extract_from_diff(before, after, "Статья") == []

    def test_four_char_edit_is_record(self):
        before = "# Режимы\n\nРежим сохраняет данные.\n"
        after = "# Режимы\n\nРежим сохраняет параметры.\n"
        records = extract_from_diff(before, after, "Статья")
        assert [record.text for record in records] == ["Режим сохраняет параметры."]

    def test_image_marker_inside_paragraph(self):
        before = "# Обзор\n\nСм. [[img:old]] для деталей.\n"
        after = "# Обзор\n\nСм. [[img:new]] для деталей.\n"
        records = extract_from_diff(before, after, "Статья")
        assert [record.text for record in records] == [
            "Обновлены изображения в статье «Статья»"
        ]

    def test_mixed_text_and_images(self):
        before = "# Обзор\n\nГлавное окно.\n\n[[img:old]]\n"
        after = "# Обзор\n\nГлавное окно программы.\n\n[[img:new]]\n"
        records = extract_from_diff(before, after, "Статья")
        assert [record.text for record in records] == [
            "Главное окно программы.",
            "Обновлены изображения в статье «Статья»",
        ]

    def test_markdown_image_line_is_image(self):
        """Строка из одной Markdown-картинки — то же, что строка маркера:
        замена даёт одну запись про изображения на статью, а не «!Подпись»
        отдельной записью (этап 8)."""
        before = "# Обзор\n\nГлавное окно.\n\n[[img:screen]]\n"
        after = "# Обзор\n\nГлавное окно.\n\n![Главное окно](../images/screen.png)\n"
        records = extract_from_diff(before, after, "Статья")
        assert [record.text for record in records] == [
            "Обновлены изображения в статье «Статья»"
        ]

    def test_removed_markdown_image_with_paragraph(self):
        before = "# Обзор\n\nСтарый абзац.\n\n![Схема](images/schema.png)\n"
        after = "# Обзор\n\nНовый абзац.\n"
        records = extract_from_diff(before, after, "Статья")
        assert [record.text for record in records] == [
            "Новый абзац.", "Обновлены изображения в статье «Статья»"
        ]

    def test_markdown_image_inside_paragraph_is_text(self):
        """Картинка внутри абзаца с текстом — обычная правка абзаца:
        в записи остаётся подпись картинки без восклицательного знака."""
        before = "# Обзор\n\nСм. схему на рисунке.\n"
        after = "# Обзор\n\nСм. ![Схема окна](images/screen.png).\n"
        records = extract_from_diff(before, after, "Статья")
        assert [record.text for record in records] == ["См. Схема окна."]

    def test_changelog_change_only_no_diff_records(self):
        """Изменился только блок изменений — сравнение ревизий молчит."""
        before = "# Статья\n\nАбзац.\n\n## История изменений\n- пункт\n"
        after = "# Статья\n\nАбзац.\n\n## История изменений\n- пункт\n- новый пункт\n"
        assert extract_from_diff(before, after, "Статья") == []

    def test_no_changes_no_records(self):
        text = "# Статья\n\nОдинаковый текст.\n"
        assert extract_from_diff(text, text, "Статья") == []

    def test_new_article_with_changelog_both_sources(self):
        """Новая статья с блоком изменений: запись статьи + пункты блока."""
        after = (
            "# Обзор\n\nАбзац.\n\n## История изменений\n\n"
            "### Версия 1.0 (01.12.2026)\n\n- первый выпуск"
        )
        records = extract_records(None, after, "Обзор")
        assert record_tuples(records) == [
            ("первый выпуск", "2026-12-01", "changelog"),
            ("Добавлена статья «Обзор»", None, "diff"),
        ]

    def test_blank_new_text_no_records(self):
        """Пустой (или пробельный) новый текст записей не даёт."""
        assert extract_from_diff("# Было", None, "Статья") == []
        assert extract_from_diff("# Было", "   ", "Статья") == []
        assert extract_from_diff(None, None, "Статья") == []

    def test_long_paragraph_truncated(self):
        before = "# Раздел\n\nКороткий абзац.\n"
        after = f"# Раздел\n\n{'Слово ' * 300}\n"
        records = extract_from_diff(before, after, "Статья")
        assert len(records) == 1
        assert len(records[0].text) == 1000
        assert records[0].text.endswith("…")
