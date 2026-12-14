"""Задачи GitHub (issues) в истории обновлений программы.

Репозиторий-источник отдаёт открытые и закрытые задачи
(`GET /repos/{owner}/{repo}/issues?state=all`); каждая задача
превращается в одну запись «Задача #N: заголовок» с датой закрытия
(для открытых — датой создания). Выбранные записи становятся
предложенными (Origin = issue, даты задач GitHub) и попадают в
историю после обычного подтверждения; повторная постановка той же
задачи не дублируется — записи ищутся по контрольной сумме текста.

Тело задачи не переносится: это обсуждение (отчёт об ошибке,
обсуждение), а не формулировка изменения; в диалоге выбора видны
номер, заголовок, состояние, метки и даты задачи.
"""
from __future__ import annotations

from datetime import datetime

from app.db import DatabaseError, _extract_code, fetchall
from app.services import changes as changes_service
from app.services.changes import ORIGIN_ISSUE, ChangeError

# Максимум задач, ставимых в очередь за один запрос (кнопка «Предложить»).
PROPOSE_LIMIT = 100

# Сообщение для базы, в которой перечисление Origin не обновлено
# (не хватило права ALTER при запуске сервера: коды 1264/1265 MySQL —
# «Data truncated for column 'Origin'» при вставке Origin = issue).
ENUM_MESSAGE = (
    "В таблице doc_change_entry нет значения issue перечисления Origin: "
    "база не обновлена при запуске сервера (обычно не хватило права ALTER). "
    "Попросите администратора базы выполнить:\n"
    "ALTER TABLE `doc_change_entry` MODIFY `Origin` "
    "ENUM('changelog','diff','manual','release','issue') NOT NULL DEFAULT 'diff';"
)


def issue_entry_text(issue: dict) -> str:
    """Текст записи истории для задачи: «Задача #N: заголовок»."""
    number = int(issue.get("number") or 0)
    title = str(issue.get("title") or "").strip()
    return f"Задача #{number}: {title}".strip()


def entry_date_of(issue: dict) -> str | None:
    """Дата записи: закрытие задачи; для открытой — дата создания."""
    closed = issue.get("closed_at") or ""
    created = issue.get("created_at") or ""
    return closed if str(closed).strip() else (created or None)


def known_hashes(program_id: int) -> set[str]:
    """Контрольные суммы записей, уже предложенных или записанных."""
    rows = fetchall(
        "SELECT `TextHash` FROM `doc_change_entry` WHERE `ProgramID` = :pid",
        pid=program_id,
    )
    return {row["TextHash"] for row in rows}


def propose_issues(program_id: int, entries: list[dict], user: str) -> dict:
    """Поставить выбранные задачи в очередь (pending).

    entries: [{"Text": "Задача #1: …", "Date": "2026-12-01T10:00:00Z"}] —
    дата задачи (закрытия или создания). Повторы (та же контрольная
    сумма) не ошибка: они пропускаются и считаются.
    """
    proposed, duplicates = 0, 0
    for item in entries[:PROPOSE_LIMIT]:
        text = str(item.get("Text") or "").strip()
        if not text:
            continue
        entry_date = _parse_date(item.get("Date"))
        record = changes_service.ChangeRecord(
            text=text, origin=ORIGIN_ISSUE, date=None, replaced=0,
        )
        if changes_service.text_hash(program_id, text) in known_hashes(program_id):
            duplicates += 1
            continue
        try:
            changes_service.propose_record(program_id, record, user, entry_date=entry_date)
            proposed += 1
        except DatabaseError as exc:
            code = _db_error_code(exc)
            if code in (1264, 1265):
                # перечисление Origin в базе без значения issue: понятное
                # сообщение вместо ошибки «Data truncated»
                raise ChangeError(ENUM_MESSAGE, status=500) from exc
            if code != 1062:
                raise
            # одновременная вставка того же текста: уникальный ключ
            duplicates += 1
    return {"proposed": proposed, "duplicates": duplicates}


def _db_error_code(exc: Exception) -> int | None:
    """Код MySQL из цепочки DatabaseError → SQLAlchemy → PyMySQL.

    DatabaseError от `execute` не несёт `.orig`: код ошибки ищется по
    цепочке причин (`__cause__`, `.orig`) до первого распознанного.
    """
    current: BaseException | None = exc
    for _ in range(4):
        code, _ = _extract_code(current)
        if code is not None:
            return code
        current = getattr(current, "__cause__", None) or getattr(current, "orig", None)
        if current is None:
            return None
    return None


def _parse_date(value) -> datetime | None:
    """ISO-дата GitHub (2026-12-01T10:00:00Z) или None."""
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


__all__ = ["entry_date_of", "issue_entry_text", "known_hashes", "propose_issues"]
