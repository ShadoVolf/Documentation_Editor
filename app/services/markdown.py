"""Разбор Markdown без внешних библиотек (шаг 9.2).

Поддерживается та же разметка, что и в интерфейсе (web/js/markup.js,
markdown-it с html = false): заголовки #, абзацы, заметки «> », вложенные
списки, блоки кода в оградке из обратных кавычек или тильд, таблицы со
строкой из дефисов, разделители, маркеры [[img:имя]], выделения
**полужирный**, *курсив*, `код`, ссылки [текст](адрес). HTML-вставки и
неизвестная разметка остаются текстом — как в интерфейсе, где исходный
HTML не исполняется.

Результат — список блоков; его рисуют упаковщики DOCX, PDF и статического
сайта (app/services/export/). Формат проверен тестами tests/test_markdown.py.
"""
from __future__ import annotations

import re
from dataclasses import dataclass


# ----------------------------------------------------------------------
# Встроенные узлы (строки и абзацы)
# ----------------------------------------------------------------------
@dataclass
class Text:
    """Обычный текст."""

    text: str


@dataclass
class Strong:
    """Полужирный: **текст**."""

    children: list


@dataclass
class Em:
    """Курсив: *текст*."""

    children: list


@dataclass
class CodeSpan:
    """Код в строке: `текст`."""

    text: str


@dataclass
class Link:
    """Ссылка [текст](адрес)."""

    url: str
    children: list


@dataclass
class Marker:
    """Маркер изображения [[img:имя]]."""

    name: str


# ----------------------------------------------------------------------
# Блоки
# ----------------------------------------------------------------------
@dataclass
class Heading:
    level: int
    inlines: list


@dataclass
class Paragraph:
    inlines: list


@dataclass
class Quote:
    """Заметка «> текст»: свои блоки внутри."""

    items: list


@dataclass
class CodeBlock:
    lang: str
    text: str


@dataclass
class ListBlock:
    ordered: bool
    start: int
    items: list  # список элементов; каждый — список блоков


@dataclass
class Table:
    aligns: list  # None | "left" | "center" | "right"; строки: списки inline
    rows: list


@dataclass
class Rule:
    """Разделитель: ---, *** или ___."""


@dataclass
class Image:
    """Строка из одного маркера [[img:имя]]."""

    name: str


FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})\s*(.*)$")
HEADING_RE = re.compile(r"^ {0,3}(#{1,6})\s+(.+?)\s*#*\s*$")
HR_RE = re.compile(r"^ {0,3}(?:(?:\*[ \t]*){3,}|(?:-[ \t]*){3,}|(?:_[ \t]*){3,})$")
LIST_RE = re.compile(r"^(\s*)([-*+]|\d{1,9}[.)])\s+(.+)$")
MARKER_RE = re.compile(r"^\[\[img:([^\s\]]+)\]\]$")
MARKER_INLINE_RE = re.compile(r"\[\[img:([^\s\]]+)\]\]")

# Порядок важен: код раньше выделений, ** раньше *, границы не дают
# превратить в курсив случайные звёздочки и подчёркивания в словах.
_INLINE_RE = re.compile(
    r"\[\[img:([^\s\]]+)\]\]"
    r"|`([^`\n]+)`"
    r"|(?<!\*)\*\*(?!\s)(.+?)(?<!\s)\*\*(?!\*)"
    r"|(?<!\w)__(?!\s)(.+?)(?<!\s)__(?!\w)"
    r"|(?<![\w*])\*(?!\s)([^*\n]+?)(?<!\s)\*(?![\w*])"
    r"|(?<!\w)_(?!\s)([^_\n]+?)(?<!\s)_(?!\w)"
    r"|\[([^\]\n]+)\]\(([^)\s]+)\)"
)

# Символы, экранированные обратной косой чертой (как в markdown-it).
ESCAPABLE = "\\`*_{}[]()#>+-!|~."


def parse(content: str) -> list:
    """Разобрать текст статьи в список блоков."""
    lines = (content or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    return _parse_blocks(lines)


def plain_text(inlines: list) -> str:
    """Текст без разметки (для заголовков таблиц и поиска)."""
    parts: list[str] = []
    for node in inlines:
        if isinstance(node, Text):
            parts.append(node.text)
        elif isinstance(node, CodeSpan):
            parts.append(node.text)
        elif isinstance(node, Marker):
            parts.append(f"[[img:{node.name}]]")
        elif isinstance(node, (Strong, Em)):
            parts.append(plain_text(node.children))
        elif isinstance(node, Link):
            parts.append(plain_text(node.children))
    return "".join(parts)


def plain_blocks_text(blocks: list) -> str:
    """Текст всех блоков документа (для индекса поиска сайта)."""
    parts: list[str] = []
    for block in blocks:
        if isinstance(block, (Heading, Paragraph)):
            parts.append(plain_text(block.inlines))
        elif isinstance(block, Quote):
            parts.append(plain_blocks_text(block.items))
        elif isinstance(block, CodeBlock):
            parts.append(block.text)
        elif isinstance(block, ListBlock):
            for item in block.items:
                parts.append(plain_blocks_text(item))
        elif isinstance(block, Table):
            for row in block.rows:
                parts.append(" | ".join(plain_text(cell) for cell in row))
    return "\n".join(part for part in parts if part)


# ----------------------------------------------------------------------
# Блоки
# ----------------------------------------------------------------------
def _parse_blocks(lines: list[str]) -> list:
    blocks: list = []
    i, total = 0, len(lines)
    while i < total:
        line = lines[i]
        stripped = line.strip()
        if not stripped:
            i += 1
            continue

        fence = FENCE_RE.match(line)
        if fence:
            marker, lang = fence.group(1), fence.group(2).strip()
            close = re.compile(r"^ {0,3}" + re.escape(marker[0]) * len(marker) + r"\s*$")
            body: list[str] = []
            i += 1
            while i < total and not close.match(lines[i]):
                body.append(lines[i])
                i += 1
            i += 1  # закрывающая оградка (или конец текста)
            blocks.append(CodeBlock(lang, "\n".join(body)))
            continue

        heading = HEADING_RE.match(line)
        if heading:
            blocks.append(Heading(len(heading.group(1)), parse_inlines(heading.group(2))))
            i += 1
            continue

        if HR_RE.match(line):
            blocks.append(Rule())
            i += 1
            continue

        if _table_start(lines, i):
            table, i = _parse_table(lines, i)
            blocks.append(table)
            continue

        marker = MARKER_RE.match(stripped)
        if marker:
            blocks.append(Image(marker.group(1)))
            i += 1
            continue

        if stripped.startswith(">"):
            quote, i = _parse_quote(lines, i)
            blocks.append(quote)
            continue

        if LIST_RE.match(line) and LIST_RE.match(line).group(3).strip():
            block, i = _parse_list(lines, i)
            blocks.append(block)
            continue

        # Абзац: до пустой строки или начала другого блока.
        body_lines = []
        while i < total and lines[i].strip() and not _starts_block(lines, i):
            body_lines.append(lines[i].strip())
            i += 1
        blocks.append(Paragraph(parse_inlines(" ".join(body_lines))))
    return blocks


def _starts_block(lines: list[str], i: int) -> bool:
    """Начинается ли на этой строке другой блочный элемент."""
    line = lines[i]
    return bool(
        FENCE_RE.match(line)
        or HEADING_RE.match(line)
        or HR_RE.match(line)
        or _table_start(lines, i)
        or line.strip().startswith(">")
        or MARKER_RE.match(line.strip())
        or (
            (m := LIST_RE.match(line)) is not None
            and m.group(3).strip()
        )
    )


def _parse_quote(lines: list[str], i: int):
    """Заметка: строки с «>»; внутри — свои блоки (абзацы, списки)."""
    inner: list[str] = []
    total = len(lines)
    while i < total:
        rest = lines[i].lstrip()
        if rest.startswith(">"):
            inner.append(rest[1:].lstrip())
            i += 1
        elif not lines[i].strip() and i + 1 < total and lines[i + 1].lstrip().startswith(">"):
            inner.append("")
            i += 1
        else:
            break
    return Quote(_parse_blocks(inner)), i


def _parse_list(lines: list[str], i: int):
    """Список с вложенностью по отступам (как markdown-it).

    Пункт уровня — строка с маркером; строки с большим отступом
    (текст-перенос и вложенные списки) относятся к текущему пункту
    и разбираются заново как отдельный документ.
    """
    first = LIST_RE.match(lines[i])
    base = len(first.group(1))
    ordered = first.group(2)[0].isdigit()
    start = int(first.group(2)[:-1]) if ordered else 1
    items: list[list] = []
    content: list[str] | None = None
    offset = 0
    total = len(lines)

    def flush():
        nonlocal content
        if content is not None:
            items.append(_parse_blocks(content))
        content = None

    while i < total:
        line = lines[i]
        if not line.strip():
            # пустая строка завершает список, только если дальше нет пункта
            k = i
            while k < total and not lines[k].strip():
                k += 1
            if k < total:
                candidate = LIST_RE.match(lines[k])
                if (candidate is not None and len(candidate.group(1)) == base
                        and candidate.group(2)[0].isdigit() == ordered):
                    i = k
                    continue
            break
        marker = LIST_RE.match(line)
        if marker is not None and len(marker.group(1)) == base:
            if marker.group(2)[0].isdigit() != ordered:
                break  # другой тип маркера — начинается новый список
            flush()
            content = [marker.group(3)]
            offset = len(marker.group(1)) + len(marker.group(2)) + 1
            i += 1
            continue
        if marker is not None and len(marker.group(1)) < base:
            break
        if content is None:
            break
        # продолжение пункта: текст-перенос или вложенный список
        indent = len(line) - len(line.lstrip(" "))
        content.append(line[min(offset, indent):] if line.strip() else "")
        i += 1
    flush()
    return ListBlock(ordered, start, items), i


def _split_table_row(line: str) -> list[str]:
    cells = line.strip()
    if cells.startswith("|"):
        cells = cells[1:]
    if cells.endswith("|"):
        cells = cells[:-1]
    return [cell.strip() for cell in cells.split("|")]


def _separator_cells(cells: list[str]) -> list | None:
    """Выравнивания строки-разделителя или None, если это не разделитель."""
    aligns = []
    for cell in cells:
        match = re.fullmatch(r"(:?)(-{1,})(:?)", cell)
        if match is None:
            return None
        left, _, right = match.groups()
        aligns.append("center" if left and right else "right" if right else "left" if left else None)
    return aligns


def _table_start(lines: list[str], i: int) -> bool:
    """Строка с «|» и следующая за ней строка-разделитель — таблица."""
    if i + 1 >= len(lines) or "|" not in lines[i]:
        return False
    header = _split_table_row(lines[i])
    separator = _separator_cells(_split_table_row(lines[i + 1]))
    return separator is not None and len(header) == len(separator) and any(header)


def _parse_table(lines: list[str], i: int):
    header = _split_table_row(lines[i])
    aligns = _separator_cells(_split_table_row(lines[i + 1]))
    rows = [[parse_inlines(cell) for cell in header]]
    i += 2
    while i < len(lines) and "|" in lines[i] and lines[i].strip():
        cells = _split_table_row(lines[i])
        # лишние ячейки отбрасываются, недостающие — пустые
        cells = cells[: len(header)] + [""] * (len(header) - len(cells))
        rows.append([parse_inlines(cell) for cell in cells])
        i += 1
    return Table(aligns or [], rows), i


# ----------------------------------------------------------------------
# Строки
# ----------------------------------------------------------------------
def parse_inlines(text: str) -> list:
    """Разобрать выделения, код, ссылки и маркеры в строке."""
    text, escapes = _protect_escapes(text or "")
    return _restore(_inline(text), escapes)


def _inline(text: str) -> list:
    nodes: list = []
    position = 0
    for match in _INLINE_RE.finditer(text):
        if match.start() > position:
            nodes.append(Text(text[position : match.start()]))
        groups = match.groups()
        if groups[0] is not None:  # [[img:имя]]
            nodes.append(Marker(groups[0]))
        elif groups[1] is not None:  # `код`
            nodes.append(CodeSpan(groups[1]))
        elif groups[2] is not None:  # **полужирный**
            nodes.append(Strong(_inline(groups[2])))
        elif groups[3] is not None:  # __полужирный__
            nodes.append(Strong(_inline(groups[3])))
        elif groups[4] is not None:  # *курсив*
            nodes.append(Em(_inline(groups[4])))
        elif groups[5] is not None:  # _курсив_
            nodes.append(Em(_inline(groups[5])))
        else:  # [текст](адрес)
            nodes.append(Link(groups[7], _inline(groups[6])))
        position = match.end()
    if position < len(text):
        nodes.append(Text(text[position:]))
    return nodes


def _protect_escapes(text: str) -> tuple[str, list[str]]:
    """Убрать экранированные символы из разбора, вернув их после."""
    if "\\" not in text:
        return text, []
    out: list[str] = []
    kept: list[str] = []
    i = 0
    while i < len(text):
        char = text[i]
        if char == "\\" and i + 1 < len(text) and text[i + 1] in ESCAPABLE:
            out.append(f"\x00{len(kept)}\x00")
            kept.append(text[i + 1])
            i += 2
        else:
            out.append(char)
            i += 1
    return "".join(out), kept


def _restore(nodes: list, escapes: list[str]) -> list:
    result: list = []
    for node in nodes:
        if isinstance(node, Text):
            parts = re.split(r"\x00(\d+)\x00", node.text)
            for index, part in enumerate(parts):
                if index % 2:  # номер экранированного символа
                    result.append(Text(escapes[int(part)]))
                elif part:
                    result.append(Text(part))
        elif isinstance(node, Strong):
            result.append(Strong(_restore(node.children, escapes)))
        elif isinstance(node, Em):
            result.append(Em(_restore(node.children, escapes)))
        elif isinstance(node, Link):
            result.append(Link(node.url, _restore(node.children, escapes)))
        else:
            result.append(node)
    return result


__all__ = [
    "CodeBlock",
    "CodeSpan",
    "Em",
    "Heading",
    "Image",
    "Link",
    "ListBlock",
    "Marker",
    "Paragraph",
    "Quote",
    "Rule",
    "Strong",
    "Table",
    "Text",
    "parse",
    "parse_inlines",
    "plain_blocks_text",
    "plain_text",
]
