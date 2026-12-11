"""Интеграционные тесты API истории изменений и очереди записей (4.1, 4.5).

Выполняются на тестовой базе (CI: MySQL 8). Критерии готовности шагов:

4.1 — существующие записи истории отображаются без искажений кириллицы;
       запись, добавленная вручную, появляется в `programs_changes`
       с заполненными ProgramID и Date; правка и удаление записи,
       созданной вне редактора, получают 403.
4.5 — одна и та же запись не попадает в `programs_changes` дважды;
       у новых записей заполнены ProgramID и Date; в тексте нет
       знаков «?» вместо стрелок; сбой между двумя шагами записи
       устраняется повторной попыткой; отклонённый текст повторно
       не предлагается; несколько записей утверждаются за один запрос.

Каждая созданная статья программы даёт черновик «Добавлена статья…»
(правило «создана новая статья», раздел 7.4), поэтому черновики
в тестах выбираются по тексту, а не по позиции.
"""
from __future__ import annotations

from datetime import date

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text as sql_text

from app import db as app_db
from app.config import Config
from app.server import create_app
from app.services import changes as changes_service
from tests.conftest import make_test_config, seed_changes, seed_programs

XRW = {"X-Requested-With": "XMLHttpRequest"}

ARTICLE_DRAFT = "Добавлена статья «Статья»"
ITEM_TEXT = "Добавлен быстрый режим расчёта"
CHANGELOG_CONTENT = (
    "# Статья\n\nПервый абзац.\n\n"
    "## История изменений\n\n### Версия 1.4 (02.12.2026)\n\n"
    f"- {ITEM_TEXT}\n"
)


@pytest.fixture
def client(prepared_schema):
    cfg = make_test_config()
    app_db.reset_engine(cfg)
    changes_service.set_config(cfg)
    try:
        yield TestClient(create_app(cfg), base_url="http://127.0.0.1")
    finally:
        app_db.reset_engine(None)
        changes_service.set_config(None)


@pytest.fixture
def program_id(prepared_schema) -> int:
    return seed_programs(
        prepared_schema, [{"name": "Спецификации", "file": None, "note": None}]
    )[0]


def seed_history_with_dates(engine, pid: int, rows: list[tuple[str, str]]) -> list[int]:
    """Записи истории с явными датами (как созданные вне редактора)."""
    ids = []
    with engine.connect() as conn:
        for entry, day in rows:
            result = conn.execute(
                sql_text(
                    "INSERT INTO `programs_changes` (`ProgramID`, `Text`, `Date`) "
                    "VALUES (:pid, :text, :day)"
                ),
                {"pid": pid, "text": entry, "day": day},
            )
            ids.append(result.lastrowid)
        conn.commit()
    return ids


def create_doc(client, pid: int, *, content: str, title: str = "Статья", slug: str = "doc"):
    response = client.post("/api/docs", headers=XRW, json={
        "ProgramID": pid, "Kind": "user", "Section": "Обзор",
        "Title": title, "Slug": slug, "Content": content,
    })
    assert response.status_code == 200, response.text
    return response.json()


def save_doc(client, doc_id: int, content: str, *, title: str = "Статья"):
    current = client.get(f"/api/docs/{doc_id}").json()["Revision"]["ID"]
    response = client.put(f"/api/docs/{doc_id}", headers=XRW, json={
        "Kind": "user", "Section": "Обзор", "Title": title,
        "Content": content, "SortOrder": 0, "BaseRevID": current,
    })
    assert response.status_code == 200, response.text
    return response.json()


def drafts_of(client, program_id: int) -> list[dict]:
    return client.get(f"/api/programs/{program_id}/change-drafts").json()["drafts"]


def draft_by_text(client, program_id: int, text: str) -> dict:
    return next(d for d in drafts_of(client, program_id) if d["Text"] == text)


def history_texts(program_id: int) -> list[str]:
    rows = app_db.fetchall(
        "SELECT `Text` FROM `programs_changes` WHERE `ProgramID` = :pid ORDER BY `ID`",
        pid=program_id,
    )
    return [row["Text"] for row in rows]


# ----------------------------------------------------------------------
# Шаг 4.1: API истории программы
# ----------------------------------------------------------------------
class TestHistoryApi:
    def test_list_order_and_cyrillic(self, client, prepared_schema, program_id):
        """Существующие записи читаются без искажений, от новых к старым."""
        seed_history_with_dates(prepared_schema, program_id, [
            ("Добавлен экспорт спецификации в Excel", "2026-11-18 10:00:00"),
            ("Обновлён алгоритм совмещения протоколов", "2026-12-02 12:00:00"),
        ])
        changes = client.get(f"/api/programs/{program_id}/changes").json()["changes"]
        assert [c["Text"] for c in changes] == [
            "Обновлён алгоритм совмещения протоколов",
            "Добавлен экспорт спецификации в Excel",
        ]
        assert all(c["CanEdit"] is False for c in changes)
        assert changes[0]["Date"].startswith("2026-12-02")

    def test_empty_text_and_date_handled(self, client, prepared_schema, program_id):
        """Существующие записи с пустым Text и пустым Date не ломают список."""
        seed_history_with_dates(prepared_schema, program_id, [("текст", "2026-12-02")])
        with prepared_schema.connect() as conn:
            conn.execute(
                sql_text(
                    "INSERT INTO `programs_changes` (`ProgramID`, `Text`, `Date`) "
                    "VALUES (:pid, NULL, NULL)"
                ),
                {"pid": program_id},
            )
            conn.commit()
        changes = client.get(f"/api/programs/{program_id}/changes").json()["changes"]
        empty = [c for c in changes if c["Text"] == ""]
        assert len(empty) == 1 and empty[0]["Date"] is None

    def test_unknown_program_404(self, client):
        assert client.get("/api/programs/999/changes").status_code == 404
        assert client.get("/api/programs/999/change-drafts").status_code == 404

    def test_manual_add_fills_program_and_date(self, client, program_id):
        """Ручная запись появляется с заполненными ProgramID и Date."""
        response = client.post(
            f"/api/programs/{program_id}/changes",
            headers=XRW, json={"Text": "Добавлен быстрый режим → расчёт"},
        )
        assert response.status_code == 200, response.text
        change_id = response.json()["ChangeID"]
        row = app_db.fetchone(
            "SELECT `ProgramID`, `Text`, `Date` FROM `programs_changes` WHERE `ID` = :id",
            id=change_id,
        )
        assert row["ProgramID"] == program_id
        assert row["Text"] == "Добавлен быстрый режим -> расчёт"
        assert row["Date"] is not None
        listed = client.get(f"/api/programs/{program_id}/changes").json()["changes"]
        assert listed[0]["CanEdit"] is True

    def test_manual_add_duplicate_409(self, client, program_id):
        client.post(f"/api/programs/{program_id}/changes", headers=XRW,
                    json={"Text": "Добавлен экспорт"})
        response = client.post(f"/api/programs/{program_id}/changes", headers=XRW,
                               json={"Text": "Добавлен экспорт"})
        assert response.status_code == 409

    def test_manual_add_empty_after_normalization_400(self, client, program_id):
        response = client.post(f"/api/programs/{program_id}/changes", headers=XRW,
                               json={"Text": "🚀✨"})
        assert response.status_code == 400

    def test_no_question_marks_instead_of_symbols(self, client, program_id):
        """В тексте записей нет знаков «?» вместо стрелок (критерий 4.5)."""
        client.post(f"/api/programs/{program_id}/changes", headers=XRW,
                    json={"Text": "Добавлен режим → (≥ 2 ГГц) ✓ и мю μ"})
        changes = client.get(f"/api/programs/{program_id}/changes").json()["changes"]
        assert changes[0]["Text"] == "Добавлен режим -> (>= 2 ГГц) + и мю µ"
        assert "?" not in changes[0]["Text"]

    def test_edit_editor_record_keeps_date(self, client, program_id):
        created = client.post(
            f"/api/programs/{program_id}/changes", headers=XRW,
            json={"Text": "Первоначальный текст"},
        ).json()["ChangeID"]
        before = app_db.fetchone(
            "SELECT `Date` FROM `programs_changes` WHERE `ID` = :id", id=created
        )
        response = client.put(f"/api/changes/{created}", headers=XRW,
                              json={"Text": "Исправленный текст"})
        assert response.status_code == 200
        after = app_db.fetchone(
            "SELECT `Text`, `Date` FROM `programs_changes` WHERE `ID` = :id", id=created
        )
        assert after["Text"] == "Исправленный текст"
        assert after["Date"] == before["Date"]  # Date = Date: дата не перезаписана

    def test_edit_record_created_outside_editor_403(self, client, prepared_schema, program_id):
        """Правка записи, созданной вне редактора, — 403 (критерий 4.1)."""
        change_id = seed_changes(prepared_schema, program_id, ["Запись модуля"])[0]
        assert client.put(
            f"/api/changes/{change_id}", headers=XRW, json={"Text": "новый текст"}
        ).status_code == 403

    def test_delete_record_created_outside_editor_403(self, client, prepared_schema, program_id):
        change_id = seed_changes(prepared_schema, program_id, ["Запись модуля"])[0]
        assert client.delete(
            f"/api/changes/{change_id}", headers=XRW
        ).status_code == 403
        row = app_db.fetchone(
            "SELECT `Text` FROM `programs_changes` WHERE `ID` = :id", id=change_id
        )
        assert row["Text"] == "Запись модуля"

    def test_delete_editor_record(self, client, program_id):
        created = client.post(f"/api/programs/{program_id}/changes", headers=XRW,
                              json={"Text": "Временная запись"}).json()["ChangeID"]
        assert client.delete(f"/api/changes/{created}", headers=XRW).status_code == 200
        assert client.get(f"/api/programs/{program_id}/changes").json()["changes"] == []

    def test_edit_missing_record_404(self, client):
        assert client.put("/api/changes/999", headers=XRW,
                          json={"Text": "x"}).status_code == 404
        assert client.delete("/api/changes/999", headers=XRW).status_code == 404


# ----------------------------------------------------------------------
# Шаги 4.3–4.5: очередь записей при сохранении статьи
# ----------------------------------------------------------------------
class TestDraftsFromSave:
    def test_save_with_changelog_creates_pending_draft(self, client, program_id):
        doc = create_doc(client, program_id, content="# Статья\n\nПервый абзац.\n")
        save_doc(client, doc["ID"], CHANGELOG_CONTENT)
        draft = draft_by_text(client, program_id, ITEM_TEXT)
        assert draft["Origin"] == "changelog"
        assert draft["Date"] == "2026-12-02"  # дата из подзаголовка версии
        assert draft["DocTitle"] == "Статья"
        assert draft["DocID"] == doc["ID"]
        # черновик статьи из момента создания тоже ждёт решения
        assert draft_by_text(client, program_id, ARTICLE_DRAFT)["Origin"] == "diff"

    def test_new_article_creates_drafts(self, client, program_id):
        create_doc(client, program_id, content=CHANGELOG_CONTENT)
        assert len(drafts_of(client, program_id)) == 2

    def test_resave_without_changes_no_new_drafts(self, client, program_id):
        """Критерий 4.3: повторное сохранение без изменений блока — пусто."""
        doc = create_doc(client, program_id, content="# Статья\n\nПервый абзац.\n")
        save_doc(client, doc["ID"], CHANGELOG_CONTENT)
        texts = [d["Text"] for d in drafts_of(client, program_id)]
        save_doc(client, doc["ID"], CHANGELOG_CONTENT)  # без изменений
        assert [d["Text"] for d in drafts_of(client, program_id)] == texts
        assert len(texts) == 2

    def test_rejected_text_not_reproposed(self, client, program_id):
        """Критерий 4.5: отклонённый текст повторно не предлагается."""
        doc = create_doc(client, program_id, content="# Статья\n\nПервый абзац.\n")
        save_doc(client, doc["ID"], CHANGELOG_CONTENT)
        draft_id = draft_by_text(client, program_id, ITEM_TEXT)["ID"]
        assert client.post(
            f"/api/change-drafts/{draft_id}/reject", headers=XRW
        ).status_code == 200
        save_doc(client, doc["ID"], CHANGELOG_CONTENT + "- лишний пункт\n")
        texts = [d["Text"] for d in drafts_of(client, program_id)]
        assert "лишний пункт" in texts
        assert ITEM_TEXT not in texts  # отклонённое не вернулось

    def test_general_doc_no_drafts(self, client, program_id):
        """Общие статьи (ProgramID = 0) записей не дают (раздел 7.1)."""
        create_doc(client, 0, content=CHANGELOG_CONTENT, slug="general")
        assert drafts_of(client, program_id) == []
        assert app_db.fetchall("SELECT `ID` FROM `doc_change_entry`") == []

    def test_draft_shows_replaced_warning(self, client, program_id):
        """Предупреждение о заменах: Replaced > 0 для символов вне cp1251."""
        doc = create_doc(client, program_id, content="# Статья\n\nАбзац.\n")
        save_doc(
            client, doc["ID"],
            "# Статья\n\nАбзац.\n\n## Изменения\n\n- Режим → (≥ 2 ГГц) ✓\n",
        )
        draft = draft_by_text(client, program_id, "Режим -> (>= 2 ГГц) +")
        assert draft["Replaced"] == 3


# ----------------------------------------------------------------------
# Утверждение, отклонение, правка черновиков
# ----------------------------------------------------------------------
class TestApproveFlow:
    def make_draft(self, client, program_id) -> dict:
        doc = create_doc(client, program_id, content="# Статья\n\nПервый абзац.\n")
        save_doc(client, doc["ID"], CHANGELOG_CONTENT)
        return draft_by_text(client, program_id, ITEM_TEXT)

    def test_approve_fills_program_and_date(self, client, program_id):
        draft = self.make_draft(client, program_id)
        response = client.post(f"/api/change-drafts/{draft['ID']}/approve", headers=XRW)
        assert response.status_code == 200
        row = app_db.fetchone(
            "SELECT `ProgramID`, `Text`, `Date` FROM `programs_changes` "
            "WHERE `ID` = :id",
            id=response.json()["ChangeID"],
        )
        assert row["ProgramID"] == program_id
        assert row["Text"] == ITEM_TEXT
        # дата из подзаголовка блока (TIMESTAMP читается как datetime)
        assert row["Date"].date() == date(2026, 12, 2)

    def test_approve_twice_single_row(self, client, program_id):
        """Критерий 4.5: одна и та же запись не попадает в историю дважды."""
        draft = self.make_draft(client, program_id)
        first = client.post(f"/api/change-drafts/{draft['ID']}/approve", headers=XRW).json()
        second = client.post(f"/api/change-drafts/{draft['ID']}/approve", headers=XRW).json()
        assert second["ChangeID"] == first["ChangeID"]
        assert history_texts(program_id) == [ITEM_TEXT]

    def test_crash_between_steps_recovered_by_retry(self, client, program_id, monkeypatch):
        """Сбой между вставкой истории и обновлением очереди (раздел 7.7)."""
        draft = self.make_draft(client, program_id)

        def broken_mark(entry_id, change_id, user):
            raise app_db.DatabaseError("сбой после вставки строки истории")

        monkeypatch.setattr(changes_service, "_mark_approved", broken_mark)
        with pytest.raises(app_db.DatabaseError):
            changes_service.approve_entry(draft["ID"], "Тест")
        # строка истории уже вставлена, запись осталась в pending
        assert history_texts(program_id) == [ITEM_TEXT]
        assert changes_service.get_entry(draft["ID"])["Status"] == "pending"

        monkeypatch.undo()  # повторная попытка
        result = changes_service.approve_entry(draft["ID"], "Тест")
        assert history_texts(program_id) == [ITEM_TEXT]  # дубль не создан
        entry = changes_service.get_entry(draft["ID"])
        assert entry["Status"] == "approved"
        assert entry["ChangeID"] == result["ChangeID"]

    def test_approve_links_existing_history_row(self, client, prepared_schema, program_id):
        """Правило 2 раздела 7.6: существующий текст связывается, не дублируется.

        Запись уже предложена, когда такая же строка появилась в истории
        (добавлена вручную вне редактора): подтверждение связывает её."""
        draft = self.make_draft(client, program_id)
        seeded = seed_history_with_dates(prepared_schema, program_id, [
            (ITEM_TEXT, "2026-10-01 09:00:00"),
        ])[0]
        response = client.post(f"/api/change-drafts/{draft['ID']}/approve", headers=XRW)
        assert response.json()["ChangeID"] == seeded
        assert history_texts(program_id) == [ITEM_TEXT]

    def test_edit_draft_before_approve(self, client, program_id):
        """Пользователь может исправить текст записи до записи в базу."""
        draft = self.make_draft(client, program_id)
        response = client.put(
            f"/api/change-drafts/{draft['ID']}", headers=XRW,
            json={"Text": "Добавлен быстрый режим кнопкой «Быстро»"},
        )
        assert response.status_code == 200
        change_id = client.post(
            f"/api/change-drafts/{draft['ID']}/approve", headers=XRW
        ).json()["ChangeID"]
        row = app_db.fetchone(
            "SELECT `Text`, `Date` FROM `programs_changes` WHERE `ID` = :id",
            id=change_id,
        )
        assert row["Text"] == "Добавлен быстрый режим кнопкой «Быстро»"
        # блок одной версии: дата определяется даже для изменённого текста
        assert row["Date"].date() == date(2026, 12, 2)

    def test_edit_draft_duplicate_409(self, client, program_id):
        doc = create_doc(client, program_id, content="# Статья\n\nПервый абзац.\n")
        save_doc(client, doc["ID"], CHANGELOG_CONTENT)
        save_doc(client, doc["ID"], CHANGELOG_CONTENT + "- второй пункт\n")
        response = client.put(
            f"/api/change-drafts/{draft_by_text(client, program_id, 'второй пункт')['ID']}",
            headers=XRW,
            json={"Text": ITEM_TEXT},
        )
        assert response.status_code == 409

    def test_edit_draft_empty_400(self, client, program_id):
        draft = self.make_draft(client, program_id)
        assert client.put(f"/api/change-drafts/{draft['ID']}", headers=XRW,
                          json={"Text": "🎉"}).status_code == 400

    def test_approve_missing_404(self, client):
        assert client.post("/api/change-drafts/999/approve",
                           headers=XRW).status_code == 404
        assert client.post("/api/change-drafts/999/reject",
                           headers=XRW).status_code == 404

    def test_reject_then_reject_409(self, client, program_id):
        draft = self.make_draft(client, program_id)
        assert client.post(
            f"/api/change-drafts/{draft['ID']}/reject", headers=XRW
        ).status_code == 200
        assert client.post(
            f"/api/change-drafts/{draft['ID']}/reject", headers=XRW
        ).status_code == 409


class TestBatchApprove:
    def make_drafts(self, client, program_id) -> list[dict]:
        doc = create_doc(client, program_id, content="# Статья\n\nПервый абзац.\n")
        save_doc(
            client, doc["ID"],
            "# Статья\n\nПервый абзац.\n\n## История изменений\n\n"
            "### Версия 1.4 (02.12.2026)\n\n- пункт один\n- пункт два\n- пункт три\n",
        )
        return drafts_of(client, program_id)

    def test_batch_approve_selected(self, client, program_id):
        """Утверждение нескольких выбранных записей за один запрос (4.5)."""
        self.make_drafts(client, program_id)
        selected = [
            draft_by_text(client, program_id, "пункт один")["ID"],
            draft_by_text(client, program_id, "пункт три")["ID"],
        ]
        response = client.post(
            f"/api/programs/{program_id}/change-drafts/approve",
            headers=XRW, json={"IDs": selected},
        )
        assert response.status_code == 200
        body = response.json()
        assert body["written"] == 2 and body["approved"] == selected and body["failed"] == []
        assert set(history_texts(program_id)) == {"пункт один", "пункт три"}
        # остальные черновики остались ждать решения
        assert [d["Text"] for d in drafts_of(client, program_id)] == [
            ARTICLE_DRAFT, "пункт два"
        ]

    def test_batch_approve_error_does_not_stop_rest(self, client, program_id):
        """Ошибка одной записи не отменяет остальные (раздел 7.7)."""
        self.make_drafts(client, program_id)
        rejected = draft_by_text(client, program_id, "пункт два")["ID"]
        client.post(f"/api/change-drafts/{rejected}/reject", headers=XRW)
        ids = [d["ID"] for d in drafts_of(client, program_id)] + [rejected]
        response = client.post(
            f"/api/programs/{program_id}/change-drafts/approve",
            headers=XRW, json={"IDs": ids},
        )
        body = response.json()
        assert body["written"] == 3  # статья и два пункта записаны
        assert [f["ID"] for f in body["failed"]] == [rejected]
        assert "уже отклонена" in body["failed"][0]["error"]

    def test_batch_approve_other_program_fails(self, client, prepared_schema, program_id):
        """Запись другой программы не утверждается через эту программу."""
        other = seed_programs(
            prepared_schema, [{"name": "Другая", "file": None, "note": None}]
        )[0]
        self.make_drafts(client, program_id)
        foreign = draft_by_text(client, program_id, "пункт один")["ID"]
        response = client.post(
            f"/api/programs/{other}/change-drafts/approve",
            headers=XRW, json={"IDs": [foreign]},
        )
        assert response.json()["written"] == 0
        assert response.json()["failed"][0]["ID"] == foreign


class TestAutoMode:
    def test_auto_mode_writes_changelog_immediately(self, client, program_id):
        """Критерий 4.6: в auto-режиме блок изменений записывается сразу."""
        changes_service.set_config(Config(changes_mode="auto"))
        try:
            create_doc(client, program_id, content=CHANGELOG_CONTENT)
            rows = app_db.fetchall(
                "SELECT `Text`, `Date` FROM `programs_changes` WHERE `ProgramID` = :pid",
                pid=program_id,
            )
            assert [r["Text"] for r in rows] == [ITEM_TEXT]
            assert rows[0]["Date"].date() == date(2026, 12, 2)
            # запись по сравнению ревизий всё ещё ждёт подтверждения
            assert [d["Text"] for d in drafts_of(client, program_id)] == [ARTICLE_DRAFT]
        finally:
            changes_service.set_config(Config())

    def test_auto_mode_then_confirm_no_duplicates(self, client, program_id):
        """После переключения режима подтверждённые записи не предлагаются."""
        changes_service.set_config(Config(changes_mode="auto"))
        try:
            doc = create_doc(client, program_id, content=CHANGELOG_CONTENT)
            save_doc(client, doc["ID"], CHANGELOG_CONTENT)
        finally:
            changes_service.set_config(Config())
        assert history_texts(program_id) == [ITEM_TEXT]


class TestDedupAcrossSaves:
    def test_same_text_from_another_article_not_proposed(self, client, program_id):
        """Один и тот же текст в двух статьях программы предлагается один раз."""
        first = create_doc(client, program_id, content="# Первая\n\nАбзац.\n", slug="one")
        second = create_doc(client, program_id, content="# Вторая\n\nАбзац.\n", slug="two")
        save_doc(client, first["ID"], CHANGELOG_CONTENT)
        save_doc(client, second["ID"], CHANGELOG_CONTENT)
        texts = [d["Text"] for d in drafts_of(client, program_id)]
        assert texts.count(ITEM_TEXT) == 1

    def test_restore_keeps_single_history_row(self, client, program_id):
        """Возврат к старой версии не дублирует записанную строку истории."""
        doc = create_doc(client, program_id, content="# Статья\n\nПервый абзац.\n")
        first_rev = client.get(f"/api/docs/{doc['ID']}").json()["Revision"]["ID"]
        save_doc(client, doc["ID"], CHANGELOG_CONTENT)
        draft = draft_by_text(client, program_id, ITEM_TEXT)
        client.post(f"/api/change-drafts/{draft['ID']}/approve", headers=XRW)
        client.post(f"/api/revisions/{first_rev}/restore", headers=XRW)
        # при возврате новых предложений нет, строка в истории одна
        assert ITEM_TEXT not in [d["Text"] for d in drafts_of(client, program_id)]
        assert history_texts(program_id) == [ITEM_TEXT]

    def test_record_in_history_not_proposed(self, client, prepared_schema, program_id):
        """Критерий 5.6: запись, уже имеющаяся в истории программы, повторно
        не предлагается — в том числе созданная вне редактора (этап 8:
        раньше такая запись предлагалась и дублировала историю)."""
        seed_changes(prepared_schema, program_id, [ARTICLE_DRAFT])
        create_doc(client, program_id, content="# Статья\n\nПервый абзац.\n")
        assert drafts_of(client, program_id) == []
        assert history_texts(program_id) == [ARTICLE_DRAFT]

    def test_auto_mode_record_in_history_not_duplicated(
        self, client, prepared_schema, program_id
    ):
        """В auto-режиме пункт блока изменений, уже записанный в историю
        вне редактора, повторно в очередь и в историю не попадает (этап 8)."""
        seed_changes(prepared_schema, program_id, [ITEM_TEXT])
        changes_service.set_config(Config(changes_mode="auto"))
        try:
            create_doc(client, program_id, content=CHANGELOG_CONTENT)
        finally:
            changes_service.set_config(Config())
        assert history_texts(program_id) == [ITEM_TEXT]
        assert [d["Text"] for d in drafts_of(client, program_id)] == [ARTICLE_DRAFT]
