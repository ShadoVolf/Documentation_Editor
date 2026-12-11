"""Разбор Markdown без внешних библиотек (шаг 9.2).

Формат повторяет web/js/markup.js (markdown-it с html = false):
заголовки, абзацы, заметки, вложенные списки, блоки кода, таблицы,
разделители, маркеры [[img:…]], выделения, ссылки, экранирование.
HTML-вставки и неизвестная разметка остаются текстом.
"""
from __future__ import annotations

from app.services import markdown as md


def kinds(blocks):
    return [type(block).__name__ for block in blocks]


def test_headings_and_paragraph():
    blocks = md.parse("# Заголовок\n\nТекст абзаца,\nпродолжение.\n\n### Раздел")
    assert kinds(blocks) == ["Heading", "Paragraph", "Heading"]
    assert blocks[0].level == 1
    assert md.plain_text(blocks[0].inlines) == "Заголовок"
    assert md.plain_text(blocks[1].inlines) == "Текст абзаца, продолжение."
    assert blocks[2].level == 3


def test_nested_lists_and_marker_types():
    blocks = md.parse(
        "- пункт один\n"
        "  - вложенный\n"
        "    - ещё глубже\n"
        "- пункт два\n"
        "\n"
        "1. первый\n"
        "2. второй\n"
    )
    assert kinds(blocks) == ["ListBlock", "ListBlock"]
    first, second = blocks
    assert first.ordered is False and second.ordered is True
    assert second.start == 1
    nested = first.items[0]
    assert kinds(nested) == ["Paragraph", "ListBlock"]
    assert md.plain_text(nested[0].inlines) == "пункт один"
    inner = nested[1]
    assert kinds(inner.items[0]) == ["Paragraph", "ListBlock"]
    assert md.plain_text(inner.items[0][0].inlines) == "вложенный"
    deepest = inner.items[0][1]
    assert md.plain_text(deepest.items[0][0].inlines) == "ещё глубже"
    assert md.plain_text(second.items[1][0].inlines) == "второй"


def test_code_blocks():
    blocks = md.parse("```python\nx = 1\n  y = 2\n```\n\n~~~\nтильда\n~~~")
    assert kinds(blocks) == ["CodeBlock", "CodeBlock"]
    assert blocks[0].lang == "python"
    assert blocks[0].text == "x = 1\n  y = 2"
    assert blocks[1].lang == ""
    assert blocks[1].text == "тильда"


def test_table_with_aligns_and_padding():
    blocks = md.parse("| A | B | C |\n|---|:--|--:|\n| 1 | 2 |\n| 3 | 4 | 5 |")
    assert kinds(blocks) == ["Table"]
    table = blocks[0]
    assert table.aligns == [None, "left", "right"]
    assert len(table.rows) == 3
    assert [md.plain_text(cell) for cell in table.rows[0]] == ["A", "B", "C"]
    # недостающая ячейка — пустая, лишняя отброшена
    assert [md.plain_text(cell) for cell in table.rows[1]] == ["1", "2", ""]
    assert [md.plain_text(cell) for cell in table.rows[2]] == ["3", "4", "5"]


def test_quote_with_inner_paragraph():
    blocks = md.parse("> Заметка.\n\n> Вторая строка той же заметки.")
    assert kinds(blocks) == ["Quote"]
    items = blocks[0].items
    # пустая строка внутри заметки делит её на абзацы (как markdown-it)
    assert kinds(items) == ["Paragraph", "Paragraph"]
    assert md.plain_text(items[0].inlines) == "Заметка."
    assert md.plain_text(items[1].inlines) == "Вторая строка той же заметки."


def test_rule_and_image_marker():
    blocks = md.parse("---\n\n[[img:скрин1]]\n\n***")
    assert kinds(blocks) == ["Rule", "Image", "Rule"]
    assert blocks[1].name == "скрин1"


def test_inline_emphasis_code_links_and_markers():
    blocks = md.parse(
        "Текст с **полужирным**, *курсивом*, `кодом`, "
        "[ссылкой](https://example.com/а) и [[img:рис]]."
    )
    inlines = blocks[0].inlines
    assert kinds(inlines) == ["Text", "Strong", "Text", "Em", "Text", "CodeSpan",
                              "Text", "Link", "Text", "Marker", "Text"]
    assert inlines[1].children[0].text == "полужирным"
    assert inlines[3].children[0].text == "курсивом"
    assert inlines[5].text == "кодом"
    assert inlines[7].url == "https://example.com/а"
    assert md.plain_text(inlines[7].children) == "ссылкой"
    assert inlines[9].name == "рис"


def test_html_and_unknown_markup_stay_text():
    blocks = md.parse("<b>жирный</b> от HTML\n\nтекст с @unknown@@ разметкой")
    assert kinds(blocks) == ["Paragraph", "Paragraph"]
    assert "<b>жирный</b> от HTML" in md.plain_text(blocks[0].inlines)
    assert "текст с @unknown@@ разметкой" in md.plain_text(blocks[1].inlines)


def test_escapes_and_lone_asterisks():
    blocks = md.parse(r"не \*курсив\* вовсе, и 2 \* 3 = 6")
    text = md.plain_text(blocks[0].inlines)
    assert text == "не *курсив* вовсе, и 2 * 3 = 6"
    # экранированные символы — обычный текст, выделений нет
    assert all(isinstance(node, md.Text) for node in blocks[0].inlines)


def test_bold_inside_emphasis_and_snake_case():
    blocks = md.parse("***всё сразу*** и snake_case_var")
    inlines = blocks[0].inlines
    strong = inlines[0]
    assert isinstance(strong, md.Strong)
    assert isinstance(strong.children[0], md.Em)
    assert "snake_case_var" in inlines[1].text
