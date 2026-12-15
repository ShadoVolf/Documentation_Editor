"""Интеграционные тесты API источников и импорта из GitHub (шаги 5.1–5.6).

Выполняются на тестовой базе (CI: MySQL 8). GitHub подменяется
репозиторием в памяти через `httpx.MockTransport` — обращений в сеть
нет. Проверяются критерии готовности шагов:

5.1 — несколько источников у программы; добавление, правка, удаление;
      дубликат отклоняется; поля проверяются; подсказка веток
      репозитория для поля «Ветка»;
5.3 — preview показывает файлы с состояниями «новый», «изменён»,
      «без изменений», «конфликт» и правила «файл — статья»
      (Slug, заголовок, раздел); понятные ошибки (нет файлов,
      репозиторий не найден);
5.4 — импорт в фоне: статьи Kind = tech с полями источника, первая
      ревизия «Импорт из GitHub» (Origin = github); изображения по
      относительным ссылкам с плейсхолдерами и подписями; абсолютные
      ссылки не меняются; ошибка одного файла не отменяет остальные;
5.5 — повторный импорт без изменений не создаёт ревизий; локальная
      правка не перезаписывается; конфликт виден и разрешается
      «взять из GitHub» и «оставить локальную»;
5.6 — после импорта предложенные записи об обновлениях ждут
      подтверждения; повторно не предлагаются.
"""
from __future__ import annotations

import hashlib
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from app import db as app_db
from app.api import sources as sources_api
from app.config import Config
from app.server import create_app
from app.services import changes as changes_service
from app.services.github import GitHubClient
from tests.conftest import make_test_config, seed_programs

XRW = {"X-Requested-With": "XMLHttpRequest"}

OWNER, REPO = "example", "docs"

OVERVIEW_V1 = "# Обзор\n\nПрограмма измеряет параметры.\n"
OVERVIEW_V2 = (
    "# Обзор\n\nПрограмма измеряет параметры резонаторов.\n\n"
    "## История изменений\n\n### Версия 2 (05.12.2026)\n\n"
    "- Добавлен быстрый режим расчёта\n"
)
INSTALL = (
    "# Установка\n\nРаспакуйте архив.\n\n"
    "![Скриншот установки](../images/screenshot.png)\n\n"
    "![Логотип](https://example.com/logo.png)\n"
)
PNG = b"\x89PNG\r\n\x1a\n" + b"screenshot-bytes" * 10


class FakeRepo:
    """Репозиторий GitHub в памяти: дерево, содержимое, коммит.

    Файлы — словарь «путь → байты»; sha блоба — SHA1 содержимого,
    поэтому изменение файла меняет контрольную сумму (как в GitHub).
    """

    def __init__(self):
        self.files: dict[str, bytes] = {}
        # пути, содержимое которых «недоступно» (для проверок ошибок)
        self.hide_content: set[str] = set()

    def set(self, path: str, data: bytes) -> None:
        self.files[path] = data

    def remove(self, path: str) -> None:
        self.files.pop(path, None)

    def sha(self, path: str) -> str:
        return hashlib.sha1(self.files[path]).hexdigest()

    def commit(self) -> str:
        return hashlib.sha1("".join(sorted(self.files)).encode("utf-8")).hexdigest()

    def tree_payload(self) -> dict:
        entries: list[dict] = []
        dirs: set[str] = set()
        for path in self.files:
            parts = path.split("/")
            for depth in range(1, len(parts)):
                dirs.add("/".join(parts[:depth]))
        for folder in sorted(dirs):
            entries.append({"path": folder, "mode": "040000", "type": "tree", "sha": "d" * 40})
        for path in sorted(self.files):
            entries.append({
                "path": path, "mode": "100644", "type": "blob",
                "sha": self.sha(path), "size": len(self.files[path]),
            })
        return {"sha": "t" * 40, "tree": entries, "truncated": False}

    def handler(self, request: httpx.Request) -> httpx.Response:
        raw_path = request.url.raw_path.decode().split("?", 1)[0]
        if raw_path == f"/repos/{OWNER}/{REPO}/git/trees/main":
            return httpx.Response(200, json=self.tree_payload())
        if raw_path == f"/repos/{OWNER}/{REPO}/commits/main":
            return httpx.Response(200, json={"sha": self.commit()})
        if raw_path == f"/repos/{OWNER}/{REPO}/branches":
            return httpx.Response(200, json=[
                {"name": "main", "commit": {"sha": self.commit()}},
                {"name": "feature/stage-5", "commit": {"sha": "b" * 40}},
                {"name": "Main_test", "commit": {"sha": "c" * 40}},
            ])
        prefix = f"/repos/{OWNER}/{REPO}/contents/"
        if raw_path.startswith(prefix):
            path = raw_path[len(prefix):]
            if path in self.files and path not in self.hide_content:
                return httpx.Response(200, content=self.files[path])
            return httpx.Response(404, json={"message": "Not Found"})
        return httpx.Response(404, json={"message": "Not Found"})

    def client(self) -> GitHubClient:
        return GitHubClient(transport=httpx.MockTransport(self.handler))


@pytest.fixture
def repo():
    fake = FakeRepo()
    fake.set("docs/overview.md", OVERVIEW_V1.encode("utf-8"))
    fake.set("docs/guide/install.md", INSTALL.encode("utf-8"))
    fake.set("docs/images/screenshot.png", PNG)
    return fake


@pytest.fixture
def client(prepared_schema, repo, monkeypatch):
    cfg = make_test_config()
    app_db.reset_engine(cfg)
    changes_service.set_config(cfg)
    monkeypatch.setattr(sources_api, "_github", lambda _request: repo.client())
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


def add_source(client, program_id: int, **overrides) -> dict:
    payload = {"Owner": OWNER, "Repo": REPO, "Branch": "main", "Path": "docs", "Include": "*.md"}
    payload.update(overrides)
    response = client.post(f"/api/programs/{program_id}/sources", headers=XRW, json=payload)
    assert response.status_code == 200, response.text
    return response.json()


def wait_job(client, job_id: str) -> dict:
    """Дождаться завершения задания импорта (фоновой поток)."""
    for _ in range(200):
        job = client.get(f"/api/jobs/{job_id}").json()
        if job["Status"] != "running":
            return job
        time.sleep(0.05)
    pytest.fail("Задание импорта не завершилось за 10 секунд")


def run_import(client, source_id: int, paths: list[str], kind: str = "tech") -> dict:
    response = client.post(
        f"/api/sources/{source_id}/import",
        headers=XRW, json={"Paths": paths, "Kind": kind},
    )
    assert response.status_code == 200, response.text
    return wait_job(client, response.json()["job_id"])


def preview(client, source_id: int, kind: str = "tech") -> dict:
    response = client.post(
        f"/api/sources/{source_id}/preview?kind={kind}", headers=XRW, json={}
    )
    assert response.status_code == 200, response.text
    return response.json()


def doc_by_slug(program_id: int, slug: str, kind: str = "tech") -> dict | None:
    return app_db.fetchone(
        "SELECT `ID`, `Kind`, `Section`, `Title`, `Slug`, `Content`, `SourceRepo`, "
        "`SourcePath`, `SourceSha` FROM `documentation` "
        "WHERE `ProgramID` = :pid AND `Kind` = :kind AND `Slug` = :slug",
        pid=program_id, kind=kind, slug=slug,
    )


def revisions(doc_id: int) -> list[dict]:
    return app_db.fetchall(
        "SELECT `RevNo`, `Title`, `Comment`, `Origin` FROM `documentation_revision` "
        "WHERE `DocID` = :id ORDER BY `RevNo`",
        id=doc_id,
    )


def edit_doc_via_api(client, doc_id: int, content: str, title: str = "Обзор") -> None:
    """Правка статьи в редакторе: ревизия с Origin = edit.

    Вид документации берётся из карточки статьи — как в редакторе,
    иначе правка молча переносила бы статью в другой вид.
    """
    card = client.get(f"/api/docs/{doc_id}").json()
    response = client.put(f"/api/docs/{doc_id}", headers=XRW, json={
        "Kind": card["Kind"], "Section": card["Section"], "Title": title,
        "Content": content, "SortOrder": card["SortOrder"],
        "BaseRevID": card["Revision"]["ID"],
    })
    assert response.status_code == 200, response.text


# ----------------------------------------------------------------------
# Шаг 5.1: источники программы
# ----------------------------------------------------------------------
class TestSourcesCrud:
    def test_add_list_update_delete(self, client, program_id):
        created = add_source(client, program_id)
        assert created["Owner"] == OWNER and created["Repo"] == REPO
        assert created["RepoFull"] == f"{OWNER}/{REPO}"
        assert created["Branch"] == "main" and created["Path"] == "docs"
        assert created["Include"] == "*.md"
        assert created["LastSyncAt"] is None

        listed = client.get(f"/api/programs/{program_id}/sources").json()["sources"]
        assert [source["ID"] for source in listed] == [created["ID"]]

        updated = client.put(
            f"/api/sources/{created['ID']}", headers=XRW,
            json={"Owner": OWNER, "Repo": REPO, "Branch": "dev", "Path": "", "Include": "*.markdown"},
        )
        assert updated.status_code == 200, updated.text
        assert updated.json()["Branch"] == "dev"

        deleted = client.delete(f"/api/sources/{created['ID']}", headers=XRW)
        assert deleted.status_code == 200
        assert client.get(f"/api/programs/{program_id}/sources").json()["sources"] == []

    def test_two_sources_for_one_program(self, client, program_id):
        """Для одной программы можно указать несколько источников."""
        first = add_source(client, program_id)
        second = add_source(client, program_id, Repo="other", Path="")
        third = add_source(client, program_id, Repo="third", Path="docs/guide")
        listed = client.get(f"/api/programs/{program_id}/sources").json()["sources"]
        assert {source["ID"] for source in listed} == {first["ID"], second["ID"], third["ID"]}

    def test_duplicate_rejected(self, client, program_id):
        add_source(client, program_id)
        response = client.post(
            f"/api/programs/{program_id}/sources", headers=XRW,
            json={"Owner": OWNER, "Repo": REPO, "Branch": "main", "Path": "docs", "Include": "*.md"},
        )
        assert response.status_code == 409

    def test_invalid_owner(self, client, program_id):
        response = client.post(
            f"/api/programs/{program_id}/sources", headers=XRW,
            json={"Owner": "владелец", "Repo": REPO, "Branch": "main", "Path": "", "Include": "*.md"},
        )
        assert response.status_code == 400
        assert "Владелец" in response.json()["detail"]

    def test_invalid_mask(self, client, program_id):
        response = client.post(
            f"/api/programs/{program_id}/sources", headers=XRW,
            json={"Owner": OWNER, "Repo": REPO, "Branch": "main", "Path": "", "Include": "docs/*.md"},
        )
        assert response.status_code == 400

    def test_program_not_found(self, client):
        response = client.post(
            "/api/programs/999/sources", headers=XRW,
            json={"Owner": OWNER, "Repo": REPO, "Branch": "main", "Path": "", "Include": "*.md"},
        )
        assert response.status_code == 404

    def test_source_not_found(self, client):
        assert client.get("/api/jobs/unknown").status_code == 404
        assert client.post("/api/sources/999/preview", headers=XRW, json={}).status_code == 404
        response = client.post("/api/sources/999/import", headers=XRW, json={"Paths": ["a.md"]})
        assert response.status_code == 404

    def test_branches_hint(self, client):
        """Ветки репозитория для подсказки в поле «Ветка» (шаг 5.1).

        Имена приходят как на GitHub, включая регистр: Main_test
        и main_test — разные ветки, подсказка исключает опечатки.
        """
        response = client.get(
            "/api/github/branches", params={"owner": OWNER, "repo": REPO})
        assert response.status_code == 200
        assert response.json() == {"branches": ["main", "feature/stage-5", "Main_test"]}

    def test_branches_hint_invalid_owner(self, client):
        response = client.get(
            "/api/github/branches", params={"owner": "владелец", "repo": REPO})
        assert response.status_code == 400
        assert "Владелец" in response.json()["detail"]

    def test_branches_hint_repo_not_found(self, client):
        """Несуществующий репозиторий — 404 с именем репозитория."""
        response = client.get(
            "/api/github/branches", params={"owner": OWNER, "repo": "missing"})
        assert response.status_code == 404
        assert f"{OWNER}/missing" in response.json()["detail"]


# ----------------------------------------------------------------------
# Шаг 5.3: просмотр файлов перед импортом
# ----------------------------------------------------------------------
class TestPreview:
    def test_all_files_new_with_mapping(self, client, program_id):
        source = add_source(client, program_id)
        data = preview(client, source["ID"])
        files = {file["Path"]: file for file in data["files"]}
        # маска *.md и папка docs: только два файла
        assert set(files) == {"docs/overview.md", "docs/guide/install.md"}
        overview = files["docs/overview.md"]
        assert overview["Status"] == "new" and overview["State"] == "новый"
        assert overview["Slug"] == "overview"
        assert overview["Title"] == "overview"          # до скачивания — имя файла
        assert overview["Section"] == "Общее"
        assert overview["Sha"] and overview["Size"] > 0
        install = files["docs/guide/install.md"]
        assert install["Slug"] == "guide/install" and install["Section"] == "guide"
        assert data["counts"]["new"] == 2

    def test_preview_statuses_counted_per_kind(self, client, program_id):
        """Состояния preview считаются по выбранному виду: файл,
        импортированный в техническую, в пользовательской — «новый»."""
        source = add_source(client, program_id)
        run_import(client, source["ID"], ["docs/overview.md"])

        tech = preview(client, source["ID"], kind="tech")
        tech_overview = next(f for f in tech["files"] if f["Path"] == "docs/overview.md")
        assert tech_overview["Status"] == "unchanged"

        user = preview(client, source["ID"], kind="user")
        user_overview = next(f for f in user["files"] if f["Path"] == "docs/overview.md")
        assert user_overview["Status"] == "new"

    def test_preview_rejects_invalid_kind(self, client, program_id):
        source = add_source(client, program_id)
        response = client.post(
            f"/api/sources/{source['ID']}/preview?kind=other", headers=XRW, json={}
        )
        assert response.status_code == 400
        assert "tech или user" in response.json()["detail"]

    def test_mask_and_folder_filtering(self, client, program_id, repo):
        repo.set("docs/notes.txt", "текст".encode("utf-8"))
        repo.set("other/readme.md", b"# Other")
        source = add_source(client, program_id, Include="*.markdown")
        repo.set("docs/guide/spec.markdown", "# Спецификация".encode("utf-8"))
        data = preview(client, source["ID"])
        assert [file["Path"] for file in data["files"]] == ["docs/guide/spec.markdown"]

    def test_empty_folder_error(self, client, program_id):
        source = add_source(client, program_id, Path="empty")
        response = client.post(f"/api/sources/{source['ID']}/preview", headers=XRW, json={})
        assert response.status_code == 404
        assert "нет файлов документации" in response.json()["detail"]

    def test_repo_not_found_error(self, client, program_id, monkeypatch):
        def broken_repo(_request):
            return GitHubClient(
                transport=httpx.MockTransport(
                    lambda _request: httpx.Response(404, json={"message": "Not Found"})
                )
            )
        monkeypatch.setattr(sources_api, "_github", broken_repo)
        source = add_source(client, program_id)
        response = client.post(f"/api/sources/{source['ID']}/preview", headers=XRW, json={})
        assert response.status_code == 404
        assert "не найдены" in response.json()["detail"]


# ----------------------------------------------------------------------
# Шаг 5.4: импорт файлов и изображений
# ----------------------------------------------------------------------
class TestImport:
    def test_import_creates_user_docs(self, client, program_id, repo):
        """Импорт в пользовательскую документацию: Kind = user, ревизия
        импорта и поля источника — как у технической."""
        source = add_source(client, program_id)
        job = run_import(client, source["ID"], ["docs/overview.md"], kind="user")
        assert job["Status"] == "done"
        assert job["Imported"] == 1 and job["Skipped"] == 0

        overview = doc_by_slug(program_id, "overview", kind="user")
        assert overview is not None
        assert overview["Kind"] == "user"
        assert overview["Title"] == "Обзор"
        assert overview["Content"] == OVERVIEW_V1
        assert overview["SourceRepo"] == f"{OWNER}/{REPO}"
        assert overview["SourcePath"] == "docs/overview.md"
        assert overview["SourceSha"] == repo.sha("docs/overview.md")
        # техническая документация не затронута
        assert doc_by_slug(program_id, "overview", kind="tech") is None
        # первая ревизия — импорт из GitHub
        revs = revisions(overview["ID"])
        assert [rev["Origin"] for rev in revs] == ["github"]

    def test_same_file_in_both_kinds_is_two_docs(self, client, program_id, repo):
        """Один файл в технической и пользовательской — две статьи:
        повторный импорт в каждый вид не мешает другому."""
        source = add_source(client, program_id)
        run_import(client, source["ID"], ["docs/overview.md"])
        job = run_import(client, source["ID"], ["docs/overview.md"], kind="user")
        assert job["Imported"] == 1

        tech = doc_by_slug(program_id, "overview", kind="tech")
        user = doc_by_slug(program_id, "overview", kind="user")
        assert tech is not None and user is not None
        assert tech["ID"] != user["ID"]
        # повторный импорт в каждый вид — «без изменений»
        again_tech = run_import(client, source["ID"], ["docs/overview.md"])
        again_user = run_import(client, source["ID"], ["docs/overview.md"], kind="user")
        assert again_tech["Imported"] == 0 and again_tech["Skipped"] == 1
        assert again_user["Imported"] == 0 and again_user["Skipped"] == 1

    def test_import_rejects_invalid_kind(self, client, program_id):
        source = add_source(client, program_id)
        response = client.post(
            f"/api/sources/{source['ID']}/import",
            headers=XRW, json={"Paths": ["docs/overview.md"], "Kind": "other"},
        )
        assert response.status_code == 400
        assert "tech или user" in response.json()["detail"]

    def test_import_creates_tech_docs_with_source_fields(self, client, program_id, repo):
        source = add_source(client, program_id)
        job = run_import(client, source["ID"], ["docs/overview.md", "docs/guide/install.md"])
        assert job["Status"] == "done"
        assert job["Imported"] == 2 and job["Updated"] == 0 and job["Skipped"] == 0

        overview = doc_by_slug(program_id, "overview")
        assert overview is not None
        assert overview["Kind"] == "tech"
        assert overview["Title"] == "Обзор"                # из первого заголовка
        assert overview["Section"] == "Общее"
        assert overview["Content"] == OVERVIEW_V1
        assert overview["SourceRepo"] == f"{OWNER}/{REPO}"
        assert overview["SourcePath"] == "docs/overview.md"
        assert overview["SourceSha"] == repo.sha("docs/overview.md")

        install = doc_by_slug(program_id, "guide/install")
        assert install["Title"] == "Установка"
        assert install["Section"] == "guide"

        # первая ревизия — «Импорт из GitHub», Origin = github
        revs = revisions(overview["ID"])
        assert [rev["Origin"] for rev in revs] == ["github"]
        assert revs[0]["Comment"] == "Импорт из GitHub"

        # синхронизация источника запомнена
        row = app_db.fetchone(
            "SELECT `LastCommitSha`, `LastSyncAt` FROM `program_repo` WHERE `ID` = :id",
            id=source["ID"],
        )
        assert row["LastCommitSha"] == repo.commit()
        assert row["LastSyncAt"] is not None

    def test_import_images_and_placeholders(self, client, program_id):
        source = add_source(client, program_id)
        run_import(client, source["ID"], ["docs/guide/install.md"])
        install = doc_by_slug(program_id, "guide/install")
        # относительная ссылка заменена маркером, абсолютная не тронута
        assert "[[img:screenshot]]" in install["Content"]
        assert "https://example.com/logo.png" in install["Content"]
        assert "](images/screenshot.png)" not in install["Content"]
        images = app_db.fetchall(
            "SELECT `Placeholder`, `MimeType`, `Caption`, OCTET_LENGTH(`Data`) AS `Size` "
            "FROM `documentation_image` WHERE `DocID` = :id",
            id=install["ID"],
        )
        assert len(images) == 1
        assert images[0]["Placeholder"] == "screenshot"
        assert images[0]["MimeType"] == "image/png"
        assert images[0]["Caption"] == "Скриншот установки"   # alt как подпись
        assert images[0]["Size"] == len(PNG)

    def test_same_image_names_get_suffixes(self, client, program_id, repo):
        repo.set(
            "docs/two.md",
            "![Первая](images/a.png)\n\n![Вторая](guide/a.png)\n".encode("utf-8"),
        )
        repo.set("docs/images/a.png", b"\x89PNG\r\n\x1a\nfirst")
        repo.set("docs/guide/a.png", b"\x89PNG\r\n\x1a\nsecond")
        source = add_source(client, program_id)
        run_import(client, source["ID"], ["docs/two.md"])
        doc = doc_by_slug(program_id, "two")
        images = app_db.fetchall(
            "SELECT `Placeholder`, `Caption` FROM `documentation_image` "
            "WHERE `DocID` = :id ORDER BY `Placeholder`",
            id=doc["ID"],
        )
        assert [image["Placeholder"] for image in images] == ["a", "a_2"]
        assert "[[img:a]]" in doc["Content"] and "[[img:a_2]]" in doc["Content"]

    def test_bad_image_left_as_link_with_warning(self, client, program_id, repo):
        repo.set("docs/broken.md", "![Не картинка](images/fake.png)\n".encode("utf-8"))
        repo.set("docs/images/fake.png", b"not an image at all")
        source = add_source(client, program_id)
        job = run_import(client, source["ID"], ["docs/broken.md"])
        doc = doc_by_slug(program_id, "broken")
        # файл импортирован, ссылка не заменена, предупреждение в итогах
        assert job["Imported"] == 1
        assert "](images/fake.png)" in doc["Content"]
        assert any("fake.png" in problem["error"] for problem in job["Warnings"])
        assert app_db.fetchone(
            "SELECT `ID` FROM `documentation_image` WHERE `DocID` = :id", id=doc["ID"]
        ) is None

    def test_cp1251_file_decoded(self, client, program_id, repo):
        repo.set("docs/old.md", "# Параметры\n\nСтарая кодировка.".encode("cp1251"))
        source = add_source(client, program_id)
        run_import(client, source["ID"], ["docs/old.md"])
        doc = doc_by_slug(program_id, "old")
        assert doc["Title"] == "Параметры"
        assert "Старая кодировка." in doc["Content"]

    def test_error_in_one_file_does_not_cancel_others(self, client, program_id, repo):
        source = add_source(client, program_id)
        repo.remove("docs/guide/install.md")   # файл исчез между просмотром и импортом
        job = run_import(client, source["ID"], ["docs/overview.md", "docs/guide/install.md"])
        assert job["Imported"] == 1 and job["Skipped"] == 1
        assert any(
            "install.md" in problem["path"] for problem in job["Errors"]
        )
        assert doc_by_slug(program_id, "overview") is not None

    def test_import_without_selection_is_rejected(self, client, program_id):
        source = add_source(client, program_id)
        response = client.post(
            f"/api/sources/{source['ID']}/import", headers=XRW, json={"Paths": []}
        )
        assert response.status_code == 400

# ----------------------------------------------------------------------
# Шаги 5.5 и 5.6: повторный импорт, конфликты, записи об обновлениях
# ----------------------------------------------------------------------
class TestReimport:
    def test_reimport_without_changes_no_new_revisions(self, client, program_id, repo):
        source = add_source(client, program_id)
        run_import(client, source["ID"], ["docs/overview.md", "docs/guide/install.md"])
        before = revisions(doc_by_slug(program_id, "overview")["ID"])
        job = run_import(client, source["ID"], ["docs/overview.md", "docs/guide/install.md"])
        assert job["Imported"] == 0 and job["Updated"] == 0 and job["Skipped"] == 2
        assert revisions(doc_by_slug(program_id, "overview")["ID"]) == before
        # повторный просмотр — все файлы «без изменений»
        data = preview(client, source["ID"])
        assert all(file["Status"] == "unchanged" for file in data["files"])
        assert data["counts"]["unchanged"] == 2

    def test_changed_file_updates_doc_with_new_revision_and_drafts(
        self, client, program_id, repo
    ):
        """Изменённый файл обновляет статью, создаёт ревизию и записи (5.5, 5.6)."""
        source = add_source(client, program_id)
        run_import(client, source["ID"], ["docs/overview.md"])
        repo.set("docs/overview.md", OVERVIEW_V2.encode("utf-8"))

        data = preview(client, source["ID"])
        changed = next(file for file in data["files"] if file["Path"] == "docs/overview.md")
        assert changed["Status"] == "changed" and changed["State"] == "изменён"

        job = run_import(client, source["ID"], ["docs/overview.md"])
        assert job["Updated"] == 1 and job["Imported"] == 0
        doc = doc_by_slug(program_id, "overview")
        assert "резонаторов" in doc["Content"]
        assert doc["SourceSha"] == repo.sha("docs/overview.md")
        revs = revisions(doc["ID"])
        assert [rev["Origin"] for rev in revs] == ["github", "github"]
        assert revs[1]["Comment"] == "Импорт из GitHub"

        # 5.6: предложенные записи об обновлениях ждут подтверждения
        drafts = client.get(f"/api/programs/{program_id}/change-drafts").json()["drafts"]
        texts = {draft["Text"] for draft in drafts}
        assert "Добавлена статья «Обзор»" in texts              # первый импорт
        assert "Добавлен быстрый режим расчёта" in texts        # пункт блока изменений
        assert "Программа измеряет параметры резонаторов." in texts  # по сравнению ревизий
        assert job["DraftsProposed"] >= 2

        # повторный импорт без изменений не предлагает записи повторно
        drafts_before = len(
            client.get(f"/api/programs/{program_id}/change-drafts").json()["drafts"]
        )
        job = run_import(client, source["ID"], ["docs/overview.md"])
        assert job["DraftsProposed"] == 0
        drafts_after = len(
            client.get(f"/api/programs/{program_id}/change-drafts").json()["drafts"]
        )
        assert drafts_after == drafts_before

    def test_local_edit_is_conflict_and_not_overwritten(self, client, program_id, repo):
        source = add_source(client, program_id)
        run_import(client, source["ID"], ["docs/overview.md"])
        doc = doc_by_slug(program_id, "overview")
        edit_doc_via_api(client, doc["ID"], "# Обзор\n\nЛокальная правка.\n")
        repo.set("docs/overview.md", OVERVIEW_V2.encode("utf-8"))

        data = preview(client, source["ID"])
        conflicted = next(file for file in data["files"] if file["Path"] == "docs/overview.md")
        assert conflicted["Status"] == "conflict"
        assert "изменена локально" in conflicted["Reason"]

        job = run_import(client, source["ID"], ["docs/overview.md"])
        assert job["Imported"] == 0 and job["Updated"] == 0 and job["Skipped"] == 1
        # локальная правка не перезаписана
        assert "Локальная правка." in doc_by_slug(program_id, "overview")["Content"]

    def test_local_article_with_same_slug_is_conflict(self, client, program_id):
        response = client.post("/api/docs", headers=XRW, json={
            "ProgramID": program_id, "Kind": "tech", "Section": "Общее",
            "Title": "Локальный обзор", "Slug": "overview", "Content": "Свой текст.",
        })
        assert response.status_code == 200, response.text
        source = add_source(client, program_id)
        data = preview(client, source["ID"])
        conflicted = next(file for file in data["files"] if file["Slug"] == "overview")
        assert conflicted["Status"] == "conflict"
        assert "создана локально" in conflicted["Reason"]
        job = run_import(client, source["ID"], ["docs/overview.md"])
        assert job["Imported"] == 0 and job["Skipped"] == 1
        assert "Свой текст." in doc_by_slug(program_id, "overview")["Content"]


class TestConflicts:
    def test_conflict_of_moved_doc_keeps_user_kind(self, client, program_id, repo):
        """Перенесённая в пользовательскую статья: конфликт виден по её
        виду, разрешение «взять из GitHub» не возвращает её в техническую."""
        source = add_source(client, program_id)
        run_import(client, source["ID"], ["docs/overview.md"])
        doc_id = doc_by_slug(program_id, "overview")["ID"]

        # Перенос статьи в пользовательскую документацию (кнопка
        # «Перенести…»: PUT с другим Kind и теми же полями).
        card = client.get(f"/api/docs/{doc_id}").json()
        moved = client.put(f"/api/docs/{doc_id}", headers=XRW, json={
            "Kind": "user", "Section": card["Section"], "Title": card["Title"],
            "Content": card["Content"], "SortOrder": card["SortOrder"],
            "BaseRevID": card["Revision"]["ID"],
        })
        assert moved.status_code == 200, moved.text
        assert doc_by_slug(program_id, "overview", kind="user") is not None
        assert doc_by_slug(program_id, "overview", kind="tech") is None

        # Локальная правка и изменение файла в репозитории — конфликт.
        edit_doc_via_api(client, doc_id, "# Обзор\n\nЛокальная правка.\n")
        repo.set("docs/overview.md", OVERVIEW_V2.encode("utf-8"))
        conflicts = client.get(f"/api/programs/{program_id}/conflicts").json()["conflicts"]
        assert len(conflicts) == 1
        assert conflicts[0]["DocID"] == doc_id
        assert conflicts[0]["Kind"] == "user"

        resolved = client.post(
            f"/api/conflicts/{doc_id}/resolve", headers=XRW, json={"Action": "take_github"}
        )
        assert resolved.status_code == 200, resolved.text
        # Статья обновлена версией из GitHub и осталась пользовательской.
        doc = doc_by_slug(program_id, "overview", kind="user")
        assert "резонаторов" in doc["Content"]
        assert doc_by_slug(program_id, "overview", kind="tech") is None

    def test_conflict_list_and_take_github(self, client, program_id, repo):
        source = add_source(client, program_id)
        run_import(client, source["ID"], ["docs/overview.md"])
        doc_id = doc_by_slug(program_id, "overview")["ID"]
        edit_doc_via_api(client, doc_id, "# Обзор\n\nЛокальная правка.\n")
        repo.set("docs/overview.md", OVERVIEW_V2.encode("utf-8"))

        conflicts = client.get(f"/api/programs/{program_id}/conflicts").json()["conflicts"]
        assert len(conflicts) == 1
        conflict = conflicts[0]
        assert conflict["DocID"] == doc_id
        assert conflict["Source"] == f"{OWNER}/{REPO}"
        assert "Локальная правка." in conflict["LocalContent"]
        assert "резонаторов" in conflict["RemoteContent"]
        assert conflict["RemoteSha"] == repo.sha("docs/overview.md")

        resolved = client.post(
            f"/api/conflicts/{doc_id}/resolve", headers=XRW, json={"Action": "take_github"}
        )
        assert resolved.status_code == 200, resolved.text
        assert resolved.json()["Status"] == "updated"
        doc = doc_by_slug(program_id, "overview")
        assert "резонаторов" in doc["Content"]              # версия из GitHub
        assert doc["SourceSha"] == repo.sha("docs/overview.md")
        revs = revisions(doc_id)
        assert revs[-1]["Origin"] == "github"               # новая ревизия импорта
        # конфликт разрешён: список пуст, запись об обновлении предложена
        assert client.get(f"/api/programs/{program_id}/conflicts").json()["conflicts"] == []
        texts = {
            draft["Text"]
            for draft in client.get(f"/api/programs/{program_id}/change-drafts").json()["drafts"]
        }
        assert "Добавлен быстрый режим расчёта" in texts

    def test_keep_local(self, client, program_id, repo):
        source = add_source(client, program_id)
        run_import(client, source["ID"], ["docs/overview.md"])
        doc_id = doc_by_slug(program_id, "overview")["ID"]
        edit_doc_via_api(client, doc_id, "# Обзор\n\nЛокальная правка.\n")
        repo.set("docs/overview.md", OVERVIEW_V2.encode("utf-8"))

        resolved = client.post(
            f"/api/conflicts/{doc_id}/resolve", headers=XRW, json={"Action": "keep_local"}
        )
        assert resolved.status_code == 200
        assert resolved.json()["Status"] == "kept"
        doc = doc_by_slug(program_id, "overview")
        assert "Локальная правка." in doc["Content"]        # локальная версия сохранена
        assert doc["SourceSha"] == repo.sha("docs/overview.md")  # сумма запомнена
        revs = revisions(doc_id)
        assert revs[-1]["Origin"] == "edit"                 # новая ревизия не создавалась
        # файла больше нет в конфликтах; повторный импорт — без изменений
        assert client.get(f"/api/programs/{program_id}/conflicts").json()["conflicts"] == []
        job = run_import(client, source["ID"], ["docs/overview.md"])
        assert job["Skipped"] == 1 and job["Updated"] == 0

    def test_invalid_action_rejected(self, client, program_id):
        source = add_source(client, program_id)
        run_import(client, source["ID"], ["docs/overview.md"])
        doc_id = doc_by_slug(program_id, "overview")["ID"]
        response = client.post(
            f"/api/conflicts/{doc_id}/resolve", headers=XRW, json={"Action": "force"}
        )
        assert response.status_code == 400

    def test_resolve_unknown_doc(self, client, program_id):
        response = client.post(
            "/api/conflicts/999/resolve", headers=XRW, json={"Action": "keep_local"}
        )
        assert response.status_code == 404


class TestJobApi:
    def test_job_snapshot_fields(self, client, program_id):
        source = add_source(client, program_id)
        response = client.post(
            f"/api/sources/{source['ID']}/import", headers=XRW,
            json={"Paths": ["docs/overview.md"]},
        )
        job_id = response.json()["job_id"]
        job = wait_job(client, job_id)
        for key in [
            "ID", "Kind", "Status", "Total", "Processed", "Imported", "Updated",
            "Skipped", "Errors", "Warnings", "DraftsProposed", "StartedAt", "FinishedAt",
        ]:
            assert key in job, key
        assert job["Kind"] == "import" and job["Status"] == "done"
        assert job["Processed"] == 1 and job["Total"] == 1

    def test_unknown_job(self, client):
        assert client.get("/api/jobs/no-such-job").status_code == 404


# ----------------------------------------------------------------------
# Дополнительные ветки: ошибки, пропуски, граничные случаи
# ----------------------------------------------------------------------
class TestSourceEdgeCases:
    def test_long_repo_name_and_mask(self, client, program_id):
        response = client.post(
            f"/api/programs/{program_id}/sources", headers=XRW,
            json={"Owner": OWNER, "Repo": "r" * 101, "Branch": "main", "Path": "", "Include": "*.md"},
        )
        assert response.status_code == 400
        response = client.post(
            f"/api/programs/{program_id}/sources", headers=XRW,
            json={"Owner": OWNER, "Repo": REPO, "Branch": "main", "Path": "", "Include": "m" * 256},
        )
        assert response.status_code == 400
        response = client.post(
            f"/api/programs/{program_id}/sources", headers=XRW,
            json={"Owner": OWNER, "Repo": REPO, "Branch": "main", "Path": "", "Include": " , "},
        )
        assert response.status_code == 400
        assert "маску" in response.json()["detail"].lower()

    def test_common_articles_have_no_sources(self, client):
        response = client.post(
            "/api/programs/0/sources", headers=XRW,
            json={"Owner": OWNER, "Repo": REPO, "Branch": "main", "Path": "", "Include": "*.md"},
        )
        assert response.status_code == 400
        assert "общим статьям" in response.json()["detail"]

    def test_update_delete_unknown_source(self, client, program_id):
        payload = {"Owner": OWNER, "Repo": REPO, "Branch": "main", "Path": "", "Include": "*.md"}
        assert client.put("/api/sources/999", headers=XRW, json=payload).status_code == 404
        assert client.delete("/api/sources/999", headers=XRW).status_code == 404

    def test_update_to_duplicate_rejected(self, client, program_id):
        first = add_source(client, program_id)
        second = add_source(client, program_id, Path="other")
        response = client.put(
            f"/api/sources/{second['ID']}", headers=XRW,
            json={"Owner": OWNER, "Repo": REPO, "Branch": "main", "Path": "docs", "Include": "*.md"},
        )
        assert response.status_code == 409
        assert first["ID"] != second["ID"]

    def test_github_client_from_config(self):
        """_github строит клиент из config.ini (токен, адрес, тайм-аут)."""
        from starlette.requests import Request

        app = create_app(Config())
        request = Request(scope={"type": "http", "app": app})
        with sources_api._github(request) as gh:
            assert gh._client.base_url == "https://api.github.com"
        # Token не задаётся — заголовка Authorization нет
        with sources_api._github(request) as gh:
            assert "authorization" not in gh._client.headers

    def test_import_start_failure(self, client, program_id, monkeypatch):
        """Сбой запуска потока задания — понятная ошибка, клиент закрыт."""
        from app.services import jobs as jobs_service

        source = add_source(client, program_id)

        def broken_start(*_args, **_kwargs):
            raise RuntimeError("потоки недоступны")

        monkeypatch.setattr(jobs_service, "start_job", broken_start)
        response = client.post(
            f"/api/sources/{source['ID']}/import", headers=XRW, json={"Paths": ["docs/overview.md"]}
        )
        assert response.status_code == 500
        assert "Не удалось запустить импорт" in response.json()["detail"]


class TestPreviewEdgeCases:
    def test_invalid_slug_file_is_skipped(self, client, program_id, repo):
        repo.set("docs/мой файл.md", "# Имя с пробелом".encode("utf-8"))
        source = add_source(client, program_id)
        data = preview(client, source["ID"])
        skipped = next(f for f in data["files"] if f["Path"] == "docs/мой файл.md")
        assert skipped["Status"] == "skipped" and skipped["Slug"] is None
        assert "Slug" in skipped["Reason"]
        assert data["counts"]["skipped"] == 1

    def test_non_markdown_file_with_wide_mask(self, client, program_id, repo):
        repo.set("docs/data.csv", b"a,b,c")
        source = add_source(client, program_id, Include="*")
        data = preview(client, source["ID"])
        by_path = {f["Path"]: f for f in data["files"]}
        assert by_path["docs/data.csv"]["Status"] == "skipped"
        assert by_path["docs/overview.md"]["Status"] == "new"
        assert by_path["docs/images/screenshot.png"]["Status"] == "skipped"

    def test_oversize_file_is_skipped(self, client, program_id, repo, monkeypatch):
        from app.services import importer as importer_service

        monkeypatch.setattr(importer_service, "MAX_FILE_SIZE", 10)
        source = add_source(client, program_id)
        data = preview(client, source["ID"])
        overview = next(f for f in data["files"] if f["Path"] == "docs/overview.md")
        assert overview["Status"] == "skipped"
        assert "100 МБ" in overview["Reason"]


class TestImportEdgeCases:
    def test_three_same_image_names(self, client, program_id, repo):
        repo.set(
            "docs/three.md",
            "![Первая](images/a.png)\n\n![Вторая](guide/a.png)\n\n![Третья](deep/a.png)\n".encode("utf-8"),
        )
        repo.set("docs/images/a.png", b"\x89PNG\r\n\x1a\none")
        repo.set("docs/guide/a.png", b"\x89PNG\r\n\x1a\ntwo")
        repo.set("docs/deep/a.png", b"\x89PNG\r\n\x1a\nthree")
        source = add_source(client, program_id)
        run_import(client, source["ID"], ["docs/three.md"])
        doc = doc_by_slug(program_id, "three")
        placeholders = [
            row["Placeholder"]
            for row in app_db.fetchall(
                "SELECT `Placeholder` FROM `documentation_image` WHERE `DocID` = :id "
                "ORDER BY `Placeholder`",
                id=doc["ID"],
            )
        ]
        # суффиксы _2, _3 — как при ручной загрузке
        assert placeholders == ["a", "a_2", "a_3"]

    def test_import_invalid_and_non_markdown_files(self, client, program_id, repo):
        repo.set("docs/мой файл.md", "# Имя с пробелом".encode("utf-8"))
        repo.set("docs/notes.txt", "заметки".encode("utf-8"))
        source = add_source(client, program_id, Include="*")
        job = run_import(
            client, source["ID"], ["docs/мой файл.md", "docs/notes.txt"]
        )
        assert job["Imported"] == 0 and job["Skipped"] == 2
        errors = {problem["path"]: problem["error"] for problem in job["Errors"]}
        assert "Slug" in errors["docs/мой файл.md"]
        assert ".md и .markdown" in errors["docs/notes.txt"]

    def test_import_file_content_unavailable(self, client, program_id, repo):
        repo.hide_content.add("docs/guide/install.md")
        source = add_source(client, program_id)
        job = run_import(client, source["ID"], ["docs/overview.md", "docs/guide/install.md"])
        assert job["Imported"] == 1 and job["Skipped"] == 1
        assert any(
            problem["path"] == "docs/guide/install.md" for problem in job["Errors"]
        )

    def test_import_doc_edited_during_import(self, client, program_id, repo, monkeypatch):
        """Статья изменена между просмотром и записью — файл не перезаписывается."""
        from app.services import docs as docs_service
        from app.services import importer as importer_service
        from app.services.docs import DocConflictError

        source = add_source(client, program_id)
        run_import(client, source["ID"], ["docs/overview.md"])
        repo.set("docs/overview.md", OVERVIEW_V2.encode("utf-8"))

        def conflicting_update(*_args, **_kwargs):
            raise DocConflictError("Статья была изменена другим пользователем.")

        monkeypatch.setattr(docs_service, "update_doc", conflicting_update)
        source_row = app_db.fetchone(
            "SELECT `ID`, `ProgramID`, `Owner`, `Repo`, `Branch`, `Path`, `Include` "
            "FROM `program_repo` WHERE `ID` = :id",
            id=source["ID"],
        )
        summary = importer_service.run_import(
            source_row, ["docs/overview.md"], repo.client(), "Тест", 4 * 1024 * 1024,
        )
        assert summary["imported"] == 0 and summary["skipped"] == 1
        assert any("изменена" in problem["error"] for problem in summary["errors"])


class TestConflictEdgeCases:
    def test_conflicts_program_not_found(self, client):
        assert client.get("/api/programs/999/conflicts").status_code == 404

    def test_conflicts_github_error(self, client, program_id, monkeypatch):
        def broken_repo(_request):
            return GitHubClient(
                transport=httpx.MockTransport(
                    lambda _request: httpx.Response(404, json={"message": "Not Found"})
                )
            )
        monkeypatch.setattr(sources_api, "_github", broken_repo)
        add_source(client, program_id)
        response = client.get(f"/api/programs/{program_id}/conflicts")
        assert response.status_code == 404
        assert "не найдены" in response.json()["detail"]

    def test_changed_not_edited_is_not_conflict(self, client, program_id, repo):
        source = add_source(client, program_id)
        run_import(client, source["ID"], ["docs/overview.md"])
        repo.set("docs/overview.md", OVERVIEW_V2.encode("utf-8"))
        # файл изменён, статья не редактировалась — конфликтов нет
        assert client.get(f"/api/programs/{program_id}/conflicts").json()["conflicts"] == []

    def test_invalid_slug_ignored_in_conflicts(self, client, program_id, repo):
        source = add_source(client, program_id)
        run_import(client, source["ID"], ["docs/overview.md"])
        doc_id = doc_by_slug(program_id, "overview")["ID"]
        edit_doc_via_api(client, doc_id, "# Обзор\n\nЛокальная правка.\n")
        repo.set("docs/overview.md", OVERVIEW_V2.encode("utf-8"))
        repo.set("docs/мой файл.md", "# Имя с пробелом".encode("utf-8"))
        conflicts = client.get(f"/api/programs/{program_id}/conflicts").json()["conflicts"]
        assert [conflict["DocID"] for conflict in conflicts] == [doc_id]

    def test_conflict_remote_content_unavailable(self, client, program_id, repo):
        source = add_source(client, program_id)
        run_import(client, source["ID"], ["docs/overview.md"])
        doc_id = doc_by_slug(program_id, "overview")["ID"]
        edit_doc_via_api(client, doc_id, "# Обзор\n\nЛокальная правка.\n")
        repo.set("docs/overview.md", OVERVIEW_V2.encode("utf-8"))
        repo.hide_content.add("docs/overview.md")
        conflict = client.get(f"/api/programs/{program_id}/conflicts").json()["conflicts"][0]
        assert conflict["RemoteContent"] is None

    def test_resolve_without_source_on_doc(self, client, program_id):
        response = client.post("/api/docs", headers=XRW, json={
            "ProgramID": program_id, "Kind": "tech", "Section": "Общее",
            "Title": "Локальная", "Slug": "local", "Content": "Текст.",
        })
        doc_id = response.json()["ID"]
        result = client.post(
            f"/api/conflicts/{doc_id}/resolve", headers=XRW, json={"Action": "keep_local"}
        )
        assert result.status_code == 400
        assert "нет источника" in result.json()["detail"]

    def test_resolve_when_source_deleted(self, client, program_id):
        source = add_source(client, program_id)
        run_import(client, source["ID"], ["docs/overview.md"])
        doc_id = doc_by_slug(program_id, "overview")["ID"]
        client.delete(f"/api/sources/{source['ID']}", headers=XRW)
        result = client.post(
            f"/api/conflicts/{doc_id}/resolve", headers=XRW, json={"Action": "keep_local"}
        )
        assert result.status_code == 404
        assert "Источник статьи не найден" in result.json()["detail"]

    def test_resolve_when_file_deleted_from_repo(self, client, program_id, repo):
        source = add_source(client, program_id)
        run_import(client, source["ID"], ["docs/overview.md"])
        doc_id = doc_by_slug(program_id, "overview")["ID"]
        repo.remove("docs/overview.md")
        result = client.post(
            f"/api/conflicts/{doc_id}/resolve", headers=XRW, json={"Action": "keep_local"}
        )
        assert result.status_code == 404
        assert "Файл статьи не найден" in result.json()["detail"]

    def test_resolve_github_error(self, client, program_id, repo, monkeypatch):
        source = add_source(client, program_id)
        run_import(client, source["ID"], ["docs/overview.md"])
        doc_id = doc_by_slug(program_id, "overview")["ID"]
        edit_doc_via_api(client, doc_id, "# Обзор\n\nЛокальная правка.\n")
        repo.set("docs/overview.md", OVERVIEW_V2.encode("utf-8"))
        # содержимое стало недоступно во время разрешения
        repo.hide_content.add("docs/overview.md")
        result = client.post(
            f"/api/conflicts/{doc_id}/resolve", headers=XRW, json={"Action": "take_github"}
        )
        assert result.status_code == 404
        assert "не найдены" in result.json()["detail"]

    def test_resolve_doc_edited_during_resolution(self, client, program_id, repo, monkeypatch):
        from app.services import docs as docs_service
        from app.services import importer as importer_service
        from app.services.docs import DocConflictError

        source = add_source(client, program_id)
        run_import(client, source["ID"], ["docs/overview.md"])
        doc_id = doc_by_slug(program_id, "overview")["ID"]
        edit_doc_via_api(client, doc_id, "# Обзор\n\nЛокальная правка.\n")
        repo.set("docs/overview.md", OVERVIEW_V2.encode("utf-8"))

        def conflicting_update(*_args, **_kwargs):
            raise DocConflictError("Статья была изменена другим пользователем.")

        monkeypatch.setattr(docs_service, "update_doc", conflicting_update)
        with pytest.raises(importer_service.SourceError) as exc_info:
            importer_service.resolve_conflict(
                doc_id, "take_github", repo.client(), "Тест", 4 * 1024 * 1024
            )
        assert exc_info.value.status == 409


class TestSourceForDoc:
    def test_fallback_to_first_source(self, client, program_id):
        """Из нескольких источников одного репозитория — совпадение по папке."""
        from app.services import sources as sources_service

        root_source = add_source(client, program_id, Path="")
        docs_source = add_source(client, program_id, Path="docs")
        found = sources_service.get_source_for_doc(
            program_id, OWNER, REPO, "docs/overview.md"
        )
        assert found["ID"] == docs_source["ID"]
        # путь вне папок источников — первый по порядку
        fallback = sources_service.get_source_for_doc(
            program_id, OWNER, REPO, "other/file.md"
        )
        assert fallback["ID"] == root_source["ID"]
        assert sources_service.get_source_for_doc(
            program_id, "unknown", "repo", "x.md"
        ) is None


class TestImportImageWarnings:
    def test_unsupported_image_type_left_as_link(self, client, program_id, repo):
        repo.set("docs/refs.md", "![Схема](images/schema.gif)\n".encode("utf-8"))
        source = add_source(client, program_id)
        job = run_import(client, source["ID"], ["docs/refs.md"])
        doc = doc_by_slug(program_id, "refs")
        assert job["Imported"] == 1
        assert "](images/schema.gif)" in doc["Content"]
        assert any("тип не поддерживается" in w["error"] for w in job["Warnings"])

    def test_missing_image_left_as_link(self, client, program_id, repo):
        repo.set("docs/refs.md", "![Нет файла](images/absent.png)\n".encode("utf-8"))
        source = add_source(client, program_id)
        job = run_import(client, source["ID"], ["docs/refs.md"])
        doc = doc_by_slug(program_id, "refs")
        assert "](images/absent.png)" in doc["Content"]
        assert any("absent.png" in w["error"] for w in job["Warnings"])

    def test_image_over_limit_left_as_link(self, client, program_id, repo):
        """Изображение больше лимита — ссылка не меняется, предупреждение."""
        from app.services import importer as importer_service

        source = add_source(client, program_id)
        source_row = app_db.fetchone(
            "SELECT `ID`, `ProgramID`, `Owner`, `Repo`, `Branch`, `Path`, `Include` "
            "FROM `program_repo` WHERE `ID` = :id", id=source["ID"],
        )
        summary = importer_service.run_import(
            source_row, ["docs/guide/install.md"], repo.client(), "Тест", 5,
        )
        assert summary["imported"] == 1
        doc = doc_by_slug(program_id, "guide/install")
        assert "](../images/screenshot.png)" in doc["Content"]
        assert any("лимита" in w["error"] for w in summary["warnings"])

    def test_create_conflict_during_import(self, client, program_id, repo, monkeypatch):
        """Slug занят при создании — файл записывается в ошибки, остальные идут."""
        from app.services import docs as docs_service
        from app.services import importer as importer_service
        from app.services.docs import DocConflictError

        def conflicting_create(*_args, **_kwargs):
            raise DocConflictError("Статья с таким Slug уже существует.")

        monkeypatch.setattr(docs_service, "create_doc", conflicting_create)
        source = add_source(client, program_id)
        source_row = app_db.fetchone(
            "SELECT `ID`, `ProgramID`, `Owner`, `Repo`, `Branch`, `Path`, `Include` "
            "FROM `program_repo` WHERE `ID` = :id", id=source["ID"],
        )
        summary = importer_service.run_import(
            source_row, ["docs/overview.md"], repo.client(), "Тест", 4 * 1024 * 1024,
        )
        assert summary["imported"] == 0 and summary["skipped"] == 1
        assert any("Slug" in problem["error"] for problem in summary["errors"])


class TestResolveWithImages:
    def test_take_github_imports_images(self, client, program_id, repo):
        """Разрешение конфликта «взять из GitHub» загружает изображения статьи."""
        source = add_source(client, program_id)
        run_import(client, source["ID"], ["docs/guide/install.md"])
        doc_id = doc_by_slug(program_id, "guide/install")["ID"]
        edit_doc_via_api(client, doc_id, "# Установка\n\nЛокальная правка.\n", title="Установка")
        repo.set("docs/guide/install.md", INSTALL.replace("архив", "новый архив").encode("utf-8"))

        resolved = client.post(
            f"/api/conflicts/{doc_id}/resolve", headers=XRW, json={"Action": "take_github"}
        )
        assert resolved.status_code == 200, resolved.text
        doc = doc_by_slug(program_id, "guide/install")
        assert "новый архив" in doc["Content"]
        assert "[[img:screenshot]]" in doc["Content"]
        images = app_db.fetchall(
            "SELECT `Placeholder` FROM `documentation_image` WHERE `DocID` = :id",
            id=doc_id,
        )
        assert [image["Placeholder"] for image in images] == ["screenshot"]


# ----------------------------------------------------------------------
# source_view: дата приходит datetime из БД и готовой ISO-строкой из view
# ----------------------------------------------------------------------
@pytest.mark.no_db
def test_source_view_datetime_and_prebuilt_view():
    """Повторный source_view над готовым view не падает на LastSyncAt.

    Воспроизводит AttributeError «'str' object has no attribute
    'isoformat'» из трейсбека list_issues: list_sources() возвращает
    view с ISO-строкой LastSyncAt, и ответ API вызывал source_view()
    второй раз — на datetime.isoformat() это падало, как только у
    источника появлялась дата синхронизации.
    """
    from datetime import datetime

    from app.services.sources import source_view

    row = {
        "ID": 7, "ProgramID": 3, "Owner": "example", "Repo": "docs",
        "Branch": "main", "Path": "docs", "Include": "*.md",
        "LastCommitSha": "abc123", "LastSyncAt": datetime(2026, 12, 14, 18, 30, 5),
    }
    once = source_view(row)
    assert once["LastSyncAt"] == "2026-12-14T18:30:05"
    # view на входе (дата — уже строка): возвращается без изменений
    assert source_view(once) == once
    # без синхронизации
    row["LastSyncAt"] = None
    assert source_view(row)["LastSyncAt"] is None
