"""API истории изменений программы и предложенных записей (шаг 4.1).

Обработчики раздела 6 плана:

* `GET /api/programs/{id}/changes` — записи `programs_changes` выбранной
  программы (`ID`, `Date`, `Text`) от новых к старым; у каждой записи
  признак `CanEdit` — создана ли она редактором (правка и удаление
  разрешены только таким записям);
* `POST /api/programs/{id}/changes` — добавление записи вручную с явным
  `ProgramID` и `Date = NOW()`;
* `PUT /api/changes/{id}`, `DELETE /api/changes/{id}` — правка и удаление
  только записей, созданных редактором (у них есть строка в
  `doc_change_entry` с таким `ChangeID`), иначе 403; при правке текста
  исходная дата сохраняется (`Date = Date`);
* `GET /api/programs/{id}/change-drafts` — предложенные записи в статусе
  `pending`;
* `PUT /api/change-drafts/{id}` — правка текста предложенной записи;
* `POST /api/change-drafts/{id}/approve` и `POST /api/change-drafts/{id}/reject`
  — утверждение и отклонение;
* `POST /api/programs/{id}/change-drafts/approve` — утверждение нескольких
  выбранных записей за один запрос (шаг 4.5).

Ошибки: 404 — программа или запись не найдена, 403 — правка записи,
созданной вне редактора, 400 — пустой текст, 409 — повтор текста или
уже решённая запись.
"""
from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from app.api.auth import author_name
from app.db import fetchone
from app.services import changes as changes_service
from app.services.changes import ChangeError

router = APIRouter(prefix="/api", tags=["changes"])


class ChangePayload(BaseModel):
    """Текст записи истории для ручного добавления и правки."""

    Text: str


class DraftPayload(BaseModel):
    """Текст предложенной записи при правке до подтверждения."""

    Text: str


class DraftsApprovePayload(BaseModel):
    """Идентификаторы записей для утверждения за один запрос."""

    IDs: list[int]


def _user(request: Request) -> str:
    """Подпись решений по записям: имя вошедшего, без входа — user.name (9.1)."""
    return author_name(request)


def _error(status: int, message: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"detail": message})


def _program_exists(program_id: int) -> bool:
    row = fetchone("SELECT `ID` FROM `programs_type` WHERE `ID` = :id", id=program_id)
    return row is not None


def _editor_created(change_id: int) -> bool:
    """Запись создана редактором: есть строка doc_change_entry с ChangeID."""
    row = fetchone(
        "SELECT `ID` FROM `doc_change_entry` WHERE `ChangeID` = :id LIMIT 1",
        id=change_id,
    )
    return row is not None


# ----------------------------------------------------------------------
# История программы
# ----------------------------------------------------------------------
@router.get("/programs/{program_id}/changes")
def list_program_changes(program_id: int):
    """Записи истории обновлений программы от новых к старым."""
    if not _program_exists(program_id):
        return _error(404, "Программа не найдена.")
    return {"changes": changes_service.list_history(program_id)}


@router.post("/programs/{program_id}/changes")
def add_program_change(program_id: int, payload: ChangePayload, request: Request):
    """Добавление записи в историю вручную; дата — текущее время."""
    if not _program_exists(program_id):
        return _error(404, "Программа не найдена.")
    try:
        created = changes_service.add_manual_record(
            program_id, payload.Text, _user(request)
        )
    except ChangeError as exc:
        return _error(exc.status, str(exc))
    return created


@router.put("/changes/{change_id}")
def update_change(change_id: int, payload: ChangePayload, request: Request):
    """Правка текста записи, созданной редактором; дата не меняется."""
    row = fetchone(
        "SELECT `ID` FROM `programs_changes` WHERE `ID` = :id", id=change_id
    )
    if row is None:
        return _error(404, "Запись истории не найдена.")
    if not _editor_created(change_id):
        return _error(
            403, "Править можно только записи, созданные редактором."
        )
    try:
        updated = changes_service.update_history_row(
            change_id, payload.Text, request.app.state.config.changes_max_text_length
        )
    except ChangeError as exc:
        return _error(exc.status, str(exc))
    return updated


@router.delete("/changes/{change_id}")
def delete_change(change_id: int):
    """Удаление записи, созданной редактором."""
    row = fetchone(
        "SELECT `ID` FROM `programs_changes` WHERE `ID` = :id", id=change_id
    )
    if row is None:
        return _error(404, "Запись истории не найдена.")
    if not _editor_created(change_id):
        return _error(
            403, "Удалять можно только записи, созданные редактором."
        )
    changes_service.delete_history_row(change_id)
    return {"deleted": True}


# ----------------------------------------------------------------------
# Предложенные записи (очередь подтверждения)
# ----------------------------------------------------------------------
@router.get("/programs/{program_id}/change-drafts")
def list_program_drafts(program_id: int):
    """Предложенные записи программы, ожидающие решения."""
    if not _program_exists(program_id):
        return _error(404, "Программа не найдена.")
    return {"drafts": changes_service.list_drafts(program_id)}


@router.put("/change-drafts/{entry_id}")
def edit_draft(entry_id: int, payload: DraftPayload, request: Request):
    """Правка текста предложенной записи до её записи в базу."""
    try:
        return changes_service.edit_draft(
            entry_id, payload.Text, request.app.state.config.changes_max_text_length
        )
    except KeyError:
        return _error(404, "Предложенная запись не найдена.")
    except ChangeError as exc:
        return _error(exc.status, str(exc))


@router.post("/change-drafts/{entry_id}/approve")
def approve_draft(entry_id: int, request: Request):
    """Утверждение записи: запись в programs_changes в два шага (7.7)."""
    try:
        return changes_service.approve_entry(entry_id, _user(request))
    except KeyError:
        return _error(404, "Предложенная запись не найдена.")
    except ChangeError as exc:
        return _error(exc.status, str(exc))


@router.post("/change-drafts/{entry_id}/reject")
def reject_draft(entry_id: int, request: Request):
    """Отклонение записи: отклонённый текст повторно не предлагается."""
    try:
        return changes_service.reject_entry(entry_id, _user(request))
    except KeyError:
        return _error(404, "Предложенная запись не найдена.")
    except ChangeError as exc:
        return _error(exc.status, str(exc))


@router.post("/programs/{program_id}/change-drafts/approve")
def approve_program_drafts(program_id: int, payload: DraftsApprovePayload, request: Request):
    """Утверждение нескольких выбранных записей за один запрос (4.5).

    Записи обрабатываются по очереди; ошибка одной не отменяет
    остальные, пользователь видит, сколько записей записано.
    """
    if not _program_exists(program_id):
        return _error(404, "Программа не найдена.")
    return changes_service.approve_entries(program_id, payload.IDs, _user(request))


__all__ = ["ChangePayload", "DraftPayload", "DraftsApprovePayload", "router"]
