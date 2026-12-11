"""Сервисный слой статей: проверки, запись, ревизии (шаги 2.3 и 2.4).

Функции по образцу `db.py` модуля Documentation (`get_doc_by_slug`,
`upsert_doc`, `delete_doc`), но с ревизиями и проверками полей.
Каждое сохранение статьи добавляет ревизию с номером на единицу
больше предыдущего; текст ревизии — снимок статьи на момент сохранения.

Обработчик `on_doc_saved` вызывается после каждого сохранения (создание,
правка, восстановление). К нему на шаге 4.5 подключается извлечение
изменений для истории программы; сейчас подписчиков нет.
"""
from __future__ import annotations

import re
from collections.abc import Callable

from app.db import DatabaseError, Transaction, execute, fetchall, fetchone, transaction

# Slug: латинские буквы в нижнем регистре, цифры, _, -, /
# (как `spec_editor/overview` в существующих статьях).
SLUG_RE = re.compile(r"^[a-z0-9_\-/]+$")

# Допустимые разделы и виды документации.
KINDS = ("user", "tech")
DEFAULT_SECTION = "Общее"

# Комментарии ревизий для служебных сохранений.
COMMENT_CREATE = "Создание статьи"
COMMENT_IMPORT = "Импорт из GitHub"
COMMENT_RESTORE = "Восстановление ревизии"
COMMENT_MIGRATION = "Перенос из модуля Documentation"

# Вид документации для интерфейса.
KIND_TITLES = {"user": "Пользовательская", "tech": "Техническая"}


class DocValidationError(Exception):
    """Ошибка проверки поля статьи. В `field` — имя поля для интерфейса."""

    def __init__(self, field: str, message: str):
        super().__init__(message)
        self.field = field


class DocConflictError(Exception):
    """Конфликт уникальности или ревизии (Slug занят, версия устарела)."""

    def __init__(self, message: str, conflict: dict | None = None):
        super().__init__(message)
        self.conflict = conflict


def _is_unique_violation(exc: Exception) -> bool:
    """Код ошибки MySQL 1062 (нарушение уникальности) в цепочке исключений.

    Обёртки `app.db` превращают ошибки SQLAlchemy в `DatabaseError`
    с понятным сообщением; исходный код ошибки остаётся в `__cause__`.
    """
    current: BaseException | None = exc
    while current is not None:
        args = getattr(current, "args", ())
        if args and isinstance(args[0], int) and args[0] == 1062:
            return True
        current = current.__cause__ or current.__context__
    return False


# ----------------------------------------------------------------------
# Обработчик сохранения (шаг 4.5 подключит извлечение изменений)
# ----------------------------------------------------------------------
# Подписчики получают (doc_id, prev_rev, new_rev): идентификатор статьи,
# словарь предыдущей ревизии (None для новой статьи) и новой ревизии.
on_doc_saved: list[Callable[[int, dict | None, dict], None]] = []


def notify_doc_saved(doc_id: int, prev_rev: dict | None, new_rev: dict) -> None:
    """Вызвать подписчиков сохранения статьи; ошибки подписчиков — наверх."""
    for handler in on_doc_saved:
        handler(doc_id, prev_rev, new_rev)


# ----------------------------------------------------------------------
# Чтение
# ----------------------------------------------------------------------
_DOC_COLUMNS = """`ID`, `ProgramID`, `Kind`, `Section`, `Title`, `Slug`,
    `Content`, `SortOrder`, `CreatedAt`, `UpdatedAt`, `CreatedBy`, `UpdatedBy`,
    `SourceRepo`, `SourcePath`, `SourceSha`, `SourceSyncedAt`"""

_REVISION_COLUMNS = "`ID`, `DocID`, `RevNo`, `Title`, `Section`, `Content`, `Comment`, `Origin`, `SavedAt`, `SavedBy`"


def get_doc(doc_id: int) -> dict | None:
    """Статья по ID со всеми столбцами."""
    return fetchone(f"SELECT {_DOC_COLUMNS} FROM `documentation` WHERE `ID` = :id", id=doc_id)


def get_doc_by_slug(program_id: int, kind: str, slug: str) -> dict | None:
    """Статья по набору (ProgramID, Kind, Slug)."""
    return fetchone(
        f"SELECT {_DOC_COLUMNS} FROM `documentation` "
        "WHERE `ProgramID` = :pid AND `Kind` = :kind AND `Slug` = :slug",
        pid=program_id, kind=kind, slug=slug,
    )


def list_docs(program_id: int | None = None, kind: str | None = None, q: str | None = None) -> list[dict]:
    """Статьи для дерева: сортировка Section, SortOrder, Title (как list_docs).

    program_id: больше 0 — статьи программы вместе с общими (ProgramID = 0);
    0 — только общие статьи; None — все статьи без фильтра по программе.
    kind: `user` или `tech`; None — оба вида.
    q: поиск по Title, Content и Section (LIKE с экранированием % и _).
    """
    where: list[str] = []
    params: dict = {}
    if program_id is not None:
        if program_id > 0:
            where.append("(`ProgramID` = :pid OR `ProgramID` = 0)")
        else:
            where.append("`ProgramID` = 0")
        params["pid"] = program_id
    if kind is not None:
        where.append("`Kind` = :kind")
        params["kind"] = kind
    if q:
        like = f"%{_escape_like(q)}%"
        where.append("(`Title` LIKE :q OR `Content` LIKE :q OR `Section` LIKE :q)")
        params["q"] = like
    sql = (
        "SELECT `ID`, `ProgramID`, `Kind`, `Section`, `Title`, `Slug`, `SortOrder`, `UpdatedAt` "
        "FROM `documentation`"
    )
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY `Section`, `SortOrder`, `Title`"
    return fetchall(sql, **params)


def _escape_like(value: str) -> str:
    r"""Экранировать спецсимволы LIKE (%, _, \) для поиска по подстроке."""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def list_images(doc_id: int) -> list[dict]:
    """Изображения статьи: плейсхолдер, тип, размер, подпись."""
    return fetchall(
        "SELECT `Placeholder`, `MimeType`, `Caption`, OCTET_LENGTH(`Data`) AS `Size` "
        "FROM `documentation_image` WHERE `DocID` = :id ORDER BY `Placeholder`",
        id=doc_id,
    )


# ----------------------------------------------------------------------
# Проверка полей
# ----------------------------------------------------------------------
def validate_doc_fields(
    *,
    title: str | None,
    slug: str | None,
    kind: str,
    section: str | None,
    program_id: int,
) -> dict:
    """Проверить поля статьи и вернуть нормализованные значения.

    Заголовок и раздел очищаются от краевых пробелов; пустой раздел
    становится «Общее». Поднимает DocValidationError с именем поля
    в `field`.
    """
    if not (title or "").strip():
        raise DocValidationError("Title", "Заголовок обязателен.")
    title = title.strip()
    if len(title) > 255:
        raise DocValidationError("Title", "Заголовок длиннее 255 символов.")
    if not (slug or "").strip():
        raise DocValidationError("Slug", "Slug обязателен.")
    slug = slug.strip()
    if not SLUG_RE.match(slug):
        raise DocValidationError(
            "Slug",
            "Slug состоит из латинских букв в нижнем регистре, цифр, «_», «-» и «/».",
        )
    if len(slug) > 150:
        raise DocValidationError("Slug", "Slug длиннее 150 символов.")
    if kind not in KINDS:
        raise DocValidationError("Kind", "Вид документации — техническая или пользовательская.")
    section = (section or "").strip() or DEFAULT_SECTION
    if len(section) > 100:
        raise DocValidationError("Section", "Название раздела длиннее 100 символов.")
    if program_id < 0:
        raise DocValidationError("ProgramID", "Программа выбрана некорректно.")
    return {"title": title, "slug": slug, "section": section}


# ----------------------------------------------------------------------
# Запись
# ----------------------------------------------------------------------
def create_doc(
    *,
    program_id: int,
    kind: str,
    section: str,
    title: str,
    slug: str,
    content: str | None,
    sort_order: int,
    user: str,
    comment: str | None = None,
    origin: str = "edit",
) -> dict:
    """Создать статью и её первую ревизию; вернуть карточку.

    При повторе набора (ProgramID, Kind, Slug) поднимает DocConflictError.
    """
    if get_doc_by_slug(program_id, kind, slug) is not None:
        raise DocConflictError(
            "Статья с таким Slug уже существует у этой программы "
            "и этого вида документации.",
        )
    result = execute(
        "INSERT INTO `documentation` "
        "(`ProgramID`, `Kind`, `Section`, `Title`, `Slug`, `Content`, `SortOrder`, "
        "`CreatedBy`, `UpdatedBy`) "
        "VALUES (:pid, :kind, :section, :title, :slug, :content, :sort, :by, :by)",
        pid=program_id, kind=kind, section=section, title=title, slug=slug,
        content=content, sort=sort_order, by=user,
    )
    doc_id = result.lastrowid
    new_rev = save_revision(
        doc_id, title=title, section=section, content=content,
        comment=comment or COMMENT_CREATE, origin=origin, saved_by=user,
    )
    notify_doc_saved(doc_id, None, new_rev)
    return get_doc(doc_id)  # type: ignore[return-value]


def update_doc(
    doc_id: int,
    *,
    kind: str,
    section: str,
    title: str,
    content: str | None,
    sort_order: int,
    user: str,
    program_id: int | None = None,
    base_rev_id: int | None = None,
    comment: str | None = None,
    origin: str = "edit",
) -> dict:
    """Сохранить изменения статьи и добавить ревизию; вернуть карточку.

    base_rev_id — номер ревизии, с которой начал работать пользователь.
    Если текущая ревизия другая, DocConflictError содержит данные для
    сравнения версий (исходная и текущая ревизии).

    Проверка исходной ревизии и запись выполняются в одной транзакции
    с блокировкой строки статьи `FOR UPDATE` (шаг 7.1): одновременное
    сохранение двумя пользователями даёт одному 200, другому —
    конфликт 409 с версиями для сравнения, а не молчаливую потерю
    правки или ошибку базы.
    """
    try:
        with transaction() as tx:
            doc = tx.fetchone(
                f"SELECT {_DOC_COLUMNS} FROM `documentation` WHERE `ID` = :id FOR UPDATE",
                id=doc_id,
            )
            if doc is None:
                raise DocConflictError("Статья не найдена.", None)
            current_rev = tx.fetchone(
                f"SELECT {_REVISION_COLUMNS} FROM `documentation_revision` "
                "WHERE `DocID` = :id ORDER BY `RevNo` DESC LIMIT 1",
                id=doc_id,
            )
            if base_rev_id is not None and (
                current_rev is None or current_rev["ID"] != base_rev_id
            ):
                base = None
                if base_rev_id is not None:
                    base = tx.fetchone(
                        f"SELECT {_REVISION_COLUMNS} FROM `documentation_revision` "
                        "WHERE `ID` = :id",
                        id=base_rev_id,
                    )
                raise DocConflictError(
                    "Статья была изменена другим пользователем.",
                    {"base": base, "current": current_rev},
                )
            # Slug не меняется; смена программы или вида проверяется
            # на уникальность.
            new_program = doc["ProgramID"] if program_id is None else program_id
            existing = tx.fetchone(
                "SELECT `ID` FROM `documentation` WHERE `ProgramID` = :pid "
                "AND `Kind` = :kind AND `Slug` = :slug",
                pid=new_program, kind=kind, slug=doc["Slug"],
            )
            if existing is not None and existing["ID"] != doc_id:
                raise DocConflictError(
                    "Статья с таким Slug уже существует у этой программы "
                    "и этого вида документации.",
                )
            tx.execute(
                "UPDATE `documentation` SET `ProgramID` = :pid, `Kind` = :kind, "
                "`Section` = :section, `Title` = :title, `Content` = :content, "
                "`SortOrder` = :sort, `UpdatedBy` = :by WHERE `ID` = :id",
                pid=new_program, kind=kind, section=section, title=title,
                content=content, sort=sort_order, by=user, id=doc_id,
            )
            new_rev = save_revision(
                doc_id, title=title, section=section, content=content,
                comment=comment, origin=origin, saved_by=user, tx=tx,
            )
            prev_rev_for_notify = current_rev
    except DatabaseError as exc:
        # Подстраховка: сохранение вне транзакции (восстановление,
        # импорт GitHub) успело добавить ревизию между проверкой и
        # записью — уникальный ключ uq_rev, код 1062. Вместо ошибки
        # базы — обычный конфликт 409 с версиями для сравнения.
        current = get_current_revision(doc_id)
        if _is_unique_violation(exc) and current is not None and current["ID"] != base_rev_id:
            base = None
            if base_rev_id is not None:
                base = fetchone(
                    f"SELECT {_REVISION_COLUMNS} FROM `documentation_revision` "
                    "WHERE `ID` = :id",
                    id=base_rev_id,
                )
            raise DocConflictError(
                "Статья была изменена другим пользователем.",
                {"base": base, "current": current},
            ) from exc
        raise
    # Подписчики вызываются после фиксации транзакции.
    notify_doc_saved(doc_id, prev_rev_for_notify, new_rev)
    return get_doc(doc_id)  # type: ignore[return-value]


def delete_doc(doc_id: int) -> bool:
    """Удалить статью; изображения и ревизии удаляет каскад внешних ключей.

    Возвращает True, если статья существовала.
    """
    result = execute("DELETE FROM `documentation` WHERE `ID` = :id", id=doc_id)
    return result.rowcount > 0


# ----------------------------------------------------------------------
# Ревизии (шаг 2.3)
# ----------------------------------------------------------------------
def save_revision(
    doc_id: int,
    *,
    title: str,
    section: str,
    content: str | None,
    comment: str | None,
    origin: str,
    saved_by: str | None,
    tx: Transaction | None = None,
) -> dict:
    """Добавить ревизию с номером на единицу больше предыдущего.

    Параметр `tx` — транзакция вызывающего кода (атомарное сохранение
    статьи); без него запросы выполняются обычными обёртками.
    """
    read = tx.fetchone if tx is not None else fetchone
    write = tx.execute if tx is not None else execute
    row = read(
        "SELECT COALESCE(MAX(`RevNo`), 0) AS max_no FROM `documentation_revision` "
        "WHERE `DocID` = :id",
        id=doc_id,
    )
    rev_no = (row["max_no"] if row else 0) + 1
    result = write(
        "INSERT INTO `documentation_revision` "
        "(`DocID`, `RevNo`, `Title`, `Section`, `Content`, `Comment`, `Origin`, `SavedBy`) "
        "VALUES (:doc, :no, :title, :section, :content, :comment, :origin, :by)",
        doc=doc_id, no=rev_no, title=title, section=section, content=content,
        comment=comment, origin=origin, by=saved_by,
    )
    if tx is not None:
        return tx.fetchone(
            f"SELECT {_REVISION_COLUMNS} FROM `documentation_revision` WHERE `ID` = :id",
            id=result.lastrowid,
        )  # type: ignore[return-value]
    return get_revision(result.lastrowid)  # type: ignore[return-value]


def list_revisions(doc_id: int) -> list[dict]:
    """Список ревизий статьи: свежие сверху, текст не включается."""
    return fetchall(
        "SELECT `ID`, `DocID`, `RevNo`, `Title`, `Section`, `Comment`, `Origin`, "
        "`SavedAt`, `SavedBy` "
        "FROM `documentation_revision` WHERE `DocID` = :id ORDER BY `RevNo` DESC",
        id=doc_id,
    )


def get_revision(rev_id: int) -> dict | None:
    """Ревизия по ID со всеми столбцами, включая текст."""
    return fetchone(
        f"SELECT {_REVISION_COLUMNS} FROM `documentation_revision` WHERE `ID` = :id",
        id=rev_id,
    )


def get_revision_by_no(doc_id: int, rev_no: int) -> dict | None:
    """Ревизия статьи по номеру."""
    return fetchone(
        f"SELECT {_REVISION_COLUMNS} FROM `documentation_revision` "
        "WHERE `DocID` = :id AND `RevNo` = :no",
        id=doc_id, no=rev_no,
    )


def get_current_revision(doc_id: int) -> dict | None:
    """Текущая (максимальная по номеру) ревизия статьи."""
    return fetchone(
        f"SELECT {_REVISION_COLUMNS} FROM `documentation_revision` "
        "WHERE `DocID` = :id ORDER BY `RevNo` DESC LIMIT 1",
        id=doc_id,
    )


def restore_revision(rev_id: int, *, user: str) -> dict:
    """Вернуть старую версию: статья обновляется, создаётся новая ревизия."""
    revision = get_revision(rev_id)
    if revision is None:
        raise DocConflictError("Ревизия не найдена.", None)
    doc_id = revision["DocID"]
    execute(
        "UPDATE `documentation` SET `Title` = :title, `Section` = :section, "
        "`Content` = :content, `UpdatedBy` = :by WHERE `ID` = :id",
        title=revision["Title"], section=revision["Section"],
        content=revision["Content"], by=user, id=doc_id,
    )
    new_rev = save_revision(
        doc_id,
        title=revision["Title"],
        section=revision["Section"],
        content=revision["Content"],
        comment=f"{COMMENT_RESTORE} №{revision['RevNo']}",
        origin="restore",
        saved_by=user,
    )
    notify_doc_saved(doc_id, revision, new_rev)
    return new_rev


__all__ = [
    "COMMENT_CREATE",
    "COMMENT_IMPORT",
    "COMMENT_MIGRATION",
    "COMMENT_RESTORE",
    "DEFAULT_SECTION",
    "DocConflictError",
    "DocValidationError",
    "KINDS",
    "KIND_TITLES",
    "SLUG_RE",
    "create_doc",
    "delete_doc",
    "get_current_revision",
    "get_doc",
    "get_doc_by_slug",
    "get_revision",
    "get_revision_by_no",
    "list_docs",
    "list_images",
    "list_revisions",
    "notify_doc_saved",
    "on_doc_saved",
    "restore_revision",
    "save_revision",
    "update_doc",
    "validate_doc_fields",
]
