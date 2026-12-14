"""Сервис источников технической документации GitHub (шаг 5.1).

Источник — строка таблицы `program_repo`: привязка «программа —
репозиторий GitHub» (владелец, репозиторий, ветка, папка, маска
файлов). Для одной программы источников может быть несколько.

Токен доступа в таблице не хранится (раздел 8.6): он лежит только
в локальном `config.ini` (`github.token`), передаётся клиенту GitHub
при запросах и не возвращается в ответах API.

Проверки полей:

* владелец и репозиторий — латиница, цифры, «-», «_», «.»;
* ветка — не пустая, до 100 символов (косые черты допустимы:
  `feature/stage-5`);
* папка — относительный путь без ведущей «/», до 500 символов;
  пустая строка — корень репозитория;
* маска — список через запятую (по умолчанию `*.md`); маска без «*»
  задаёт точное имя файла.
"""
from __future__ import annotations

import re

from app.db import execute, fetchall, fetchone

DEFAULT_BRANCH = "main"
DEFAULT_INCLUDE = "*.md"

# Владелец и репозиторий: латиница, цифры, дефис, подчёркивание, точка.
OWNER_RE = re.compile(r"^[A-Za-z0-9_.\-]+$")

# Ветка: без пробелов; буквы, цифры, знаки и «/» (feature/stage-5).
BRANCH_RE = re.compile(r"^[^\s]+$")

# Папка: относительный путь без ведущей и ведомой «/».
PATH_RE = re.compile(r"^[^\s]+$")

# Маска: без разделителей пути.
INCLUDE_RE = re.compile(r"^[^\s/\\]+$")

REPO_DISPLAY_MAX = 200


class SourceError(Exception):
    """Ошибка проверки или сохранения источника. `status` — код ответа API."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def _error(message: str, status: int = 400) -> SourceError:
    return SourceError(message, status)


def validate_source_fields(
    *,
    owner: str | None,
    repo: str | None,
    branch: str | None,
    path: str | None,
    include: str | None,
) -> dict:
    """Проверить поля источника и вернуть нормализованные значения.

    Поднимает SourceError с сообщением для интерфейса.
    """
    owner = (owner or "").strip()
    repo = (repo or "").strip()
    if not owner or not OWNER_RE.match(owner):
        raise _error(
            "Владелец репозитория состоит из латинских букв, цифр, «-», «_» и «.».",
        )
    if len(owner) > 100:
        raise _error("Имя владельца длиннее 100 символов.")
    if not repo or not OWNER_RE.match(repo):
        raise _error(
            "Имя репозитория состоит из латинских букв, цифр, «-», «_» и «.».",
        )
    if len(repo) > 100:
        raise _error("Имя репозитория длиннее 100 символов.")

    branch = (branch or "").strip() or DEFAULT_BRANCH
    if len(branch) > 100 or not BRANCH_RE.match(branch):
        raise _error(
            "Ветка — имя без пробелов до 100 символов (по умолчанию main).",
        )

    path = (path or "").strip().strip("/")
    if len(path) > 500 or (path and not PATH_RE.match(path)):
        raise _error(
            "Папка — относительный путь без пробелов до 500 символов; "
            "пустое поле — корень репозитория.",
        )

    include = (include or "").strip() or DEFAULT_INCLUDE
    if len(include) > 255:
        raise _error("Маска файлов длиннее 255 символов.")
    masks = [mask.strip() for mask in include.split(",") if mask.strip()]
    if not masks:
        raise _error("Укажите хотя бы одну маску файлов, например *.md.")
    for mask in masks:
        if not INCLUDE_RE.match(mask):
            raise _error(
                f"Маска «{mask}» недопустима: без пробелов и разделителей пути "
                "(например *.md или *.markdown).",
            )
    include = ", ".join(masks)

    return {
        "owner": owner,
        "repo": repo,
        "branch": branch,
        "path": path,
        "include": include,
    }


def source_view(row: dict) -> dict:
    """Источник для ответа API: без служебных полей, дата — ISO-строкой.

    `LastSyncAt` из БД приходит datetime (DATETIME через SQLAlchemy);
    принимается и готовый view, у которого дата уже ISO-строка — она
    возвращается без изменений (защита от повторного применения view,
    которое раньше рвалось с AttributeError на str).
    """
    synced = row.get("LastSyncAt")
    if synced is not None and not isinstance(synced, str):
        synced = synced.isoformat()
    return {
        "ID": row["ID"],
        "ProgramID": row["ProgramID"],
        "Owner": row["Owner"],
        "Repo": row["Repo"],
        "RepoFull": f"{row['Owner']}/{row['Repo']}",
        "Branch": row["Branch"],
        "Path": row["Path"],
        "Include": row["Include"],
        "LastCommitSha": row.get("LastCommitSha"),
        "LastSyncAt": synced,
    }


# ----------------------------------------------------------------------
# Чтение и запись
# ----------------------------------------------------------------------
_COLUMNS = (
    "`ID`, `ProgramID`, `Owner`, `Repo`, `Branch`, `Path`, `Include`, "
    "`LastCommitSha`, `LastSyncAt`"
)


def get_source(source_id: int) -> dict | None:
    """Источник по ID со всеми столбцами."""
    return fetchone(
        f"SELECT {_COLUMNS} FROM `program_repo` WHERE `ID` = :id", id=source_id
    )


def list_sources(program_id: int) -> list[dict]:
    """Источники программы, отсортированные по репозиторию и папке."""
    rows = fetchall(
        f"SELECT {_COLUMNS} FROM `program_repo` WHERE `ProgramID` = :pid "
        "ORDER BY `Owner`, `Repo`, `Path`",
        pid=program_id,
    )
    return [source_view(row) for row in rows]


def add_source(
    *,
    program_id: int,
    owner: str,
    repo: str,
    branch: str | None,
    path: str | None,
    include: str | None,
) -> dict:
    """Добавить источник программе и вернуть его для ответа API."""
    if program_id <= 0:
        raise _error("Источник привязывается к программе, а не к общим статьям.")
    row = fetchone("SELECT `ID` FROM `programs_type` WHERE `ID` = :id", id=program_id)
    if row is None:
        raise _error("Программа не найдена.", 404)
    fields = validate_source_fields(
        owner=owner, repo=repo, branch=branch, path=path, include=include
    )
    duplicate = fetchone(
        "SELECT `ID` FROM `program_repo` WHERE `ProgramID` = :pid "
        "AND `Owner` = :owner AND `Repo` = :repo AND `Branch` = :branch "
        "AND `Path` = :path LIMIT 1",
        pid=program_id, owner=fields["owner"], repo=fields["repo"],
        branch=fields["branch"], path=fields["path"],
    )
    if duplicate is not None:
        raise _error(
            "Такой источник уже привязан к программе "
            "(тот же репозиторий, ветка и папка).",
            409,
        )
    result = execute(
        "INSERT INTO `program_repo` "
        "(`ProgramID`, `Owner`, `Repo`, `Branch`, `Path`, `Include`) "
        "VALUES (:pid, :owner, :repo, :branch, :path, :include)",
        pid=program_id, owner=fields["owner"], repo=fields["repo"],
        branch=fields["branch"], path=fields["path"], include=fields["include"],
    )
    created = get_source(result.lastrowid or 0)
    return source_view(created)  # type: ignore[arg-type]


def update_source(
    source_id: int,
    *,
    owner: str,
    repo: str,
    branch: str | None,
    path: str | None,
    include: str | None,
) -> dict:
    """Изменить источник; синхронизация не сбрасывается."""
    existing = get_source(source_id)
    if existing is None:
        raise _error("Источник не найден.", 404)
    fields = validate_source_fields(
        owner=owner, repo=repo, branch=branch, path=path, include=include
    )
    duplicate = fetchone(
        "SELECT `ID` FROM `program_repo` WHERE `ProgramID` = :pid "
        "AND `Owner` = :owner AND `Repo` = :repo AND `Branch` = :branch "
        "AND `Path` = :path AND `ID` <> :id LIMIT 1",
        pid=existing["ProgramID"], owner=fields["owner"], repo=fields["repo"],
        branch=fields["branch"], path=fields["path"], id=source_id,
    )
    if duplicate is not None:
        raise _error(
            "Такой источник уже привязан к программе "
            "(тот же репозиторий, ветка и папка).",
            409,
        )
    execute(
        "UPDATE `program_repo` SET `Owner` = :owner, `Repo` = :repo, "
        "`Branch` = :branch, `Path` = :path, `Include` = :include "
        "WHERE `ID` = :id",
        owner=fields["owner"], repo=fields["repo"], branch=fields["branch"],
        path=fields["path"], include=fields["include"], id=source_id,
    )
    updated = get_source(source_id)
    return source_view(updated)  # type: ignore[arg-type]


def delete_source(source_id: int) -> None:
    """Удалить источник. Статьи, импортированные из него, остаются."""
    existing = get_source(source_id)
    if existing is None:
        raise _error("Источник не найден.", 404)
    execute("DELETE FROM `program_repo` WHERE `ID` = :id", id=source_id)


def get_source_for_doc(
    program_id: int, owner: str, repo: str, doc_path: str
) -> dict | None:
    """Источник программы по репозиторию статьи (для конфликта, 5.5).

    Из нескольких источников одного репозитория выбирается тот, чья
    папка — префикс пути файла статьи; иначе первый.
    """
    rows = fetchall(
        f"SELECT {_COLUMNS} FROM `program_repo` "
        "WHERE `ProgramID` = :pid AND `Owner` = :owner AND `Repo` = :repo "
        "ORDER BY `Path`",
        pid=program_id, owner=owner, repo=repo,
    )
    for row in rows:
        folder = (row["Path"] or "").strip().strip("/")
        if folder and (doc_path == folder or doc_path.startswith(folder.rstrip("/") + "/")):
            return row
    return rows[0] if rows else None


__all__ = [
    "DEFAULT_BRANCH",
    "DEFAULT_INCLUDE",
    "SourceError",
    "add_source",
    "delete_source",
    "get_source",
    "get_source_for_doc",
    "list_sources",
    "source_view",
    "update_source",
    "validate_source_fields",
]
