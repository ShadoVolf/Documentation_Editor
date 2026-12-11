"""Модульные тесты фоновых заданий (шаг 5.4) — без базы и сети.

Проверяются: запуск в потоке и идентификатор, снапшот состояния,
ошибка задания записывается в итог, ограничение хранилища завершённых
заданий.
"""
from __future__ import annotations

import time

import pytest

from app.services import jobs as jobs_service

pytestmark = pytest.mark.no_db


def _wait_done(job_id: str, attempts: int = 100) -> dict:
    for _ in range(attempts):
        job = jobs_service.get_job(job_id)
        if job is not None and job.status != "running":
            return job.snapshot()
        time.sleep(0.01)
    pytest.fail("Задание не завершилось")


class TestJobs:
    def test_start_and_finish(self):
        """Задание выполняется в фоне, итог переносится в счётчики."""

        def run(job):
            job.processed = 2
            job.total = 2
            return {"imported": 2, "updated": 0, "skipped": 0, "errors": [], "total": 2}

        job_id = jobs_service.start_job("import", run)
        snapshot = _wait_done(job_id)
        assert snapshot["Status"] == "done"
        assert snapshot["Imported"] == 2 and snapshot["Total"] == 2
        assert snapshot["FinishedAt"] is not None
        assert jobs_service.get_job(job_id) is not None

    def test_error_recorded(self):
        """Исключение задания не поднимается наружу — записывается в итог."""

        def run(_job):
            raise RuntimeError("сеть недоступна")

        job_id = jobs_service.start_job("import", run)
        snapshot = _wait_done(job_id)
        assert snapshot["Status"] == "error"
        assert "сеть недоступна" in snapshot["Error"]
        assert snapshot["FinishedAt"] is not None

    def test_unknown_job(self):
        assert jobs_service.get_job("no-such") is None

    def test_finished_jobs_pruned(self):
        """Хранится не больше _KEEP_FINISHED завершённых заданий."""
        jobs_service._jobs.clear()
        for _ in range(jobs_service._KEEP_FINISHED + 5):
            jobs_service.start_job("import", lambda _job: {})
        # дождаться завершения всех потоков
        deadline = time.time() + 5
        while time.time() < deadline:
            running = [job for job in jobs_service._jobs.values() if job.status == "running"]
            if not running:
                break
            time.sleep(0.01)
        jobs_service.start_job("import", lambda _job: {})  # запуск вызывает чистку
        deadline = time.time() + 5
        while time.time() < deadline:
            running = [job for job in jobs_service._jobs.values() if job.status == "running"]
            if not running:
                break
            time.sleep(0.01)
        assert len(jobs_service._jobs) <= jobs_service._KEEP_FINISHED + 1
        jobs_service._jobs.clear()
