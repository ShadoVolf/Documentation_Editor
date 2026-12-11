"""Нормализация текста записи истории для cp1251 (шаг 4.2).

Столбец `Text` таблицы `programs_changes` хранит текст в кодировке
cp1251, поэтому любой текст (в том числе обычный Markdown из GitHub)
перед записью приводится к виду, который сохраняется без потерь
(раздел 7.5 плана):

* удаляется разметка Markdown: жирный, курсив, код, ссылки
  (текст ссылки сохраняется), маркеры `[[img:...]]`;
* переводы строк заменяются пробелами;
* символы, которых нет в cp1251, заменяются по таблице раздела 7.5
  (стрелки, знаки сравнения, степени, греческие буквы и другие);
* специальные пробелы приводятся к обычному, невидимые символы
  и маркеры списков удаляются;
* прочие символы вне cp1251 удаляются, их число возвращается
  вместе с текстом и показывается пользователю (предупреждение
  в диалоге подтверждения, шаг 4.6);
* длина записи ограничена (по умолчанию 1000 символов); более
  длинный текст обрезается и заканчивается многоточием.

Результат всегда кодируется в cp1251 без ошибок — это проверяется
тестом по всей таблице замен и утверждением в каждом тесте.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

# ----------------------------------------------------------------------
# Таблица замен по разделу 7.5 плана: символ -> чем заменяется.
# Каждый заменённый символ учитывается в счётчике `replaced`.
# ----------------------------------------------------------------------
REPLACEMENTS: dict[str, str] = {
    # Стрелки.
    "→": "->",
    "←": "<-",
    "↑": "^",
    "↓": "v",
    "↔": "<->",
    "⇒": "=>",
    # Знаки сравнения.
    "≥": ">=",
    "≤": "<=",
    "≠": "!=",
    "≈": "~",
    # Арифметика.
    "×": "x",
    "÷": "/",
    # Степени и дроби.
    "²": "^2",
    "³": "^3",
    "¼": "1/4",
    "½": "1/2",
    # Галочки.
    "✓": "+",
    "✔": "+",
    # Флажки.
    "☐": "[ ]",
    "☑": "[x]",
    # Греческая мю: в cp1251 есть только знак микро (внешне тот же).
    "\u03bc": "\u00b5",  # μ (U+03BC) -> µ (U+00B5)
    # Остальные греческие буквы — словами.
    "π": "pi",
    "λ": "lambda",
    "Ω": "Ом",
    "Δ": "дельта",
    "α": "alfa",
    "β": "beta",
    # Математика словами.
    "∞": "inf",
    "√": "sqrt",
    "∑": "sum",
    # Штрихи.
    "′": "'",
    "″": '"',
    # Специальные пробелы -> обычный пробел.
    "\u00a0": " ",  # неразрывный
    "\u202f": " ",  # узкий неразрывный
    "\u2009": " ",  # тонкий
    # Тире -> дефис.
    "‒": "-",
    "―": "-",
}

# Невидимые символы и маркеры списков: удаляются (раздел 7.5).
INVISIBLE_CHARS = frozenset({
    "\u200b",  # пробел нулевой ширины
    "\u00ad",  # мягкий перенос
    "\ufeff",  # метка порядка байтов
})
MARKER_CHARS = frozenset("■□◆▶★⚠ℹ")

# Символы, которые есть в cp1251 и сохраняются без замены (7.5).
PRESERVED = "—–…«»№•·±°§©®™€„“”‘’"

# Разметка Markdown: маркеры изображений, картинки, код, ссылки, жирный, курсив.
_IMAGE_MARKER_RE = re.compile(r"\[\[img:[^\s\]]*\]\]")
# Картинка `![подпись](адрес)`: в текст записи остаётся подпись.
_MD_IMAGE_RE = re.compile(r"!\[([^\]]*)\]\([^)]*\)")
_CODE_RE = re.compile(r"`([^`]*)`")
_LINK_RE = re.compile(r"\[([^\]]*)\]\([^)]*\)")
_BOLD_RE = re.compile(r"\*\*([^*]+)\*\*")
_ITALIC_RE = re.compile(r"\*([^*]+)\*")

# Многоточие для обрезки длинного текста (в cp1251 есть).
ELLIPSIS = "…"

# Предел длины записи по умолчанию (совпадает с [changes] max_text_length).
DEFAULT_MAX_TEXT_LENGTH = 1000


@dataclass(frozen=True)
class NormalizeResult:
    """Результат нормализации: текст и число заменённых/удалённых символов."""

    text: str
    replaced: int


def strip_markdown(text: str) -> str:
    """Удалить разметку Markdown, сохранив текст.

    Убираются маркеры `[[img:...]]`, обратные кавычки кода, звёздочки
    жирного и курсива; ссылки `[текст](адрес)` заменяются текстом, картинка
    `![подпись](адрес)` — подписью (без восклицательного знака).
    """
    text = _IMAGE_MARKER_RE.sub(" ", text)
    text = _MD_IMAGE_RE.sub(r"\1", text)
    text = _CODE_RE.sub(r"\1", text)
    text = _LINK_RE.sub(r"\1", text)
    text = _BOLD_RE.sub(r"\1", text)
    text = _ITALIC_RE.sub(r"\1", text)
    return text


def replace_chars(text: str) -> tuple[str, int]:
    """Заменить символы по таблице раздела 7.5; вернуть текст и счётчик.

    Замене подлежат символы из `REPLACEMENTS`; невидимые символы
    и маркеры списков удаляются. Каждый заменённый или удалённый
    символ увеличивает счётчик на единицу.
    """
    result: list[str] = []
    replaced = 0
    for char in text:
        if char in REPLACEMENTS:
            result.append(REPLACEMENTS[char])
            replaced += 1
        elif char in INVISIBLE_CHARS or char in MARKER_CHARS:
            replaced += 1
        else:
            result.append(char)
    return "".join(result), replaced


def drop_non_cp1251(text: str) -> tuple[str, int]:
    """Удалить символы, которых нет в cp1251; вернуть текст и их число.

    Итоговая проверка раздела 7.5: всё, что не кодируется в cp1251,
    удаляется (эмодзи и другие символы).
    """
    kept: list[str] = []
    dropped = 0
    for char in text:
        try:
            char.encode("cp1251")
        except UnicodeEncodeError:
            dropped += 1
        else:
            kept.append(char)
    return "".join(kept), dropped


def normalize_change_text(
    text: str | None, max_length: int = DEFAULT_MAX_TEXT_LENGTH
) -> NormalizeResult:
    """Привести текст записи к виду для столбца cp1251 (раздел 7.5).

    Порядок: удаление разметки Markdown, замена символов по таблице,
    переводы строк и повторные пробелы — в один пробел, удаление
    символов вне cp1251, обрезка до `max_length` с многоточием.
    Возвращается готовый текст и число заменённых или удалённых
    символов (`Replaced` в `doc_change_entry`).
    """
    stripped = strip_markdown(text or "")
    replaced_text, replaced = replace_chars(stripped)
    # Переводы строк — пробелы; повторные пробелы — в один.
    collapsed = re.sub(r"\s+", " ", replaced_text).strip()
    clean, dropped = drop_non_cp1251(collapsed)
    replaced += dropped
    # После удаления символов вне cp1251 пробелы могут сдвоиться —
    # приводим текст к виду ещё раз.
    clean = re.sub(r"\s+", " ", clean).strip()
    if max_length > 0 and len(clean) > max_length:
        clean = clean[: max_length - 1].rstrip() + ELLIPSIS
    return NormalizeResult(text=clean, replaced=replaced)


__all__ = [
    "DEFAULT_MAX_TEXT_LENGTH",
    "ELLIPSIS",
    "INVISIBLE_CHARS",
    "MARKER_CHARS",
    "PRESERVED",
    "REPLACEMENTS",
    "NormalizeResult",
    "drop_non_cp1251",
    "normalize_change_text",
    "replace_chars",
    "strip_markdown",
]
