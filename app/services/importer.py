"""Импорт технической документации из GitHub (шаги 5.3–5.6, раздел 8).

Правила сопоставления «файл — статья» (раздел 8.3):

* `SourcePath` — путь файла в репозитории, `SourceSha` — контрольная
  сумма блоба (по ней определяется изменение при повторном импорте);
* `Slug` — относительный путь без расширения в нижнем регистре
  (`docs/guide/install.md` при папке `docs` → `guide/install`);
* `Title` — первый заголовок `# `, при его отсутствии — имя файла;
* `Section` — имя папки файла; файлы в корне папки источника — «Общее»;
* `Kind` — вид документации, выбранный при импорте (по умолчанию
  `tech` — техническая; импорт в пользовательскую задаётся параметром
  `kind`); содержимое декодируется как UTF-8 (BOM удаляется), при
  неудаче — как cp1251. Повторный импорт сопоставляет статьи по Slug
  внутри того же вида: один и тот же файл может лежать и в технической,
  и в пользовательской документации как две статьи.

Состояния файла при повторном импорте (раздел 8.5):

* «без изменений» — сумма совпала, файл пропускается;
* «изменён» — сумма изменилась, статья не редактировалась после
  прошлого импорта (текущая ревизия создана импортом): обновление
  статьи и новая ревизия;
* «конфликт» — сумма изменилась, а статья редактировалась в редакторе
  (текущая ревизия создана не импортом): статья не перезаписывается
  и попадает в список конфликтов (шаг 5.5).

Изображения (раздел 8.4): относительные ссылки `![alt](path)`
загружаются в `documentation_image`, ссылка заменяется маркером
`[[img:плейсхолдер]]`, alt сохраняется как подпись; при совпадении
имён добавляется суффикс `_2`, `_3`; абсолютные адреса не меняются.

Шаг 5.6: создание и обновление статей идёт через сервис статей,
поэтому срабатывает подписка `on_doc_saved` — записи об обновлениях
извлекаются и попадают в очередь подтверждения как при правке
в редакторе; повторные записи отбрасываются по `TextHash`.
"""
from __future__ import annotations

import posixpath
import re
from dataclasses import dataclass
from fnmatch import fnmatch
from urllib.parse import unquote

from app.db import execute
from app.services import changes as changes_service
from app.services import docs as docs_service
from app.services import sources as sources_service
from app.services.docs import COMMENT_IMPORT, DEFAULT_SECTION, SLUG_RE
from app.services.github import MAX_FILE_SIZE, GitHubClient, GitHubError
from app.services.sources import SourceError

KIND_TECH = "tech"

# Расширения файлов документации (шаг 5.4: только .md и .markdown).
DOC_EXTENSIONS = (".md", ".markdown")

# Изображения — те же типы, что и при ручной загрузке (шаг 2.5).
IMAGE_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg", ".bmp"})

# Состояния файла источника (раздел 8.5) и их подписи для интерфейса.
STATUS_NEW = "new"
STATUS_CHANGED = "changed"
STATUS_UNCHANGED = "unchanged"
STATUS_CONFLICT = "conflict"
STATUS_SKIPPED = "skipped"
STATUS_TITLES = {
    STATUS_NEW: "новый",
    STATUS_CHANGED: "изменён",
    STATUS_UNCHANGED: "без изменений",
    STATUS_CONFLICT: "конфликт",
    STATUS_SKIPPED: "пропущен",
}

# Markdown-ссылка на изображение (CommonMark): ![alt](url "необязательный
# заголовок"). Путь с пробелами записывается либо кодированием (%20),
# либо в угловых скобках — <file name.png>; поддерживаются обе формы.
_IMAGE_REF_RE = re.compile(
    r"!\[([^\]]*)\]\((?:<([^>]*)>|([^)\s]+))(?:\s+\"[^\"]*\")?\s*\)"
)

# Первый заголовок `# ` (уровень 1, начало строки).
_H1_RE = re.compile(r"^#\s+(.+?)\s*$", re.MULTILINE)

# Схемы ссылок, которые не трогаются при импорте изображений (8.4).
_ABSOLUTE_PREFIXES = ("http://", "https://", "//", "#", "mailto:", "data:")


# ----------------------------------------------------------------------
# Чистые правила сопоставления «файл — статья» (раздел 8.3)
# ----------------------------------------------------------------------
def decode_markdown(data: bytes) -> str:
    """Декодировать файл: UTF-8 без BOM, при неудаче — cp1251."""
    if data.startswith(b"\xef\xbb\xbf"):
        data = data[3:]
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("cp1251", errors="replace")


def file_slug(rel_path: str) -> str | None:
    """Slug из относительного пути: без расширения, в нижнем регистре.

    None — если в пути есть символы, недопустимые в Slug (пробелы,
    кириллица, точки в имени папки), или путь длиннее 150 символов.
    """
    stem = posixpath.splitext(rel_path)[0].strip().lower()
    if not stem or len(stem) > 150 or not SLUG_RE.match(stem):
        return None
    return stem


def file_title(content: str | None, rel_path: str) -> str:
    """Заголовок статьи: первый `# ` в файле, иначе имя файла."""
    if content:
        match = _H1_RE.search(content)
        if match:
            return match.group(1).strip()[:255]
    return posixpath.splitext(posixpath.basename(rel_path))[0][:255]


def file_section(rel_path: str) -> str:
    """Раздел — имя папки файла; файл в корне папки источника — «Общее»."""
    folder = posixpath.basename(posixpath.dirname(rel_path))
    return folder[:100] if folder else DEFAULT_SECTION


def relative_path(path: str, folder: str) -> str | None:
    """Путь файла относительно папки источника (None — файл вне папки)."""
    folder = (folder or "").strip().strip("/")
    if not folder:
        return path.lstrip("/")
    prefix = folder.rstrip("/") + "/"
    if path == folder or path.startswith(prefix):
        return path[len(prefix) :] if path.startswith(prefix) else ""
    return None


def matches_masks(path: str, include: str) -> bool:
    """Файл подходит под маски источника (список через запятую)."""
    name = posixpath.basename(path)
    masks = [mask.strip() for mask in (include or "").split(",") if mask.strip()]
    return any(fnmatch(name, mask) for mask in masks)


def image_refs(text: str) -> list[re.Match]:
    """Ссылки на изображения в тексте Markdown (в порядке следования)."""
    return list(_IMAGE_REF_RE.finditer(text))


def resolve_image_path(url: str, md_path: str) -> str | None:
    """Путь изображения в репозитории по ссылке из файла.

    Абсолютные адреса (http://, https:// и другие схемы) и якоря
    возвращаются как None — они при импорте не меняются. Относительный
    путь разрешается от папки файла, путь от корня репозитория
    (начинается с «/») — от корня. Кодированные символы (%20 и другие)
    декодируются: GitHub API ожидает настоящий путь файла, а не адрес
    из ссылки, иначе путь кодируется повторно и файл не находится.
    """
    clean = url.strip()
    if clean.startswith(_ABSOLUTE_PREFIXES):
        return None
    clean = clean.split("#", 1)[0].split("?", 1)[0]
    if not clean:
        return None
    if clean.startswith("<") and clean.endswith(">"):
        clean = clean[1:-1]
    clean = unquote(clean)
    if clean.startswith("/"):  # от корня репозитория
        return posixpath.normpath(clean.lstrip("/"))
    base = posixpath.dirname(md_path)
    return posixpath.normpath(posixpath.join(base, clean)) if base else posixpath.normpath(clean)


# ----------------------------------------------------------------------
# Просмотр файлов перед импортом (шаг 5.3)
# ----------------------------------------------------------------------
@dataclass
class FilePreview:
    """Файл источника с состоянием относительно базы."""

    path: str          # полный путь в репозитории
    rel_path: str      # путь относительно папки источника
    slug: str | None
    title: str         # по имени файла (текст скачивается при импорте)
    section: str
    size: int
    sha: str
    status: str        # new / changed / unchanged / conflict / skipped
    reason: str | None
    doc_id: int | None


def _status_for(
    source: dict, entry, program_id: int, kind: str = KIND_TECH
) -> tuple[str, str | None, int | None]:
    """Состояние файла: сравнение sha со статьёй и проверка локальных правок.

    Статья ищется по Slug внутри выбранного вида документации
    (``kind``): один и тот же файл может быть импортирован и в
    техническую, и в пользовательскую документацию как две статьи.
    Статья не редактировалась после импорта, если её текущая ревизия
    создана импортом (`Origin = github`): правка в редакторе или
    восстановление ревизии делает `Origin` другим, и файл попадает
    в конфликты (раздел 8.5).
    """
    rel = relative_path(entry.path, source["Path"]) or ""
    slug = file_slug(rel)
    if slug is None:
        return STATUS_SKIPPED, "Недопустимое имя файла для Slug (пробелы или спецсимволы).", None
    doc = docs_service.get_doc_by_slug(program_id, kind, slug)
    if doc is None:
        return STATUS_NEW, None, None
    if doc.get("SourceSha") == entry.sha:
        return STATUS_UNCHANGED, None, doc["ID"]
    current = docs_service.get_current_revision(doc["ID"])
    if current is not None and current.get("Origin") == "github":
        return STATUS_CHANGED, None, doc["ID"]
    if doc.get("SourceRepo"):
        reason = "Статья изменена локально после прошлого импорта."
    else:
        reason = "Статья с таким Slug создана локально, а не импортом."
    return STATUS_CONFLICT, reason, doc["ID"]


def _source_files(source: dict, client: GitHubClient) -> list:
    """Файлы дерева репозитория в папке источника под масками."""
    tree = client.get_tree(source["Owner"], source["Repo"], source["Branch"])
    files = []
    for entry in sorted((e for e in tree if not e.is_dir), key=lambda e: e.path):
        rel = relative_path(entry.path, source["Path"])
        if rel is None or rel == "":
            continue
        if not matches_masks(entry.path, source["Include"]):
            continue
        files.append(entry)
    return files


def preview_files(source: dict, client: GitHubClient, kind: str = KIND_TECH) -> dict:
    """Файлы источника с состояниями для диалога импорта (шаг 5.3).

    Новые и изменённые файлы в диалоге включены; «без изменений» и
    конфликты выключены и не импортируются. Состояния считаются для
    выбранного вида документации ``kind`` (техническая по умолчанию):
    один и тот же файл в другом виде — «новый».
    """
    program_id = source["ProgramID"]
    entries = _source_files(source, client)
    files: list[FilePreview] = []
    for entry in entries:
        rel = relative_path(entry.path, source["Path"]) or ""
        status, reason, doc_id = _status_for(source, entry, program_id, kind)
        if status != STATUS_SKIPPED and not entry.path.lower().endswith(DOC_EXTENSIONS):
            status, reason = STATUS_SKIPPED, (
                "Импортируются только файлы .md и .markdown "
                "(маска источника охватывает другие файлы)."
            )
        if status != STATUS_SKIPPED and entry.size > MAX_FILE_SIZE:
            status, reason = STATUS_SKIPPED, "Файл больше 100 МБ."
        files.append(
            FilePreview(
                path=entry.path,
                rel_path=rel,
                slug=file_slug(rel),
                title=file_title(None, rel),
                section=file_section(rel),
                size=entry.size,
                sha=entry.sha,
                status=status,
                reason=reason,
                doc_id=doc_id,
            )
        )
    if not files:
        raise SourceError(
            "В папке источника нет файлов документации: проверьте ветку, папку "
            "и маску файлов (по умолчанию *.md).",
            404,
        )
    counts = {key: 0 for key in (STATUS_NEW, STATUS_CHANGED, STATUS_UNCHANGED, STATUS_CONFLICT, STATUS_SKIPPED)}
    for item in files:
        counts[item.status] += 1
    return {
        "files": [preview_view(item) for item in files],
        "counts": counts,
        "source": sources_service.source_view(source),
    }


def preview_view(item: FilePreview) -> dict:
    """Файл для ответа API."""
    return {
        "Path": item.path,
        "RelPath": item.rel_path,
        "Slug": item.slug,
        "Title": item.title,
        "Section": item.section,
        "Size": item.size,
        "Sha": item.sha,
        "Status": item.status,
        "State": STATUS_TITLES[item.status],
        "Reason": item.reason,
        "DocID": item.doc_id,
    }


# ----------------------------------------------------------------------
# Импорт файлов и изображений (шаг 5.4)
# ----------------------------------------------------------------------
@dataclass
class _ImportedImage:
    """Загруженное изображение до вставки в базу."""

    placeholder: str
    mime_type: str
    data: bytes
    caption: str


def _unique_placeholder(base: str, taken: set[str]) -> str:
    """Свободный плейсхолдер: совпадение имени — суффикс _2, _3 (8.4)."""
    if base not in taken:
        return base
    number = 2
    while f"{base}_{number}" in taken:
        number += 1
    return f"{base}_{number}"


def _download_images(
    text: str,
    md_path: str,
    source: dict,
    client: GitHubClient,
    taken: set[str],
    image_limit: int,
) -> tuple[str, list[_ImportedImage], list[str]]:
    """Загрузить изображения по относительным ссылкам и заменить ссылки.

    Возвращает текст с маркерами `[[img:...]]`, список изображений
    и список сообщений о пропущенных ссылках (недопустимый тип,
    размер, повреждённый файл, ошибка сети — ссылка не меняется).
    """
    images: list[_ImportedImage] = []
    warnings: list[str] = []
    pieces: list[str] = []
    cursor = 0
    for match in image_refs(text):
        # группа 2 — путь в угловых скобках, группа 3 — обычный
        alt, url = match.group(1), match.group(2) or match.group(3)
        pieces.append(text[cursor : match.start()])
        cursor = match.end()
        repo_path = resolve_image_path(url, md_path)
        if repo_path is None:
            pieces.append(match.group(0))  # абсолютная ссылка — не меняется
            continue
        extension = posixpath.splitext(repo_path)[1].lower()
        if extension not in IMAGE_EXTENSIONS:
            pieces.append(match.group(0))
            warnings.append(
                f"{repo_path}: тип не поддерживается (допустимы PNG, JPG, "
                "JPEG и BMP), ссылка оставлена как есть."
            )
            continue
        try:
            data = client.get_file(source["Owner"], source["Repo"], repo_path, source["Branch"])
        except GitHubError as exc:
            pieces.append(match.group(0))
            warnings.append(f"{repo_path}: {exc}")
            continue
        if len(data) > image_limit:
            pieces.append(match.group(0))
            warnings.append(
                f"{repo_path}: изображение больше лимита {image_limit // (1024 * 1024)} МБ."
            )
            continue
        from app.api.images import detect_image_type, normalize_placeholder

        mime = detect_image_type(data)
        if mime is None:
            pieces.append(match.group(0))
            warnings.append(f"{repo_path}: файл не является изображением PNG, JPEG или BMP.")
            continue
        # Имя файла нормализуется как при загрузке: пробелы и скобки
        # («Снимок экрана 1.png») заменяются на «_», иначе маркер
        # [[img:…]] с пробелом не находится предпросмотром статьи.
        base = normalize_placeholder(posixpath.splitext(posixpath.basename(repo_path))[0])
        placeholder = _unique_placeholder(base, taken)
        taken.add(placeholder)
        images.append(
            _ImportedImage(
                placeholder=placeholder,
                mime_type=mime,
                data=data,
                caption=alt.strip()[:255],
            )
        )
        pieces.append(f"[[img:{placeholder}]]")
    pieces.append(text[cursor:])
    return "".join(pieces), images, warnings


def _set_source_fields(doc_id: int, source: dict, path: str, sha: str) -> None:
    """Заполнить поля источника у статьи (SourceRepo, Path, Sha, SyncedAt)."""
    execute(
        "UPDATE `documentation` SET `SourceRepo` = :repo, `SourcePath` = :path, "
        "`SourceSha` = :sha, `SourceSyncedAt` = NOW() WHERE `ID` = :id",
        repo=f"{source['Owner']}/{source['Repo']}", path=path, sha=sha, id=doc_id,
    )


def _import_one(
    source: dict,
    entry,
    client: GitHubClient,
    user: str,
    image_limit: int,
    kind: str = KIND_TECH,
) -> tuple[str, str | None, list[str]]:
    """Импортировать один файл. Возвращает (результат, ошибка, предупреждения).

    результат: created / updated / unchanged / conflict / error.
    Существующая статья ищется по Slug внутри вида ``kind``; «unchanged» —
    контрольная сумма совпала: файл пропускается без ревизии (раздел 8.5).
    Ошибка и конфликт не отменяют остальные файлы; предупреждения —
    о пропущенных изображениях (ссылки в тексте не менялись).
    """
    rel = relative_path(entry.path, source["Path"]) or ""
    slug = file_slug(rel)
    if slug is None:
        return "error", "Недопустимое имя файла для Slug.", []
    if not entry.path.lower().endswith(DOC_EXTENSIONS):
        return "error", "Импортируются только файлы .md и .markdown.", []
    program_id = source["ProgramID"]
    existing = docs_service.get_doc_by_slug(program_id, kind, slug)
    if existing is not None and existing.get("SourceSha") == entry.sha:
        return "unchanged", None, []

    data = client.get_file(
        source["Owner"], source["Repo"], entry.path, source["Branch"], size_hint=entry.size
    )
    content = decode_markdown(data)
    title = file_title(content, rel)
    section = file_section(rel)

    # Плейсхолдеры свободны: у новой статьи изображений нет, а при
    # обновлении прежние изображения удаляются после записи (ниже) —
    # повторный импорт того же файла сохраняет имена без суффиксов.
    taken: set[str] = set()
    content, images, warnings = _download_images(
        content, entry.path, source, client, taken, image_limit
    )

    if existing is None:
        doc = docs_service.create_doc(
            program_id=program_id,
            kind=kind,
            section=section,
            title=title,
            slug=slug,
            content=content,
            sort_order=0,
            user=user,
            comment=COMMENT_IMPORT,
            origin="github",
        )
        doc_id = doc["ID"]
        outcome = "created"
    else:
        doc_id = existing["ID"]
        current = docs_service.get_current_revision(doc_id)
        if current is not None and current.get("Origin") != "github":
            return "conflict", (
                "Статья изменена локально после прошлого импорта — "
                "файл перенесён в конфликты."
            ), []
        try:
            docs_service.update_doc(
                doc_id,
                kind=kind,
                section=section,
                title=title,
                content=content,
                sort_order=existing.get("SortOrder") or 0,
                user=user,
                program_id=program_id,
                base_rev_id=current["ID"] if current else None,
                comment=COMMENT_IMPORT,
                origin="github",
            )
        except docs_service.DocConflictError as exc:
            return "error", f"Статья изменена во время импорта: {exc}", []
        outcome = "updated"
        execute("DELETE FROM `documentation_image` WHERE `DocID` = :id", id=doc_id)

    for image in images:
        execute(
            "INSERT INTO `documentation_image` "
            "(`DocID`, `Placeholder`, `MimeType`, `Data`, `Caption`) "
            "VALUES (:doc, :ph, :mime, :data, :caption)",
            doc=doc_id, ph=image.placeholder, mime=image.mime_type,
            data=image.data, caption=image.caption or None,
        )
    _set_source_fields(doc_id, source, entry.path, entry.sha)
    return outcome, None, warnings


def run_import(
    source: dict,
    paths: list[str],
    client: GitHubClient,
    user: str,
    image_limit: int,
    progress=None,
    kind: str = KIND_TECH,
) -> dict:
    """Импортировать выбранные файлы (задание шага 5.4).

    Статьи создаются в виде документации ``kind`` (техническая по
    умолчанию, пользовательская — при выборе в диалоге импорта).
    Файлы обрабатываются по очереди; ошибка одного не отменяет
    остальные. Возвращает итог: импортировано, обновлено, пропущено,
    ошибок, число предложенных записей об обновлениях (шаг 5.6).
    """
    program_id = source["ProgramID"]
    drafts_before = len(changes_service.list_drafts(program_id))
    entries = {
        entry.path: entry
        for entry in client.get_tree(source["Owner"], source["Repo"], source["Branch"])
        if not entry.is_dir
    }
    total = len(paths)
    imported = updated = skipped = 0
    errors: list[dict] = []
    warnings: list[dict] = []
    for index, path in enumerate(paths, start=1):
        entry = entries.get(path)
        if entry is None:
            errors.append({"path": path, "error": "Файл исчез из репозитория."})
            skipped += 1
        else:
            try:
                outcome, error, file_warnings = _import_one(
                    source, entry, client, user, image_limit, kind
                )
            except GitHubError as exc:
                outcome, error, file_warnings = "error", str(exc), []
            except docs_service.DocConflictError as exc:
                outcome, error, file_warnings = "error", str(exc), []
            if outcome == "created":
                imported += 1
            elif outcome == "updated":
                updated += 1
            else:  # conflict и error — файл не записан
                skipped += 1
            if error:
                errors.append({"path": path, "error": error})
            for warning in file_warnings:
                warnings.append({"path": path, "error": warning})
        if progress is not None:
            progress(
                processed=index, total=total, imported=imported,
                updated=updated, skipped=skipped, errors=errors,
            )
    commit_sha = client.get_branch_commit(source["Owner"], source["Repo"], source["Branch"])
    execute(
        "UPDATE `program_repo` SET `LastCommitSha` = :sha, `LastSyncAt` = NOW() "
        "WHERE `ID` = :id",
        sha=commit_sha, id=source["ID"],
    )
    drafts_proposed = len(changes_service.list_drafts(program_id)) - drafts_before
    return {
        "total": total,
        "imported": imported,
        "updated": updated,
        "skipped": skipped,
        "errors": errors,
        "warnings": warnings,
        "drafts_proposed": drafts_proposed,
    }


# ----------------------------------------------------------------------
# Конфликты повторного импорта (шаг 5.5)
# ----------------------------------------------------------------------
def collect_conflicts(program_id: int, client: GitHubClient) -> list[dict]:
    """Статьи программы с конфликтом «локальная правка против GitHub».

    Конфликт: статья импортирована, файл в репозитории изменился,
    а текущая ревизия статьи создана не импортом. Ответ содержит
    локальный и удаленный текст для сравнения.

    Статья ищется по Slug в обоих видах документации: файл мог быть
    импортирован и в техническую, и в пользовательскую — это две
    статьи, и конфликт каждой показывается отдельно.
    """
    conflicts: list[dict] = []
    for source in sources_service.list_sources(program_id):
        for entry in _source_files(source, client):
            rel = relative_path(entry.path, source["Path"]) or ""
            slug = file_slug(rel)
            if slug is None:
                continue
            for kind in docs_service.KINDS:
                doc = docs_service.get_doc_by_slug(program_id, kind, slug)
                if doc is None or doc.get("SourceSha") == entry.sha:
                    continue
                _append_conflict(conflicts, source, entry, doc, client)
    return conflicts


def _append_conflict(
    conflicts: list[dict], source: dict, entry, doc: dict, client: GitHubClient
) -> None:
    """Добавить конфликт статьи, если её правка локальная (шаг 5.5)."""
    current = docs_service.get_current_revision(doc["ID"])
    if current is not None and current.get("Origin") == "github":
        return  # просто изменён, конфликтов нет
    remote_content = None
    try:
        remote_content = decode_markdown(
            client.get_file(
                source["Owner"], source["Repo"], entry.path,
                source["Branch"], size_hint=entry.size,
            )
        )
    except GitHubError:
        remote_content = None  # файл недоступен — сравнение недоступно
    conflicts.append(
        {
            "DocID": doc["ID"],
            "DocTitle": doc["Title"],
            "Slug": doc["Slug"],
            "Kind": doc["Kind"],
            "SourceID": source["ID"],
            "Source": source["RepoFull"],
            "Branch": source["Branch"],
            "Path": entry.path,
            "RemoteSha": entry.sha,
            "LocalContent": current.get("Content") if current else doc.get("Content"),
            "RemoteContent": remote_content,
            "Reason": (
                "Статья изменена локально после прошлого импорта."
                if doc.get("SourceRepo")
                else "Статья с таким Slug создана локально, а не импортом."
            ),
        }
    )


def resolve_conflict(
    doc_id: int, action: str, client: GitHubClient, user: str, image_limit: int
) -> dict:
    """Разрешить конфликт статьи (шаг 5.5).

    `take_github` — заменить локальный текст версией из GitHub (новая
    ревизия, записи об обновлениях извлекаются как при правке);
    `keep_local` — оставить локальную версию и запомнить контрольную
    сумму файла, чтобы файл перестал быть конфликтом.
    """
    if action not in ("take_github", "keep_local"):
        raise SourceError(
            "Действие конфликта — take_github (взять из GitHub) или "
            "keep_local (оставить локальную версию).",
            400,
        )
    doc = docs_service.get_doc(doc_id)
    if doc is None:
        raise SourceError("Статья не найдена.", 404)
    if not doc.get("SourceRepo"):
        raise SourceError("У статьи нет источника GitHub.", 400)
    owner_repo = str(doc["SourceRepo"])
    owner, _, repo = owner_repo.partition("/")
    row = sources_service.get_source_for_doc(
        doc["ProgramID"], owner, repo, doc.get("SourcePath") or ""
    )
    if row is None:
        raise SourceError("Источник статьи не найден среди источников программы.", 404)

    tree = client.get_tree(row["Owner"], row["Repo"], row["Branch"])
    entry = next((e for e in tree if not e.is_dir and e.path == doc["SourcePath"]), None)
    if entry is None:
        raise SourceError(
            "Файл статьи не найден в репозитории: возможно, он был удалён.",
            404,
        )

    if action == "keep_local":
        execute(
            "UPDATE `documentation` SET `SourceSha` = :sha, `SourceSyncedAt` = NOW() "
            "WHERE `ID` = :id",
            sha=entry.sha, id=doc_id,
        )
        return {"DocID": doc_id, "Action": action, "Status": "kept"}

    data = client.get_file(row["Owner"], row["Repo"], doc["SourcePath"], row["Branch"], size_hint=entry.size)
    content = decode_markdown(data)
    rel = relative_path(doc["SourcePath"], row["Path"]) or doc["SourcePath"]
    # прежние изображения удаляются после записи — имена свободны
    taken: set[str] = set()
    content, images, _warnings = _download_images(
        content, doc["SourcePath"], row, client, taken, image_limit
    )
    current = docs_service.get_current_revision(doc_id)
    try:
        docs_service.update_doc(
            doc_id,
            # Вид статьи не меняется при разрешении конфликта: статья
            # могла быть перенесена в пользовательскую документацию.
            kind=doc["Kind"],
            section=file_section(rel),
            title=file_title(content, rel),
            content=content,
            sort_order=doc.get("SortOrder") or 0,
            user=user,
            program_id=doc["ProgramID"],
            base_rev_id=current["ID"] if current else None,
            comment=COMMENT_IMPORT,
            origin="github",
        )
    except docs_service.DocConflictError as exc:
        raise SourceError(f"Статья изменена во время разрешения конфликта: {exc}", 409) from exc
    execute("DELETE FROM `documentation_image` WHERE `DocID` = :id", id=doc_id)
    for image in images:
        execute(
            "INSERT INTO `documentation_image` "
            "(`DocID`, `Placeholder`, `MimeType`, `Data`, `Caption`) "
            "VALUES (:doc, :ph, :mime, :data, :caption)",
            doc=doc_id, ph=image.placeholder, mime=image.mime_type,
            data=image.data, caption=image.caption or None,
        )
    _set_source_fields(doc_id, row, doc["SourcePath"], entry.sha)
    return {"DocID": doc_id, "Action": action, "Status": "updated"}


__all__ = [
    "DOC_EXTENSIONS",
    "IMAGE_EXTENSIONS",
    "STATUS_CHANGED",
    "STATUS_CONFLICT",
    "STATUS_NEW",
    "STATUS_SKIPPED",
    "STATUS_TITLES",
    "STATUS_UNCHANGED",
    "collect_conflicts",
    "decode_markdown",
    "file_section",
    "file_slug",
    "file_title",
    "image_refs",
    "matches_masks",
    "preview_files",
    "preview_view",
    "relative_path",
    "resolve_conflict",
    "resolve_image_path",
    "run_import",
]
