"""Тесты нормализации текста записи для cp1251 (шаг 4.2).

Критерии готовности шага:

* любой входной текст после нормализации кодируется в cp1251 без ошибок
  (проверяется утверждением в каждом тесте);
* пример «Добавлен быстрый режим → расчёт (≥ 2 ГГц) ✓» даёт текст
  «Добавлен быстрый режим -> расчёт (>= 2 ГГц) +»;
* в записи нет разметки Markdown, текст остаётся читаемым.
"""
from __future__ import annotations

import pytest

from app.services.normalize import (
    DEFAULT_MAX_TEXT_LENGTH,
    ELLIPSIS,
    MARKER_CHARS,
    PRESERVED,
    REPLACEMENTS,
    normalize_change_text,
)

pytestmark = pytest.mark.no_db


def assert_cp1251(text: str) -> None:
    """Критерий шага 4.2: результат кодируется в cp1251 без ошибок."""
    text.encode("cp1251")  # UnicodeEncodeError уронит тест


class TestReplacementTable:
    """Таблица замен по разделу 7.5 плана — целиком."""

    def test_full_replacement_table(self):
        cases = {
            "→": "->", "←": "<-", "↑": "^", "↓": "v", "↔": "<->", "⇒": "=>",
            "≥": ">=", "≤": "<=", "≠": "!=", "≈": "~",
            "×": "x", "÷": "/",
            "²": "^2", "³": "^3", "¼": "1/4", "½": "1/2",
            "✓": "+", "✔": "+",
            "☐": "[ ]", "☑": "[x]",
            "\u03bc": "\u00b5",  # мю -> знак микро
            "π": "pi", "λ": "lambda", "Ω": "Ом", "Δ": "дельта",
            "α": "alfa", "β": "beta",
            "∞": "inf", "√": "sqrt", "∑": "sum",
            "′": "'", "″": '"',
            "\u00a0": " ", "\u202f": " ", "\u2009": " ",
            "‒": "-", "―": "-",
        }
        assert cases == REPLACEMENTS, "таблица замен должна совпадать с разделом 7.5 плана"
        for source, expected in cases.items():
            result = normalize_change_text(f"а{source}б")
            assert_cp1251(result.text)
            assert result.text == f"а{expected}б", source
            assert result.replaced == 1, source

    def test_invisible_chars_removed(self):
        result = normalize_change_text("а\u200bб\u00adв\ufeffг")
        assert result.text == "абвг"
        assert result.replaced == 3

    def test_marker_chars_removed(self):
        for marker in MARKER_CHARS:
            result = normalize_change_text(f"{marker} Пункт списка")
            assert_cp1251(result.text)
            assert result.text == "Пункт списка", marker
            assert result.replaced == 1, marker

    def test_mu_replaced_by_micro_sign(self):
        """Мю (U+03BC) заменяется знаком микро (U+00B5) — он в cp1251 есть."""
        result = normalize_change_text("100 мкФ = 100 μФ")
        assert result.text == "100 мкФ = 100 µФ"
        assert result.replaced == 1
        assert "µ" in result.text and "µ".encode("cp1251")

    def test_preserved_chars_stay(self):
        """Символы, которые есть в cp1251, сохраняются без замены."""
        for char in PRESERVED:
            result = normalize_change_text(f"Слово {char} слово")
            assert_cp1251(result.text)
            assert result.text == f"Слово {char} слово", char
            assert result.replaced == 0, char


class TestMarkdownStripping:
    """Разметка Markdown удаляется, текст остаётся читаемым."""

    def test_bold_italic_code(self):
        result = normalize_change_text("**Жирный** и *курсив*, `код` остался текстом")
        assert result.text == "Жирный и курсив, код остался текстом"
        assert result.replaced == 0

    def test_link_keeps_text(self):
        result = normalize_change_text("См. [документацию](https://example.com/docs) программы")
        assert result.text == "См. документацию программы"

    def test_image_keeps_caption(self):
        """Картинка заменяется подписью — без восклицательного знака (этап 8)."""
        result = normalize_change_text("См. ![Схема](images/schema.png) и [документацию](https://x.y)")
        assert result.text == "См. Схема и документацию"
        assert result.replaced == 0

    def test_image_marker_removed(self):
        result = normalize_change_text("Скриншот [[img:overview_new]] готов")
        assert result.text == "Скриншот готов"
        assert result.replaced == 0  # маркер разметки, не заменённый символ

    def test_newlines_become_spaces(self):
        result = normalize_change_text("Первая строка\nвторая строка\r\nтретья")
        assert result.text == "Первая строка вторая строка третья"
        assert result.replaced == 0  # перевод строки — не замена символа

    def test_repeated_spaces_collapsed(self):
        result = normalize_change_text("Слово   и   ещё  слово")
        assert result.text == "Слово и ещё слово"

    def test_example_from_plan(self):
        """Пример критерия шага 4.2 (он же образец 02 из change-format)."""
        result = normalize_change_text("Добавлен быстрый режим расчёта → кнопка «Быстро» (≥ 2 ГГц) ✓")
        assert_cp1251(result.text)
        assert result.text == "Добавлен быстрый режим расчёта -> кнопка «Быстро» (>= 2 ГГц) +"
        assert result.replaced == 3  # стрелка, знак ≥, галочка


class TestNonCp1251:
    """Итоговая проверка: символы вне cp1251 удаляются, их число возвращается."""

    def test_emoji_removed_with_count(self):
        result = normalize_change_text("Добавлен экспорт 🚀 в Excel")
        assert result.text == "Добавлен экспорт в Excel"
        assert result.replaced == 1

    def test_emoji_only_text_becomes_empty(self):
        """Текст без единого символа из cp1251 (только эмодзи)."""
        result = normalize_change_text("🚀✨🎉🤖")
        assert result.text == ""
        assert result.replaced == 4
        assert_cp1251(result.text)

    def test_count_includes_table_replacements_and_drops(self):
        result = normalize_change_text("α → β 🚀")
        assert result.text == "alfa -> beta"
        assert result.replaced == 4  # α, →, β по таблице и один эмодзи

    def test_mixed_text_still_encodable(self):
        result = normalize_change_text("Ω ≈ ∞ × ÷ ² ³ π Δ ™ € — « » … № ⚠ 💡")
        assert_cp1251(result.text)
        assert result.text == "Ом ~ inf x / ^2 ^3 pi дельта ™ € — « » … №"


class TestLengthLimit:
    """Ограничение длины записи (по умолчанию 1000) с многоточием."""

    def test_long_text_truncated_with_ellipsis(self):
        result = normalize_change_text("а" * 1500)
        assert len(result.text) == DEFAULT_MAX_TEXT_LENGTH
        assert result.text.endswith(ELLIPSIS)
        assert_cp1251(result.text)

    def test_custom_max_length(self):
        result = normalize_change_text("слово " * 10, max_length=20)
        assert len(result.text) == 20
        assert result.text.endswith(ELLIPSIS)

    def test_text_at_limit_untouched(self):
        text = "а" * DEFAULT_MAX_TEXT_LENGTH
        result = normalize_change_text(text)
        assert result.text == text
        assert result.replaced == 0

    def test_truncation_keeps_normalization(self):
        """Обрезка не ломает кодируемость: многоточие тоже в cp1251."""
        result = normalize_change_text("π" * 2000)
        assert_cp1251(result.text)
        assert len(result.text) == DEFAULT_MAX_TEXT_LENGTH


class TestEdgeCases:
    def test_empty_and_none(self):
        assert normalize_change_text("").text == ""
        assert normalize_change_text(None).text == ""
        assert normalize_change_text("   ").text == ""

    def test_plain_cyrillic_untouched(self):
        text = "Исправлена ошибка сохранения поля Примечание"
        result = normalize_change_text(text)
        assert result.text == text
        assert result.replaced == 0

    def test_result_always_cp1251_for_github_markdown(self):
        """Обычный Markdown из GitHub (шаг 4.2) после нормализации
        кодируется в cp1251 целиком."""
        sample = (
            "# Заголовок\n\n- пункт с **жирным** и `кодом`\n"
            "- ссылка [текст](https://example.com)\n"
            "- стрелка →, мю μ, галочка ✓ и эмодзи 🎉\n"
            "- [[img:screenshot_1]]\n"
        )
        result = normalize_change_text(sample)
        assert_cp1251(result.text)
        assert "**" not in result.text and "`" not in result.text
        assert "[[" not in result.text and "]]" not in result.text
        assert "→" not in result.text and "🎉" not in result.text
        assert result.text == (
            "# Заголовок - пункт с жирным и кодом - ссылка текст "
            "- стрелка ->, мю \u00b5, галочка + и эмодзи -"
        )
        # Маркеры заголовков (#) остаются текстом: в записи истории их не
        # бывает — извлечение записей отрезает заголовки (app/services/changes.py).
