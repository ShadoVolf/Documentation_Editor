"""Тесты разбиения на блоки и сравнения текстов (шаг 2.3, модуль без базы).

Критерии готовности шага: сравнение возвращает только изменившиеся
блоки, а не весь текст; блоки разбиты по видам (заголовок, абзац,
пункт списка, код, маркер изображения).
"""
from __future__ import annotations

import pytest

from app.services.diff import CODE, HEADING, IMAGE, LIST, PARAGRAPH, diff_texts, split_blocks


class TestSplitBlocks:
    def test_heading_paragraph_list_note(self):
        text = "# Заголовок\n\nАбзац текста.\n\n- пункт один\n- пункт два\n\n> заметка"
        kinds = [(b.kind, b.text) for b in split_blocks(text)]
        assert kinds == [
            (HEADING, "# Заголовок"),
            (PARAGRAPH, "Абзац текста."),
            (LIST, "- пункт один"),
            (LIST, "- пункт два"),
            (PARAGRAPH, "> заметка"),
        ]

    def test_multiline_paragraph_is_one_block(self):
        text = "первая строка\nвторая строка\n\nновый абзац"
        blocks = split_blocks(text)
        assert [b.kind for b in blocks] == [PARAGRAPH, PARAGRAPH]
        assert blocks[0].text == "первая строка\nвторая строка"

    def test_code_block_with_language(self):
        text = "текст до\n\n```python\nprint(1)\n```\n\nтекст после"
        blocks = split_blocks(text)
        assert [b.kind for b in blocks] == [PARAGRAPH, CODE, PARAGRAPH]
        assert "print(1)" in blocks[1].text

    def test_unclosed_code_block(self):
        blocks = split_blocks("```\nостался открытым")
        assert [b.kind for b in blocks] == [CODE]

    def test_image_marker_line(self):
        blocks = split_blocks("текст\n\n[[img:screen1]]\n\nещё текст")
        assert (IMAGE, "[[img:screen1]]") in [(b.kind, b.text) for b in blocks]

    def test_image_marker_inside_paragraph_stays(self):
        blocks = split_blocks("абзац с [[img:screen1]] внутри")
        assert [b.kind for b in blocks] == [PARAGRAPH]

    def test_markdown_image_line(self):
        """Строка из одной Markdown-картинки — блок-изображение (этап 8)."""
        blocks = split_blocks("текст\n\n![Главное окно](../images/screen.png)\n\nещё текст")
        assert (IMAGE, "![Главное окно](../images/screen.png)") in [
            (b.kind, b.text) for b in blocks
        ]
        assert [b.kind for b in blocks].count(PARAGRAPH) == 2

    def test_markdown_image_inside_paragraph_stays(self):
        blocks = split_blocks("абзац с ![схема](images/schema.png) внутри")
        assert [b.kind for b in blocks] == [PARAGRAPH]

    def test_empty_and_none(self):
        assert split_blocks("") == []
        assert split_blocks(None) == []
        assert split_blocks("\n\n\n") == []

    def test_numbered_list(self):
        blocks = split_blocks("1. первый\n2) второй")
        assert [b.kind for b in blocks] == [LIST, LIST]

    def test_hash_heading_levels(self):
        blocks = split_blocks("## Второй\n### Третий\n# Первый")
        assert [b.kind for b in blocks] == [HEADING, HEADING, HEADING]


class TestDiffTexts:
    def test_unchanged_text_gives_no_changes(self):
        text = "# Заголовок\n\nАбзац.\n\n- пункт"
        assert diff_texts(text, text) == []

    def test_changed_paragraph_only(self):
        old = "# Заголовок\n\nАбзац один.\n\n- пункт"
        new = "# Заголовок\n\nАбзац два.\n\n- пункт"
        changes = diff_texts(old, new)
        assert len(changes) == 1
        assert changes[0].status == "changed"
        assert changes[0].kind == PARAGRAPH
        assert changes[0].old_text == "Абзац один."
        assert changes[0].new_text == "Абзац два."

    def test_added_and_removed_blocks(self):
        old = "# Заголовок\n\nАбзац."
        new = "# Заголовок\n\nАбзац.\n\n- новый пункт"
        changes = diff_texts(old, new)
        assert [(c.status, c.kind) for c in changes] == [("added", LIST)]

        changes = diff_texts(new, old)
        assert [(c.status, c.kind) for c in changes] == [("removed", LIST)]

    def test_typo_fix_reports_changed_block(self):
        old = "Абзац с опечаткоц."
        new = "Абзац с опечаткой."
        changes = diff_texts(old, new)
        assert [c.status for c in changes] == ["changed"]
        # Правило «не более трёх заменённых символов подряд» — шаг 4.4;
        # здесь сравнение честно сообщает об изменённом блоке.

    def test_new_article_all_added(self):
        changes = diff_texts(None, "# Новый\n\nТекст")
        assert [c.status for c in changes] == ["added", "added"]

    def test_removed_code_block(self):
        old = "до\n\n```\ncode\n```\n\nпосле"
        new = "до\n\nпосле"
        changes = diff_texts(old, new)
        assert [(c.status, c.kind) for c in changes] == [("removed", CODE)]

    def test_heading_change_is_changed_block(self):
        changes = diff_texts("## Старый раздел\n\nтекст", "## Новый раздел\n\nтекст")
        assert [c.status for c in changes] == ["changed"]
        assert changes[0].kind == HEADING

    def test_block_kind_change_is_remove_and_add(self):
        # Абзац превращается в пункт списка: блоки разного вида
        # не объединяются в «изменился».
        changes = diff_texts("просто текст", "- теперь пункт")
        assert [c.status for c in changes] == ["removed", "added"]

    def test_many_blocks_context_preserved(self):
        # Изменение одного блока в середине не тянет за собой остальные.
        old = "\n\n".join(f"Абзац номер {i}" for i in range(1, 9))
        middle = old.split("\n\n")
        middle[4] = "Абзац номер 5 (изменён)"
        new = "\n\n".join(middle)
        changes = diff_texts(old, new)
        assert [c.status for c in changes] == ["changed"]
        assert changes[0].old_text == "Абзац номер 5"


@pytest.mark.parametrize(
    "old,new,expected",
    [
        ("a\n\nb", "a\n\nb", 0),
        ("a", "a\n\nb", 1),
        ("a\n\nb", "a", 1),
        ("a\n\nb", "a\n\nc", 1),
    ],
)
def test_diff_counts(old, new, expected):
    assert len(diff_texts(old, new)) == expected
