"""Клиент GitHub API (шаг 5.2, раздел 8.2 плана).

Библиотека `httpx`, две операции REST API:

* получение дерева репозитория —
  `GET /repos/{owner}/{repo}/git/trees/{branch}?recursive=1`; при
  `truncated = true` (больше 100 000 элементов или 7 МБ) дерево
  дочитывается по папкам;
* получение содержимого файла —
  `GET /repos/{owner}/{repo}/contents/{path}?ref={branch}` с заголовком
  `Accept: application/vnd.github.raw+json` (raw-медиатип обязателен
  для файлов от 1 до 100 МБ; файлы свыше 100 МБ API не отдаёт —
  клиент возвращает ошибку, импорт пропускает такой файл);
* получение задач (issues) —
  `GET /repos/{owner}/{repo}/issues?state=all` — открытые и закрытые
  страницы по 100 штук; запросы на слияние отфильтровываются;
* получение веток репозитория —
  `GET /repos/{owner}/{repo}/branches` — имена для подсказки в диалоге
  источника, страницы по 100 штук.

Ограничения, которые клиент обрабатывает сам (раздел 8.2):

* лимит запросов (60/час без токена, 5 000/час с токеном): при ответе
  403/429 читается заголовок `X-RateLimit-Reset`, клиент ждёт до
  времени сброса и повторяет запрос — не более трёх ожиданий; без
  токена ожидание дольше минуты не выполняется — сразу понятная
  ошибка с советом задать токен;
* ошибки сети и тайм-аут (по умолчанию 20 секунд из config.ini):
  до трёх повторов с паузой;
* коды 404/401/403 переводятся в сообщения на русском языке
  («репозиторий не найден», «нет прав доступа», «токен отклонён»);
  сообщение 404 называет репозиторий и ветку запроса — так проще
  найти опечатку в имени ветки.

Токен передаётся только в заголовке `Authorization` и нигде не
сохраняется. Заголовки запроса: `Authorization` (при заданном токене),
`User-Agent` (GitHub отклоняет запросы без него) и `X-GitHub-Api-Version`.

Тесты (`tests/test_github_client.py`) выполняются на сохранённых
ответах API через `httpx.MockTransport` — доступа в интернет не нужно.
"""
from __future__ import annotations

import base64
import time
from dataclasses import dataclass
from urllib.parse import quote

import httpx

# Версия API, сверяется с документацией GitHub (раздел 8.2 плана).
API_VERSION = "2022-11-28"

# Имя в заголовке User-Agent: GitHub требует непустой агент.
USER_AGENT = "DocumentationEditor/1.0"

# Число повторов: ожидание сброса лимита и ошибки сети.
MAX_RETRIES = 3

# Пауза между повторами при ошибках сети, секунды.
NETWORK_RETRY_DELAY = 0.5

# Файл больше 100 МБ содержимым не отдаётся (раздел 8.2).
MAX_FILE_SIZE = 100 * 1024 * 1024

# Ожидание сброса лимита больше часа не выполняется: скорее всего,
# заголовок повреждён — сразу ошибка вместо часа блокировки.
MAX_RATE_WAIT = 3700

# Граница чтения задач (issues): не более 10 страниц по 100 штук.
MAX_ISSUE_PAGES = 10

# Граница чтения веток: не более 10 страниц по 100 штук (как у задач).
MAX_BRANCH_PAGES = 10

# Без токена лимит запросов — 60 в час, и сброс наступает не скоро.
# Часовое ожидание в диалоге источника бессмысленно: если до сброса
# больше минуты, клиент советует задать токен (5 000 запросов в час).
MAX_UNAUTH_RATE_WAIT = 60


class GitHubError(Exception):
    """Ошибка обращения к GitHub API с сообщением на русском языке.

    `status` — код ответа, который возвращается пользователю:
    404 (не найдено), 403 (нет прав), 429 (лимит), 502 (сеть/сервер).
    """

    def __init__(self, message: str, status: int = 502):
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class TreeEntry:
    """Файл или папка из дерева репозитория.

    `size` заполнен только для файлов (блобов); дерево использует его,
    чтобы пропустить файлы больше 100 МБ до загрузки.
    """

    path: str
    sha: str
    is_dir: bool
    size: int = 0


class GitHubClient:
    """Обёртка над двумя операциями GitHub API с повторами и лимитами.

    `transport` (httpx.MockTransport) подставляется тестами; `sleeper`
    и `now` — заменяются тестами, чтобы не ждать сброса лимита по-настоящему.
    """

    def __init__(
        self,
        token: str = "",
        api_base: str = "https://api.github.com",
        timeout: float = 20.0,
        verify_ssl: bool = True,
        transport: httpx.BaseTransport | None = None,
        sleeper=None,
        now=None,
    ):
        self._token = (token or "").strip()
        # Настройка видна снаружи (тесты и диагностика): True — проверка
        # SSL-сертификата сервера включена, False — отключена.
        self.verify_ssl = verify_ssl
        base = (api_base or "https://api.github.com").rstrip("/")
        self._client = httpx.Client(
            base_url=base,
            timeout=timeout,
            # verify=False отключает проверку SSL-сертификата сервера —
            # настройка github.verify_ssl = false из config.ini для сетей
            # с подменённым сертификатом (корпоративный прокси, антивирус).
            verify=verify_ssl,
            transport=transport,
            headers=self._headers(),
        )
        self._sleep = sleeper if sleeper is not None else time.sleep
        self._now = now if now is not None else time.time

    # ------------------------------------------------------------------
    # Заголовки и низкоуровневый запрос
    # ------------------------------------------------------------------
    def _headers(self) -> dict[str, str]:
        headers = {
            "User-Agent": USER_AGENT,
            "X-GitHub-Api-Version": API_VERSION,
            "Accept": "application/vnd.github+json",
        }
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        return headers

    def _request(
        self, method: str, path: str, *, accept: str | None = None,
        params: dict | None = None, json: dict | None = None,
        context: str = "",
    ) -> httpx.Response:
        """Запрос с повторами: лимит запросов и ошибки сети.

        При 403/429 с исчерпанным лимитом (`X-RateLimit-Remaining = 0`
        или код 429) клиент ждёт до `X-RateLimit-Reset` и повторяет
        запрос; не более трёх ожиданий. Без токена длинное ожидание не
        выполняется — сразу ошибка с советом задать токен: лимит
        60 запросов в час сбрасывается медленно, и ждать в диалоге
        источника дольше минуты бессмысленно. Ошибки сети повторяются
        с паузой до трёх раз. Остальные коды переводятся в GitHubError;
        сообщение 404 включает `context` — репозиторий и ветку запроса.
        """
        headers = {"Accept": accept} if accept else None
        rate_waits = 0
        network_tries = 0
        while True:
            try:
                response = self._client.request(
                    method, path, params=params, headers=headers, json=json)
            except httpx.TransportError as exc:  # сеть и тайм-ауты — повтор
                network_tries += 1
                if network_tries >= MAX_RETRIES:
                    hint = ""
                    if "CERTIFICATE_VERIFY_FAILED" in str(exc):
                        hint = (
                            " Возможно, сеть подменяет SSL-сертификат "
                            "(прокси, антивирус): отключите проверку "
                            "параметром github.verify_ssl = false в config.ini."
                        )
                    raise GitHubError(
                        f"Не удалось соединиться с GitHub: {exc}. "
                        f"Проверьте подключение к сети.{hint}",
                        status=502,
                    ) from exc
                self._sleep(NETWORK_RETRY_DELAY * network_tries)
                continue
            if response.status_code in (403, 429):
                reset = _header_int(response, "x-ratelimit-reset")
                remaining = _header_int(response, "x-ratelimit-remaining")
                is_rate_limit = response.status_code == 429 or remaining == 0
                if is_rate_limit and reset is not None and rate_waits < MAX_RETRIES:
                    wait = reset - self._now()
                    if wait <= 0:
                        wait = 1.0
                    if wait > MAX_RATE_WAIT:
                        raise GitHubError(
                            "Превышен лимит запросов GitHub, время сброса недоступно. "
                            "Повторите позже.",
                            status=429,
                        )
                    if not self._token and wait > MAX_UNAUTH_RATE_WAIT:
                        raise GitHubError(
                            "Превышен лимит запросов GitHub без токена (60 в час). "
                            "Задайте github.token в настройках: с токеном лимит "
                            "5 000 запросов в час, и ожидание сброса не понадобится.",
                            status=429,
                        )
                    rate_waits += 1
                    self._sleep(wait)
                    continue
                if rate_waits >= MAX_RETRIES:
                    raise GitHubError(
                        "Превышен лимит запросов GitHub: сброс лимита не помог. "
                        "Повторите импорт позже.",
                        status=429,
                    )
                raise _http_error(response)
            if response.status_code == 404:
                where = f" ({context})" if context else ""
                raise GitHubError(
                    f"Репозиторий, ветка или файл не найдены{where}. Проверьте "
                    "владельца, имя репозитория, ветку и папку источника; имя "
                    "ветки вводится как на GitHub, посимвольно, включая регистр "
                    "букв (Main_test и main_test — разные ветки).",
                    status=404,
                )
            if response.status_code in (401, 403):
                raise _http_error(response)
            if response.status_code >= 500:
                network_tries += 1
                if network_tries >= MAX_RETRIES:
                    raise GitHubError(
                        f"Сервер GitHub ответил ошибкой {response.status_code}. "
                        "Повторите позже.",
                        status=502,
                    )
                self._sleep(NETWORK_RETRY_DELAY)
                continue
            return response

    # ------------------------------------------------------------------
    # Дерево репозитория
    # ------------------------------------------------------------------
    def get_tree(self, owner: str, repo: str, branch: str) -> list[TreeEntry]:
        """Дерево ветки рекурсивно; при `truncated` — дочитка по папкам.

        Ответ обрезается при 100 000 элементов или 7 МБ. Тогда папки
        верхнего уровня запрашиваются по отдельности по их sha из
        частичного ответа (дерево папки тоже может обрезаться — тогда
        спуск на уровень глубже, не более `_MAX_TREE_DEPTH` уровней).
        """
        owner, repo = _clean_segment(owner), _clean_segment(repo)
        branch = _clean_branch(branch)
        url = f"/repos/{owner}/{repo}/git/trees/{quote(branch, safe='')}"
        response = self._request(
            "GET", url, params={"recursive": "1"},
            context=f"{owner}/{repo}, ветка {branch}",
        )
        payload = response.json()
        entries = _parse_tree(payload)
        truncated = bool(payload.get("truncated"))
        if not truncated:
            return entries
        # Обрезанное дерево: папки запрашиваются по отдельности по sha.
        result: dict[str, TreeEntry] = {entry.path: entry for entry in entries if not entry.is_dir}
        folders = [entry for entry in entries if entry.is_dir]
        for folder in folders:
            self._add_subtree(owner, repo, folder, result, depth=1)
        return list(result.values())

    def _add_subtree(
        self, owner: str, repo: str, folder: TreeEntry, result: dict[str, TreeEntry], depth: int
    ) -> None:
        """Добавить содержимое папки из обрезанного дерева.

        Запрашивается дерево объекта папки (`git/trees/{sha}`) с
        рекурсией: не обрезанный ответ содержит все файлы папки целиком;
        если и он обрезан — спуск в подпапки по их sha, глубина
        ограничена `_MAX_TREE_DEPTH`.
        """
        if depth > _MAX_TREE_DEPTH:
            return
        url = f"/repos/{owner}/{repo}/git/trees/{quote(folder.sha, safe='')}"
        response = self._request(
            "GET", url, params={"recursive": "1"},
            context=f"{owner}/{repo}, дерево папки {folder.path}",
        )
        payload = response.json()
        for entry in _parse_tree(payload):
            if not entry.is_dir:
                result[entry.path] = entry
        if not payload.get("truncated"):
            return
        for entry in _parse_tree(payload):
            if entry.is_dir:
                self._add_subtree(owner, repo, entry, result, depth + 1)

    # ------------------------------------------------------------------
    # Содержимое файла и коммит ветки
    # ------------------------------------------------------------------
    def get_file(self, owner: str, repo: str, path: str, branch: str, size_hint: int = 0) -> bytes:
        """Содержимое файла в raw-медиатипе (исходные байты).

        `size_hint` — размер из дерева; файл больше 100 МБ не запрашивается:
        API его не отдаёт (раздел 8.2), клиент возвращает ошибку со
        сообщением для пропуска файла при импорте.
        """
        if size_hint > MAX_FILE_SIZE:
            raise GitHubError(
                f"Файл {path} больше 100 МБ ({size_hint} байт): GitHub не отдаёт "
                "его содержимое, файл будет пропущен.",
                status=413,
            )
        owner, repo = _clean_segment(owner), _clean_segment(repo)
        branch = _clean_branch(branch)
        quoted = quote(path.lstrip("/"), safe="/")
        url = f"/repos/{owner}/{repo}/contents/{quoted}"
        response = self._request(
            "GET", url, params={"ref": branch},
            accept="application/vnd.github.raw+json",
            context=f"{owner}/{repo}, ветка {branch}, файл {path}",
        )
        return response.content

    def list_releases(self, owner: str, repo: str) -> list[dict]:
        """Релизы репозитория (шаг 9.4): тег, название, дата, описание."""
        owner, repo = _clean_segment(owner), _clean_segment(repo)
        response = self._request(
            "GET", f"/repos/{owner}/{repo}/releases", params={"per_page": 100},
            context=f"{owner}/{repo}",
        )
        releases = []
        for item in response.json():
            tag = str(item.get("tag_name") or "").strip()
            if not tag:
                continue
            releases.append({
                "tag": tag,
                "name": str(item.get("name") or "").strip(),
                "published_at": item.get("published_at"),
                "body": str(item.get("body") or ""),
            })
        return releases

    def list_issues(self, owner: str, repo: str, state: str = "all") -> list[dict]:
        """Задачи (issues) репозитория — открытые и закрытые (state=all).

        API issues возвращает вместе с задачами и запросы на слияние
        (у них есть ключ `pull_request`) — они отфильтровываются:
        историю обновлений программы пополняют только задачи.

        Страницы читаются по 100 штук, пока страница не вернёт меньше
        ста (`MAX_ISSUE_PAGES` страниц — граница, чтобы не зациклиться);
        для большинства репозиториев хватает одного запроса.
        """
        owner, repo = _clean_segment(owner), _clean_segment(repo)
        if state not in ("all", "open", "closed"):
            state = "all"
        issues: list[dict] = []
        for page in range(1, MAX_ISSUE_PAGES + 1):
            response = self._request(
                "GET", f"/repos/{owner}/{repo}/issues",
                params={"state": state, "per_page": 100, "page": page},
                context=f"{owner}/{repo}",
            )
            try:
                items = response.json()
            except ValueError as exc:
                # тело не JSON: страницу прокси или HTML-ошибку вместо ответа
                raise GitHubError(
                    "GitHub вернул ответ в неожиданном формате: тело без JSON "
                    "вместо списка задач. Повторите позже.",
                    status=502,
                ) from exc
            if not isinstance(items, list):
                raise GitHubError(
                    "GitHub вернул неожиданный формат списка задач. Повторите позже.",
                    status=502,
                )
            for item in items:
                if not isinstance(item, dict) or item.get("pull_request"):
                    continue  # запрос на слияние или неожиданный элемент
                issues.append({
                    "number": int(item.get("number") or 0),
                    "title": str(item.get("title") or "").strip(),
                    "state": str(item.get("state") or "open"),
                    "created_at": item.get("created_at"),
                    "closed_at": item.get("closed_at"),
                    "labels": [
                        str(label.get("name") or "").strip()
                        for label in (item.get("labels") or [])
                        if isinstance(label, dict) and label.get("name")
                    ],
                    "user": str((item.get("user") or {}).get("login") or "").strip(),
                    "html_url": str(item.get("html_url") or "").strip(),
                })
            if len(items) < 100:
                break
        return issues

    def list_branches(self, owner: str, repo: str) -> list[str]:
        """Имена веток репозитория — подсказка для поля «Ветка» (шаг 5.1).

        Страницы читаются по 100 штук до конца списка (`MAX_BRANCH_PAGES`
        страниц — граница, чтобы не зациклиться), как у задач. Возвращаются
        только имена: список подставляется в подсказку диалога источника,
        чтобы имя ветки совпадало с GitHub посимвольно, включая регистр
        (Main_test и main_test — разные ветки).
        """
        owner, repo = _clean_segment(owner), _clean_segment(repo)
        branches: list[str] = []
        for page in range(1, MAX_BRANCH_PAGES + 1):
            response = self._request(
                "GET", f"/repos/{owner}/{repo}/branches",
                params={"per_page": 100, "page": page},
                context=f"{owner}/{repo}",
            )
            try:
                items = response.json()
            except ValueError as exc:
                # тело не JSON: страницу прокси или HTML-ошибку вместо ответа
                raise GitHubError(
                    "GitHub вернул ответ в неожиданном формате: тело без JSON "
                    "вместо списка веток. Повторите позже.",
                    status=502,
                ) from exc
            if not isinstance(items, list):
                raise GitHubError(
                    "GitHub вернул неожиданный формат списка веток. Повторите позже.",
                    status=502,
                )
            for item in items:
                name = str(item.get("name") or "").strip() if isinstance(item, dict) else ""
                if name:
                    branches.append(name)
            if len(items) < 100:
                break
        return branches

    def get_branch_commit(self, owner: str, repo: str, branch: str) -> str:
        """SHA последнего коммита ветки (контрольная сумма источника, 5.5)."""
        owner, repo = _clean_segment(owner), _clean_segment(repo)
        branch = _clean_branch(branch)
        url = f"/repos/{owner}/{repo}/commits/{quote(branch, safe='')}"
        response = self._request(
            "GET", url, context=f"{owner}/{repo}, ветка {branch}",
        )
        sha = response.json().get("sha")
        if not sha:
            raise GitHubError("GitHub не вернул коммит ветки.", status=502)
        return str(sha)

    def get_file_info(self, owner: str, repo: str, path: str,
                      branch: str) -> dict | None:
        """Сведения о файле в ветке (sha, размер); None — файла нет.

        «Файл не найден» — не ошибка: публикация сама создаёт файл.
        """
        owner, repo = _clean_segment(owner), _clean_segment(repo)
        branch = _clean_branch(branch)
        quoted = quote(path.lstrip("/"), safe="/")
        url = f"/repos/{owner}/{repo}/contents/{quoted}"
        try:
            response = self._request(
                "GET", url, params={"ref": branch},
                context=f"{owner}/{repo}, ветка {branch}, файл {path}",
            )
        except GitHubError as exc:
            if exc.status == 404:
                return None
            raise
        payload = response.json()
        sha = payload.get("sha")
        if not sha:
            raise GitHubError("GitHub не вернул версию файла.", status=502)
        return {"sha": str(sha), "size": payload.get("size") or 0}

    def put_file(self, owner: str, repo: str, path: str, branch: str,
                 message: str, content: bytes, sha: str | None = None) -> str:
        """Записать файл через API содержимого (шаг 9.3).

        `sha` — версия, поверх которой пишем (обновление); без sha GitHub
        создаёт файл. Токен нужен с правом `contents: write`. Возвращает
        sha новой версии файла.
        """
        owner, repo = _clean_segment(owner), _clean_segment(repo)
        branch = _clean_branch(branch)
        quoted = quote(path.lstrip("/"), safe="/")
        url = f"/repos/{owner}/{repo}/contents/{quoted}"
        body = {
            "message": message,
            "content": base64.b64encode(content).decode("ascii"),
            "branch": branch,
        }
        if sha:
            body["sha"] = sha
        try:
            response = self._request(
                "PUT", url, json=body,
                context=f"{owner}/{repo}, ветка {branch}, файл {path}",
            )
        except GitHubError as exc:
            if exc.status == 409:
                raise GitHubError(
                    "Файл в репозитории изменён с момента последней публикации. "
                    "Проверьте различия и повторите.", status=409,
                ) from exc
            raise
        payload = response.json()
        new_sha = (payload.get("content") or {}).get("sha")
        if not new_sha:
            raise GitHubError("GitHub не вернул версию записанного файла.", status=502)
        return str(new_sha)

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "GitHubClient":
        return self

    def __exit__(self, *_exc) -> None:
        self.close()


# Глубина обхода папок обрезанного дерева.
_MAX_TREE_DEPTH = 10


def client_for(cfg) -> GitHubClient:
    """Клиент с настройками приложения (токен, адрес, тайм-аут, SSL)."""
    return GitHubClient(
        token=cfg.github_token,
        api_base=cfg.github_api_base,
        timeout=cfg.github_request_timeout,
        verify_ssl=cfg.github_verify_ssl,
    )


def _parse_tree(payload: dict) -> list[TreeEntry]:
    """Элементы ответа дерева: файлы и папки с sha и размером."""
    entries: list[TreeEntry] = []
    for item in payload.get("tree") or []:
        entry_type = str(item.get("type", ""))
        if entry_type not in ("blob", "tree"):
            continue  # symlinks и коммиты не участвуют
        entries.append(
            TreeEntry(
                path=str(item.get("path", "")),
                sha=str(item.get("sha", "")),
                is_dir=entry_type == "tree",
                size=int(item.get("size") or 0),
            )
        )
    return entries


def _clean_segment(value: str) -> str:
    """Владелец или имя репозитория: без пробелов и косых черт."""
    cleaned = (value or "").strip().strip("/")
    if not cleaned:
        raise GitHubError("Пустое имя владельца, репозитория или ветки.", status=400)
    return cleaned


def _clean_branch(value: str) -> str:
    """Имя ветки без краевых пробелов; внутренние «/» допустимы."""
    cleaned = (value or "").strip().strip("/")
    if not cleaned:
        raise GitHubError("Пустое имя владельца, репозитория или ветки.", status=400)
    return cleaned


def _header_int(response: httpx.Response, name: str) -> int | None:
    """Целое число из заголовка (X-RateLimit-Reset, -Remaining)."""
    raw = response.headers.get(name)
    if raw is None or not raw.strip().isdigit():
        return None
    return int(raw.strip())


def _http_error(response: httpx.Response) -> GitHubError:
    """Ошибка доступа: 401 — токен отклонён, 403 — нет прав или файл велик."""
    body = response.text or ""
    if "too_large" in body or "too_large" in str(response.headers.get("x-github-error")):
        return GitHubError(
            "Файл больше 100 МБ: GitHub не отдаёт его содержимое, "
            "файл будет пропущен.",
            status=413,
        )
    if response.status_code == 401:
        return GitHubError(
            "GitHub отклонил токен. Проверьте github.token в настройках.",
            status=403,
        )
    return GitHubError(
        "Нет доступа к репозиторию. Для приватного репозитория нужен токен "
        "с правом чтения содержимого (github.token в настройках).",
        status=403,
    )


__all__ = [
    "API_VERSION",
    "GitHubClient",
    "GitHubError",
    "MAX_BRANCH_PAGES",
    "MAX_FILE_SIZE",
    "MAX_ISSUE_PAGES",
    "MAX_RETRIES",
    "MAX_UNAUTH_RATE_WAIT",
    "TreeEntry",
    "USER_AGENT",
    "client_for",
]
