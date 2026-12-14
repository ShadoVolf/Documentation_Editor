"""Сервис изменений: извлечение записей и запись в историю программы.

Шаги 4.3–4.5 плана (разделы 7.2–7.7):

* извлечение записей из блока изменений статьи (шаг 4.3, раздел 7.3):
  заголовки блока — `CHANGE_BLOCK_HEADERS` (фиксированы в
  docs/change-format.md), каждый пункт списка или абзац — отдельная
  запись, дата берётся из подзаголовка «Версия 1.4 (02.12.2026)»
  или заголовка блока, предлагаются только новые пункты;
* извлечение записей из сравнения ревизий (шаг 4.4, раздел 7.4):
  правила «добавлена статья», «добавлен/удалён раздел», изменённый
  абзац, замена изображений; шум отбрасывается — исправление опечатки
  (заменено не более трёх символов подряд), изменения только
  пробелов, знаков препинания или оформления, а также содержимое
  блока изменений (оно обработано шагом 4.3);
* очередь записей и запись в `programs_changes` (шаг 4.5):
  предложенные записи хранятся в `doc_change_entry` со статусом
  `pending`, подтверждение выполняется по разделу 7.7 — вставка
  строки в `programs_changes`, затем обновление `doc_change_entry`;
  при сбое на втором шаге повторная попытка находит уже вставленную
  строку по тексту и связывает её (MyISAM без транзакций).

Записи с признаком «по сравнению версий» предлагаются только через
подтверждение в любом режиме; пункты блока изменений в режиме
`auto` записываются сразу после сохранения статьи (раздел 7.2).

Дата из подзаголовка блока в `doc_change_entry` не хранится (схема
шага 1.4): при показе черновика и при утверждении она заново
извлекается из текста ревизии `RevID`, с которой запись предложена.
"""
from __future__ import annotations

import hashlib
import logging
import re
from dataclasses import dataclass
from datetime import date, datetime

from app.config import Config
from app.db import DatabaseError, execute, fetchall, fetchone
from app.services import docs as docs_service
from app.services.diff import (
    HEADING,
    IMAGE,
    BlockChange,
    diff_texts,
)
from app.services.normalize import (
    DEFAULT_MAX_TEXT_LENGTH,
    normalize_change_text,
)

logger = logging.getLogger(__name__)

# Заголовки блока изменений (docs/change-format.md, шаг 0.3),
# регистр не учитывается.
CHANGE_BLOCK_HEADERS = ("история изменений", "изменения", "что нового", "changelog")

# Дата в заголовке/подзаголовке блока: ДД.ММ.ГГГГ (раздел 7.3).
_DATE_RE = re.compile(r"(\d{2})\.(\d{2})\.(\d{4})")

# Дата или пояснение в скобках в конце заголовка блока
# («## Что нового (05.12.2026)» — раздел 7.3: дата может быть
# указана в самом заголовке блока).
_HEADING_SUFFIX_RE = re.compile(r"\s*\([^)]*\)\s*$")

# Заголовок и пункт списка (те же правила, что в app/services/diff.py).
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
_LIST_RE = re.compile(r"^([-*+]|\d+[.)])\s+(.+?)\s*$")

# Происхождение записи (столбец Origin в doc_change_entry).
ORIGIN_CHANGELOG = "changelog"
ORIGIN_DIFF = "diff"
ORIGIN_MANUAL = "manual"
ORIGIN_RELEASE = "release"   # описание релиза GitHub (шаг 9.4)
ORIGIN_ISSUE = "issue"       # задача GitHub (issues: открытые и закрытые)

# Статусы записи.
STATUS_PENDING = "pending"
STATUS_APPROVED = "approved"
STATUS_REJECTED = "rejected"


class ChangeError(Exception):
    """Ошибка операции с записью истории. `status` — код ответа API."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status

# Порог опечатки: суммарная правка не более трёх символов подряд
# (раздел 7.4, уточнено шагом 0.3 по образцам).
TYPO_LIMIT = 3


@dataclass(frozen=True)
class ChangeRecord:
    """Предложенная запись об обновлении (после нормализации).

    text:     нормализованный текст для `programs_changes`;
    origin:   `changelog` — из блока изменений, `diff` — по сравнению
              ревизий (записывается только после подтверждения);
    date:     дата из заголовка/подзаголовка блока, None — текущее время;
    replaced: сколько символов заменено или удалено при нормализации.
    """

    text: str
    origin: str
    date: date | None
    replaced: int


@dataclass(frozen=True)
class _ChangelogItem:
    """Пункт блока изменений: нормализованный текст, дата и число замен."""

    text: str
    date: date | None
    replaced: int = 0


# ----------------------------------------------------------------------
# Конфигурация (режим confirm/auto, предел длины записи)
# ----------------------------------------------------------------------
_config: Config | None = None


def set_config(cfg: Config | None) -> None:
    """Запомнить конфигурацию сервиса (вызывается create_app)."""
    global _config
    _config = cfg


def current_config() -> Config:
    """Текущая конфигурация сервиса или значения по умолчанию."""
    return _config if _config is not None else Config()


# ----------------------------------------------------------------------
# Блок изменений (шаг 4.3, раздел 7.3)
# ----------------------------------------------------------------------
def _is_changelog_heading(heading: str) -> bool:
    """Заголовок блока изменений (регистр не учитывается).

    Допустимые заголовки — `CHANGE_BLOCK_HEADERS` (docs/change-format.md);
    дата в скобках в конце заголовка не мешает распознаванию.
    """
    canonical = _HEADING_SUFFIX_RE.sub("", heading.strip()).strip().lower()
    return canonical in CHANGE_BLOCK_HEADERS


def _heading_level(line: str) -> int | None:
    """Уровень заголовка (1–6) или None, если строка — не заголовок."""
    match = _HEADING_RE.match(line.strip())
    return len(match.group(1)) if match else None


def _heading_text(line: str) -> str:
    """Текст заголовка без решёток."""
    match = _HEADING_RE.match(line.strip())
    return match.group(2) if match else line.strip()


def _parse_date(text: str) -> date | None:
    """Дата ДД.ММ.ГГГГ из заголовка блока или подзаголовка версии."""
    match = _DATE_RE.search(text)
    if match is None:
        return None
    try:
        return datetime.strptime(
            f"{match.group(1)}.{match.group(2)}.{match.group(3)}", "%d.%m.%Y"
        ).date()
    except ValueError:
        return None


def _changelog_block(text: str | None) -> tuple[str, list[str]] | None:
    """Заголовок и строки первого блока изменений статьи.

    Блок начинается с заголовка из `CHANGE_BLOCK_HEADERS` и длится до
    следующего заголовка того же или более высокого уровня.
    Возвращает (текст заголовка, строки содержимого) или None, если
    блока нет. Дата из заголовка блока тоже действует (раздел 7.3).
    """
    lines = (text or "").split("\n")
    start: int | None = None
    level = 0
    for index, line in enumerate(lines):
        line_level = _heading_level(line)
        if line_level is None:
            continue
        if start is not None and line_level <= level:
            return _heading_text(lines[start]), lines[start + 1 : index]
        if start is None:
            if _is_changelog_heading(_heading_text(line)):
                start = index
                level = line_level
    if start is None:
        return None
    return _heading_text(lines[start]), lines[start + 1 :]


def extract_changelog_items(
    text: str | None, max_length: int = DEFAULT_MAX_TEXT_LENGTH
) -> list[_ChangelogItem]:
    """Пункты блока изменений: нормализованный текст и дата каждого.

    Дата берётся из ближайшего подзаголовка внутри блока (например
    «Версия 1.4 (02.12.2026)») или из заголовка блока; без даты —
    None (текущее время при записи). Абзац внутри блока — тоже
    отдельная запись.
    """
    items: list[_ChangelogItem] = []
    paragraph: list[str] = []
    block = _changelog_block(text)
    current_date = _parse_date(block[0]) if block is not None else None

    def flush_paragraph() -> None:
        nonlocal paragraph
        if paragraph:
            result = normalize_change_text("\n".join(paragraph), max_length)
            if result.text:
                items.append(_ChangelogItem(result.text, current_date, result.replaced))
            paragraph = []

    if block is None:
        return items
    for line in block[1]:
        stripped = line.strip()
        if _heading_level(stripped) is not None:
            # Подзаголовок внутри блока: задаёт дату последующим пунктам.
            # Подзаголовок без даты дату не сбрасывает — пункт относится
            # к версии подзаголовка уровнем выше.
            flush_paragraph()
            heading_date = _parse_date(_heading_text(stripped))
            if heading_date is not None:
                current_date = heading_date
            continue
        if not stripped:
            flush_paragraph()
            continue
        list_match = _LIST_RE.match(stripped)
        if list_match:
            flush_paragraph()
            result = normalize_change_text(list_match.group(2), max_length)
            if result.text:
                items.append(_ChangelogItem(result.text, current_date, result.replaced))
            continue
        paragraph.append(stripped)
    flush_paragraph()
    return items


def extract_from_changelog(
    old_text: str | None,
    new_text: str | None,
    max_length: int = DEFAULT_MAX_TEXT_LENGTH,
) -> list[ChangeRecord]:
    """Записи из блока изменений: только новые пункты (раздел 7.3).

    Блок новой ревизии сравнивается с блоком предыдущей по
    нормализованному тексту пунктов, поэтому повторное сохранение
    статьи без изменения блока не даёт новых записей, а правки
    оформления известных пунктов не предлагают их повторно.
    """
    new_items = extract_changelog_items(new_text, max_length)
    if not new_items:
        return []
    known = {item.text for item in extract_changelog_items(old_text, max_length)}
    return [
        ChangeRecord(
            text=item.text,
            origin=ORIGIN_CHANGELOG,
            date=item.date,
            replaced=item.replaced,
        )
        for item in new_items
        if item.text not in known
    ]


def strip_changelog(text: str | None) -> str:
    """Текст статьи без блока изменений (для сравнения ревизий).

    Содержимое блока изменений обрабатывается шагом 4.3 и не должно
    попадать в записи по сравнению ревизий (раздел 7.4). Удаляется
    сам заголовок блока и всё до следующего заголовка того же или
    более высокого уровня.
    """
    lines = (text or "").split("\n")
    result: list[str] = []
    inside_block = False
    block_level = 0
    for line in lines:
        level = _heading_level(line)
        if inside_block:
            if level is not None and level <= block_level:
                inside_block = False
            else:
                continue
        if not inside_block and level is not None:
            if _heading_text(line).strip().lower() in CHANGE_BLOCK_HEADERS:
                inside_block = True
                block_level = level
                continue
        result.append(line)
    return "\n".join(result)


def date_for_changelog_item(
    revision_content: str | None, record_text: str
) -> date | None:
    """Дата записи по тексту ревизии, с которой она предложена.

    Сначала ищется пункт блока изменений с точно таким текстом —
    берётся дата его подзаголовка. Если текст записи был изменён
    до утверждения, берётся единственная дата блока (блок одной
    версии); при нескольких версиях дата неизвестна — текущее время.
    """
    items = extract_changelog_items(revision_content)
    for item in items:
        if item.text == record_text and item.date is not None:
            return item.date
    dates = {item.date for item in items if item.date is not None}
    if len(dates) == 1:
        return dates.pop()
    return None


# ----------------------------------------------------------------------
# Сравнение ревизий (шаг 4.4, раздел 7.4)
# ----------------------------------------------------------------------
def _without_images(text: str) -> str:
    """Текст без маркеров изображений и разметки, пробелы схлопнуты."""
    from app.services.normalize import strip_markdown

    return re.sub(r"\s+", " ", strip_markdown(text or "")).strip()


_IMG_MARKER_RE = re.compile(r"\[\[img:[^\s\]]*\]\]")


def _only_images_changed(old_text: str, new_text: str) -> bool:
    """Изменились ли только маркеры `[[img:...]]` в блоке.

    Маркеры должны отличаться, а текст вне маркеров (с точностью до
    пробелов) — совпадать. Изменение только оформления (жирный,
    курсив) сюда не попадает: разметка вне маркеров сравнивается
    как есть и проверяется правилом шума отдельно.
    """
    if _IMG_MARKER_RE.findall(old_text) == _IMG_MARKER_RE.findall(new_text):
        return False
    old_plain = re.sub(r"\s+", " ", _IMG_MARKER_RE.sub("", old_text)).strip()
    new_plain = re.sub(r"\s+", " ", _IMG_MARKER_RE.sub("", new_text)).strip()
    return old_plain == new_plain


def _letters_only(text: str) -> str:
    """Буквы и цифры текста без разметки, пробелов и знаков препинания.

    Совпадение таких текстов означает, что изменились только пробелы,
    знаки препинания или оформление (жирный, курсив), — запись
    не создаётся (раздел 7.4).
    """
    stripped = _without_images(text)
    return "".join(char for char in stripped if char.isalnum())


def _typo_size(old_text: str, new_text: str) -> int:
    """Сколько символов заменено при правке абзаца.

    Суммарный размер заменённых, вставленных и удалённых символов
    при посимвольном сопоставлении (difflib). Правка не более трёх
    символов подряд считается исправлением опечатки — шума.
    """
    import difflib

    matcher = difflib.SequenceMatcher(a=old_text, b=new_text, autojunk=False)
    return sum(
        (i2 - i1) + (j2 - j1)
        for tag, i1, i2, j1, j2 in matcher.get_opcodes()
        if tag != "equal"
    )


def _is_noise(old_text: str | None, new_text: str | None) -> bool:
    """Отбрасывать изменение: пробелы, пунктуация, оформление, опечатка."""
    old, new = old_text or "", new_text or ""
    if not old.strip() or not new.strip():
        return True
    if _letters_only(old) == _letters_only(new):
        return True  # только пробелы, знаки препинания или оформление
    return _typo_size(_without_images(old), _without_images(new)) <= TYPO_LIMIT


def _strip_list_marker(text: str) -> str:
    """Текст пункта списка без маркера «- », «1. » и остальных."""
    match = _LIST_RE.match(text.strip())
    return match.group(2) if match else text.strip()


@dataclass
class _RunResult:
    """Результат разбора подряд идущих добавленных/удалённых блоков."""

    records: list[ChangeRecord]
    images_touched: bool


def _process_run(blocks: list[BlockChange], *, removed: bool,
                 max_length: int) -> _RunResult:
    """Превратить подряд идущие добавленные (удалённые) блоки в записи.

    Заголовок с содержимым под ним — одна запись «Добавлен раздел
    «Заголовок»» (или «Удалён раздел»); абзац или пункт списка без
    заголовка — своя запись (для удалённых — с префиксом «Удалено: »).
    """
    records: list[ChangeRecord] = []
    images_touched = False
    section: str | None = None
    section_level = 0

    def flush_section() -> None:
        nonlocal section
        if section is not None:
            _add_record(
                records,
                f"Удалён раздел «{section}»" if removed
                else f"Добавлен раздел «{section}»",
                ORIGIN_DIFF,
                max_length,
            )
            section = None

    for block in blocks:
        kind = block.kind
        text = block.old_text if removed else block.new_text
        if kind == HEADING:
            level = _heading_level(text or "")
            if section is not None and level is not None and level <= section_level:
                flush_section()
            if section is None:
                section = _heading_text(text or "")
                section_level = level or 1
            # подзаголовок более глубокого уровня — часть раздела
            continue
        if section is not None:
            # Содержимое добавленного (удалённого) раздела — включая
            # изображения — не отдельная запись (раздел 7.4).
            continue
        if kind == IMAGE:
            images_touched = True
            continue
        body = _strip_list_marker(text or "")
        if removed:
            body = f"Удалено: {body}"
        _add_record(records, body, ORIGIN_DIFF, max_length)
    flush_section()
    return _RunResult(records=records, images_touched=images_touched)


def _add_record(
    records: list[ChangeRecord], raw_text: str, origin: str, max_length: int
) -> None:
    """Нормализовать текст и добавить запись; пустой текст пропускается."""
    result = normalize_change_text(raw_text, max_length)
    if result.text:
        records.append(
            ChangeRecord(
                text=result.text, origin=origin, date=None, replaced=result.replaced
            )
        )


def extract_from_diff(
    old_text: str | None,
    new_text: str | None,
    title: str,
    max_length: int = DEFAULT_MAX_TEXT_LENGTH,
) -> list[ChangeRecord]:
    """Записи по сравнению ревизий (раздел 7.4) с фильтрами шума.

    Новая статья даёт одну запись «Добавлена статья «Заголовок»»,
    а не по записи на каждый абзац. Пустой новый текст не даёт
    записей. Содержимое блока изменений исключено (оно обработано
    шагом 4.3). Изменение только маркеров `[[img:...]]` даёт одну
    запись на статью «Обновлены изображения».
    """
    if new_text is None or not new_text.strip():
        return []
    if old_text is None or not old_text.strip():
        records: list[ChangeRecord] = []
        _add_record(records, f"Добавлена статья «{title}»", ORIGIN_DIFF, max_length)
        return records

    old_plain = strip_changelog(old_text)
    new_plain = strip_changelog(new_text)
    records: list[ChangeRecord] = []
    images_touched = False

    run_blocks: list[BlockChange] = []
    run_removed = False

    def flush_run() -> None:
        nonlocal run_blocks, images_touched
        if run_blocks:
            outcome = _process_run(run_blocks, removed=run_removed, max_length=max_length)
            records.extend(outcome.records)
            images_touched = images_touched or outcome.images_touched
            run_blocks = []

    for change in diff_texts(old_plain, new_plain):
        if change.status in ("added", "removed"):
            is_removed = change.status == "removed"
            if run_blocks and is_removed != run_removed:
                flush_run()
            run_removed = is_removed
            run_blocks.append(change)
            continue
        # Изменённый блок: заголовок — раздел, абзац — новый текст,
        # изображение — признак замены изображений.
        flush_run()
        new_raw, old_raw = change.new_text or "", change.old_text or ""
        if change.kind == IMAGE:
            images_touched = True
            continue
        if _only_images_changed(old_raw, new_raw):
            # изменились только маркеры [[img:...]] внутри абзаца
            images_touched = True
            continue
        if change.kind == HEADING:
            if not _is_noise(old_raw, new_raw):
                _add_record(
                    records, f"Изменён раздел «{_heading_text(new_raw)}»",
                    ORIGIN_DIFF, max_length,
                )
            continue
        if not _is_noise(old_raw, new_raw):
            _add_record(records, _strip_list_marker(new_raw), ORIGIN_DIFF, max_length)
    flush_run()

    if images_touched:
        _add_record(
            records, f"Обновлены изображения в статье «{title}»", ORIGIN_DIFF, max_length
        )
    return records


def extract_records(
    old_text: str | None,
    new_text: str | None,
    title: str,
    max_length: int = DEFAULT_MAX_TEXT_LENGTH,
) -> list[ChangeRecord]:
    """Все предложенные записи: блок изменений + сравнение ревизий.

    Конвейер раздела 7.2: источник 1 — блок изменений, источник 2 —
    сравнение ревизий (блок изменений из сравнения исключён, поэтому
    записи не дублируются).
    """
    changelog_records = extract_from_changelog(old_text, new_text, max_length)
    diff_records = extract_from_diff(old_text, new_text, title, max_length)
    changelog_texts = {record.text for record in changelog_records}
    return changelog_records + [
        record for record in diff_records if record.text not in changelog_texts
    ]


# ----------------------------------------------------------------------
# Очередь записей и запись в programs_changes (шаг 4.5)
# ----------------------------------------------------------------------
def text_hash(program_id: int, text: str) -> str:
    """Контрольная сумма записи: программа + нормализованный текст (7.6).

    Уникальный индекс `(ProgramID, TextHash)` не позволяет сохранить
    в `doc_change_entry` две записи с одинаковым текстом для одной
    программы — в том числе повторно предложить отклонённый текст.
    """
    return hashlib.md5(f"{program_id}:{text}".encode("utf-8")).hexdigest()


def _find_history_row(program_id: int, text: str) -> int | None:
    """Строка `programs_changes` с таким же текстом у программы (7.6.2).

    Сравнение с CONVERT USING cp1251: столбец Text в cp1251, параметр
    приходит в utf8mb4, а смешение кодировок в сравнении MariaDB
    отклоняет (вывод аудита базы, шаг 0.1).
    """
    row = fetchone(
        "SELECT `ID` FROM `programs_changes` "
        "WHERE `ProgramID` = :pid AND `Text` = CONVERT(:text USING cp1251) "
        "LIMIT 1",
        pid=program_id, text=text,
    )
    return row["ID"] if row else None


def _insert_history_row(program_id: int, text: str, entry_date: date | None) -> int:
    """Вставить строку истории с явной датой (раздел 7.7, шаг 1).

    `Date` не заполняется при вставке (аудит шага 0.1), поэтому дата
    всегда задаётся явно: из блока изменений или NOW().
    """
    if entry_date is None:
        result = execute(
            "INSERT INTO `programs_changes` (`ProgramID`, `Text`, `Date`) "
            "VALUES (:pid, :text, NOW())",
            pid=program_id, text=text,
        )
    else:
        result = execute(
            "INSERT INTO `programs_changes` (`ProgramID`, `Text`, `Date`) "
            "VALUES (:pid, :text, :date)",
            pid=program_id, text=text, date=entry_date,
        )
    return result.lastrowid or 0


def _mark_approved(entry_id: int, change_id: int, user: str) -> None:
    """Связать запись с строкой истории (раздел 7.7, шаг 2).

    При сбое этого шага строка в истории уже существует, а запись
    остаётся в статусе pending: повторная попытка найдёт строку по
    тексту (правило 2 раздела 7.6) и свяжет её.
    """
    execute(
        "UPDATE `doc_change_entry` SET `Status` = :approved, `ChangeID` = :cid, "
        "`DecidedAt` = NOW(), `DecidedBy` = :user WHERE `ID` = :id",
        approved=STATUS_APPROVED, cid=change_id, user=user, id=entry_id,
    )


def handle_doc_saved(doc_id: int, prev_rev: dict | None, new_rev: dict) -> None:
    """Подписчик `on_doc_saved`: поставить записи в очередь.

    Обрабатываются только статьи с программой (`ProgramID` больше 0):
    у общей статьи нет программы, в историю которой можно добавить
    запись (раздел 7.1). Ошибка очереди не отменяет сохранение статьи:
    оно уже выполнено, поэтому ошибка записывается в журнал.
    """
    try:
        queue_changes_for_doc(doc_id, prev_rev, new_rev)
    except DatabaseError as exc:
        logger.warning("Не удалось поставить записи об обновлении в очередь: %s", exc)


def queue_changes_for_doc(doc_id: int, prev_rev: dict | None, new_rev: dict) -> list[int]:
    """Извлечь записи из сохранённой статьи и поставить их в очередь.

    В режиме `auto` пункты блока изменений записываются в историю
    сразу (раздел 7.2); записи по сравнению ревизий и в режиме
    `confirm` все записи ждут подтверждения. Запись, уже имеющаяся
    в истории программы, не предлагается (шаг 5.6).
    """
    doc = docs_service.get_doc(doc_id)
    if doc is None or doc["ProgramID"] <= 0:
        return []
    cfg = current_config()
    records = extract_records(
        prev_rev["Content"] if prev_rev else None,
        new_rev["Content"],
        new_rev["Title"],
        max_length=cfg.changes_max_text_length,
    )
    auto = cfg.changes_mode == "auto"
    created: list[int] = []
    for record in records:
        # Запись, уже имеющаяся в истории программы, не предлагается
        # (шаг 5.6): в том числе запись, созданная вне редактора.
        if _find_history_row(doc["ProgramID"], record.text) is not None:
            continue
        digest = text_hash(doc["ProgramID"], record.text)
        existing = fetchone(
            "SELECT `ID` FROM `doc_change_entry` "
            "WHERE `ProgramID` = :pid AND `TextHash` = :hash LIMIT 1",
            pid=doc["ProgramID"], hash=digest,
        )
        if existing is not None:
            continue  # уже предлагалась (в любом статусе) — защита от повторов
        if auto and record.origin == ORIGIN_CHANGELOG:
            created.append(
                _write_record(
                    doc["ProgramID"], doc_id, new_rev["ID"], record,
                    STATUS_APPROVED, new_rev.get("SavedBy"),
                )
            )
        else:
            created.append(
                _write_record(
                    doc["ProgramID"], doc_id, new_rev["ID"], record,
                    STATUS_PENDING, new_rev.get("SavedBy"),
                )
            )
    return created


def propose_record(program_id: int, record: ChangeRecord, user: str | None,
                   entry_date=None) -> int:
    """Поставить запись в очередь подтверждения (pending).

    Так попадают в очередь записи по сравнению ревизий и описания
    релизов GitHub (шаг 9.4): в историю они записываются только после
    подтверждения.
    """
    return _write_record(
        program_id, None, None, record, STATUS_PENDING, user,
        entry_date=entry_date,
    )


def _write_record(
    program_id: int,
    doc_id: int,
    rev_id: int,
    record: ChangeRecord,
    status: str,
    user: str | None,
    entry_date=None,
) -> int:
    """Сохранить запись в `doc_change_entry`; для approved — и в историю.

    Запись двух шагов по разделу 7.7: сначала строка истории, затем
    связанная строка очереди. Сбой между шагами устраняется повторной
    попыткой утверждения (`approve_entry`).

    `entry_date` — дата записи (например, дата релиза GitHub, шаг 9.4);
    используется при утверждении, если у записи нет блока изменений.
    """
    change_id = None
    if status == STATUS_APPROVED:
        change_id = _find_history_row(program_id, record.text)
        if change_id is None:
            change_id = _insert_history_row(program_id, record.text, record.date)
    result = execute(
        "INSERT INTO `doc_change_entry` "
        "(`ProgramID`, `DocID`, `RevID`, `Text`, `TextHash`, `Origin`, `Status`, "
        "`ChangeID`, `Replaced`, `CreatedBy`, `EntryDate`) "
        "VALUES (:pid, :doc, :rev, :text, :hash, :origin, :status, :cid, "
        ":replaced, :by, :edate)",
        pid=program_id, doc=doc_id, rev=rev_id, text=record.text,
        hash=text_hash(program_id, record.text), origin=record.origin,
        status=status, cid=change_id, replaced=record.replaced, by=user,
        edate=entry_date,
    )
    return result.lastrowid or 0


def list_drafts(program_id: int) -> list[dict]:
    """Черновики записей программы в статусе pending (шаг 4.1).

    Для записей из блока изменений дата заново извлекается из текста
    ревизии `RevID` — она показывается в диалоге подтверждения и
    используется при записи в историю.
    """
    rows = fetchall(
        "SELECT e.`ID`, e.`ProgramID`, e.`DocID`, e.`RevID`, e.`Text`, "
        "e.`Origin`, e.`Replaced`, e.`EntryDate`, e.`CreatedAt`, e.`CreatedBy`, "
        "d.`Title` AS `DocTitle` "
        "FROM `doc_change_entry` e "
        "LEFT JOIN `documentation` d ON d.`ID` = e.`DocID` "
        "WHERE e.`ProgramID` = :pid AND e.`Status` = :status "
        "ORDER BY e.`ID`",
        pid=program_id, status=STATUS_PENDING,
    )
    drafts = []
    for row in rows:
        draft = dict(row)
        draft["Date"] = None
        if row["Origin"] == ORIGIN_CHANGELOG and row["RevID"]:
            revision = fetchone(
                "SELECT `Content` FROM `documentation_revision` WHERE `ID` = :id",
                id=row["RevID"],
            )
            if revision is not None:
                found = date_for_changelog_item(revision["Content"], row["Text"])
                if found is not None:
                    draft["Date"] = found.isoformat()
        elif row["Origin"] in (ORIGIN_RELEASE, ORIGIN_ISSUE) and row.get("EntryDate"):
            # дата релиза (9.4) или даты задачи GitHub (закрытия/создания)
            draft["Date"] = row["EntryDate"].isoformat()
        drafts.append(draft)
    return drafts


def get_entry(entry_id: int) -> dict | None:
    """Запись очереди по ID со всеми столбцами."""
    return fetchone(
        "SELECT `ID`, `ProgramID`, `DocID`, `RevID`, `Text`, `TextHash`, `Origin`, "
        "`Status`, `ChangeID`, `Replaced`, `CreatedAt`, `CreatedBy`, "
        "`DecidedAt`, `DecidedBy`, `EntryDate` FROM `doc_change_entry` "
        "WHERE `ID` = :id",
        id=entry_id,
    )


def edit_draft(entry_id: int, text: str, max_length: int) -> dict:
    """Исправить текст предложенной записи до её записи в базу.

    Текст заново нормализуется; пустой результат — ошибка. Повтор
    текста другой записи программы отклоняется (уникальность
    `(ProgramID, TextHash)`).
    """
    entry = get_entry(entry_id)
    if entry is None:
        raise KeyError(f"Запись №{entry_id} не найдена.")
    if entry["Status"] != STATUS_PENDING:
        raise ChangeError(f"Запись №{entry_id} уже решена.", 409)
    result = normalize_change_text(text, max_length)
    if not result.text:
        raise ChangeError("Текст записи пуст после нормализации.", 400)
    digest = text_hash(entry["ProgramID"], result.text)
    duplicate = fetchone(
        "SELECT `ID` FROM `doc_change_entry` "
        "WHERE `ProgramID` = :pid AND `TextHash` = :hash AND `ID` <> :id LIMIT 1",
        pid=entry["ProgramID"], hash=digest, id=entry_id,
    )
    if duplicate is not None:
        raise ChangeError("Запись с таким текстом уже предложена для этой программы.", 409)
    execute(
        "UPDATE `doc_change_entry` SET `Text` = :text, `TextHash` = :hash, "
        "`Replaced` = :replaced WHERE `ID` = :id",
        text=result.text, hash=digest, replaced=result.replaced, id=entry_id,
    )
    return {"ID": entry_id, "Text": result.text, "Replaced": result.replaced}


def approve_entry(entry_id: int, user: str) -> dict:
    """Утвердить запись: записать в историю и связать (раздел 7.7).

    Перед вставкой ищется строка истории с таким же текстом (правило 2
    раздела 7.6): если строка уже есть (в том числе после сбоя между
    шагами записи), новая не вставляется, а найденная связывается.
    """
    entry = get_entry(entry_id)
    if entry is None:
        raise KeyError(f"Запись №{entry_id} не найдена.")
    if entry["Status"] == STATUS_APPROVED and entry["ChangeID"]:
        return {"ID": entry_id, "ChangeID": entry["ChangeID"]}  # повтор попытки
    if entry["Status"] != STATUS_PENDING:
        raise ChangeError(f"Запись №{entry_id} уже отклонена.", 409)

    entry_date = None
    if entry["Origin"] == ORIGIN_CHANGELOG and entry["RevID"]:
        revision = fetchone(
            "SELECT `Content` FROM `documentation_revision` WHERE `ID` = :id",
            id=entry["RevID"],
        )
        if revision is not None:
            entry_date = date_for_changelog_item(revision["Content"], entry["Text"])
    elif entry["Origin"] in (ORIGIN_RELEASE, ORIGIN_ISSUE) and entry.get("EntryDate"):
        entry_date = entry["EntryDate"]   # дата релиза (9.4) или задачи GitHub
    change_id = _find_history_row(entry["ProgramID"], entry["Text"])
    if change_id is None:
        change_id = _insert_history_row(entry["ProgramID"], entry["Text"], entry_date)
    _mark_approved(entry_id, change_id, user)
    return {"ID": entry_id, "ChangeID": change_id}


def reject_entry(entry_id: int, user: str) -> dict:
    """Отклонить запись: отклонённый текст повторно не предлагается."""
    entry = get_entry(entry_id)
    if entry is None:
        raise KeyError(f"Запись №{entry_id} не найдена.")
    if entry["Status"] != STATUS_PENDING:
        raise ChangeError(f"Запись №{entry_id} уже решена.", 409)
    execute(
        "UPDATE `doc_change_entry` SET `Status` = :status, "
        "`DecidedAt` = NOW(), `DecidedBy` = :user WHERE `ID` = :id",
        status=STATUS_REJECTED, user=user, id=entry_id,
    )
    return {"ID": entry_id, "Status": STATUS_REJECTED}


def approve_entries(program_id: int, entry_ids: list[int], user: str) -> dict:
    """Утвердить несколько выбранных записей за один запрос (шаг 4.5).

    Записи обрабатываются по очереди; ошибка одной не отменяет
    остальные — пользователь видит, сколько записей записано.
    """
    approved: list[int] = []
    failed: list[dict] = []
    for entry_id in entry_ids:
        try:
            entry = get_entry(entry_id)
            if entry is None or entry["ProgramID"] != program_id:
                raise KeyError(f"Запись №{entry_id} не найдена.")
            approve_entry(entry_id, user)
            approved.append(entry_id)
        except (KeyError, ValueError, ChangeError, DatabaseError) as exc:
            failed.append({"ID": entry_id, "error": str(exc)})
    return {"approved": approved, "failed": failed, "written": len(approved)}


def add_manual_record(program_id: int, text: str, user: str) -> dict:
    """Добавить запись в историю вручную (шаг 4.1).

    Текст нормализуется для cp1251. Запись помечается как созданная
    редактором: для неё создаётся строка `doc_change_entry`
    (Origin = manual, Status = approved), поэтому её можно править
    и удалять из интерфейса; записи, созданные вне редактора,
    редактор не трогает.
    """
    cfg = current_config()
    result = normalize_change_text(text, cfg.changes_max_text_length)
    if not result.text:
        raise ChangeError("Текст записи пуст после нормализации.", 400)
    existing = _find_history_row(program_id, result.text)
    if existing is not None:
        raise ChangeError("Такая запись уже есть в истории программы.", 409)
    digest = text_hash(program_id, result.text)
    duplicate = fetchone(
        "SELECT `ID` FROM `doc_change_entry` "
        "WHERE `ProgramID` = :pid AND `TextHash` = :hash LIMIT 1",
        pid=program_id, hash=digest,
    )
    if duplicate is not None:
        raise ChangeError("Запись с таким текстом уже предложена для этой программы.", 409)
    change_id = _insert_history_row(program_id, result.text, None)
    execute(
        "INSERT INTO `doc_change_entry` "
        "(`ProgramID`, `Text`, `TextHash`, `Origin`, `Status`, `ChangeID`, "
        "`Replaced`, `CreatedBy`, `DecidedAt`, `DecidedBy`) "
        "VALUES (:pid, :text, :hash, :origin, :status, :cid, :replaced, :by, NOW(), :by)",
        pid=program_id, text=result.text, hash=digest, origin=ORIGIN_MANUAL,
        status=STATUS_APPROVED, cid=change_id, replaced=result.replaced, by=user,
    )
    return {"ChangeID": change_id, "Text": result.text, "Replaced": result.replaced}


def list_history(program_id: int) -> list[dict]:
    """Записи истории программы от новых к старым (шаг 4.1).

    Существующие записи с пустым `Text` и пустым `Date` выводятся
    без ошибок: пустой текст — пустая строка, пустая дата — null.
    """
    rows = fetchall(
        "SELECT c.`ID`, c.`Text`, c.`Date` FROM `programs_changes` c "
        "WHERE c.`ProgramID` = :pid ORDER BY c.`Date` DESC, c.`ID` DESC",
        pid=program_id,
    )
    editable = fetchall(
        "SELECT `ChangeID` FROM `doc_change_entry` "
        "WHERE `ProgramID` = :pid AND `ChangeID` IS NOT NULL",
        pid=program_id,
    )
    editable_ids = {row["ChangeID"] for row in editable}
    return [
        {
            "ID": row["ID"],
            "Text": row["Text"] or "",
            "Date": row["Date"].isoformat() if row["Date"] is not None else None,
            "CanEdit": row["ID"] in editable_ids,
        }
        for row in rows
    ]


def update_history_row(change_id: int, text: str, max_length: int) -> dict:
    """Изменить текст записи истории, созданной редактором (4.1).

    Дата сохраняется: `Date = Date`, иначе правило ON UPDATE
    CURRENT_TIMESTAMP перезапишет её текущим временем.
    """
    result = normalize_change_text(text, max_length)
    if not result.text:
        raise ChangeError("Текст записи пуст после нормализации.", 400)
    updated = execute(
        "UPDATE `programs_changes` SET `Text` = CONVERT(:text USING cp1251), "
        "`Date` = `Date` WHERE `ID` = :id",
        text=result.text, id=change_id,
    )
    if updated.rowcount == 0:
        raise KeyError(f"Запись истории №{change_id} не найдена.")
    return {"ID": change_id, "Text": result.text}


def delete_history_row(change_id: int) -> None:
    """Удалить запись истории, созданную редактором (4.1).

    Вместе со строкой истории удаляется её строка очереди, чтобы
    статус записи не оставался «утверждена» без строки.
    """
    execute("DELETE FROM `doc_change_entry` WHERE `ChangeID` = :id", id=change_id)
    deleted = execute("DELETE FROM `programs_changes` WHERE `ID` = :id", id=change_id)
    if deleted.rowcount == 0:
        raise KeyError(f"Запись истории №{change_id} не найдена.")


__all__ = [
    "CHANGE_BLOCK_HEADERS",
    "ORIGIN_CHANGELOG",
    "ORIGIN_DIFF",
    "ORIGIN_ISSUE",
    "ORIGIN_MANUAL",
    "STATUS_APPROVED",
    "STATUS_PENDING",
    "STATUS_REJECTED",
    "TYPO_LIMIT",
    "ChangeError",
    "ChangeRecord",
    "add_manual_record",
    "approve_entries",
    "approve_entry",
    "current_config",
    "date_for_changelog_item",
    "delete_history_row",
    "edit_draft",
    "extract_changelog_items",
    "extract_from_changelog",
    "extract_from_diff",
    "extract_records",
    "get_entry",
    "handle_doc_saved",
    "list_drafts",
    "list_history",
    "queue_changes_for_doc",
    "reject_entry",
    "set_config",
    "strip_changelog",
    "text_hash",
    "update_history_row",
]
