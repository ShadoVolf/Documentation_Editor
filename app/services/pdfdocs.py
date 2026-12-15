"""Документы ТУ из PDF-файлов на машине запуска сервера.

Папка с PDF задаётся в config.ini на сервере (раздел [pdf], параметр
folder). Файлы читаются прямо с диска: ничего не копируется в базу.
У каждого файла определяется наличие текстового слоя:

    * текстовый слой есть — текст извлекается и используется для поиска
      (если преобразование включено: pdf.text_search = true, отключаемо
      в настройках);
    * текстового слоя нет (скан) — текста нет, страницы всегда
      показываются как изображения (рендер страницы в PNG средствами
      PyMuPDF); поиск по скану невозможен в принципе.

Имя файла из запроса проверяется: только имя без пути, только .pdf,
файл обязан лежать прямо в заданной папке — выход за папку исключён.
"""
from __future__ import annotations

import re
import threading
from pathlib import Path

# Логика слов запроса совпадает с поиском по статьям (app/services/search.py):
# слово — последовательность букв и цифр, для слов от шести букв допускается
# совпадение по основе (слово без двух последних букв). Здесь она выделена
# отдельно: поиск по PDF работает без базы и не тянет модуль соединения.
WORD_RE = re.compile(r"[0-9A-Za-zА-Яа-яЁё]+")
MAX_WORDS = 10
SNIPPET_RADIUS = 80

# Сколько страниц файла проверяется на наличие текстового слоя при
# составлении списка. У сканов текста нет ни на одной странице, у файлов
# с текстовым слоем он есть почти на всех; обложка и штампы текста часто
# не содержат, поэтому файл просматривается не только с первой страницы.
TEXT_PROBE_PAGES = 30

# Имя файла: без разделителей пути, заканчивается на .pdf.
NAME_RE = re.compile(r"^[\w\-. ]+\.pdf$", re.IGNORECASE)


class PdfDocsError(Exception):
    """Ошибка работы с PDF: `status` — код ответа API."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


# ----------------------------------------------------------------------
# Слова запроса (как в поиске по статьям)
# ----------------------------------------------------------------------
def _words(query: str) -> list[str]:
    """Слова запроса (не больше десяти), в нижнем регистре."""
    return [word.lower() for word in WORD_RE.findall(query or "")][:MAX_WORDS]


def _stem(word: str) -> str:
    """Основа слова: без двух последних букв (для слов от шести букв)."""
    return word[:-2] if len(word) >= 6 else word


def _same_basis(a: str, b: str) -> bool:
    """Одинаковые слова или (от шести букв) одинаковые основы."""
    if a == b:
        return True
    return len(a) >= 6 and len(b) >= 6 and _stem(a) == _stem(b)


# ----------------------------------------------------------------------
# Библиотека PDF (PyMuPDF) — загружается при первом обращении
# ----------------------------------------------------------------------
def _pymupdf():
    """Модуль PyMuPDF или понятная ошибка, если библиотека не установлена."""
    try:
        import pymupdf  # noqa: PLC0415 — тяжёлый модуль: только в режиме «ТУ (PDF)…»
    except ImportError:
        try:
            import fitz as pymupdf  # noqa: PLC0415 — старые версии поставляются как fitz
        except ImportError as exc:
            raise PdfDocsError(
                "Библиотека PyMuPDF не установлена: "
                "pip install pymupdf (см. requirements-lock.txt)."
            ) from exc
    return pymupdf


# ----------------------------------------------------------------------
# Пути и имена файлов
# ----------------------------------------------------------------------
def folder_path(cfg) -> Path | None:
    """Настроенная папка PDF; пустой параметр — None (функция не задана)."""
    value = (getattr(cfg, "pdf_folder", "") or "").strip()
    return Path(value) if value else None


def _resolve(cfg, name: str) -> Path:
    """Полный путь файла: имя без пути, только .pdf, только внутри папки."""
    folder = folder_path(cfg)
    if folder is None:
        raise PdfDocsError(
            "Папка PDF не задана: укажите pdf.folder в настройках на сервере "
            "(Настройки… → раздел «Документы ТУ (PDF)»)."
        )
    if not NAME_RE.match(name or "") or ".." in name:
        raise PdfDocsError(
            "Некорректное имя файла: допускаются буквы, цифры, «_», «-», «.» "
            f"и пробел, имя заканчивается на .pdf. Получено {name!r}."
        )
    folder = folder.expanduser()
    if not folder.is_dir():
        raise PdfDocsError(f"Папка PDF не найдена на сервере: {folder}.")
    path = (folder / name).resolve()
    if path.parent != folder.resolve():
        # Подстраховка от симлинков и «хитрых» имён: файл лежит прямо в папке.
        raise PdfDocsError("Файл должен лежать в заданной папке PDF.")
    if not path.is_file():
        raise PdfDocsError(f"Файл «{name}» не найден в папке PDF.")
    return path


def _open_document(path: Path):
    """Открыть PDF с понятными ошибками для отсутствующего и битого файла.

    Возвращает открытый документ (закрывать вызовом close или через with).
    Файл, защищённый паролем без пустого пароля, открывается с ошибкой.
    """
    pymupdf = _pymupdf()
    if not path.is_file():
        raise PdfDocsError(f"Файл «{path.name}» не найден в папке PDF.")
    try:
        doc = pymupdf.open(str(path))
    except Exception as exc:  # noqa: BLE001 — любая ошибка разбора файла
        raise PdfDocsError(
            f"Не удалось открыть «{path.name}»: файл повреждён или не является PDF."
        ) from exc
    if doc.needs_pass and not doc.authenticate(""):
        doc.close()
        raise PdfDocsError(
            f"Файл «{path.name}» защищён паролем: открыть его нельзя."
        )
    return doc


# ----------------------------------------------------------------------
# Кэш текстов страниц
# ----------------------------------------------------------------------
# Файл → (отпечаток (mtime_ns, размер), [текст страниц]). Отпечаток
# отсекает устаревший текст, если файл на диске заменили.
_PAGE_TEXT_CACHE: dict[str, tuple[tuple[int, int], list[str]]] = {}
_CACHE_LOCK = threading.Lock()
_CACHE_LIMIT = 24


def _page_texts(path: Path) -> list[str]:
    """Тексты всех страниц файла (пустые строки — страницы без текста)."""
    fingerprint = (path.stat().st_mtime_ns, path.stat().st_size)
    with _CACHE_LOCK:
        cached = _PAGE_TEXT_CACHE.get(str(path))
    if cached and cached[0] == fingerprint:
        return cached[1]
    with _open_document(path) as doc:
        pages = [page.get_text() or "" for page in doc]
    with _CACHE_LOCK:
        if len(_PAGE_TEXT_CACHE) >= _CACHE_LIMIT and str(path) not in _PAGE_TEXT_CACHE:
            _PAGE_TEXT_CACHE.pop(next(iter(_PAGE_TEXT_CACHE)))
        _PAGE_TEXT_CACHE[str(path)] = (fingerprint, pages)
    return pages


def has_text_layer(pages: list[str]) -> bool:
    """True, если хотя бы одна страница файла несёт текст."""
    return any((page or "").strip() for page in pages)


# ----------------------------------------------------------------------
# Список файлов
# ----------------------------------------------------------------------
def list_files(cfg) -> dict:
    """Список PDF-файлов папки и состояние настройки.

    Возвращает словарь с folder (путь или None), files и подсказкой
    hint, когда папка не задана или не найдена.
    """
    folder = folder_path(cfg)
    result: dict = {
        "folder": str(folder) if folder else "",
        "text_search": bool(cfg.pdf_text_search),
        "files": [],
        "hint": "",
    }
    if folder is None:
        result["hint"] = (
            "Папка PDF не задана: укажите pdf.folder в настройках на сервере."
        )
        return result
    if not folder.is_dir():
        result["hint"] = f"Папка не найдена на сервере: {folder}."
        return result
    pymupdf = _pymupdf()
    files = []
    for path in sorted(folder.glob("*.pdf"), key=lambda item: item.name.lower()):
        if not path.is_file():
            continue
        entry: dict = {
            "Name": path.name,
            "Size": path.stat().st_size,
            "Pages": 0,
            "HasText": False,
            "Error": "",
        }
        try:
            with pymupdf.open(str(path)) as doc:
                if doc.needs_pass and not doc.authenticate(""):
                    entry["Error"] = "файл защищён паролем"
                else:
                    entry["Pages"] = doc.page_count
                    # Текстовый слой: достаточно одного окна из первых страниц.
                    texts = [doc[i].get_text() or "" for i in range(min(doc.page_count, TEXT_PROBE_PAGES))]
                    entry["HasText"] = has_text_layer(texts)
        except Exception as exc:  # noqa: BLE001 — битый файл не мешает списку
            entry["Error"] = str(exc) or "не удалось открыть файл"
        entry["Searchable"] = bool(entry["HasText"]) and cfg.pdf_text_search
        files.append(entry)
    result["files"] = files
    if not files:
        result["hint"] = "В папке нет PDF-файлов."
    return result


def file_info(cfg, name: str) -> dict:
    """Сведения о файле: страницы, текстовый слой, поиск."""
    path = _resolve(cfg, name)
    with _open_document(path) as doc:
        page_count = doc.page_count
    pages = _page_texts(path)
    return {
        "Name": name,
        "Pages": page_count,
        "Size": path.stat().st_size,
        "HasText": has_text_layer(pages),
        "Searchable": has_text_layer(pages) and cfg.pdf_text_search,
    }


# ----------------------------------------------------------------------
# Текст и изображение страницы
# ----------------------------------------------------------------------
def page_text(cfg, name: str, page: int) -> str:
    """Текст страницы (нумерация с 1). Требует текстовый слой и настройку."""
    path = _resolve(cfg, name)
    pages = _page_texts(path)
    _check_page(name, page, len(pages))
    _require_text(cfg, name, pages)
    return pages[page - 1]


def file_text(cfg, name: str) -> str:
    """Текст всего файла страницами, разделёнными переводами строк."""
    path = _resolve(cfg, name)
    pages = _page_texts(path)
    _require_text(cfg, name, pages)
    return "\n".join(page for page in pages if page.strip())


def _require_text(cfg, name: str, pages: list[str]) -> None:
    """Текст доступен, только если он включён и у файла есть слой.

    Настройка pdf.text_search отключает преобразование в текст целиком:
    тогда все страницы показываются как изображения, а у сканов текста
    нет независимо от настроек.
    """
    if not cfg.pdf_text_search:
        raise PdfDocsError(
            "Преобразование PDF в текст отключено в настройках сервера "
            "(pdf.text_search = false): страницы показываются как изображения.",
            status=409,
        )
    if not has_text_layer(pages):
        raise PdfDocsError(
            f"У файла «{name}» нет текстового слоя (скан): страницы "
            "показываются как изображения, текст недоступен.",
            status=409,
        )


def page_image(cfg, name: str, page: int, scale: float | None = None) -> tuple[bytes, int]:
    """PNG страницы (нумерация с 1); возвращает (данные, всего страниц)."""
    path = _resolve(cfg, name)
    pymupdf = _pymupdf()
    with _open_document(path) as doc:
        _check_page(name, page, doc.page_count)
        factor = scale if scale else float(cfg.pdf_render_scale)
        matrix = pymupdf.Matrix(factor, factor)
        pix = doc[page - 1].get_pixmap(matrix=matrix, alpha=False)
        return pix.tobytes("png"), doc.page_count


def _check_page(name: str, page: int, page_count: int) -> None:
    """Номер страницы в диапазоне файла (нумерация с 1)."""
    if page < 1 or page > page_count:
        raise PdfDocsError(
            f"Страницы {page} нет в файле «{name}»: в нём {page_count} стр."
        )


# ----------------------------------------------------------------------
# Поиск по текстовым слоям файлов папки
# ----------------------------------------------------------------------
def search(cfg, query: str, limit: int = 30) -> dict:
    """Найти страницы PDF, где встречаются все слова запроса.

    Условия того же духа, что и поиск по статьям (app/services/search.py):
    точное вхождение слова, для слов от шести букв — совпадение по основе.
    Результат — файл, страница, фрагмент текста с вхождением. Файлы без
    текстового слоя (сканы) не ищутся в принципе.
    """
    if not cfg.pdf_text_search:
        raise PdfDocsError(
            "Поиск по PDF отключён в настройках (pdf.text_search = false): "
            "включите преобразование в текст на сервере.",
            status=409,
        )
    words = _words(query)
    if not words:
        raise PdfDocsError("Введите слово для поиска по PDF.")

    folder = folder_path(cfg)
    if folder is None:
        raise PdfDocsError(
            "Папка PDF не задана: укажите pdf.folder в настройках на сервере."
        )
    results: list[dict] = []
    for entry in list_files(cfg)["files"]:
        if entry["Error"] or not entry["HasText"]:
            continue  # сканы и битые файлы не ищутся
        pages = _page_texts(folder / entry["Name"])
        matches = _match_pages(pages, words)
        if not matches:
            continue
        page_no, snippet = matches[0]
        results.append({
            "Name": entry["Name"],
            "Page": page_no,
            "Pages": entry["Pages"],
            "Snippet": snippet,
            "Score": _score(pages, words),
        })
    results.sort(key=lambda item: (-item["Score"], item["Name"].lower(), item["Page"]))
    return {"results": results[: max(1, min(limit, 100))], "query": query}


def _match_pages(pages: list[str], words: list[str]) -> list[tuple[int, str]]:
    """Страницы файла, где встречаются все слова: (номер с 1, фрагмент)."""
    matches = []
    lowered_pages = [(page or "").lower() for page in pages]
    for index, lowered in enumerate(lowered_pages):
        page_words = set(WORD_RE.findall(lowered))
        if all(word in page_words or any(
            _same_basis(word, other) for other in page_words
        ) for word in words):
            matches.append((index + 1, _page_snippet(pages[index], words)))
    return matches


def _score(pages: list[str], words: list[str]) -> int:
    """Ранг файла: количество вхождений слов запроса по всем страницам."""
    lowered_pages = [(page or "").lower() for page in pages]
    total = 0
    for word in words:
        total += sum(lowered.count(word) for lowered in lowered_pages)
        stem = _stem(word)
        if stem != word:
            total += sum(lowered.count(stem) for lowered in lowered_pages)
    return total


def _page_snippet(text: str, words: list[str]) -> str:
    """Фрагмент страницы вокруг первого вхождения слова запроса."""
    lowered = (text or "").lower()
    position = None
    for word in words:
        found = lowered.find(word)
        if found >= 0 and (position is None or found < position):
            position = found
        stem = _stem(word)
        if stem != word:
            found = lowered.find(stem)
            if found >= 0 and (position is None or found < position):
                position = found
    if position is None:
        return " ".join((text or "").split())[: 2 * SNIPPET_RADIUS]
    start = max(0, position - SNIPPET_RADIUS)
    end = min(len(text), position + SNIPPET_RADIUS)
    prefix = "…" if start > 0 else ""
    suffix = "…" if end < len(text) else ""
    fragment = " ".join(text[start:end].split())
    return f"{prefix}{fragment}{suffix}"


__all__ = [
    "NAME_RE",
    "PdfDocsError",
    "file_info",
    "file_text",
    "folder_path",
    "has_text_layer",
    "list_files",
    "page_image",
    "page_text",
    "search",
]
