"""Интеграционные тесты базы данных (шаг 7.1).

Дополнение к существующим интеграционным тестам (tests/test_db_integration.py,
tests/test_changes_api.py): одновременное сохранение одной статьи двумя
пользователями и запись специальных символов в столбец cp1251.

Критерии готовности шага 7.1:
- тесты проходят без ручных действий (CI на MySQL 8 и MariaDB 11.8);
- искажение кириллицы или потеря символа при записи падает тестом.
"""
from __future__ import annotations

import threading

import pytest
from fastapi.testclient import TestClient

from app import db as app_db
from app.server import create_app
from app.services import docs as docs_service
from tests.conftest import make_test_config

XRW = {"X-Requested-With": "XMLHttpRequest"}


@pytest.fixture
def make_client(prepared_schema):
    """Фабрика клиентов API, подключённых к тестовой базе."""
    cfg = make_test_config()
    app_db.reset_engine(cfg)
    created = []

    def factory() -> TestClient:
        client = TestClient(create_app(cfg), base_url="http://127.0.0.1")
        created.append(client)
        return client

    yield factory
    app_db.reset_engine(None)
    docs_service.on_doc_saved.clear()


def _create_doc(client: TestClient, title: str) -> dict:
    response = client.post("/api/docs", headers=XRW, json={
        "ProgramID": 1,
        "Kind": "user",
        "Section": "Редактор спецификаций",
        "Title": title,
        "Slug": "spec_editor/concurrent",
        "Content": f"# {title}\n\nИсходный текст.",
        "SortOrder": 0,
    })
    assert response.status_code == 200, response.text
    return response.json()


class TestConcurrentSave:
    """Одновременное сохранение одной статьи двумя пользователями (7.1)."""

    def test_two_users_one_winner_one_conflict(self, make_client):
        """Два сеанса сохраняют с одной исходной ревизией одновременно.

        Ожидается: ровно один ответ 200, второй — 409 с данными для
        сравнения версий; текст статьи совпадает с версией победителя;
        ревизии нумеруются подряд без дублей.
        """
        base_client = make_client()
        created = _create_doc(base_client, "Статья для конфликта")
        doc_id = created["ID"]
        base_rev = created["Revision"]["ID"]

        barrier = threading.Barrier(2, timeout=15)
        results: dict[str, object] = {}

        def save_as(title: str, content: str, key: str) -> None:
            client = make_client()
            payload = {
                "Kind": "user", "Section": "Редактор спецификаций",
                "Title": title, "Content": content, "SortOrder": 0,
                "BaseRevID": base_rev,
            }
            barrier.wait()
            response = client.put(f"/api/docs/{doc_id}", headers=XRW, json=payload)
            results[key] = {
                "status": response.status_code,
                "body": response.json(),
            }

        threads = [
            threading.Thread(target=save_as, args=("Правка А", "текст А", "A")),
            threading.Thread(target=save_as, args=("Правка Б", "текст Б", "B")),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)

        assert set(results) == {"A", "B"}
        statuses = sorted(r["status"] for r in results.values())
        assert statuses == [200, 409], results

        winner = next(r for r in results.values() if r["status"] == 200)
        loser = next(r for r in results.values() if r["status"] == 409)

        # Конфликт содержит версии для сравнения (шаг 3.7).
        conflict = loser["body"]["conflict"]
        assert conflict["current"]["RevNo"] == 2
        assert conflict["base"]["RevNo"] == 1
        assert conflict["current"]["Title"] == winner["body"]["Title"]

        # Текст статьи совпадает с версией победителя, дубликатов ревизий нет.
        card = base_client.get(f"/api/docs/{doc_id}").json()
        assert card["Title"] == winner["body"]["Title"]
        revisions = base_client.get(f"/api/docs/{doc_id}/revisions").json()["revisions"]
        assert [r["RevNo"] for r in revisions] == [2, 1]

        # Проигравший может сохранить поверх текущей версии (шаг 3.7).
        retry = make_client().put(f"/api/docs/{doc_id}", headers=XRW, json={
            "Kind": "user", "Section": "Редактор спецификаций",
            "Title": "Правка А", "Content": "текст А", "SortOrder": 0,
            "BaseRevID": conflict["current"]["ID"],
        })
        assert retry.status_code == 200, retry.text
        assert retry.json()["Revision"]["RevNo"] == 3

    def test_conflict_after_concurrent_save_keeps_loser_text(self, make_client):
        """409 не перезаписывает статью: текст победителя остаётся в базе."""
        base_client = make_client()
        created = _create_doc(base_client, "Статья для проверки текста")
        doc_id = created["ID"]
        base_rev = created["Revision"]["ID"]

        barrier = threading.Barrier(2, timeout=15)

        def save(title: str, content: str, out: dict) -> None:
            client = make_client()
            barrier.wait()
            response = client.put(f"/api/docs/{doc_id}", headers=XRW, json={
                "Kind": "user", "Section": "Редактор спецификаций",
                "Title": title, "Content": content, "SortOrder": 0,
                "BaseRevID": base_rev,
            })
            out["status"] = response.status_code
            out["body"] = response.json()
            out["content"] = content

        first: dict = {}
        second: dict = {}
        threads = [
            threading.Thread(target=save, args=("Победитель", "текст победителя", first)),
            threading.Thread(target=save, args=("Проигравший", "текст проигравшего", second)),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)

        # Победителем может оказаться любой из двух сеансов: имя —
        # только подпись потока, а не ожидаемый исход.
        winner = first if first["status"] == 200 else second
        loser = second if winner is first else first
        assert loser["status"] == 409

        card = base_client.get(f"/api/docs/{doc_id}").json()
        assert card["Content"] == winner["content"]
        assert loser["content"] not in card["Content"]


class TestSpecialCharacters:
    """Специальные символы в столбце cp1251 (критерий 7.1)."""

    def test_cp1251_symbols_roundtrip(self, prepared_schema):
        """Символы, имеющиеся в cp1251, записываются и читаются без потерь.

        Потеря символа при записи («?» на месте кириллицы или символа)
        делает тест падающим — требование шага 7.1. Символы × и ÷ в
        таблице cp1251 интерпретатора Python отсутствуют (pymysql не
        может их передать), поэтому на уровне приложения их заменяет
        нормализация шага 4.2; прямой запрос работает с остальными.
        """
        text = (
            "Обновлён расчёт: №5, погрешность ±0,5 %, диапазон 20…120 °C, "
            "курс «доллар», тире — длинное, параграф §, микрофарады µФ"
        )
        result = app_db.execute(
            "INSERT INTO `programs_changes` (`ProgramID`, `Text`, `Date`) "
            "VALUES (:pid, :text, NOW())",
            pid=1, text=text,
        )
        row = app_db.fetchone(
            "SELECT `Text` FROM `programs_changes` WHERE `ID` = :id",
            id=result.lastrowid,
        )
        assert row["Text"] == text, row["Text"]
        assert "?" not in row["Text"]
        row["Text"].encode("cp1251")  # кодируется без ошибок

    def test_cyrillic_title_and_section_roundtrip_through_api(self, make_client):
        """Кириллица в полях статьи проходит через API и базу без искажений."""
        client = make_client()
        title = "Настройка «Режим маркировки» №2"
        section = "Изделие «Опора МК-12»"
        created = client.post("/api/docs", headers=XRW, json={
            "ProgramID": 1,
            "Kind": "user",
            "Section": section,
            "Title": title,
            "Slug": "spec_editor/cyrillic",
            "Content": f"# {title}\n\nТаблица стилей: α ≤ 0,05; длина Ø 40 мм.",
            "SortOrder": 0,
        })
        assert created.status_code == 200, created.text
        card = client.get(f"/api/docs/{created.json()['ID']}").json()
        assert card["Title"] == title
        assert card["Section"] == section
        assert card["Content"].endswith("длина Ø 40 мм.")
        # Ø отсутствует в cp1251 — в таблицах приложения это utf8mb4, а
        # извлечение записей истории нормализует такие символы отдельно.
