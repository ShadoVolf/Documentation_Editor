"""Публикация статей в GitHub (шаг 9.3).

Статья отправляется в репозиторий, откуда документация берётся
импортом: файл через API содержимого GitHub, изображения — в подпапку
`images`, маркеры `[[img:…]]` заменяются относительными ссылками.
Защита от перезаписи: если файл в репозитории отличается от версии,
известной редактору, — ошибка 409 с текстами обеих версий.
"""
from __future__ import annotations

import posixpath
import re

from app.db import execute
from app.services import docs as docs_service
from app.services import sources as sources_service
from app.services.export import load_images
from app.services.export.media import image_kind
from app.services.github import GitHubClient, GitHubError

MARKER_RE = re.compile(r"\[\[img:([^\s\]]+)\]\]")
# расширение файла рисунка по типу содержимого (как в источниках GitHub)
EXT_BY_KIND = {"png": "png", "jpeg": "jpg", "bmp": "bmp"}


class PublishError(Exception):
    """Ошибка публикации: статус ответа и доп. данные (тексты для 409)."""

    def __init__(self, message: str, status: int = 400, extra: dict | None = None):
        super().__init__(message)
        self.status = status
        self.extra = extra or {}


def _doc_or_404(doc_id: int) -> dict:
    doc = docs_service.get_doc(doc_id)
    if doc is None:
        raise PublishError("Статья не найдена.", status=404)
    return doc


def _branch_for_sources(sources: list[dict], repo_full: str) -> str:
    for source in sources:
        if f"{source['Owner']}/{source['Repo']}" == repo_full:
            return source["Branch"]
    return "main"


def _default_path(doc: dict, sources: list[dict],
                  source: dict | None) -> tuple[str, str]:
    """Путь файла и ветка по умолчанию: папка источника + Slug.md."""
    if source is None and doc.get("SourceRepo"):
        # статья уже связана с репозиторием: прежний путь и ветка источника
        branch = _branch_for_sources(sources, doc["SourceRepo"])
        return doc["SourcePath"], branch
    chosen = source or (sources[0] if sources else None)
    if chosen is None:
        return f"{doc['Slug']}.md", "main"
    folder = (chosen["Path"] or "").strip("/")
    path = posixpath.join(folder, f"{doc['Slug']}.md") if folder else f"{doc['Slug']}.md"
    return path, chosen["Branch"]


def publish_info(doc_id: int, gh: GitHubClient, token_set: bool) -> dict:
    """Сведения для диалога публикации: источники, путь, файл в репозитории."""
    doc = _doc_or_404(doc_id)
    sources = sources_service.list_sources(doc["ProgramID"]) if doc["ProgramID"] else []
    owner = repo_name = None
    if doc.get("SourceRepo"):
        owner, repo_name = doc["SourceRepo"].split("/", 1)
    elif sources:
        owner, repo_name = sources[0]["Owner"], sources[0]["Repo"]
    default_path, branch = _default_path(doc, sources, None)

    remote = None
    if owner and repo_name:
        info = gh.get_file_info(owner, repo_name, default_path, branch)
        if info:
            remote = {"sha": info["sha"], "size": info["size"],
                      "same": info["sha"] == doc.get("SourceSha")}
    return {
        "doc": {"ID": doc["ID"], "Title": doc["Title"], "Slug": doc["Slug"],
                "SourceRepo": doc.get("SourceRepo"), "SourcePath": doc.get("SourcePath"),
                "SourceSha": doc.get("SourceSha")},
        # list_sources() уже возвращает view: повторный source_view()
        # падал с AttributeError на ISO-строке LastSyncAt (после первой
        # синхронизации источника).
        "sources": sources,
        "default": {
            "path": default_path,
            "branch": branch,
            "message": f"Статья «{doc['Title']}» из редактора документации",
        },
        "remote": remote,
        "token": token_set,
    }


def publish_doc(doc_id: int, payload: dict, gh: GitHubClient) -> dict:
    """Записать статью и её изображения в репозиторий.

    payload: SourceID (источник программы), Path, Branch, Message,
    Overwrite (перезаписать изменённый в репозитории файл).
    """
    doc = _doc_or_404(doc_id)
    sources = sources_service.list_sources(doc["ProgramID"]) if doc["ProgramID"] else []

    source = None
    if payload.get("SourceID"):
        source = sources_service.get_source(int(payload["SourceID"]))
        if source is None or source["ProgramID"] != doc["ProgramID"]:
            raise PublishError("Источник не найден у этой программы.", status=400)

    if source:
        owner, repo_name = source["Owner"], source["Repo"]
    elif doc.get("SourceRepo"):
        owner, repo_name = doc["SourceRepo"].split("/", 1)
    elif sources:
        owner, repo_name = sources[0]["Owner"], sources[0]["Repo"]
    else:
        raise PublishError(
            "У программы нет источника GitHub и статья не связана с репозиторием. "
            "Добавьте источник в диалоге «GitHub…».", status=400)

    default_path, default_branch = _default_path(doc, sources, source)
    path = str(payload.get("Path") or "").strip().lstrip("/") or default_path
    if not path:
        raise PublishError("Путь файла в репозитории не задан.", status=400)
    if not path.lower().endswith((".md", ".markdown")):
        raise PublishError("Путь файла должен оканчиваться на .md или .markdown.", status=400)
    branch = str(payload.get("Branch") or "").strip() or default_branch
    message = str(payload.get("Message") or "").strip()
    if not message:
        message = f"Статья «{doc['Title']}» из редактора документации"
    overwrite = bool(payload.get("Overwrite"))

    # защита от перезаписи: sha в репозитории должен совпадать с известным
    info = gh.get_file_info(owner, repo_name, path, branch)
    sha = None
    if info:
        if info["sha"] != doc.get("SourceSha") and not overwrite:
            remote_text = ""
            try:
                remote_text = gh.get_file(
                    owner, repo_name, path, branch, info["size"]
                ).decode("utf-8", "replace")
            except GitHubError:
                remote_text = ""
            raise PublishError(
                "Файл уже есть в репозитории и отличается от версии, известной "
                "редактору. Проверьте различия; повторите публикацию с флажком "
                "«Перезаписать изменённый файл».", status=409,
                extra={"remote": remote_text, "article": doc["Content"] or "",
                       "path": path, "sha": info["sha"]})
        sha = info["sha"]

    # текст: маркеры [[img:…]] → ссылки на изображения в подпапке images
    images = load_images(doc_id)
    used: dict[str, tuple[str, bytes, str]] = {}
    missing: list[str] = []
    folder = posixpath.dirname(path)
    image_folder = posixpath.join(folder, "images") if folder else "images"

    def marker(match: re.Match) -> str:
        name = match.group(1)
        entry = images.get(name)
        if entry is None:
            missing.append(name)
            return f"[Скриншот {name} еще не добавлен]"
        caption, data = entry
        kind = image_kind(data)
        if kind is None:
            missing.append(name)
            return f"[Скриншот {name} еще не добавлен]"
        extension = EXT_BY_KIND[kind]
        used[name] = (caption, data, extension)
        alt = caption or name
        return f"![{alt}](images/{name}.{extension})"

    content = MARKER_RE.sub(marker, doc["Content"] or "").encode("utf-8")
    new_sha = gh.put_file(owner, repo_name, path, branch, message, content, sha=sha)

    uploaded: list[str] = []
    for name, (_caption, data, extension) in used.items():
        image_path = f"{image_folder}/{name}.{extension}"
        image_info = gh.get_file_info(owner, repo_name, image_path, branch)
        gh.put_file(
            owner, repo_name, image_path, branch,
            f"Изображение {name} статьи «{doc['Title']}»", data,
            sha=image_info["sha"] if image_info else None,
        )
        uploaded.append(image_path)

    # статья связана с источником: повторный импорт видит «без изменений»
    execute(
        "UPDATE `documentation` SET `SourceRepo` = :repo, `SourcePath` = :path, "
        "`SourceSha` = :sha, `SourceSyncedAt` = NOW() WHERE `ID` = :id",
        repo=f"{owner}/{repo_name}", path=path, sha=new_sha, id=doc_id,
    )
    return {
        "ok": True,
        "repo": f"{owner}/{repo_name}",
        "path": path,
        "branch": branch,
        "sha": new_sha,
        "uploaded_images": uploaded,
        "missing_images": sorted(set(missing)),
    }


__all__ = ["PublishError", "publish_doc", "publish_info"]
