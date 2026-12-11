"""Сквозные сценарии в реальном браузере (шаг 7.2, Playwright).

Запускаются только при переменной окружения PLAYWRIGHT_E2E=1 (в CI —
отдельная задача workflow tests.yml). Сервер приложения поднимается
на тестовой базе MySQL; браузер Chromium проверяет основные сценарии
раздела 10.3: выбор программы, создание статьи, предпросмотр, блок
изменений с подтверждением записей, поиск.
"""
from __future__ import annotations

import os
import re
import socket
import threading
import time

import pytest
from sqlalchemy import text

playwright = pytest.importorskip(
    "playwright.sync_api", reason="Playwright не установлен (PLAYWRIGHT_E2E=1)"
)

if not os.environ.get("PLAYWRIGHT_E2E"):
    pytest.skip("Сквозные тесты Playwright включаются переменной PLAYWRIGHT_E2E=1",
                allow_module_level=True)

from playwright.sync_api import expect  # noqa: E402

from tests.conftest import make_test_config  # noqa: E402


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture(scope="module")
def server_url(prepared_schema):
    """Запущенный сервер приложения на свободном порту."""
    from uvicorn import Config as UvicornConfig
    from uvicorn import Server

    cfg = make_test_config()
    port = _free_port()

    def serve() -> None:
        import app.db as app_db
        from app.server import create_app

        app_db.reset_engine(cfg)
        app = create_app(cfg)
        server = Server(UvicornConfig(app, host="127.0.0.1", port=port,
                                      log_level="error"))
        server.run()

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{port}/"
    for _ in range(60):
        try:
            import urllib.request

            with urllib.request.urlopen(url + "api/health", timeout=2) as resp:
                if resp.status == 200:
                    break
        except Exception:  # noqa: BLE001
            time.sleep(0.5)
    else:
        pytest.fail("Сервер не поднялся для сквозного теста")
    yield url
    # Движок закрывается фикстурой prepared_schema при выходе.


@pytest.mark.e2e
class TestEndToEnd:
    def test_create_article_with_changelog_and_search(self, prepared_schema, server_url, browser):
        """Сценарии 2 и 3 раздела 10.3: создание статьи, блок изменений,
        подтверждение записей, поиск по тексту."""
        page = browser.new_page()
        page.goto(server_url)

        # Выбор программы в списке; в названии option есть счётчик
        # статей, поэтому ищем по подстроке.
        page.get_by_role("button", name="Все программы ▾").click()
        page.get_by_role("option", name=re.compile("Редактор спецификаций")).click()

        # Создание статьи.
        page.get_by_role("button", name="Новая").click()
        dialog = page.locator(".dialog", has_text="Редактирование статьи")
        dialog.get_by_placeholder("spec_editor/overview").fill("e2e_check")
        # Поля без placeholder: первое — «Раздел», второе — «Заголовок».
        dialog.locator('input[type="text"]:not([placeholder])').nth(1).fill(
            "Сценарий сквозной проверки"
        )
        textarea = dialog.locator("textarea").first
        textarea.fill(
            "# Сценарий сквозной проверки\n\nТекст сценария.\n\n"
            "## История изменений (11.12.2026)\n\n- Добавлен сквозной сценарий"
        )
        dialog.get_by_role("button", name="Сохранить").click()

        # Диалог предлагаемых записей: запись из блока изменений.
        drafts = page.locator(".dialog", has_text="Предлагаемые изменения")
        expect(drafts).to_be_visible()
        expect(drafts).to_contain_text("Добавлен сквозной сценарий")
        drafts.get_by_role("button", name="Записать выбранные").click()

        # Статья появилась в дереве, строка записана в базу.
        tree = page.locator("nav")
        expect(tree).to_contain_text("Сценарий сквозной проверки")
        with prepared_schema.connect() as conn:
            row = conn.execute(
                text("SELECT `Text` FROM `programs_changes` WHERE `Text` LIKE :t"),
                {"t": "%сквозной сценарий%"},
            ).first()
        assert row is not None, "запись не попала в programs_changes"

        # Поиск по слову из текста находит статью.
        search = page.get_by_placeholder("Поиск по документации")
        search.fill("сквозной")
        expect(tree).to_contain_text("Сценарий сквозной проверки")
        page.close()
