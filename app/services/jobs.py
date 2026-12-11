"""Фоновые задания приложения (шаг 5.4).

Импорт технической документации выполняется в фоне, чтобы большая
папка не блокировала интерфейс: `POST /api/sources/{id}/import`
возвращает идентификатор задания сразу, а ход выполнения читается
`GET /api/jobs/{job_id}` — число обработанных файлов, импортировано,
обновлено, пропущено и ошибки по каждому файлу.

Задания живут в памяти процесса: приложение локальное и однопользовательское,
при перезапуске сервера список заданий очищается (импорт можно запустить
заново — повторные файлы пропускаются по контрольной сумме).
"""
from __future__ import annotations

import threading
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable

# Хранение заданий: словарь под блокировкой (поток задания пишет,
# запросы API читают снапшот).
_jobs: dict[str, "Job"] = {}
_lock = threading.Lock()

# Сколько завершённых заданий хранится в памяти.
_KEEP_FINISHED = 50


@dataclass
class Job:
    """Задание: вид, состояние и счётчики выполнения."""

    id: str
    kind: str                     # например, "import"
    status: str = "running"       # running / done / error
    total: int = 0
    processed: int = 0
    imported: int = 0
    updated: int = 0
    skipped: int = 0
    errors: list[dict] = field(default_factory=list)
    warnings: list[dict] = field(default_factory=list)
    drafts_proposed: int = 0      # предложенные записи об обновлениях (5.6)
    started_at: datetime = field(default_factory=datetime.now)
    finished_at: datetime | None = None
    error: str | None = None

    def snapshot(self) -> dict:
        """Ответ GET /api/jobs/{id}: состояние на текущий момент."""
        return {
            "ID": self.id,
            "Kind": self.kind,
            "Status": self.status,
            "Total": self.total,
            "Processed": self.processed,
            "Imported": self.imported,
            "Updated": self.updated,
            "Skipped": self.skipped,
            "Errors": list(self.errors),
            "Warnings": list(self.warnings),
            "DraftsProposed": self.drafts_proposed,
            "StartedAt": self.started_at.isoformat(),
            "FinishedAt": self.finished_at.isoformat() if self.finished_at else None,
            "Error": self.error,
        }


def start_job(kind: str, run: Callable[["Job"], dict]) -> str:
    """Запустить задание в фоновом потоке и вернуть его идентификатор.

    `run(job)` выполняет работу, обновляя счётчики задания, и возвращает
    итог (он же сохраняется в задании через `finish_job`). Ошибка
    задания не поднимается наружу: она записывается в задание.
    """
    job = Job(id=uuid.uuid4().hex[:12], kind=kind)
    with _lock:
        _prune_finished()
        _jobs[job.id] = job

    def wrapper() -> None:
        try:
            summary = run(job) or {}
            finish_job(job, summary)
        except Exception as exc:  # noqa: BLE001 — ошибка задания показывается в итогах
            job.status = "error"
            job.error = str(exc)
            job.finished_at = datetime.now()

    threading.Thread(target=wrapper, daemon=True, name=f"job-{job.id}").start()
    return job.id


def finish_job(job: "Job", summary: dict) -> None:
    """Завершить задание успешно и перенести итог в счётчики."""
    job.imported = int(summary.get("imported", job.imported))
    job.updated = int(summary.get("updated", job.updated))
    job.skipped = int(summary.get("skipped", job.skipped))
    job.errors = list(summary.get("errors", job.errors))
    job.warnings = list(summary.get("warnings", job.warnings))
    job.drafts_proposed = int(summary.get("drafts_proposed", job.drafts_proposed))
    job.total = int(summary.get("total", job.total))
    job.status = "done"
    job.finished_at = datetime.now()


def get_job(job_id: str) -> "Job | None":
    """Задание по идентификатору."""
    with _lock:
        return _jobs.get(job_id)


def _prune_finished() -> None:
    """Держать не больше `_KEEP_FINISHED` завершённых заданий."""
    finished = [job for job in _jobs.values() if job.status != "running"]
    if len(finished) <= _KEEP_FINISHED:
        return
    for job in sorted(finished, key=lambda j: j.started_at)[: len(finished) - _KEEP_FINISHED]:
        _jobs.pop(job.id, None)


__all__ = ["Job", "get_job", "start_job"]
