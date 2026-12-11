"""Описания релизов GitHub в истории обновлений программы (шаг 9.4).

Описание релиза разбирается на записи: непустые строки без маркеров
списка; заголовок становится приставкой «Заголовок: » к последующим
строкам, общие заголовки («What's Changed», «Изменения») пропускаются;
каждая запись начинается с «Версия {тег}: ». Выбранные записи становятся
предложенными (Origin = release, дата — дата публикации релиза) и
попадают в историю после обычного подтверждения.
"""
from __future__ import annotations

import re
from datetime import datetime

from app.db import DatabaseError, fetchall
from app.services import changes as changes_service
from app.services.changes import ChangeRecord

# Общие заголовки описаний релизов: сами по себе записи не дают.
SKIP_HEADINGS = {
    "what's changed", "what changed", "изменения", "изменено", "новое",
    "новое в версии", "changelog", "changes", "полный список изменений",
}
_HEADING_RE = re.compile(r"^#{1,6}\s+(.+?)\s*#*\s*$")
_BOLD_RE = re.compile(r"^\*\*(.+?)\*\*\s*[:]?\s*$")
_LIST_RE = re.compile(r"^([-*+]|\d+[.)])\s+(.+?)\s*$")


def parse_release(tag: str, body: str) -> list[str]:
    """Разобрать описание релиза в записи истории программы."""
    prefix = ""
    in_code = False
    entries: list[str] = []
    for raw_line in (body or "").split("\n"):
        line = raw_line.strip()
        if line.startswith("```"):
            in_code = not in_code
            continue
        if not line or in_code:
            continue
        heading = _HEADING_RE.match(line) or _BOLD_RE.match(line)
        if heading:
            title = heading.group(1).strip().rstrip(":").strip("*").strip()
            prefix = "" if title.lower() in SKIP_HEADINGS else f"{title}: "
            continue
        item = _LIST_RE.match(line)
        text = (item.group(2) if item else line).strip()
        if not text:
            continue
        entries.append(f"Версия {tag}: {prefix}{text}")
    return entries


def known_hashes(program_id: int) -> set[str]:
    """Контрольные суммы записей, уже предложенных или записанных."""
    rows = fetchall(
        "SELECT `TextHash` FROM `doc_change_entry` WHERE `ProgramID` = :pid",
        pid=program_id,
    )
    return {row["TextHash"] for row in rows}


def propose_entries(program_id: int, entries: list[dict], user: str) -> dict:
    """Поставить выбранные записи релизов в очередь (pending).

    entries: [{"Text": "...", "Date": "2026-11-30T12:00:00"}] — записи с
    датой публикации релиза. Повторы (та же контрольная сумма) не
    ошибка: они пропускаются и считаются.
    """
    proposed, duplicates = 0, 0
    for item in entries[:100]:
        text = str(item.get("Text") or "").strip()
        if not text:
            continue
        released = item.get("Date")
        if isinstance(released, str) and released:
            try:
                released = datetime.fromisoformat(released.replace("Z", "+00:00"))
            except ValueError:
                released = None
        else:
            released = None
        record = ChangeRecord(
            text=text, origin=changes_service.ORIGIN_RELEASE,
            date=None, replaced=0,
        )
        if changes_service.text_hash(program_id, text) in known_hashes(program_id):
            duplicates += 1
            continue
        try:
            changes_service.propose_record(program_id, record, user, entry_date=released)
            proposed += 1
        except DatabaseError:
            # одновременная вставка того же текста: уникальный ключ
            duplicates += 1
    return {"proposed": proposed, "duplicates": duplicates}


__all__ = ["known_hashes", "parse_release", "propose_entries"]
