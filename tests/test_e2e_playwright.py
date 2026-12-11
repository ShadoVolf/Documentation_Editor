"""Сквозные сценарии раздела 10.3 плана в реальном браузере (шаги 7.2, 8.2, 9.5 и 10.5).

Запускаются только при переменной окружения PLAYWRIGHT_E2E=1 (в CI —
обязательная задача e2e workflow tests.yml). Сервер приложения поднимается
на тестовой базе; браузер Chromium проходит сценарии:

1. первый запуск и мастер подключения к недоступной базе;
2. выбор программы, вида документации, поиск, чтение статьи;
3. создание и редактирование статьи, скриншоты;
4. блок изменений и подтверждение предложенных записей;
5. записи по сравнению версий;
6. конфликт двух пользователей;
7. импорт из GitHub и конфликты версий;
<arg_value>8. история статьи и восстановление;
9. вход по паролю на общем сервере: администратор и редактор;
10. экспорт статьи и документации программы в Word, PDF и статический сайт;
11. публикация статьи в репозиторий на имитации GitHub и защита от перезаписи чужого файла.

API GitHub заменён локальным стабом (фикстура github_stub): он отдаёт
дерево ветки, файлы и коммит так же, как api.github.com, поэтому сценарии
импорта не зависят от сети и токена. Программы и статьи-заготовки
создаются в тестовой базе до действий в браузере; обращения к элементам
страницы — по id, ролям и подписям полей, а не по порядку в документе.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import posixpath
import re
import socket
import struct
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from sqlalchemy import text

playwright = pytest.importorskip(
    "playwright.sync_api", reason="Playwright не установлен (PLAYWRIGHT_E2E=1)"
)

if not os.environ.get("PLAYWRIGHT_E2E"):
    pytest.skip("Сквозные тесты Playwright включаются переменной PLAYWRIGHT_E2E=1",
                allow_module_level=True)

from playwright.sync_api import expect, sync_playwright  # noqa: E402

from tests.conftest import make_test_config, seed_changes, seed_programs  # noqa: E402

# Ожидания — до 10 секунд: сервер, база и браузер работают на одной машине,
# но импорт и перезагрузка страницы занимают больше секунды.
expect.set_options(timeout=10000)

XRW = {"X-Requested-With": "XMLHttpRequest"}

PROGRAM = {"name": "Редактор спецификаций", "file": "spec_editor.exe", "note": "Спецификации"}
EMPTY_PROGRAM = {"name": "Программа без документации", "file": "empty.exe", "note": "Пустая"}
OTHER_PROGRAM = {"name": "Калькулятор", "file": "calc.exe", "note": "Расчёты"}

OWNER, REPO = "stubowner", "stubrepo"

OVERVIEW_V1 = (
    "# Обзор системы\n\n"
    "<script>window.__e2eXss = 1;</script>\n\n"
    "Назначение программы и её основные окна.\n\n"
    "![Экран системы](../images/screen.png)\n"
)
OVERVIEW_V2 = OVERVIEW_V1.replace(
    "Назначение программы и её основные окна.",
    "Назначение программы, её основные окна и панели инструментов.",
)
# Локальная правка — в редакторе, где картинка уже заменена маркером
# (так статья хранится после импорта).
OVERVIEW_LOCAL = OVERVIEW_V2.replace(
    "![Экран системы](../images/screen.png)", "[[img:screen]]"
).replace(
    "Назначение программы, её основные окна и панели инструментов.",
    "Локальная правка статьи.",
)
OVERVIEW_V3 = OVERVIEW_V2.replace("Назначение программы,", "Расширенное описание программы,")
OVERVIEW_V4 = "# Обзор системы\n\nПолностью переписанный обзор из репозитория.\n"
INSTALL = "# Установка\n\nПорядок установки программы.\n"


# ----------------------------------------------------------------------
# Стаб API GitHub
# ----------------------------------------------------------------------
class _GitHubStub:
    """Файлы ветки репозитория; sha — по содержимому, как у git-объектов."""

    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}
        self.requests: list[tuple[str, str | None]] = []
        self.releases: list[dict] = []
        self.base_url = ""

    def sha(self, path: str) -> str:
        return hashlib.sha1(self.files[path]).hexdigest()

    @property
    def commit(self) -> str:
        digest = hashlib.sha1()
        for path in sorted(self.files):
            digest.update(path.encode("utf-8") + self.sha(path).encode("ascii"))
        return digest.hexdigest()

    def set_file(self, path: str, content: str | bytes) -> None:
        self.files[path] = content.encode("utf-8") if isinstance(content, str) else content

    def tree(self) -> list[dict]:
        entries: list[dict] = []
        folders: set[str] = set()
        for path, content in sorted(self.files.items()):
            folder = posixpath.dirname(path)
            while folder and folder not in folders:
                folders.add(folder)
                folder = posixpath.dirname(folder)
            entries.append({
                "path": path, "mode": "100644", "type": "blob",
                "sha": self.sha(path), "size": len(content),
            })
        for folder in sorted(folders):
            entries.append({"path": folder, "mode": "040000", "type": "tree", "sha": "0" * 40})
        return entries


class _StubHandler(BaseHTTPRequestHandler):
    """Ответы как у api.github.com: дерево ветки, файл, коммит."""

    def log_message(self, format, *args):  # noqa: A001 — журнал запросов не нужен
        pass

    def do_GET(self):
        stub: _GitHubStub = self.server.stub  # type: ignore[attr-defined]
        path = urllib.parse.unquote(urllib.parse.urlsplit(self.path).path)
        stub.requests.append((path, self.headers.get("Authorization")))
        match = re.fullmatch(r"/repos/([^/]+)/([^/]+)/(git/trees|contents|commits)/(.+)", path)
        if not match or match.group(1, 2) != (OWNER, REPO):
            if path == f"/repos/{OWNER}/{REPO}/releases":
                return self._send_json(200, stub.releases)
            return self._send_json(404, {"message": "Not Found"})
        kind, rest = match.group(3), match.group(4)
        if kind == "git/trees":
            return self._send_json(200, {"sha": stub.commit, "truncated": False,
                                         "tree": stub.tree()})
        if kind == "commits":
            return self._send_json(200, {"sha": stub.commit})
        if rest not in stub.files:
            return self._send_json(404, {"message": "Not Found"})
        content = stub.files[rest]
        accept = self.headers.get("Accept", "")
        if "raw" not in accept:
            # сведения о файле (шаг 9.3): sha и размер
            return self._send_json(200, {
                "sha": stub.sha(rest), "size": len(content),
            })
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def do_PUT(self):
        """Запись файла через API содержимого (публикация, шаг 9.3)."""
        stub: _GitHubStub = self.server.stub  # type: ignore[attr-defined]
        path = urllib.parse.unquote(urllib.parse.urlsplit(self.path).path)
        match = re.fullmatch(r"/repos/([^/]+)/([^/]+)/contents/(.+)", path)
        if not match or match.group(1, 2) != (OWNER, REPO):
            return self._send_json(404, {"message": "Not Found"})
        length = int(self.headers.get("Content-Length") or 0)
        payload = json.loads(self.rfile.read(length) or b"{}")
        rest = match.group(3)
        given_sha = payload.get("sha")
        if rest in stub.files and given_sha != stub.sha(rest):
            return self._send_json(409, {"message": "sha does not match"})
        if rest not in stub.files and given_sha:
            return self._send_json(409, {"message": "sha does not match"})
        stub.set_file(rest, base64.b64decode(payload["content"]))
        return self._send_json(200, {"content": {"sha": stub.sha(rest)},
                                     "commit": {"sha": stub.commit}})

    def _send_json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture(scope="module")
def github_stub():
    """Локальный стаб API GitHub для сценариев импорта."""
    stub = _GitHubStub()
    server = ThreadingHTTPServer(("127.0.0.1", 0), _StubHandler)
    server.daemon_threads = True
    server.stub = stub  # type: ignore[attr-defined]
    stub.base_url = f"http://127.0.0.1:{server.server_address[1]}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield stub
    server.shutdown()
    server.server_close()


# ----------------------------------------------------------------------
# Браузер
# ----------------------------------------------------------------------
@pytest.fixture(scope="session")
def browser():
    """Chromium для сквозных сценариев.

    Своя фикстура вместо плагина pytest-playwright: сценариям нужен только
    пакет playwright, а неограниченный доступ к API нужен сценарию 6 (два
    пользователя — два контекста браузера).
    """
    with sync_playwright() as playwright_instance:
        yield playwright_instance.chromium.launch()


@pytest.fixture
def page(browser):
    """Страница браузера в отдельном контексте; шаги страницы — до 15 секунд."""
    context = browser.new_context()
    tab = context.new_page()
    tab.set_default_timeout(15000)
    yield tab
    context.close()


# ----------------------------------------------------------------------
# Сервер приложения
# ----------------------------------------------------------------------
def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _start_server(cfg):
    """Запустить uvicorn в фоновом потоке и дождаться /api/health.

    Возвращает (сервер, адрес): should_exit сервера останавливает его."""
    from uvicorn import Config as UvicornConfig
    from uvicorn import Server

    import app.db as app_db
    from app.server import create_app

    port = _free_port()
    holder: dict = {}

    def serve() -> None:
        app_db.reset_engine(cfg)
        app = create_app(cfg)
        server = Server(UvicornConfig(app, host="127.0.0.1", port=port, log_level="error"))
        holder["server"] = server
        server.run()

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{port}"
    for _attempt in range(120):
        try:
            with urllib.request.urlopen(url + "/api/health", timeout=2) as resp:
                if resp.status == 200:
                    break
        except OSError:
            time.sleep(0.25)
    else:
        pytest.fail("Сервер приложения не поднялся для сквозного теста")
    return holder["server"], url


@pytest.fixture(scope="module")
def server_url(prepared_schema, github_stub, tmp_path_factory):
    """Сервер приложения на тестовой базе, со стабом GitHub и временным config.ini."""
    cfg = make_test_config(
        github_api_base=github_stub.base_url,
        source_path=tmp_path_factory.mktemp("e2e-config") / "config.ini",
        server_open_browser=False,
        user_name="Автор теста",
    )
    server, url = _start_server(cfg)
    yield url
    server.should_exit = True


@pytest.fixture
def offline_server_url(github_stub, tmp_path):
    """Сервер без базы: config.ini указывает на закрытый порт (сценарий 1).

    Фикстура действует в пределах одной проверки и запускается после чистки
    таблиц, поэтому движок приложения указывает на недоступную базу на весь
    сценарий."""
    cfg = make_test_config(
        db_port=_free_port(),
        github_api_base=github_stub.base_url,
        source_path=tmp_path / "config.ini",
        server_open_browser=False,
    )
    server, url = _start_server(cfg)
    yield url
    server.should_exit = True


@pytest.fixture
def auth_server_url(github_stub, tmp_path):
    """Сервер с включённым входом по паролю (сценарий 9, шаг 9.1).

    Таблицы пользователей очищает фикстура clean_tables: пользователи
    создаются в самом сценарии.
    """
    cfg = make_test_config(
        github_api_base=github_stub.base_url,
        auth_enabled=True,
        source_path=tmp_path / "config.ini",
        server_open_browser=False,
    )
    server, url = _start_server(cfg)
    yield url
    server.should_exit = True


@pytest.fixture
def offline_auth_server_url(github_stub, tmp_path):
    """Сервер с включённым входом и недоступной базой (сценарий 9: страница входа
    сообщает о базе и предлагает мастер подключения)."""
    cfg = make_test_config(
        db_port=_free_port(),
        github_api_base=github_stub.base_url,
        auth_enabled=True,
        source_path=tmp_path / "config.ini",
        server_open_browser=False,
    )
    server, url = _start_server(cfg)
    yield url
    server.should_exit = True


# ----------------------------------------------------------------------
# Помощники: API, база, страница
# ----------------------------------------------------------------------
def _http(base: str, method: str, path: str, data=None, headers=None):
    """Запрос к API приложения с заголовком интерфейса: (код, ответ JSON)."""
    request = urllib.request.Request(
        base + path, data=data, method=method, headers={**XRW, **(headers or {})}
    )
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            code, body = response.status, response.read()
    except urllib.error.HTTPError as exc:
        code, body = exc.code, exc.read()
    return code, (json.loads(body) if body else None)


def _api(base: str, method: str, path: str, payload: dict | None = None, status: int = 200):
    """Запрос к API; ответ проверяется на ожидаемый код."""
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else None
    code, parsed = _http(base, method, path, data, headers)
    assert code == status, f"{method} {path}: {code} {parsed}"
    return parsed


def _rows(engine, query: str, **params) -> list[dict]:
    with engine.connect() as conn:
        return [dict(row) for row in conn.execute(text(query), params).mappings()]


def _history(engine, program_id: int) -> list[str]:
    rows = _rows(
        engine,
        "SELECT `Text` FROM `programs_changes` WHERE `ProgramID` = :pid ORDER BY `ID`",
        pid=program_id,
    )
    return [row["Text"] for row in rows]


def _clear_drafts(engine) -> None:
    """Убрать записи, предложенные при подготовке данных через API.

    Статья, созданная или изменённая через API, тоже даёт запись
    «Добавлена статья…»; сценарии проверяют предложения из браузера."""
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM `doc_change_entry`"))


def _create_doc(base, program_id, slug, title, content, section="Общее", kind="user") -> dict:
    return _api(base, "POST", "/api/docs", {
        "ProgramID": program_id, "Kind": kind, "Section": section,
        "Title": title, "Slug": slug, "Content": content,
    })


def _update_doc(base, card, content, title=None) -> dict:
    return _api(base, "PUT", f"/api/docs/{card['ID']}", {
        "Kind": card["Kind"], "Section": card["Section"],
        "Title": title or card["Title"], "Content": content,
        "BaseRevID": card["Revision"]["ID"],
    })


def _card(base, doc_id: int) -> dict:
    return _api(base, "GET", f"/api/docs/{doc_id}")


def _png(width: int = 3, height: int = 2) -> bytes:
    """Корректный PNG, как скриншот, загружаемый пользователем."""
    def chunk(kind: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data)) + kind + data
            + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
        )

    raw = b"".join(b"\x00" + bytes((90, 140, 200)) * width for _ in range(height))
    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )


def _upload_image(base, doc_id: int, name: str, placeholder: str | None = None) -> dict:
    """Загрузить PNG как изображение статьи (подготовка данных сценария)."""
    boundary = "----e2e-image-boundary"
    parts = []

    def part(headers: dict[str, str], payload: bytes) -> None:
        head = "".join(f"{key}: {value}\r\n" for key, value in headers.items())
        parts.append(f"--{boundary}\r\n{head}\r\n".encode("utf-8") + payload + b"\r\n")

    part(
        {
            "Content-Disposition": f'form-data; name="file"; filename="{name}"',
            "Content-Type": "image/png",
        },
        _png(),
    )
    if placeholder:
        part({"Content-Disposition": 'form-data; name="placeholder"'}, placeholder.encode("utf-8"))
    body = b"".join(parts) + f"--{boundary}--\r\n".encode("ascii")
    code, parsed = _http(
        base, "POST", f"/api/docs/{doc_id}/images", body,
        {"Content-Type": f"multipart/form-data; boundary={boundary}"},
    )
    assert code == 200, f"загрузка {name}: {code} {parsed}"
    return parsed


def _load_app(page, url: str) -> None:
    """Открыть приложение и дождаться строки состояния (проверки базы)."""
    page.goto(url)
    expect(page.locator("#db-state")).not_to_have_text("")


def _open_program(page, name: str) -> None:
    page.locator("#program-button").click()
    expect(page.locator("#program-panel")).to_be_visible()
    page.locator("#program-search").fill(name)
    page.locator("#program-options [role=option]", has_text=name).click()
    expect(page.locator("#program-name")).to_have_text(name)
    expect(page.locator("#program-panel")).to_be_hidden()


def _open_article(page, title: str) -> None:
    page.locator("#tree-pane .tree-article", has_text=title).first.click()
    expect(page.locator("#view-pane .article__title")).to_have_text(title)


def _refresh_tree(page) -> None:
    """Нажать «Обновить» и дождаться ответа дерева."""
    with page.expect_response(lambda response: "/api/docs" in response.url):
        page.locator("#refresh-button").click()


def _editor(page, *, new: bool) -> None:
    """Открыть редактор (новой статьи при new=True) и вернуть диалог."""
    page.locator("#new-button" if new else "#edit-button").click()
    dialog = page.locator("#editor-dialog")
    expect(dialog).to_be_visible()
    return dialog


def _save(page, dialog) -> None:
    """Сохранить статью и дождаться закрытия редактора."""
    with page.expect_response(lambda response: response.url.endswith("/revisions")
                             or "/api/docs" in response.url):
        dialog.get_by_role("button", name="Сохранить", exact=True).click()
    expect(dialog).to_have_count(0)


def _drafts(page):
    """Диалог «Предлагаемые изменения» (открывается после действия сам)."""
    dialog = page.locator("#drafts-dialog")
    expect(dialog).to_be_visible()
    return dialog


def _draft_texts(dialog) -> list[str]:
    return dialog.locator(".draft-row textarea").evaluate_all("areas => areas.map(a => a.value)")


def _draft_row(dialog, text: str):
    """Строка диалога с записью «text» (текст записи — значение textarea)."""
    return dialog.locator(".draft-row").nth(_draft_texts(dialog).index(text))


def _resolve_drafts(page, action: str) -> None:
    """Записать («Записать») или отклонить («Отклонить») все предложенные записи."""
    dialog = _drafts(page)
    dialog.get_by_role("button", name=f"{action} выбранные", exact=True).click()
    expect(dialog).to_have_count(0)


def _close(dialog) -> None:
    dialog.get_by_role("button", name="Закрыть", exact=True).click()
    expect(dialog).to_have_count(0)


def _confirm(page, title: str, yes: str) -> None:
    """Подтвердить вопрос «title» кнопкой «yes»."""
    box = page.locator(".dialog", has_text=title)
    box.get_by_role("button", name=yes, exact=True).click()
    expect(box).to_have_count(0)


def _sources_panel(page):
    page.locator("#sources-button").click()
    panel = page.locator("#sources-panel")
    expect(panel).to_be_visible()
    return panel


def _preview(page, panel):
    """Открыть просмотр файлов единственного источника."""
    panel.get_by_role("button", name="Просмотреть…", exact=True).click()
    preview = page.locator("#import-preview")
    expect(preview.locator("tr.source-row").first).to_be_visible()
    return preview


def _import_checked(page, preview, count: int):
    """Импортировать выбранные файлы и дождаться итога задания."""
    preview.get_by_role("button", name=f"Импортировать выбранные ({count})", exact=True).click()
    job = page.locator("#import-dialog")
    expect(job.locator(".source-summary")).to_be_visible()
    return job


def _marker_count(dialog) -> int:
    return dialog.locator("#editor-text").evaluate("area => area.value.split('[[img:').length - 1")


def _assert_toolbar_no_overlap(page) -> None:
    """Кнопки и поля панели инструментов не перекрывают друг друга.

    Щелчок по кнопке под другой кнопкой попадает не туда: при ширине окна
    1280–1366 px «Обновить» оказывалась под «Редактировать» (шаг 8.1)."""
    overlaps = page.evaluate("""() => {
        const nodes = [...document.querySelectorAll('.toolbar__rows button, .toolbar__rows input')];
        const boxes = nodes.map((node) => {
            const r = node.getBoundingClientRect();
            return [node.id, r.left, r.right, r.top, r.bottom];
        });
        const found = [];
        for (let i = 0; i < boxes.length; i++) {
            for (let j = i + 1; j < boxes.length; j++) {
                const a = boxes[i], b = boxes[j];
                if (a[1] < b[2] && b[1] < a[2] && a[3] < b[4] && b[3] < a[4]) {
                    found.push(`${a[0]} × ${b[0]}`);
                }
            }
        }
        return found;
    }""")
    assert overlaps == [], f"элементы панели инструментов перекрываются: {overlaps}"


# ----------------------------------------------------------------------
# Сценарии
# ----------------------------------------------------------------------
@pytest.mark.e2e
class TestEndToEnd:
    def test_1_first_start_wizard_with_unreachable_database(
        self, page, offline_server_url, tmp_path
    ):
        """Сценарий 1: первый запуск, база недоступна, мастер подключения."""
        test_cfg = make_test_config()
        config_path = tmp_path / "config.ini"
        closed_port = _api(offline_server_url, "GET", "/api/settings")["settings"]["database.port"]
        _load_app(page, offline_server_url)
        expect(page.locator("#db-state")).to_have_text("База: недоступна")
        assert _api(offline_server_url, "GET", "/api/health")["database"] == "недоступна"

        # Мастер обязателен: закрыть его нельзя, документация не загрузилась.
        wizard = page.locator("#setup-dialog")
        expect(wizard).to_be_visible()
        expect(wizard.get_by_role("button", name="✕")).to_have_count(0)
        expect(page.locator("#tree-pane")).to_have_text("")
        expect(page.locator("#setup-button")).to_be_visible()

        # Поля заполнены параметрами сервера (закрытый порт): понятная ошибка
        # соединения называет адрес сервера.
        expect(wizard.get_by_label("Порт", exact=True)).to_have_value(str(closed_port))
        wizard.get_by_role("button", name="Проверить соединение").click()
        alert = wizard.locator(".field-error")
        expect(alert).to_contain_text("Не удалось подключиться к серверу MySQL")
        assert test_cfg.db_host in alert.text_content()

        # Параметры тестовой базы: проверка соединения, сохранение в config.ini,
        # перезагрузка страницы с документацией.
        for label, value in (
            ("Сервер базы данных", test_cfg.db_host),
            ("Порт", str(test_cfg.db_port)),
            ("Имя базы", test_cfg.db_name),
            ("Пользователь базы", test_cfg.db_user),
            ("Имя автора", "Автор мастера"),
            ("Порт приложения", offline_server_url.rsplit(":", 1)[1]),
        ):
            wizard.get_by_label(label, exact=True).fill(value)
        wizard.get_by_role("button", name="Проверить соединение").click()
        messages = wizard.locator(".setup-messages li")
        expect(messages).to_have_count(3)
        expect(messages.nth(0)).to_contain_text("Соединение установлено, сервер MySQL")
        expect(alert).to_have_text("")
        wizard.get_by_role("button", name="Сохранить и открыть").click()
        expect(page.locator("#db-state")).to_have_text(re.compile("База: ок"))

        expect(page.locator("#setup-dialog")).to_have_count(0)
        expect(page.locator("#setup-button")).to_be_hidden()
        expect(page.locator("#program-name")).to_have_text("Все программы")
        assert _api(offline_server_url, "GET", "/api/health")["database"] == "ок"
        saved = config_path.read_text(encoding="utf-8")
        assert f"port = {test_cfg.db_port}" in saved
        assert "name = Автор мастера" in saved

    def test_2_programs_kinds_search_and_reading(self, page, prepared_schema, server_url):
        """Сценарий 2: программы, вид документации, поиск, чтение статьи."""
        program_id, _empty_id, other_id = seed_programs(
            prepared_schema, [PROGRAM, EMPTY_PROGRAM, OTHER_PROGRAM]
        )
        overview = _create_doc(
            server_url, program_id, "overview", "Обзор редактора", section="Общее",
            content="Общее описание редактора.\n\n[[img:экран]]",
        )
        _create_doc(server_url, program_id, "setup/montage", "Монтаж спецификаций",
                    section="Монтаж", content="Инструкция по монтажу.")
        _create_doc(server_url, program_id, "arch", "Архитектура",
                    section="Архитектура", content="Структура программы.")
        _create_doc(server_url, 0, "common/info", "Общие сведения", "Сведения для всех программ.")
        _create_doc(server_url, other_id, "other", "Чужая статья", "Статья другой программы.")
        _upload_image(server_url, overview["ID"], "экран.png", "экран")
        _clear_drafts(prepared_schema)

        _load_app(page, server_url)
        expect(page.locator("#program-name")).to_have_text("Все программы")
        tree = page.locator("#tree-pane")
        _open_program(page, PROGRAM["name"])

        # Дерево — только статьи программы (и общие); разделы — по алфавиту.
        expect(page.locator("#doc-count")).to_have_text("Статей: 4")
        expect(tree).to_contain_text("Монтаж спецификаций")
        expect(tree).to_contain_text("Общие сведения")
        expect(tree).not_to_contain_text("Чужая статья")
        expect(tree.locator(".tree-section__title")).to_have_text(["Архитектура", "Монтаж", "Общее"])
        assert f"program={program_id}" in page.evaluate("location.hash")

        # Выбранные программа и вид документации сохраняются при перезагрузке.
        page.reload()
        expect(page.locator("#program-name")).to_have_text(PROGRAM["name"])
        expect(page.locator("#kind-switch input[value=user]")).to_be_checked()
        expect(page.locator("#doc-count")).to_have_text("Статей: 4")

        # Свёрнутое состояние раздела сохраняется при «Обновить».
        header = tree.locator(".tree-section__header", has_text="Монтаж")
        header.click()
        expect(header).to_have_attribute("aria-expanded", "false")
        _refresh_tree(page)
        expect(tree.locator(".tree-section__header", has_text="Монтаж")).to_have_attribute(
            "aria-expanded", "false"
        )
        # После «Обновить» выбор программы по-прежнему открывается (шаг 8.1:
        # повторная привязка слушателей закрывала список сразу после открытия).
        page.locator("#program-button").click()
        expect(page.locator("#program-panel")).to_be_visible()
        # Число статей у каждой программы — с правильной формой слова.
        expect(page.locator("#program-options [role=option]")).to_have_text([
            "Все программы",
            f"{OTHER_PROGRAM['name']}1 статья",
            f"{EMPTY_PROGRAM['name']}0 статей",
            f"{PROGRAM['name']}3 статьи",
        ])
        page.locator("#program-search").fill("кальк")
        expect(page.locator("#program-options [role=option]")).to_have_text(
            [f"{OTHER_PROGRAM['name']}1 статья"]
        )
        page.locator("#view-pane").click()
        expect(page.locator("#program-panel")).to_be_hidden()
        tree.locator(".tree-section__header", has_text="Монтаж").click()

        # Вид документации: технических статей нет — «(нет статей)».
        page.get_by_text("Техническая", exact=True).click()
        expect(page.locator("#doc-count")).to_have_text("Статей: 0")
        expect(tree).to_have_text("(нет статей)")
        page.reload()
        expect(page.locator("#kind-switch input[value=tech]")).to_be_checked()
        page.get_by_text("Пользовательская", exact=True).click()
        expect(page.locator("#doc-count")).to_have_text("Статей: 4")

        # Поиск — по названию, тексту и разделу.
        for query, expected in (("архитект", "Архитектура"), ("структура", "Архитектура"),
                                ("монтаж", "Монтаж спецификаций")):
            page.locator("#search-input").fill(query)
            expect(page.locator("#doc-count")).to_have_text("Статей: 1")
            expect(tree.locator(".tree-article")).to_have_text([expected])
        page.locator("#search-input").fill("нет-такого-слова")
        expect(page.locator("#doc-count")).to_have_text("Статей: 0")
        page.locator("#search-input").fill("")
        expect(page.locator("#doc-count")).to_have_text("Статей: 4")

        # Чтение статьи с изображением.
        _open_article(page, "Обзор редактора")
        view = page.locator("#view-pane")
        expect(view).to_contain_text("Общее описание редактора.")
        expect(view.locator(".article__meta")).to_contain_text("Ревизия: №1")
        image = view.locator("img")
        expect(image).to_have_attribute("alt", "экран")
        image.evaluate("img => img.decode()")
        assert image.evaluate("img => img.naturalWidth") == 3
        assert f"doc={overview['ID']}" in page.evaluate("location.hash")

        # Ширина окна: элементы панели инструментов не перекрываются
        # (при 375 px — только вертикальная прокрутка, дерево — в выдвижной панели).
        for width in (1366, 1280, 1024):
            page.set_viewport_size({"width": width, "height": 700})
            _assert_toolbar_no_overlap(page)
        page.set_viewport_size({"width": 375, "height": 700})
        _assert_toolbar_no_overlap(page)
        assert page.evaluate("document.documentElement.scrollWidth") <= 375
        page.locator("#tree-toggle").click()
        expect(page.locator("body")).to_have_class(re.compile(r"\btree-open\b"))
        # Панель выезжает 0,2 с: ждём её появления на экране.
        page.wait_for_function(
            "document.getElementById('tree-pane').getBoundingClientRect().left >= -0.5"
        )

    def test_3_create_edit_delete_article_with_screenshots(self, page, prepared_schema, server_url):
        """Сценарий 3: создание статьи, разметка, предпросмотр, скриншоты, удаление."""
        program_id, _ = seed_programs(prepared_schema, [PROGRAM, EMPTY_PROGRAM])
        _load_app(page, server_url)
        _open_program(page, PROGRAM["name"])

        # «Новая» дважды подряд — один диалог, а не два (этап 8).
        page.locator("#new-button").click()
        page.locator("#new-button").dispatch_event("click")
        expect(page.locator("#editor-dialog")).to_have_count(1)
        dialog = page.locator("#editor-dialog")

        # Пустые заголовок и Slug: ошибки у полей, статья не создана. Сервер
        # проверяет поля по очереди: сначала заголовок, затем Slug.
        dialog.get_by_role("button", name="Сохранить", exact=True).click()
        expect(dialog.locator("#editor-error-title")).to_have_text("Заголовок обязателен.")
        expect(dialog.locator("#editor-error-slug")).to_have_text("")
        dialog.get_by_label("Заголовок", exact=True).fill("Статья сквозного сценария")
        dialog.get_by_role("button", name="Сохранить", exact=True).click()
        expect(dialog.locator("#editor-error-slug")).to_have_text("Slug обязателен.")
        assert _api(server_url, "GET", "/api/docs")["docs"] == []

        # Скриншот в несохранённую статью: причина названа, текст не потерян.
        text = dialog.locator("#editor-text")
        text.fill("Текст до сохранения.")
        dialog.locator(".images-block input[type=file]").set_input_files(
            {"name": "скрин.png", "mimeType": "image/png", "buffer": _png()}
        )
        expect(dialog.locator(".images-block .field-error")).to_contain_text(
            "Сначала сохраните статью: проверьте поля Slug и Заголовок"
        )
        expect(text).to_have_value("Текст до сохранения.")

        dialog.get_by_label("Slug", exact=True).fill("e2e/created")
        dialog.get_by_label("Раздел", exact=True).fill("Проверка")

        # Вставка разметки — в позицию курсора, в пустой текст — в начало.
        text.fill("Первый абзац статьи.")
        text.evaluate("node => node.setSelectionRange(0, 0)")
        dialog.get_by_role("button", name="H1", exact=True).click()
        expect(text).to_have_value("# Первый абзац статьи.")
        text.fill("")
        dialog.get_by_role("button", name="Список", exact=True).click()
        expect(text).to_have_value("- ")
        dialog.get_by_role("button", name="Картинка", exact=True).click()
        expect(text).to_have_value("- [[img:]]")
        text.fill("# Первый абзац статьи.\n\nТекст статьи.\n\n[[img:экран]]")

        # Живой предпросмотр.
        dialog.get_by_role("button", name="Предпросмотр", exact=True).click()
        expect(dialog.locator("#editor-preview h1")).to_have_text("Первый абзац статьи.")
        dialog.get_by_role("button", name="Рядом", exact=True).click()
        expect(dialog.locator("#editor-preview")).to_contain_text("Текст статьи.")
        dialog.get_by_role("button", name="Текст", exact=True).click()

        page.evaluate("window.__e2eMarker = 1")
        _save(page, dialog)
        expect(page.locator("#view-pane .article__title")).to_have_text("Статья сквозного сценария")
        expect(page.locator("#view-pane")).to_contain_text("[Скриншот экран еще не добавлен]")
        expect(page.locator("#tree-pane")).to_contain_text("Статья сквозного сценария")
        doc_id = int(re.search(r"doc=(\d+)", page.evaluate("location.hash")).group(1))
        assert _api(server_url, "GET", f"/api/docs/{doc_id}")["Title"] == "Статья сквозного сценария"
        assert page.evaluate("window.__e2eMarker") == 1, "страница перезагрузилась"
        # Новая статья — запись «Добавлена статья…»: диалог открывается сам.
        assert _draft_texts(_drafts(page)) == ["Добавлена статья «Статья сквозного сценария»"]
        _resolve_drafts(page, "Отклонить")

        # Скриншот: загрузка, маркер в тексте, изображение в статье.
        dialog = _editor(page, new=False)
        expect(dialog.get_by_label("Slug", exact=True)).to_be_disabled()
        images = dialog.locator(".images-block")
        images.get_by_placeholder("Плейсхолдер").fill("экран")
        images.locator("input[type=file]").set_input_files(
            {"name": "ekran.png", "mimeType": "image/png", "buffer": _png()}
        )
        expect(images.locator(".images-table")).to_contain_text("экран")
        assert _marker_count(dialog) == 1, "маркер изображения продублирован"
        images_placeholder = _api(server_url, "GET", f"/api/docs/{doc_id}/images")["images"][0]
        assert images_placeholder["Placeholder"] == "экран"
        _save(page, dialog)
        image = page.locator("#view-pane img")
        expect(image).to_have_attribute("alt", "экран")
        image.evaluate("img => img.decode()")
        assert image.evaluate("img => img.naturalWidth") == 3

        # Файл, не являющийся изображением: сообщение, текст сохранён.
        # Расширение допустимое — сервер проверяет содержимое файла.
        dialog = _editor(page, new=False)
        images = dialog.locator(".images-block")
        before = dialog.locator("#editor-text").input_value()
        images.locator("input[type=file]").set_input_files(
            {"name": "маска.png", "mimeType": "image/png", "buffer": "не изображение".encode()}
        )
        expect(images.locator(".field-error")).to_contain_text("не является изображением")
        expect(dialog.locator("#editor-text")).to_have_value(before)

        # Удаление изображения кнопкой в строке.
        images.locator(".images-table").get_by_role("button", name="Удалить", exact=True).click()
        confirm = page.locator(".dialog", has_text="Удаление изображения")
        expect(confirm).to_contain_text("Удалить изображение «экран»?")
        confirm.get_by_role("button", name="Удалить", exact=True).click()
        expect(confirm).to_have_count(0)
        expect(images).to_contain_text("Изображений пока нет.")
        _save(page, dialog)
        expect(page.locator("#view-pane .missing")).to_have_text("[Скриншот экран еще не добавлен]")

        # Загрузка с плейсхолдером из имени файла и удаление по плейсхолдеру.
        dialog = _editor(page, new=False)
        images = dialog.locator(".images-block")
        images.locator("input[type=file]").set_input_files(
            {"name": "ekran.png", "mimeType": "image/png", "buffer": _png()}
        )
        expect(images.locator(".images-table")).to_contain_text("ekran")
        # Плейсхолдер из имени файла: в текст вставлен свой маркер.
        assert _marker_count(dialog) == 2
        images.get_by_placeholder("Плейсхолдер").fill("ekran")
        images.get_by_role("button", name="Удалить по плейсхолдеру", exact=True).click()
        _confirm(page, "Удаление изображения", "Удалить")
        expect(images).to_contain_text("Изображений пока нет.")
        assert _api(server_url, "GET", f"/api/docs/{doc_id}/images")["images"] == []
        # Маркер удалённого изображения остаётся в тексте: убираем его вручную.
        expect(dialog.locator("#editor-text")).to_have_value(before + "[[img:ekran]]")
        dialog.locator("#editor-text").fill(before)

        # Правка без перезагрузки страницы: новый заголовок — в статье и в дереве.
        dialog.locator("#editor-title").fill("Статья сквозного сценария (правка)")
        page.evaluate("window.__e2eMarker = 2")
        _save(page, dialog)
        expect(page.locator("#view-pane .article__title")).to_have_text("Статья сквозного сценария (правка)")
        expect(page.locator("#tree-pane")).to_contain_text("Статья сквозного сценария (правка)")
        assert page.evaluate("window.__e2eMarker") == 2

        # Удаление статьи — с подтверждением.
        dialog = _editor(page, new=False)
        dialog.get_by_role("button", name="Удалить статью", exact=True).click()
        confirm = page.locator(".dialog", has_text="Удаление статьи")
        expect(confirm).to_contain_text(
            "Удалить статью «Статья сквозного сценария (правка)» "
            "вместе с изображениями и ревизиями?"
        )
        confirm.get_by_role("button", name="Удалить", exact=True).click()
        expect(dialog).to_have_count(0)
        expect(page.locator("#view-pane")).to_have_text("Статья удалена.")
        expect(page.locator("#tree-pane")).not_to_contain_text("Статья сквозного сценария")
        assert _api(server_url, "GET", f"/api/docs/{doc_id}", status=404)["detail"] == (
            "Статья не найдена."
        )

    def test_4_changelog_block_drafts(self, page, prepared_schema, server_url):
        """Сценарий 4: блок изменений в тексте, подтверждение записей."""
        program_id, _ = seed_programs(prepared_schema, [PROGRAM, EMPTY_PROGRAM])
        seed_changes(prepared_schema, program_id, ["Добавлен старый модуль"])
        _load_app(page, server_url)
        _open_program(page, PROGRAM["name"])

        dialog = _editor(page, new=True)
        dialog.get_by_label("Slug", exact=True).fill("e2e/changelog")
        dialog.get_by_label("Заголовок", exact=True).fill("Статья с историей изменений")
        dialog.locator("#editor-text").fill(
            "Текст статьи.\n\n## История изменений (11.12.2026)\n\n"
            "- Добавлен сквозной сценарий\n- Исправлена ошибка поиска"
        )
        dialog.get_by_role("button", name="Сохранить", exact=True).click()
        # Единый диалог: два пункта блока изменений и запись по сравнению версий.
        drafts = _drafts(page)
        rows = drafts.locator(".draft-row")
        expect(rows).to_have_count(3)
        expect(drafts.locator(".draft-row__origin")).to_have_text(
            ["из блока изменений", "из блока изменений", "по сравнению версий"]
        )
        expect(drafts.locator(".draft-row__date")).to_have_text(
            ["дата: 11.12.2026", "дата: 11.12.2026", "дата: текущая"]
        )
        assert _draft_texts(drafts) == [
            "Добавлен сквозной сценарий", "Исправлена ошибка поиска",
            "Добавлена статья «Статья с историей изменений»",
        ]

        # Текст исправляется до записи; неотмеченные записи остаются ждать.
        rows.nth(0).locator("textarea").fill("Добавлен сквозной сценарий импорта")
        rows.nth(1).locator("input[type=checkbox]").uncheck()
        rows.nth(2).locator("input[type=checkbox]").uncheck()
        drafts.get_by_role("button", name="Записать выбранные", exact=True).click()
        expect(drafts.locator(".draft-row")).to_have_count(2)
        assert _history(prepared_schema, program_id) == [
            "Добавлен старый модуль", "Добавлен сквозной сценарий импорта",
        ]
        dates = _rows(
            prepared_schema,
            "SELECT `Date` FROM `programs_changes` WHERE `Text` = 'Добавлен сквозной сценарий импорта'",
        )
        assert str(dates[0]["Date"]).startswith("2026-12-11")
        badge = page.locator("#changes-badge")
        expect(badge).to_be_visible()
        expect(badge).to_have_text("2")

        # Оставшиеся записи отмечены по умолчанию; записаны обе — диалог закрыт.
        drafts.get_by_role("button", name="Записать выбранные", exact=True).click()
        expect(drafts).to_have_count(0)
        assert _history(prepared_schema, program_id) == [
            "Добавлен старый модуль", "Добавлен сквозной сценарий импорта",
            "Исправлена ошибка поиска", "Добавлена статья «Статья с историей изменений»",
        ]
        expect(badge).to_be_hidden()
        expect(page.locator("#editor-dialog")).to_have_count(0)
        expect(page.locator("#view-pane .article__title")).to_have_text("Статья с историей изменений")

        # Повторное сохранение без изменений не предлагает записей.
        dialog = _editor(page, new=False)
        _save(page, dialog)
        page.wait_for_timeout(700)
        expect(page.locator("#drafts-dialog")).to_have_count(0)

        # Панель «Изменения»: все записи в истории; запись, созданная вне
        # редактора, помечена, у записей редактора есть кнопки правки.
        page.locator("#changes-button").click()
        panel = page.locator("#changes-panel")
        table = panel.locator(".changes-table")
        expect(table).to_contain_text("Исправлена ошибка поиска")
        expect(table).to_contain_text("Добавлен старый модуль")
        expect(table.locator("tr", has_text="Добавлен старый модуль")).to_contain_text(
            "создана вне редактора"
        )
        expect(table.locator("tr", has_text="Исправлена ошибка поиска")).not_to_contain_text(
            "создана вне редактора"
        )

    def test_5_diff_drafts_edit_and_reject(self, page, prepared_schema, server_url):
        """Сценарий 5: записи по сравнению версий, правка до записи, отклонение."""
        program_id, _ = seed_programs(prepared_schema, [PROGRAM, EMPTY_PROGRAM])
        card = _create_doc(server_url, program_id, "e2e/diffs", "Статья с правками",
                           "Первая версия абзаца.\n\nНеизменный абзац.")
        _clear_drafts(prepared_schema)
        _load_app(page, server_url)
        _open_program(page, PROGRAM["name"])
        _open_article(page, "Статья с правками")

        dialog = _editor(page, new=False)
        dialog.locator("#editor-text").fill(
            "Вторая версия абзаца.\n\nНеизменный абзац.\n\n## Установка\n\nИнструкция по установке."
        )
        dialog.get_by_role("button", name="Сохранить", exact=True).click()
        drafts = _drafts(page)
        expect(drafts.locator(".draft-row__origin")).to_have_text(["по сравнению версий"] * 2)
        texts = _draft_texts(drafts)
        assert set(texts) == {"Вторая версия абзаца.", "Добавлен раздел «Установка»"}
        assert _card(server_url, card["ID"])["Revision"]["RevNo"] == 2

        # Запись редактируется до записи; неотмеченная остаётся.
        _draft_row(drafts, "Вторая версия абзаца.").locator("textarea").fill(
            "Вторая версия абзаца (исправлена до записи)."
        )
        _draft_row(drafts, "Добавлен раздел «Установка»").locator("input[type=checkbox]").uncheck()
        drafts.get_by_role("button", name="Записать выбранные", exact=True).click()
        expect(drafts.locator(".draft-row")).to_have_count(1)
        assert _history(prepared_schema, program_id) == [
            "Вторая версия абзаца (исправлена до записи)."
        ]

        # Отклонённая запись повторно не предлагается.
        drafts.get_by_role("button", name="Отклонить выбранные", exact=True).click()
        expect(drafts).to_have_count(0)
        assert _history(prepared_schema, program_id) == [
            "Вторая версия абзаца (исправлена до записи)."
        ]
        dialog = _editor(page, new=False)
        _save(page, dialog)
        page.wait_for_timeout(700)
        expect(page.locator("#drafts-dialog")).to_have_count(0)
        assert _api(server_url, "GET", f"/api/programs/{program_id}/change-drafts") == {"drafts": []}

    def test_6_conflict_between_two_users(self, browser, prepared_schema, server_url):
        """Сценарий 6: два пользователя сохраняют одну статью (шаг 3.7)."""
        program_id, _ = seed_programs(prepared_schema, [PROGRAM, EMPTY_PROGRAM])
        card = _create_doc(server_url, program_id, "e2e/conflict", "Статья для двух пользователей",
                           "Исходный текст статьи.")
        _clear_drafts(prepared_schema)
        context_a, context_b = browser.new_context(), browser.new_context()
        page_a, page_b = context_a.new_page(), context_b.new_page()
        pages = (page_a, page_b)
        try:
            for user_page in pages:
                user_page.set_default_timeout(15000)
                _load_app(user_page, server_url)
                _open_program(user_page, PROGRAM["name"])
                _open_article(user_page, "Статья для двух пользователей")
            dialog_a = _editor(page_a, new=False)
            dialog_b = _editor(page_b, new=False)

            # Пользователь А сохраняется первым (запись по сравнению версий
            # предлагается — диалог у А открыт, А его ещё не решил).
            dialog_a.locator("#editor-text").fill("Текст пользователя А.")
            _save(page_a, dialog_a)
            expect(page_a.locator("#view-pane")).to_contain_text("Текст пользователя А.")
            expect(_drafts(page_a).locator(".draft-row")).to_have_count(1)

            # Пользователь Б сохраняет то же основание — диалог конфликта.
            # Правка пользователя Б существенная: правка в одну букву
            # отфильтровывается как опечатка (раздел 7.4) и записи не даёт.
            dialog_b.locator("#editor-text").fill("Пользователь Б переписал абзац и добавил пример.")
            dialog_b.get_by_role("button", name="Сохранить", exact=True).click()
            conflict = page_b.locator("#conflict-dialog")
            expect(conflict).to_be_visible()
            expect(conflict.locator(".conflict-pane")).to_have_count(3)
            expect(conflict.locator(".conflict-pane").nth(0)).to_contain_text("Исходный текст статьи.")
            expect(conflict.locator(".conflict-pane").nth(1)).to_contain_text("Текст пользователя А.")
            expect(conflict.locator(".conflict-pane").nth(2)).to_contain_text("Пользователь Б переписал абзац и добавил пример.")

            # Возврат к редактированию: текст пользователя остаётся в редакторе.
            conflict.get_by_role("button", name="Вернуться к редактированию", exact=True).click()
            expect(conflict).to_have_count(0)
            expect(dialog_b.locator("#editor-text")).to_have_value("Пользователь Б переписал абзац и добавил пример.")
            assert _card(server_url, card["ID"])["Content"] == "Текст пользователя А."

            # Повторное сохранение — снова конфликт; теперь поверх текущей версии.
            dialog_b.get_by_role("button", name="Сохранить", exact=True).click()
            expect(conflict).to_be_visible()
            conflict.get_by_role("button", name="Сохранить мою версию поверх текущей", exact=True).click()
            expect(conflict).to_have_count(0)
            expect(dialog_b).to_have_count(0)
            saved = _card(server_url, card["ID"])
            assert saved["Content"] == "Пользователь Б переписал абзац и добавил пример."
            assert saved["Revision"]["RevNo"] == 3
            expect(page_b.locator("#view-pane")).to_contain_text("Пользователь Б переписал абзац и добавил пример.")
            revisions = _api(server_url, "GET", f"/api/docs/{card['ID']}/revisions")["revisions"]
            assert [rev["RevNo"] for rev in revisions] == [3, 2, 1]
            # Обе записи (А и Б) ожидают подтверждения в едином диалоге.
            assert sorted(_draft_texts(_drafts(page_b))) == [
                "Пользователь Б переписал абзац и добавил пример.", "Текст пользователя А.",
            ]
        finally:
            context_a.close()
            context_b.close()

    def test_7_github_import_and_conflicts(self, page, prepared_schema, server_url, github_stub):
        """Сценарий 7: импорт из GitHub, повторный импорт, конфликты версий."""
        program_id, _ = seed_programs(prepared_schema, [PROGRAM, EMPTY_PROGRAM])
        # Запись «Добавлена статья «Установка»» уже есть в истории программы.
        seed_changes(prepared_schema, program_id, ["Добавлена статья «Установка»"])
        github_stub.set_file("docs/overview.md", OVERVIEW_V1)
        github_stub.set_file("docs/install.md", INSTALL)
        github_stub.set_file("images/screen.png", _png())
        _load_app(page, server_url)
        _open_program(page, PROGRAM["name"])

        panel = _sources_panel(page)
        expect(panel).to_contain_text("Источников нет")
        panel.get_by_placeholder("Владелец (например, ShadoVolf)").fill(OWNER)
        panel.get_by_placeholder("Репозиторий (например, MeasureJ2)").fill(REPO)
        panel.get_by_role("button", name="Добавить источник", exact=True).click()
        expect(panel.locator(".sources-table")).to_contain_text(f"{OWNER}/{REPO}")

        # Просмотр: оба файла новые, токен не потребовался.
        preview = _preview(page, panel)
        expect(preview.locator("tr.source-row")).to_have_count(2)
        expect(preview.locator("tr.source-row--new .source-state")).to_have_text(["новый", "новый"])
        expect(preview.locator(".tree-empty").last).to_have_text("новых: 2")
        assert {auth for _path, auth in github_stub.requests} == {None}

        job = _import_checked(page, preview, 2)
        expect(job.locator(".source-summary")).to_have_text(
            "Итог: импортировано 2, обновлено 0, пропущено 0 из 2, ошибок 0. "
            "Предложено записей об обновлениях: 1."
        )
        # Единый диалог предложенных записей открывается сам; запись, которая
        # уже есть в истории программы, повторно не предлагается (шаг 5.6).
        drafts = _drafts(page)
        assert _draft_texts(drafts) == ["Добавлена статья «Обзор системы»"]
        assert drafts.locator(".draft-row__doc").nth(0).inner_text() == (
            "статья: Обзор системы"
        )
        drafts.get_by_role("button", name="Записать выбранные", exact=True).click()
        expect(drafts).to_have_count(0)
        assert _history(prepared_schema, program_id) == [
            "Добавлена статья «Установка»", "Добавлена статья «Обзор системы»",
        ]
        # Счётчик обновился числом, а не «undefined» (шаг 8.1).
        badge = page.locator("#changes-badge")
        expect(badge).to_be_hidden()
        expect(job.locator("button", has_text="Предлагаемые записи")).to_be_hidden()
        _close(job)
        _close(panel)

        # Импортированные статьи — вид «Техническая», с источником и изображением.
        page.get_by_text("Техническая", exact=True).click()
        expect(page.locator("#doc-count")).to_have_text("Статей: 2")
        expect(page.locator("#tree-pane .tree-section__title")).to_have_text(["docs"])
        _open_article(page, "Обзор системы")
        view = page.locator("#view-pane")
        expect(view).to_contain_text("Назначение программы и её основные окна.")
        expect(view.locator(".article__source")).to_contain_text(f"{OWNER}/{REPO}")
        expect(view.locator(".article__source")).to_contain_text("docs/overview.md")
        image = view.locator("img")
        expect(image).to_have_attribute("alt", "Экран системы")
        image.evaluate("img => img.decode()")
        assert image.evaluate("img => img.naturalWidth") == 3
        assert page.evaluate("window.__e2eXss") is None, "сценарий из статьи исполнен"

        # Повторный просмотр без изменений в репозитории импортировать нечего.
        panel = _sources_panel(page)
        preview = _preview(page, panel)
        expect(preview.locator("tr.source-row--unchanged .source-state")).to_have_text(
            ["без изменений", "без изменений"]
        )
        expect(preview).to_contain_text("без изменений: 2")
        expect(preview.get_by_role("button", name="Импортировать выбранные",
                                   exact=True)).to_be_disabled()
        _close(preview)

        # Файл в репозитории изменился: статья обновляется, запись предлагается;
        # открытая статья показывает новый текст без «Обновить» (шаг 8.1).
        github_stub.set_file("docs/overview.md", OVERVIEW_V2)
        preview = _preview(page, panel)
        expect(preview).to_contain_text("изменённых: 1")
        job = _import_checked(page, preview, 1)
        expect(job.locator(".source-summary")).to_contain_text(
            "Итог: импортировано 0, обновлено 1, пропущено 0 из 1, ошибок 0. "
            "Предложено записей об обновлениях: 1."
        )
        drafts = _drafts(page)
        assert _draft_texts(drafts) == [
            "Назначение программы, её основные окна и панели инструментов."
        ]
        drafts.get_by_role("button", name="Записать выбранные", exact=True).click()
        expect(drafts).to_have_count(0)
        assert _history(prepared_schema, program_id)[-1] == (
            "Назначение программы, её основные окна и панели инструментов."
        )
        expect(badge).to_be_hidden()
        _close(job)
        _close(panel)
        expect(page.locator("#view-pane")).to_contain_text(
            "Назначение программы, её основные окна и панели инструментов."
        )

        # Локальная правка и новое изменение файла — конфликт версий.
        dialog = _editor(page, new=False)
        dialog.locator("#editor-text").fill(OVERVIEW_LOCAL)
        dialog.get_by_role("button", name="Сохранить", exact=True).click()
        _resolve_drafts(page, "Отклонить")
        github_stub.set_file("docs/overview.md", OVERVIEW_V3)
        panel = _sources_panel(page)
        preview = _preview(page, panel)
        expect(preview).to_contain_text("конфликтов: 1")
        conflict_box = preview.locator("tr.source-row--conflict input[type=checkbox]")
        expect(conflict_box).not_to_be_checked()
        _close(preview)
        panel.get_by_role("button", name="Конфликты версий…", exact=True).click()
        conflicts = page.locator("#conflicts-panel")
        expect(conflicts.locator(".conflict-item")).to_have_count(1)
        expect(conflicts).to_contain_text("Локальная правка статьи.")
        expect(conflicts).to_contain_text("Расширенное описание программы, её основные окна")
        conflicts.get_by_role("button", name="Оставить локальную версию", exact=True).click()
        expect(conflicts).to_contain_text("Конфликтов нет.")
        _close(conflicts)
        _close(panel)

        # Файл изменился снова: на этот раз версию берут из GitHub — статья в
        # дереве и на экране обновляется, записи предлагаются в едином диалоге.
        github_stub.set_file("docs/overview.md", OVERVIEW_V4)
        panel = _sources_panel(page)
        panel.get_by_role("button", name="Конфликты версий…", exact=True).click()
        conflicts = page.locator("#conflicts-panel")
        expect(conflicts.locator(".conflict-item")).to_have_count(1)
        expect(conflicts).to_contain_text("Полностью переписанный обзор из репозитория.")
        conflicts.get_by_role("button", name="Взять из GitHub", exact=True).click()
        expect(conflicts).to_contain_text("Конфликтов нет.")
        expect(page.locator("#view-pane")).to_contain_text(
            "Полностью переписанный обзор из репозитория."
        )
        # Удалённые абзац и картинка, добавленный абзац: изображения —
        # одной записью на статью (раздел 7.4).
        assert sorted(_draft_texts(_drafts(page))) == sorted([
            "Полностью переписанный обзор из репозитория.",
            "Удалено: Локальная правка статьи.",
            "Обновлены изображения в статье «Обзор системы»",
        ])
        _resolve_drafts(page, "Записать")
        expect(page.locator("#changes-badge")).to_be_hidden()
        _close(conflicts)
        _close(panel)
        assert sorted(_history(prepared_schema, program_id)[-3:]) == sorted([
            "Полностью переписанный обзор из репозитория.",
            "Удалено: Локальная правка статьи.",
            "Обновлены изображения в статье «Обзор системы»",
        ])

    def test_8_history_diff_and_restore(self, page, prepared_schema, server_url):
        """Сценарий 8: история статьи, сравнение ревизий, восстановление."""
        program_id, _ = seed_programs(prepared_schema, [PROGRAM, EMPTY_PROGRAM])
        card = _create_doc(server_url, program_id, "e2e/history", "Статья с ревизиями",
                           "Первая редакция первого абзаца.\n\nНеизменный абзац.")
        card = _update_doc(server_url, card, (
            "Вторая редакция первого абзаца.\n\nНеизменный абзац.\n\n"
            "## Новый раздел\n\nТекст нового раздела."
        ))
        _update_doc(server_url, card, (
            "Третья редакция первого абзаца.\n\nНеизменный абзац.\n\n"
            "## Новый раздел\n\nТекст нового раздела."
        ))
        _clear_drafts(prepared_schema)
        _load_app(page, server_url)
        _open_program(page, PROGRAM["name"])
        _open_article(page, "Статья с ревизиями")
        page.locator("#history-button").click()
        history = page.locator("#history-dialog")
        expect(history.locator(".revisions-table tbody tr")).to_have_count(3)
        expect(history.locator(".revisions-table tbody tr td.num")).to_have_text(["3", "2", "1"])
        expect(history.locator(".revisions-table tbody tr").nth(2)).to_contain_text("Автор теста")

        # Выбор ревизии: её текст показывается только для чтения.
        history.locator(".revisions-table tbody tr").nth(2).click()
        expect(history.locator(".history-viewer")).to_contain_text("Первая редакция первого абзаца.")
        expect(history).to_contain_text("Выбрана ревизия №1")

        # Сравнение — только изменившиеся блоки.
        from_rev, to_rev = history.locator("select").nth(0), history.locator("select").nth(1)
        expect(from_rev).to_have_value("1")
        expect(to_rev).to_have_value("3")
        history.get_by_role("button", name="Сравнить выбранные", exact=True).click()
        diff = history.locator("#history-diff")
        expect(diff.locator(".diff-block")).to_have_count(3)
        changed = diff.locator(".diff-block.changed")
        expect(changed.locator(".status")).to_have_text("изменён (paragraph)")
        expect(changed).to_contain_text(
            "Первая редакция первого абзаца.\n→\nТретья редакция первого абзаца."
        )
        expect(diff.locator(".diff-block.added .status")).to_have_text(
            ["добавлен (heading)", "добавлен (paragraph)"]
        )
        expect(diff.locator(".diff-block.added")).to_contain_text(
            ["Новый раздел", "Текст нового раздела."]
        )
        expect(diff).not_to_contain_text("Неизменный абзац")

        # Восстановление — с понятным подтверждением; новая ревизия №4.
        history.get_by_role("button", name="Восстановить эту версию", exact=True).click()
        confirm = page.locator(".dialog", has_text="Восстановление версии")
        expect(confirm).to_contain_text(
            "Восстановить версию №1? Текст выбранной версии станет текущим текстом статьи "
            "и сохранится как новая ревизия №4. Старые ревизии не изменятся."
        )
        confirm.get_by_role("button", name="Восстановить", exact=True).click()
        expect(history).to_have_count(0)
        expect(page.locator("#view-pane")).to_contain_text("Первая редакция первого абзаца.")
        expect(page.locator("#view-pane .article__meta")).to_contain_text("Ревизия: №4")
        revisions = _api(server_url, "GET", f"/api/docs/{card['ID']}/revisions")["revisions"]
        assert [rev["RevNo"] for rev in revisions] == [4, 3, 2, 1]
        assert _history(prepared_schema, program_id) == []


# ----------------------------------------------------------------------
# Общий сервер: вход по паролю
# ----------------------------------------------------------------------
def _session_api(page, base: str, method: str, path: str, payload=None, status: int = 200):
    """Запрос к API из контекста страницы — с cookie её сеанса."""
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {**XRW, "Content-Type": "application/json"} if data is not None else XRW
    response = page.request.fetch(base + path, method=method, headers=headers, data=data)
    assert response.status == status, f"{method} {path}: {response.status} {response.text()}"
    return response.json()


def _user_rows(engine) -> list[str]:
    return [row["Login"] for row in _rows(engine, "SELECT `Login` FROM `app_user` ORDER BY `ID`")]


@pytest.mark.e2e
class TestSharedServer:
    """Сценарий 9 раздела 10.3 плана (шаг 9.5): вход по паролю на общем сервере.

    Сервер с включённым входом (фикстура auth_server_url); пользователи
    создаются действиями в браузере: первый администратор — на странице
    входа, редактор — в диалоге «Пользователи…». Редактор не видит
    настроек и управления пользователями; сеанс, удалённый из базы,
    перестаёт действовать с возвратом на страницу входа.
    """

    def test_9_login_users_and_rights(self, page, prepared_schema, auth_server_url):
        base = auth_server_url
        program_id, _ = seed_programs(prepared_schema, [PROGRAM, EMPTY_PROGRAM])

        # Без сеанса документация открывается страницей входа; адрес, с
        # которого ушли, сохраняется в hash. Пользователей ещё нет —
        # предложено создать первого администратора.
        page.goto(base + "/#program=" + str(program_id))
        page.wait_for_url(base + "/login.html#program=" + str(program_id))
        expect(page.locator("#login-lead")).to_have_text(
            "Пользователей ещё нет: создайте администратора."
        )
        expect(page.locator("#login-form")).to_be_hidden()
        expect(page.locator("#setup-form")).to_be_visible()

        page.locator("#setup-login").fill("admin")
        page.locator("#setup-name").fill("Анна Администраторова")
        page.locator("#setup-password").fill("Пароль-админа-2026")
        page.locator("#setup-confirm").fill("другой-пароль-2026")
        page.locator("#setup-submit").click()
        expect(page.locator("#login-error")).to_have_text("Пароли не совпадают.")
        page.locator("#setup-confirm").fill("Пароль-админа-2026")
        page.locator("#setup-submit").click()
        # после входа возвращается адрес, с которого ушли на страницу входа
        page.wait_for_url(base + "/#program=" + str(program_id))
        expect(page.locator("#current-user")).to_have_text("Анна Администраторова")
        expect(page.locator("#program-name")).to_have_text(PROGRAM["name"])
        for button in ("#settings-button", "#users-button", "#logout-button"):
            expect(page.locator(button)).to_be_visible()

        # В базе — только хеши пароля и токена; cookie сеанса (HttpOnly)
        # недоступен сценарию страницы.
        sessions = _rows(prepared_schema, "SELECT `TokenHash` FROM `app_session`")
        assert len(sessions) == 1 and re.fullmatch(r"[0-9a-f]{64}", sessions[0]["TokenHash"])
        stored = _rows(
            prepared_schema, "SELECT `PasswordHash` FROM `app_user` WHERE `Login` = 'admin'"
        )
        assert stored[0]["PasswordHash"].startswith("scrypt$")
        cookie = next(c for c in page.context.cookies() if c["name"] == "de_session")
        assert cookie["httpOnly"] is True and cookie["sameSite"] == "Strict"
        assert "de_session" not in page.evaluate("document.cookie")
        me = page.request.get(base + "/api/auth/me").json()
        assert me["user"]["Name"] == "Анна Администраторова"
        assert me["user"]["Role"] == "admin" and "PasswordHash" not in me["user"]

        # Диалог «Пользователи…»: добавление редактора, повтор логина,
        # изменение имени.
        page.locator("#users-button").click()
        users = page.locator("#users-dialog")
        expect(users.locator(".users-table tbody tr")).to_have_count(1)
        expect(users.locator(".users-table tbody tr")).to_contain_text("Анна Администраторова")
        page.locator("#user-login").fill("editor")
        page.locator("#user-name").fill("Борис Редакторов")
        page.locator("#user-password").fill("Пароль-редактора-2026")
        page.locator("#user-save").click()
        expect(users.locator(".users-table tbody tr")).to_have_count(2)
        editor_row = users.locator(".users-table tbody tr").nth(1)
        expect(editor_row.locator("td")).to_contain_text(
            ["editor", "Борис Редакторов", "редактор", time.strftime("%d.%m.%Y")]
        )

        page.locator("#user-login").fill("admin")
        page.locator("#user-name").fill("Двойник")
        page.locator("#user-password").fill("Пароль-двойника-2026")
        page.locator("#user-save").click()
        expect(users.locator(".field-error")).to_have_text("Логин 'admin' уже занят.")

        editor_row.get_by_role("button", name="Изменить").click()
        expect(users.locator("#user-login")).to_be_disabled()
        expect(users.locator("#user-password")).to_have_attribute(
            "placeholder", "оставьте пустым, чтобы не менять"
        )
        users.locator("#user-name").fill("Борис Ред.")
        users.locator("#user-save").click()
        expect(editor_row).to_contain_text("Борис Ред.")
        expect(users.locator("#user-login")).to_be_enabled()
        _close(users)

        # Выход удаляет сеанс из базы; неверный пароль — сообщение.
        page.locator("#logout-button").click()
        page.wait_for_url(base + "/login.html")
        assert _rows(prepared_schema, "SELECT `TokenHash` FROM `app_session`") == []
        page.locator("#login").fill("admin")
        page.locator("#password").fill("неверный-пароль")
        page.locator("#login-submit").click()
        expect(page.locator("#login-error")).to_have_text("Неверный логин или пароль.")

        # Редактор работает с документацией, но не видит настроек,
        # подключения к базе и управления пользователями.
        page.locator("#password").fill("Пароль-редактора-2026")
        page.locator("#login").fill("editor")
        page.locator("#login-submit").click()
        page.wait_for_url(base + "/")
        expect(page.locator("#current-user")).to_have_text("Борис Ред.")
        for button in ("#settings-button", "#users-button", "#setup-button"):
            expect(page.locator(button)).to_be_hidden()
        page.goto(base + "/#setup")
        expect(page.locator("#current-user")).to_have_text("Борис Ред.")
        expect(page.locator("#setup-dialog")).to_have_count(0)
        expect(page.locator("#settings-button")).to_be_hidden()
        for path in ("/api/settings", "/api/users"):
            _session_api(page, base, "GET", path, status=403)
        _session_api(page, base, "POST", "/api/users", {
            "Login": "third", "Password": "Пароль-третьего-2026", "Name": "Третий",
        }, status=403)
        # автор статьи — имя вошедшего редактора
        card = _session_api(page, base, "POST", "/api/docs", {
            "ProgramID": program_id, "Kind": "user", "Section": "Общее",
            "Title": "Статья редактора", "Slug": "e2e/editor", "Content": "Текст редактора.",
        })
        assert card["CreatedBy"] == "Борис Ред."

        # Сеанс, удалённый из базы, перестаёт действовать: приложение
        # возвращается на страницу входа, сохраняя адрес статьи.
        _open_program(page, PROGRAM["name"])
        _refresh_tree(page)
        _open_article(page, "Статья редактора")
        with prepared_schema.begin() as conn:
            conn.execute(text("DELETE FROM `app_session`"))
        _refresh_tree(page)
        article_hash = f"#program={program_id}&kind=user&doc={card['ID']}"
        page.wait_for_url(base + "/login.html" + article_hash)

        # Администратор возвращается к той же статье.
        page.locator("#login").fill("admin")
        page.locator("#password").fill("Пароль-админа-2026")
        page.locator("#login-submit").click()
        page.wait_for_url(base + "/" + article_hash)
        expect(page.locator("#view-pane .article__title")).to_have_text("Статья редактора")

        # Удаление пользователя — с подтверждением; себя удалить нельзя.
        page.locator("#users-button").click()
        users = page.locator("#users-dialog")
        expect(users.locator(".users-table tbody tr")).to_have_count(2)
        users.locator(".users-table tbody tr").nth(1).get_by_role(
            "button", name="Удалить"
        ).click()
        confirm = page.locator(".dialog", has_text="Удалить пользователя editor")
        expect(confirm).to_contain_text("Его сеансы будут завершены.")
        confirm.get_by_role("button", name="Удалить", exact=True).click()
        expect(users.locator(".users-table tbody tr")).to_have_count(1)
        users.locator(".users-table tbody tr").nth(0).get_by_role(
            "button", name="Удалить"
        ).click()
        confirm = page.locator(".dialog", has_text="Удалить пользователя admin")
        confirm.get_by_role("button", name="Удалить", exact=True).click()
        expect(users.locator(".field-error")).to_have_text(
            "Нельзя удалить собственную учётную запись."
        )
        assert _user_rows(prepared_schema) == ["admin"]
        assert len(_rows(prepared_schema, "SELECT `TokenHash` FROM `app_session`")) == 1
        _close(users)

        # Настройки: вход включён, срок сеанса изменяется.
        page.locator("#settings-button").click()
        settings = page.locator(".dialog", has_text="Общий сервер и вход по паролю")
        expect(settings.locator("#settings-auth")).to_be_checked()
        hours = settings.get_by_label("Срок действия сеанса, часов (1–720)")
        expect(hours).to_have_value("12")
        hours.fill("8")
        settings.get_by_role("button", name="Сохранить", exact=True).click()
        expect(settings).to_have_count(0)
        saved = page.request.get(base + "/api/settings").json()["settings"]
        assert saved["auth.enabled"] is True and saved["auth.session_hours"] == 8

        # Удалённый редактор войти не может.
        page.locator("#logout-button").click()
        page.wait_for_url(base + "/login.html")
        page.locator("#login").fill("editor")
        page.locator("#password").fill("Пароль-редактора-2026")
        page.locator("#login-submit").click()
        expect(page.locator("#login-error")).to_have_text("Неверный логин или пароль.")

    def test_9_login_page_with_unreachable_database(
        self, page, prepared_schema, offline_auth_server_url
    ):
        """Сценарий 9, база недоступна: страница входа сообщает об этом и
        предлагает мастер подключения — им можно воспользоваться на самом
        сервере (запросы браузера идут с 127.0.0.1)."""
        base = offline_auth_server_url
        test = make_test_config()
        page.goto(base + "/")
        page.wait_for_url(base + "/login.html")
        expect(page.locator("#login-error")).to_contain_text("База данных недоступна")
        expect(page.locator("#login-error")).to_contain_text("Вход невозможен")
        expect(page.locator("#setup-button")).to_be_visible()

        # вход при недоступной базе — сообщение вместо сеанса
        page.locator("#login").fill("admin")
        page.locator("#password").fill("Пароль-админа-2026")
        page.locator("#login-submit").click()
        expect(page.locator("#login-error")).to_contain_text("База данных недоступна")
        expect(page.locator("#login-error")).not_to_contain_text("Вход невозможен")

        page.locator("#setup-button").click()
        wizard = page.locator("#setup-dialog")
        expect(wizard).to_be_visible()
        expect(wizard.get_by_role("button", name="✕")).to_be_visible()
        expect(wizard.locator(".field-error")).to_contain_text("прочитать не удалось")
        for label, value in (
            ("Сервер базы данных", test.db_host),
            ("Порт", str(test.db_port)),
            ("Имя базы", test.db_name),
            ("Пользователь базы", test.db_user),
        ):
            wizard.get_by_label(label, exact=True).fill(value)
        wizard.get_by_role("button", name="Проверить соединение").click()
        expect(wizard.locator(".setup-messages li").first).to_contain_text(
            "Соединение установлено"
        )
        wizard.get_by_role("button", name="Сохранить и открыть").click()
        # параметры сохранены, страница перезагружена: база на месте,
        # пользователей нет — снова предложено создать администратора
        expect(page.locator("#setup-form")).to_be_visible()
        expect(page.locator("#login-lead")).to_have_text(
            "Пользователей ещё нет: создайте администратора."
        )
        assert _api(base, "GET", "/api/health")["database"] == "ок"


# ----------------------------------------------------------------------
# Экспорт документации
# ----------------------------------------------------------------------
@pytest.mark.e2e
class TestExportDocs:
    """Сценарий 10 раздела 10.3 плана (шаг 9.5): экспорт статьи и
    документации программы в Word, PDF и статический сайт."""

    def test_10_export_three_formats(self, page, prepared_schema, server_url):
        program_id, _ = seed_programs(prepared_schema, [PROGRAM, OTHER_PROGRAM])
        card = _create_doc(server_url, program_id, "e2e/export", "Обзор системы",
                           "Первый абзац статьи.\n\n## Раздел\n\nТекст раздела.")
        _upload_image(server_url, card["ID"], "скрин.png", "скрин")
        _load_app(page, server_url)
        _open_program(page, PROGRAM["name"])
        _open_article(page, "Обзор системы")

        page.locator("#export-button").click()
        export = page.locator("#export-dialog")
        expect(export).to_be_visible()

        # статья в Word: имя файла от сервера, пакет OOXML
        export.locator('input[name="export-format"][value="docx"]').check()
        with page.expect_download() as info:
            export.locator("#export-download").click()
        download = info.value
        assert download.suggested_filename.startswith("Обзор системы")
        assert download.suggested_filename.endswith(".docx")
        data = Path(download.path()).read_bytes()
        assert data.startswith(b"PK") and b"word/document.xml" in data

        # документация программы в PDF: встроенный шрифт с кириллицей
        export.locator('input[name="export-scope"][value="program"]').check()
        export.locator('input[name="export-format"][value="pdf"]').check()
        with page.expect_download() as info:
            export.locator("#export-download").click()
        data = Path(info.value.path()).read_bytes()
        assert data.startswith(b"%PDF") and b"/CIDFontType2" in data

        # статический сайт: архив с оглавлением, статьёй, поиском и рисунком
        export.locator('input[name="export-format"][value="html"]').check()
        with page.expect_download() as info:
            export.locator("#export-download").click()
        with zipfile.ZipFile(info.value.path()) as package:
            names = package.namelist()
            assert {"index.html", f"program-{program_id}.html", "search.html",
                    "search-index.js", "css/site.css"} <= set(names)
            assert any(name.startswith(f"img/doc{card['ID']}-") for name in names)
            index = package.read("index.html").decode("utf-8")
            assert "Редактор спецификаций" in index
            article = package.read(f"doc-{card['ID']}.html").decode("utf-8")
            assert "Текст раздела" in article
            assert 'src="img/doc' in article


# ----------------------------------------------------------------------
# Публикация статей в GitHub
# ----------------------------------------------------------------------
@pytest.mark.e2e
class TestPublishGitHub:
    """Сценарий 11 раздела 10.3 плана (шаг 9.5): публикация статьи в
    репозиторий на имитации GitHub и защита от перезаписи чужого файла."""

    def test_11_publish_article_to_github(self, page, prepared_schema, server_url,
                                          github_stub):
        program_id = seed_programs(prepared_schema, [PROGRAM])[0]
        card = _create_doc(server_url, program_id, "e2e/publish", "Обзор системы",
                           "Текст статьи с рисунком [[img:скрин]].")
        _upload_image(server_url, card["ID"], "скрин.png", "скрин")
        _api(server_url, "POST", f"/api/programs/{program_id}/sources", {
            "Owner": OWNER, "Repo": REPO, "Branch": "main",
            "Path": "docs", "Include": "*.md",
        })

        _load_app(page, server_url)
        _open_program(page, PROGRAM["name"])
        _open_article(page, "Обзор системы")
        page.locator("#publish-button").click()
        dialog = page.locator("#publish-dialog")
        expect(dialog).to_be_visible()
        # путь — из папки источника и Slug статьи, ветка — из источника
        expect(dialog.locator("#publish-path")).to_have_value("docs/e2e/publish.md")
        expect(dialog.locator("#publish-branch")).to_have_value("main")

        dialog.locator("#publish-submit").click()
        done = page.locator(".dialog", has_text="Публикация выполнена")
        expect(done).to_contain_text(f"{OWNER}/{REPO}")
        # файл и рисунок появились в репозитории, маркер стал ссылкой
        published = github_stub.files["docs/e2e/publish.md"].decode("utf-8")
        assert "![скрин](images/скрин.png)" in published
        assert github_stub.files["docs/e2e/images/скрин.png"]
        done.get_by_role("button", name="Закрыть", exact=True).click()
        expect(done).to_have_count(0)

        # файл изменили в репозитории напрямую: публикация не перезаписывает молча
        github_stub.set_file("docs/e2e/publish.md",
                             "# Изменён напрямую из репозитория\n")
        page.locator("#publish-button").click()
        dialog = page.locator("#publish-dialog")
        dialog.locator("#publish-submit").click()
        diff = dialog.locator("#publish-diff")
        expect(diff).to_contain_text("Изменён напрямую из репозитория")
        expect(diff).to_contain_text("Текст статьи с рисунком")

        # с флажком «Перезаписать» публикация выполняется
        dialog.locator("#publish-overwrite").check()
        dialog.locator("#publish-submit").click()
        done = page.locator(".dialog", has_text="Публикация выполнена")
        expect(done).to_contain_text(f"{OWNER}/{REPO}")
        assert "[[img:скрин]]" not in github_stub.files["docs/e2e/publish.md"].decode("utf-8")

    def test_11_releases_to_history(self, page, prepared_schema, server_url, github_stub):
        """Сценарий 11: описания релизов GitHub — в историю обновлений."""
        program_id = seed_programs(prepared_schema, [PROGRAM])[0]
        github_stub.releases = [{
            "tag_name": "v2.1.0", "name": "Второй релиз",
            "published_at": "2026-11-30T12:00:00Z",
            "body": "## Изменения\n\n### Ускорение\n\n- Пересчёт быстрее в 2 раза\n",
        }]
        _api(server_url, "POST", f"/api/programs/{program_id}/sources", {
            "Owner": OWNER, "Repo": REPO, "Branch": "main",
            "Path": "docs", "Include": "*.md",
        })

        _load_app(page, server_url)
        _open_program(page, PROGRAM["name"])
        page.locator("#sources-button").click()
        panel = page.locator("#sources-panel")
        panel.locator("#sources-releases").click()
        releases = page.locator("#releases-dialog")
        expect(releases).to_be_visible()
        expect(releases).to_contain_text("v2.1.0 — Второй релиз")
        expect(releases).to_contain_text(
            "Версия v2.1.0: Ускорение: Пересчёт быстрее в 2 раза")

        releases.locator("#releases-propose").click()
        done = page.locator(".dialog", has_text="Предложено записей: 1")
        expect(done).to_contain_text("Предложено записей: 1")
        done.get_by_role("button", name="Закрыть", exact=True).click()

        # записи в очереди: дата релиза, источник «Релиз GitHub»
        drafts = _api(
            server_url, "GET",
            f"/api/programs/{program_id}/change-drafts")["drafts"]
        assert len(drafts) == 1
        assert drafts[0]["Origin"] == "release"
        assert drafts[0]["Date"].startswith("2026-11-30")
        approved = _api(server_url, "POST",
                        f"/api/change-drafts/{drafts[0]['ID']}/approve")
        assert approved["ChangeID"]
        changes = _api(
            server_url, "GET", f"/api/programs/{program_id}/changes")["changes"]
        assert changes[0]["Text"] == "Версия v2.1.0: Ускорение: Пересчёт быстрее в 2 раза"
        assert changes[0]["Date"].startswith("2026-11-30")


# ----------------------------------------------------------------------
# Полнотекстовый поиск
# ----------------------------------------------------------------------
@pytest.mark.e2e
class TestSearchDocs:
    """Сценарий 12 раздела 10.3 плана (шаг 10.5): поиск по тексту статьи
    и переход к найденной."""

    def test_12_full_text_search(self, page, prepared_schema, server_url):
        program_id, other_id = seed_programs(prepared_schema, [PROGRAM, OTHER_PROGRAM])
        _create_doc(server_url, program_id, "e2e/search", "Сервер приложения",
                    "# Назначение\n\nСервер хранит документацию и отдаёт её интерфейсу.")
        _create_doc(server_url, other_id, "e2e/other", "Другая статья",
                    "Про сервер здесь ничего нет, только заметки.")
        _create_doc(server_url, program_id, "e2e/tech", "Сборка сервера",
                    "Инструкция по сборке сервера из исходников.", kind="tech")
        _load_app(page, server_url)

        # Enter в поле поиска открывает диалог полнотекстового поиска
        page.locator("#search-input").fill("сервер документация")
        page.locator("#search-input").press("Enter")
        dialog = page.locator("#search-dialog")
        expect(dialog).to_be_visible()
        results = dialog.locator(".search-result")
        expect(results).to_have_count(1)
        expect(results.locator(".search-result__title")).to_have_text("Сервер приложения")
        expect(results.locator(".search-result__snippet")).to_contain_text("документацию")
        expect(results.locator("mark").first).to_contain_text("Сервер")
        expect(results.locator("mark").nth(1)).to_contain_text("документац")

        # переход к найденной статье
        results.locator(".search-result__title").click()
        expect(dialog).to_have_count(0)
        expect(page).to_have_url(
            server_url + f"/#program={program_id}&kind=user&doc=1")
        expect(page.locator("#view-pane .article__title")).to_have_text(
            "Сервер приложения")

        # основа слова: запрос с другим окончанием находит статью
        page.locator("#search-input").fill("документации")
        page.locator("#search-input").press("Enter")
        dialog = page.locator("#search-dialog")
        expect(dialog.locator(".search-result__title")).to_have_text(
            "Сервер приложения")
        # пустой результат — понятное сообщение
        page.locator("#search-query").fill("ноутбук")
        page.locator("#search-query").press("Enter")
        expect(dialog).to_contain_text("Ничего не найдено")


# ----------------------------------------------------------------------
# Встраиваемая страница документации
# ----------------------------------------------------------------------
@pytest.mark.e2e
class TestEmbedPage:
    """Сценарий 15 раздела 10.3 плана (шаг 10.5): встраиваемая страница
    документации одной программы — только чтение, без правки."""

    def test_15_embed_page(self, page, prepared_schema, server_url):
        program_id, other_id = seed_programs(prepared_schema, [PROGRAM, OTHER_PROGRAM])
        card = _create_doc(server_url, program_id, "e2e/embed", "Обзор системы",
                           "Текст обзорной статьи.")
        _create_doc(server_url, other_id, "e2e/other", "Чужая статья",
                    "Статья другой программы.")

        page.goto(f"{server_url}/embed.html?program={program_id}&kind=user&doc={card['ID']}")
        expect(page.locator("#embed-title")).to_have_text(PROGRAM["name"])
        expect(page.locator("#embed-view .article__title")).to_have_text("Обзор системы")
        # только чтение: кнопок редактора нет, чужая программа не видна
        expect(page.locator("#edit-button")).to_have_count(0)
        expect(page.locator("#new-button")).to_have_count(0)
        expect(page.locator("#embed-tree")).not_to_contain_text("Чужая статья")
        # переход между статьями и адрес «Открыть в редакторе»
        expect(page.locator("#embed-open")).to_have_attribute(
            "href", f"/#program={program_id}&kind=user&doc={card['ID']}")
        # без параметра doc открывается первая статья
        page.goto(f"{server_url}/embed.html?program={program_id}")
        expect(page.locator("#embed-view .article__title")).to_have_text("Обзор системы")
