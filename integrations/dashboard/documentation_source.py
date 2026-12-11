"""Модуль обмена Documentation Editor → DashBoard (шаг 10.2).

Копируется в репозиторий DashBoard и заменяет собой Documentation/db.py
в окне Documentation: те же имена функций (list_docs, get_doc,
get_doc_by_slug, get_image), но статьи выбираются по программе и виду, а
запись статей из DashBoard не выполняется — статьи редактируются только
в Documentation Editor.

Модуль самостоятельный: ему нужен SQLAlchemy и PyMySQL, но не код
редактора. Как включить — docs/dashboard-integration.md.
"""
from __future__ import annotations

from urllib.parse import quote

from sqlalchemy import create_engine, text

KINDS = ("user", "tech")


class DocumentationSource:
    """Чтение документации редактора из базы DashBoard.

    Подключение указывает на ту же базу, что и Documentation Editor
    (его config.ini, раздел [database]).
    """

    def __init__(self, host: str, port: int, name: str, user: str,
                 password: str = ""):
        url = (f"mysql+pymysql://{user}:{password}@{host}:{port}/{name}"
               "?charset=utf8mb4")
        self._engine = create_engine(url, pool_pre_ping=True)

    def close(self):
        self._engine.dispose()

    def _query(self, sql: str, params: dict) -> list[dict]:
        with self._engine.connect() as conn:
            return [dict(row._mapping) for row in conn.execute(text(sql), params)]

    def _one(self, sql: str, params: dict) -> dict | None:
        with self._engine.connect() as conn:
            row = conn.execute(text(sql), params).first()
        return dict(row._mapping) if row is not None else None

    # -- программы -----------------------------------------------------
    def list_programs(self) -> list[dict]:
        """Программы с числом статей — выбор программы в DashBoard."""
        return self._query(
            "SELECT p.`ID` AS ID, p.`Name` AS Name, p.`File` AS File "
            "FROM `programs_type` p ORDER BY p.`Name`", {}
        )

    def find_program_by_file(self, file: str) -> dict | None:
        """Программа по имени файла: так DashBoard узнаёт свою программу."""
        return self._one(
            "SELECT p.`ID` AS ID, p.`Name` AS Name, p.`File` AS File "
            "FROM `programs_type` p WHERE TRIM(p.`File`) = :file "
            "ORDER BY p.`ID` LIMIT 1",
            {"file": (file or "").strip()},
        )

    # -- статьи --------------------------------------------------------
    def list_docs(self, program_id: int, kind: str = "user",
                  search: str = "") -> list[dict]:
        """Статьи программы и вида: как Documentation.db.list_docs, но
        без смешивания программ. Общие статьи (ProgramID = 0) входят."""
        if kind not in KINDS:
            kind = "user"
        sql = ("SELECT `ID`, `Section`, `Title`, `Slug`, `SortOrder` "
               "FROM `documentation` "
               "WHERE (`ProgramID` = :pid OR `ProgramID` = 0) AND `Kind` = :kind")
        params: dict = {"pid": int(program_id), "kind": kind}
        if search:
            sql += (" AND (`Title` LIKE :q OR `Content` LIKE :q "
                    "OR `Section` LIKE :q)")
            params["q"] = f"%{search}%"
        sql += " ORDER BY `Section`, `SortOrder`, `Title`"
        return self._query(sql, params)

    def get_doc(self, doc_id: int) -> dict | None:
        """Статья со всеми полями; None — не найдена."""
        return self._one(
            "SELECT * FROM `documentation` WHERE `ID` = :id",
            {"id": int(doc_id)},
        )

    def get_doc_by_slug(self, program_id: int, kind: str, slug: str) -> dict | None:
        """Статья по набору (программа, вид, Slug) — как открывает
        Documentation в DashBoard."""
        if kind not in KINDS:
            kind = "user"
        return self._one(
            "SELECT * FROM `documentation` "
            "WHERE (`ProgramID` = :pid OR `ProgramID` = 0) AND `Kind` = :kind "
            "AND `Slug` = :slug ORDER BY `ProgramID` DESC LIMIT 1",
            {"pid": int(program_id), "kind": kind, "slug": slug},
        )

    def get_image(self, doc_id: int, placeholder: str) -> dict | None:
        """Изображение статьи: Data (байты), Caption, MimeType."""
        return self._one(
            "SELECT `Data`, `Caption`, `MimeType` FROM `documentation_image` "
            "WHERE `DocID` = :d AND `Placeholder` = :p",
            {"d": int(doc_id), "p": placeholder},
        )

    # -- адреса редактора ---------------------------------------------
    def editor_url(self, program_id: int, kind: str, doc_id: int | None = None,
                   base: str = "http://127.0.0.1:8097") -> str:
        """Адрес «Открыть в редакторе» для статьи."""
        if kind not in KINDS:
            kind = "user"
        url = f"{base.rstrip('/')}/#program={int(program_id)}&kind={kind}"
        if doc_id is not None:
            url += f"&doc={int(doc_id)}"
        return url

    def embed_url(self, program_id: int, kind: str,
                  base: str = "http://127.0.0.1:8097") -> str:
        """Адрес встраиваемой страницы документации программы."""
        if kind not in KINDS:
            kind = "user"
        return (f"{base.rstrip('/')}/embed.html?program="
                f"{quote(str(int(program_id)))}&kind={kind}")


__all__ = ["DocumentationSource"]
