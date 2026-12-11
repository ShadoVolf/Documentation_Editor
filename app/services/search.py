"""Полнотекстовый поиск по документации (шаг 10.1).

Все слова запроса должны встретиться в заголовке, разделе или тексте
статьи; если точного вхождения нет, для слов от шести букв допускается
совпадение по основе (слово без двух последних букв). Вхождение в
заголовок весит больше, чем в раздел, раздел — больше, чем в текст;
рядом с результатом показывается фрагмент текста с вхождением.
"""
from __future__ import annotations

import re

from app.db import fetchall
from app.services import markdown
from app.services.docs import KINDS

WORD_RE = re.compile(r"[0-9A-Za-zА-Яа-яЁё]+")

# Вес вхождения по месту: заголовок > раздел > текст.
WEIGHTS = {"title": 30, "section": 20, "text": 10}
SNIPPET_RADIUS = 70
MAX_WORDS = 10


class SearchError(Exception):
    """Ошибка поиска: `status` — код ответа API."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def _stem(word: str) -> str:
    """Основа слова: без двух последних букв (для слов от шести букв)."""
    return word[:-2] if len(word) >= 6 else word


def _same_basis(a: str, b: str) -> bool:
    """Одинаковые слова или (от шести букв) одинаковые основы."""
    if a == b:
        return True
    return len(a) >= 6 and len(b) >= 6 and _stem(a) == _stem(b)


def _words(query: str) -> list[str]:
    """Слова запроса (не больше десяти), в нижнем регистре."""
    return [word.lower() for word in WORD_RE.findall(query or "")][:MAX_WORDS]


def search(query: str, program_id: int | None = None, kind: str | None = None,
           limit: int = 30) -> list[dict]:
    """Найти статьи по запросу; результаты ранжированы по месту вхождения.

    program_id: больше 0 — статьи программы вместе с общими; 0 — только
    общие; None — все статьи. kind: user/tech; None — оба вида.
    """
    if kind is not None and kind not in KINDS:
        raise SearchError("Вид документации — tech или user.")
    words = _words(query)
    if not words:
        raise SearchError("Введите слово для поиска.")
    if program_id is not None and program_id < 0:
        raise SearchError("Программа указана неверно.")

    where, params = ["1 = 1"], {}
    if kind is not None:
        where.append("`Kind` = :kind")
        params["kind"] = kind
    if program_id is not None:
        if program_id > 0:
            where.append("(`ProgramID` = :pid OR `ProgramID` = 0)")
        else:
            where.append("`ProgramID` = 0")
        params["pid"] = program_id
    rows = fetchall(
        "SELECT `ID`, `ProgramID`, `Kind`, `Section`, `Title`, `Content` "
        f"FROM `documentation` WHERE {' AND '.join(where)}",
        **params,
    )

    results = []
    for row in rows:
        title_words = set(WORD_RE.findall((row["Title"] or "").lower()))
        section_words = set(WORD_RE.findall((row["Section"] or "").lower()))
        text = markdown.plain_blocks_text(
            markdown.parse(row["Content"] or ""))
        text_words = set(WORD_RE.findall(text.lower()))
        score = 0
        all_found = True
        for word in words:
            places = (("title", title_words), ("section", section_words),
                      ("text", text_words))
            found = False
            for place_name, place_words in places:
                if word in place_words:  # точное вхождение
                    score += WEIGHTS[place_name]
                    found = True
            if found:
                continue
            # точного вхождения нет — совпадение по основе (от шести букв)
            for place_name, place_words in places:
                if any(_same_basis(word, other) for other in place_words):
                    score += WEIGHTS[place_name] // 2
                    found = True
            if not found:
                all_found = False
                break
        if not all_found:
            continue
        results.append({
            "ID": row["ID"],
            "ProgramID": row["ProgramID"],
            "Kind": row["Kind"],
            "Section": row["Section"],
            "Title": row["Title"],
            "Snippet": _snippet(row["Content"] or "", words),
            "Score": score,
        })
    results.sort(key=lambda item: (-item["Score"], item["Title"]))
    return results[: max(1, min(limit, 100))]


def _snippet(content: str, words: list[str]) -> str:
    """Фрагмент текста без разметки вокруг первого вхождения слова."""
    text = markdown.plain_blocks_text(markdown.parse(content)).strip()
    lowered = text.lower()
    position = None
    for word in words:
        found = lowered.find(word)
        if found >= 0 and (position is None or found < position):
            position = found
        stem = _stem(word)
        if stem != word:
            found = lowered.find(stem)
            if found >= 0 and (position is None or found < position):
                position = found
    if position is None:
        return text[: 2 * SNIPPET_RADIUS].strip()
    start = max(0, position - SNIPPET_RADIUS)
    end = min(len(text), position + SNIPPET_RADIUS)
    prefix = "…" if start > 0 else ""
    suffix = "…" if end < len(text) else ""
    fragment = text[start:end].replace("\n", " ").strip()
    return f"{prefix}{fragment}{suffix}"


__all__ = ["SearchError", "search"]
