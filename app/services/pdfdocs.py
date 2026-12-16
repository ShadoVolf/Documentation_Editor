"""Документы ТУ из PDF-файлов на машине запуска сервера.

Папки с PDF задаются в config.ini на сервере: единичная папка — параметр
[pdf] folder (совместимость, ключ «default»), остальные — секции
[pdf_docs.<key>] с параметрами path (путь на сервере) и alias (название
для интерфейса). Папки и алиасы заводятся в панели «ТУ (PDF)…»
(только администратор) или правкой config.ini; файлы читаются с диска
напрямую и в базу не копируются.

У каждого файла определяется наличие текстового слоя:

    * текстовый слой есть — текст извлекается и используется для поиска
      (если преобразование включено: pdf.text_search = true, отключаемо
      в настройках);
    * текстового слоя нет (скан) — текста нет, страницы всегда
      показываются как изображения (рендер страницы в PNG средствами
      PyMuPDF); поиск по скану невозможен в принципе.

Список файлов составляется без открытия PDF (только имена и размер) —
большая папка показывается мгновенно; число страниц и наличие текстового
слоя возвращает file_info, интерфейс добирает их в фоне.

Имя файла из запроса проверяется: имя без разделителей пути, суффикс
.pdf (регистр не важен), и после склейки файл обязан остаться внутри
заданной папки — выход за папку исключён.
"""
from __future__ import annotations

import re
import threading
from pathlib import Path

from app.config import LEGACY_FOLDER_KEY, clean_folder_value, load_pdf_folders

# Логика слов запроса совпадает с поиском по статьям (app/services/search.py):
# слово — последовательность букв и цифр, для слов от шести букв допускается
# совпадение по основе (слово без двух последних букв). Здесь она выделена
# отдельно: поиск по PDF работает без базы и не тянет модуль соединения.
WORD_RE = re.compile(r"[0-9A-Za-zА-Яа-яЁё]+")
SNIPPET_RADIUS = 80

# Суффикс файлов, попадающих в список и в поиск; регистр не важен
# (files с «.PDF» показываются так же, как с «.pdf»).
NAME_SUFFIX = ".pdf"

# Сколько страниц файла проверяется на наличие текстового слоя при
# получении сведений. У сканов текста нет ни на одной странице, у файлов
# с текстовым слоем он есть почти на всех; обложка и штампы текста часто
# не содержат, поэтому файл просматривается не только с первой страницы.
TEXT_PROBE_PAGES = 30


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
    return [word.lower() for word in WORD_RE.findall(query or "")][:10]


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
# Папки: список и поиск по идентификатору
# ----------------------------------------------------------------------
def legacy_folder(cfg) -> Path | None:
    """Единичная папка из [pdf] folder: чистый путь или None, если пусто."""
    value = clean_folder_value(getattr(cfg, "pdf_folder", "") or "")
    return Path(value).expanduser() if value else None


def folder_entries(cfg) -> list[dict]:
    """Настроенные папки: [{Id, Alias, Path}] — единичная, затем секции.

    Порядок стабилен: [pdf] folder (если задана), секции [pdf_docs.*]
    по возрастанию ключа. Секция без пути пропускается; пустой алиас
    заменяется именем папки.
    """
    entries = []
    legacy = legacy_folder(cfg)
    if legacy is not None:
        entries.append({
            "Id": LEGACY_FOLDER_KEY,
            "Alias": legacy.name or LEGACY_FOLDER_KEY,
            "Path": str(legacy),
        })
    for item in load_pdf_folders(cfg.source_path):
        value = clean_folder_value(item["Path"])
        if not value:
            continue  # секция без пути — не показывать
        path = Path(value).expanduser()
        entries.append({
            "Id": item["Id"],
            "Alias": item["Alias"] or path.name or item["Id"],
            "Path": str(path),
        })
    return entries


def folder_by_id(cfg, folder_id: str) -> dict:
    """Папка по ключу из адреса API; неизвестный ключ — ошибка 404."""
    for entry in folder_entries(cfg):
        if entry["Id"] == folder_id:
            return entry
    raise PdfDocsError(f"Папка PDF «{folder_id}» не найдена в настройках.", status=404)


# ----------------------------------------------------------------------
# Пути и имена файлов
# ----------------------------------------------------------------------
def _resolve(cfg, folder_id: str, name: str) -> tuple[Path, dict]:
    """Полный путь файла и его папка: имя без пути, .pdf, только внутри папки."""
    entry = folder_by_id(cfg, folder_id)
    folder = Path(entry["Path"])
    if not folder.is_dir():
        raise PdfDocsError(f"Папка PDF не найдена на сервере: {folder}.")
    if not name or "/" in name or "\\" in name or name.startswith("."):
        raise PdfDocsError(
            "Некорректное имя файла: имя без разделителей пути. "
            f"Получено {name!r}."
        )
    if not name.lower().endswith(NAME_SUFFIX):
        raise PdfDocsError("Файл должен иметь расширение .pdf.")
    path = (folder / name).resolve()
    if path.parent != folder.resolve():
        # Подстраховка от симлинков и «хитрых» имён: файл лежит прямо в папке.
        raise PdfDocsError("Файл должен лежать в заданной папке PDF.")
    if not path.is_file():
        raise PdfDocsError(f"Файл «{name}» не найден в папке «{entry['Alias']}».")
    return path, entry


def _check_page(name: str, page: int, page_count: int) -> None:
    """Номер страницы в диапазоне файла (нумерация с 1)."""
    if page < 1 or page > page_count:
        raise PdfDocsError(
            f"Страницы {page} нет в файле «{name}»: в нём {page_count} стр."
        )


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
# Список папок и файлов (быстрый, без открытия PDF)
# ----------------------------------------------------------------------
def list_folders(cfg) -> dict:
    """Папки с файлами: только имена и размер — список мгновенный.

    Сведения о страницах и текстовом слое каждого файла возвращает
    file_info; интерфейс добирает их в фоне, не блокируя список.
    """
    entries = folder_entries(cfg)
    result: dict = {
        "text_search": bool(cfg.pdf_text_search),
        "folders": [],
        "hint": "",
    }
    if not entries:
        result["hint"] = (
            "Папки PDF не заданы: добавьте папку кнопкой «Добавить папку…» "
            "(администратор) или укажите pdf.folder в настройках на сервере."
        )
        return result
    for entry in entries:
        folder = Path(entry["Path"])
        item: dict = {
            "Id": entry["Id"],
            "Alias": entry["Alias"],
            "Path": entry["Path"],
            "Exists": folder.is_dir(),
            "Hint": "",
            "Files": [],
        }
        if not folder.is_dir():
            item["Hint"] = f"Папка не найдена на сервере: {folder}."
        else:
            files = []
            for child in folder.iterdir():
                try:
                    if not child.is_file() or child.suffix.lower() != NAME_SUFFIX:
                        continue
                    files.append({"Name": child.name, "Size": child.stat().st_size})
                except OSError:
                    continue  # исчезнувший или недоступный файл — без него
            files.sort(key=lambda file: file["Name"].lower())
            item["Files"] = files
            if not files:
                item["Hint"] = "В папке нет PDF-файлов."
        result["folders"].append(item)
    return result


def file_info(cfg, folder_id: str, name: str) -> dict:
    """Сведения о файле: страницы, текстовый слой, поиск (открывает файл)."""
    path, entry = _resolve(cfg, folder_id, name)
    with _open_document(path) as doc:
        page_count = doc.page_count
        # Текстовый слой: достаточно одного окна из первых страниц.
        texts = [doc[i].get_text() or "" for i in range(min(page_count, TEXT_PROBE_PAGES))]
    return {
        "FolderId": entry["Id"],
        "Alias": entry["Alias"],
        "Name": name,
        "Pages": page_count,
        "Size": path.stat().st_size,
        "HasText": has_text_layer(texts),
        "Searchable": has_text_layer(texts) and cfg.pdf_text_search,
    }


# ----------------------------------------------------------------------
# Текст и изображение страницы
# ----------------------------------------------------------------------
def page_text(cfg, folder_id: str, name: str, page: int) -> str:
    """Текст страницы (нумерация с 1). Требует текстовый слой и настройку."""
    path, _entry = _resolve(cfg, folder_id, name)
    pages = _page_texts(path)
    _check_page(name, page, len(pages))
    _require_text(cfg, name, pages)
    return pages[page - 1]


def file_text(cfg, folder_id: str, name: str) -> str:
    """Текст всего файла страницами, разделёнными переводами строк."""
    path, _entry = _resolve(cfg, folder_id, name)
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


def page_image(
    cfg, folder_id: str, name: str, page: int, scale: float | None = None
) -> tuple[bytes, int]:
    """PNG страницы (нумерация с 1); возвращает (данные, всего страниц)."""
    path, _entry = _resolve(cfg, folder_id, name)
    pymupdf = _pymupdf()
    with _open_document(path) as doc:
        _check_page(name, page, doc.page_count)
        factor = scale if scale else float(cfg.pdf_render_scale)
        matrix = pymupdf.Matrix(factor, factor)
        pix = doc[page - 1].get_pixmap(matrix=matrix, alpha=False)
        return pix.tobytes("png"), doc.page_count


# ----------------------------------------------------------------------
# Поиск по текстовым слоям файлов всех папок
# ----------------------------------------------------------------------
def search(cfg, query: str, limit: int = 30) -> dict:
    """Найти страницы PDF, где встречаются все слова запроса.

    Условия того же духа, что и поиск по статьям (app/services/search.py):
    точное вхождение слова, для слов от шести букв — совпадение по основе.
    Ищет по всем настроенным папкам; у сканов текстового слоя нет — они
    не ищутся в принципе.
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
    entries = folder_entries(cfg)
    if not entries:
        raise PdfDocsError("Папки PDF не заданы: добавьте папку в панели «ТУ (PDF)…».")

    results: list[dict] = []
    for entry in entries:
        folder = Path(entry["Path"])
        if not folder.is_dir():
            continue  # отсутствующая папка не мешает остальным
        for child in folder.iterdir():
            try:
                if not child.is_file() or child.suffix.lower() != NAME_SUFFIX:
                    continue
                pages = _page_texts(child)
            except (PdfDocsError, OSError):
                continue  # защищённый или битый файл — не ищется
            if not has_text_layer(pages):
                continue
            matches = _match_pages(pages, words)
            if not matches:
                continue
            page_no, snippet = matches[0]
            results.append({
                "FolderId": entry["Id"],
                "Alias": entry["Alias"],
                "Name": child.name,
                "Page": page_no,
                "Pages": len(pages),
                "Snippet": snippet,
                "Score": _score(pages, words),
            })
    results.sort(key=lambda item: (
        -item["Score"], item["Alias"].lower(), item["Name"].lower(), item["Page"],
    ))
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
        for candidate in (word, _stem(word)):
            found = lowered.find(candidate)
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
    "PdfDocsError",
    "file_info",
    "file_text",
    "folder_by_id",
    "folder_entries",
    "has_text_layer",
    "legacy_folder",
    "list_folders",
    "page_image",
    "page_text",
    "search",
]
