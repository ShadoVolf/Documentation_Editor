"""Разбиение текста статьи на блоки и сравнение блоков двух версий (шаг 2.3).

Модуль без состояния и без обращения к базе. Им пользуются сравнение
ревизий (`GET /api/docs/{id}/diff`) и извлечение изменений для истории
обновлений программы (шаг 4.4).

Блок — минимальная единица сравнения (раздел 7.4 плана):

* `heading`   — строка заголовка (`#`, `##`, `###` и далее);
* `paragraph` — абзац: строки до пустой строки или начала другого блока
  (заметки `> ` — тоже абзацы);
* `list`      — один пункт списка (`-`, `*`, `+`, `1.`, `1)`);
* `code`      — блок кода в тройных обратных кавычках целиком;
* `image`     — строка из одного маркера `[[img:имя]]` или из одной
  Markdown-картинки `![подпись](адрес)`.

Сопоставление блоков — `difflib.SequenceMatcher` по текстам блоков:
совпавшие блоки не менялись, «replace» даёт пары «изменился», остатки
сторон — «добавлен» и «удалён». Сравнение работает по блокам, поэтому
косметические правки одного абзаца не затрагивают остальные.
"""
from __future__ import annotations

import difflib
import re
from dataclasses import dataclass

# Заголовок: от 1 до 6 решёток, затем пробел и текст.
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
# Пункт списка: маркер, пробел, текст.
_LIST_RE = re.compile(r"^([-*+]|\d+[.)])\s+(.+?)\s*$")
# Строка, состоящая только из маркера изображения или только из
# Markdown-картинки: для автора это одна и та же картинка в отдельной
# строке (маркерами становятся картинки, импортированные из GitHub).
_IMAGE_RE = re.compile(r"^\[\[img:([^\s\]]+)\]\]\s*$")
_MD_IMAGE_RE = re.compile(r"^!\[[^\]]*\]\([^)]*\)\s*$")
# Открывающая и закрывающая строка блока кода (``` или ```python).
_CODE_FENCE_RE = re.compile(r"^```")

# Виды блоков.
HEADING = "heading"
PARAGRAPH = "paragraph"
LIST = "list"
CODE = "code"
IMAGE = "image"


@dataclass(frozen=True)
class Block:
    """Блок текста: вид и текст (для заголовков и пунктов — строка целиком)."""

    kind: str
    text: str


@dataclass(frozen=True)
class BlockChange:
    """Изменившийся блок между двумя версиями.

    status: `added` (новый), `removed` (удалён), `changed` (изменён).
    Совпавшие блоки в результат не попадают — сравнение возвращает
    только изменившиеся (критерий шага 2.3).
    """

    status: str
    kind: str
    old_text: str | None = None
    new_text: str | None = None


def split_blocks(text: str | None) -> list[Block]:
    """Разбить текст статьи на блоки.

    Блок кода собирается от строки ``` до закрывающей строки ```; если
    закрывающей нет, кодом считается остаток текста. Строки маркеров
    `[[img:...]]` и Markdown-картинок `![подпись](адрес)` выделяются
    в отдельные блоки; маркер внутри абзаца
    остаётся частью абзаца (правило «изменились только маркеры»
    проверяется на шаге 4.4 по изменившемуся абзацу).
    """
    blocks: list[Block] = []
    paragraph: list[str] = []
    code: list[str] | None = None

    def flush_paragraph() -> None:
        if paragraph:
            blocks.append(Block(PARAGRAPH, "\n".join(paragraph)))
            paragraph.clear()

    for raw_line in (text or "").split("\n"):
        line = raw_line.rstrip("\r").rstrip()
        if code is not None:
            code.append(line)
            if _CODE_FENCE_RE.match(line.strip()):
                blocks.append(Block(CODE, "\n".join(code)))
                code = None
            continue
        stripped = line.strip()
        if _CODE_FENCE_RE.match(stripped):
            flush_paragraph()
            code = [line]
            continue
        if not stripped:
            flush_paragraph()
            continue
        if _IMAGE_RE.match(stripped) or _MD_IMAGE_RE.match(stripped):
            flush_paragraph()
            blocks.append(Block(IMAGE, stripped))
            continue
        if _HEADING_RE.match(stripped):
            flush_paragraph()
            blocks.append(Block(HEADING, stripped))
            continue
        if _LIST_RE.match(stripped):
            flush_paragraph()
            blocks.append(Block(LIST, stripped))
            continue
        paragraph.append(line)

    flush_paragraph()
    if code is not None:  # незакрытый блок кода — тоже блок
        blocks.append(Block(CODE, "\n".join(code)))
    return blocks


def match_blocks(old: list[Block], new: list[Block]) -> list[BlockChange]:
    """Сопоставить блокы двух версий и вернуть только изменения.

    Пары «replace» с одинаковым видом блока помечаются `changed`
    (старый и новый текст); блоки разных видов в паре считаются
    удалением старого и добавлением нового.
    """
    changes: list[BlockChange] = []
    matcher = difflib.SequenceMatcher(
        a=[block.text for block in old], b=[block.text for block in new], autojunk=False
    )
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            continue
        if tag in ("replace", "delete", "insert"):
            paired = min(i2 - i1, j2 - j1) if tag == "replace" else 0
            for k in range(paired):
                old_block, new_block = old[i1 + k], new[j1 + k]
                if old_block.kind == new_block.kind:
                    changes.append(
                        BlockChange(
                            status="changed",
                            kind=old_block.kind,
                            old_text=old_block.text,
                            new_text=new_block.text,
                        )
                    )
                else:
                    changes.append(
                        BlockChange(status="removed", kind=old_block.kind, old_text=old_block.text)
                    )
                    changes.append(
                        BlockChange(status="added", kind=new_block.kind, new_text=new_block.text)
                    )
            for k in range(i1 + paired, i2):
                changes.append(
                    BlockChange(status="removed", kind=old[k].kind, old_text=old[k].text)
                )
            for k in range(j1 + paired, j2):
                changes.append(
                    BlockChange(status="added", kind=new[k].kind, new_text=new[k].text)
                )
    return changes


def diff_texts(old_text: str | None, new_text: str | None) -> list[BlockChange]:
    """Сравнить два текста статей по блокам; вернуть изменившиеся блоки."""
    return match_blocks(split_blocks(old_text), split_blocks(new_text))


__all__ = [
    "CODE",
    "HEADING",
    "IMAGE",
    "LIST",
    "PARAGRAPH",
    "Block",
    "BlockChange",
    "diff_texts",
    "match_blocks",
    "split_blocks",
]
