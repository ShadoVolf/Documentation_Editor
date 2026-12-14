"""API программ: список из `programs_type` и карточка программы (шаг 2.1).

Существующие таблицы программ приложение только читает и не изменяет.
В списке участвуют все программы, включая те, у которых нет ни статей,
ни записей истории. Число статей берётся из `documentation` (общие
статьи с ProgramID = 0 ни к какой программе не относятся), число
записей истории — из `programs_changes`.

Для программы без имени (пустая строка или NULL) в ответе подставляется
«Программа №ID». Повторяющиеся имена выводятся как есть: идентификатором
служит ID. Сортировка — по имени, затем по ID.
"""
from __future__ import annotations

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from app.db import fetchall, fetchone

router = APIRouter(prefix="/api/programs", tags=["programs"])

# Имя для показа: пустое или NULL заменяется на «Программа №ID».
# Литерал переводится в cp1251 (кодировку programs_type): MariaDB
# отклоняет COALESCE со строками cp1251 и utf8mb4 разом («Illegal mix
# of collations»), MySQL 8 допускает — перевод делает запрос одинаковым
# для обеих СУБД. Результат сервер сам отдаёт в utf8mb4 соединения.
_DISPLAY_NAME = (
    "COALESCE(NULLIF(TRIM(p.`Name`), ''), "
    "CONVERT(CONCAT('Программа №', p.`ID`) USING cp1251))"
)

# Счётчики статей и записей истории по каждой программе.
_COUNTS_SQL = """
LEFT JOIN (
    SELECT `ProgramID`, COUNT(*) AS doc_count
    FROM `documentation`
    WHERE `ProgramID` > 0
    GROUP BY `ProgramID`
) d ON d.`ProgramID` = p.`ID`
LEFT JOIN (
    SELECT `ProgramID`, COUNT(*) AS change_count
    FROM `programs_changes`
    GROUP BY `ProgramID`
) c ON c.`ProgramID` = p.`ID`
"""

_LIST_SQL = f"""
SELECT p.`ID` AS ID,
       {_DISPLAY_NAME} AS Name,
       p.`File` AS File,
       p.`Note` AS Note,
       COALESCE(d.doc_count, 0) AS DocCount,
       COALESCE(c.change_count, 0) AS ChangeCount
FROM `programs_type` p
{_COUNTS_SQL}
ORDER BY {_DISPLAY_NAME}, p.`ID`
"""

_CARD_SQL = f"""
SELECT p.`ID` AS ID,
       {_DISPLAY_NAME} AS Name,
       p.`File` AS File,
       p.`Note` AS Note,
       p.`History` AS History,
       COALESCE(d.doc_count, 0) AS DocCount,
       COALESCE(c.change_count, 0) AS ChangeCount
FROM `programs_type` p
{_COUNTS_SQL}
WHERE p.`ID` = :id
"""


@router.get("")
def list_programs():
    """Список программ с числом статей и записей истории; сортировка по имени."""
    return fetchall(_LIST_SQL)


@router.get("/by-file/{file}")
def get_program_by_file(file: str):
    """Программа по имени файла (programs_type.File) — шаг 10.2.

    Так окно Documentation в DashBoard узнаёт свою программу и показывает
    только её документацию.
    """
    row = fetchone(
        f"SELECT p.`ID` AS ID, {_DISPLAY_NAME} AS Name, p.`File` AS File, "
        "p.`Note` AS Note FROM `programs_type` p "
        "WHERE TRIM(p.`File`) = :file ORDER BY p.`ID` LIMIT 1",
        file=file.strip(),
    )
    if row is None:
        return JSONResponse(
            status_code=404, content={"detail": "Программа с таким именем файла не найдена."})
    return row


@router.get("/{program_id}")
def get_program(program_id: int):
    """Карточка программы: те же поля плюс доступная только для чтения History."""
    row = fetchone(_CARD_SQL, id=program_id)
    if row is None:
        return JSONResponse(status_code=404, content={"detail": "Программа не найдена."})
    return row


__all__ = ["router"]
