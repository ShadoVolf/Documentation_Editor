"""Конфигурация приложения: чтение и создание config.ini.

Файл настройки располагается рядом с exe при собранном запуске
или в корне проекта при запуске из исходников. Пароль базы и токен
GitHub хранятся только в этом файле и никогда не попадают в репозиторий
и в ответы API.

Схема файла:

    [server]
    host = 127.0.0.1          # адрес, который слушает сервер
    port = 8097               # порт (если занят — берётся следующий свободный)
    open_browser = true       # открывать браузер после запуска

    [database]
    host = 127.0.0.1
    port = 3306
    name = dashboard
    user = doceditor
    password =
    charset = utf8mb4
    time_zone = SYSTEM        # часовой пояс сеанса для столбцов TIMESTAMP

    [user]
    name = Автор              # подпись статей и ревизий

    [github]
    token =
    api_base = https://api.github.com
    request_timeout = 20      # секунды
    verify_ssl = true         # проверка SSL-сертификата; false — если сеть подменяет
                              # сертификат (прокси, антивирус) и соединение падает
                              # с ошибкой CERTIFICATE_VERIFY_FAILED

    [changes]
    mode = confirm            # confirm — с подтверждением, auto — блок изменений сразу
    max_text_length = 1000    # предел длины записи для programs_changes

    [limits]
    max_image_mb = 4          # максимальный размер скриншота

    [pdf]
    folder =                  # одна папка PDF (совместимость); список папок —
                              # секции [pdf_docs.<key>] с path и alias (название),
                              # разделы «Документы ТУ (PDF)» панели «ТУ (PDF)…»
    text_search = true        # PDF с текстовым слоем преобразовывать в текст
                              # для поиска; false — поиск по PDF выключен,
                              # страницы всегда показываются как изображения
    render_scale = 2          # масштаб рендера страниц (2 ≈ 144 dpi: 1 — быстрее,
                              # 3 — крупнее и чётче, но дольше и тяжелее)

    [auth]
    enabled = false           # вход по паролю (шаг 9.1): обязателен для общего сервера
    session_hours = 12        # срок действия сеанса после входа
    source = local            # local — пользователи приложения (app_user);
                              # db — общая таблица «Пользователи» базы данных,
                              # как в RoketBot: администратор — роль «Администратор»,
                              # остальные роли — только чтение
    users_table = пользователи  # таблица пользователей БД для source = db
                                # (если её нет, пробуется users)
    roles_table = users_roles_id  # справочник ролей: id роли → имя
    admin_role = Администратор  # роль с правом редактирования и настройки
"""
from __future__ import annotations

import configparser
import os
import re
import sys
from dataclasses import dataclass, field, fields
from pathlib import Path

SECTIONS = ("server", "database", "user", "github", "changes", "limits", "pdf", "auth")

# Параметры, которые не возвращаются через API и не сохраняются в журнал.
SECRET_PARAMS = frozenset({"database.password", "github.token"})

TRUE_VALUES = frozenset({"1", "true", "yes", "on", "да"})
FALSE_VALUES = frozenset({"0", "false", "no", "off", "нет"})


class ConfigError(Exception):
    """Ошибка в файле настройки. Сообщение содержит имя параметра."""


@dataclass
class Config:
    """Значения всех параметров config.ini."""

    # [server]
    server_host: str = "127.0.0.1"
    server_port: int = 8097
    server_open_browser: bool = True

    # [database]
    db_host: str = "127.0.0.1"
    db_port: int = 3306
    db_name: str = "dashboard"
    db_user: str = "doceditor"
    db_password: str = ""
    db_charset: str = "utf8mb4"
    db_time_zone: str = "SYSTEM"
    db_pool_size: int = 5

    # [user]
    user_name: str = "unknown"

    # [github]
    github_token: str = ""
    github_api_base: str = "https://api.github.com"
    github_request_timeout: int = 20
    # Проверка SSL-сертификата сервера GitHub. Отключается (false) в сетях
    # с подменённым сертификатом (корпоративный прокси, антивирус) — иначе
    # соединение падает с CERTIFICATE_VERIFY_FAILED. По умолчанию включена.
    github_verify_ssl: bool = True

    # [changes]
    changes_mode: str = "confirm"
    changes_max_text_length: int = 1000

    # [limits]
    limits_max_image_mb: int = 4

    # [pdf] — документы ТУ из PDF-файлов на машине запуска сервера
    pdf_folder: str = ""
    # Отключаемое преобразование PDF в текст для поиска: у файла с текстовым
    # слоем текст извлекается и индексируется; у сканов (без текстового слоя)
    # текста нет — страницы показываются как изображения в любом случае.
    pdf_text_search: bool = True
    pdf_render_scale: int = 2

    # [auth] — вход по паролю (шаг 9.1)
    auth_enabled: bool = False
    auth_session_hours: int = 12
    # Источник учётных данных: local — таблица приложения app_user
    # (пользователи создаются в настройках), db — общая таблица
    # «Пользователи» базы данных (как в RoketBot).
    auth_source: str = "local"
    auth_users_table: str = "пользователи"
    auth_roles_table: str = "users_roles_id"
    auth_admin_role: str = "Администратор"

    # где лежит файл, из которого прочитана конфигурация
    source_path: Path | None = field(default=None, repr=False)

    # ------------------------------------------------------------------
    # Чтение и запись
    # ------------------------------------------------------------------
    @classmethod
    def from_parser(cls, parser: configparser.ConfigParser, path: Path | None) -> "Config":
        cfg = cls()
        cfg.source_path = path
        mapping = _field_to_param()
        for fld in fields(cls):
            if fld.name == "source_path":
                continue
            section, param = mapping[fld.name]
            if not parser.has_section(section):
                # Раздел отсутствует целиком — используется значение по умолчанию.
                continue
            raw = parser.get(section, param, fallback=None)
            if raw is None:
                continue
            setattr(cfg, fld.name, _convert(fld, f"{section}.{param}", raw))
        _validate(cfg)
        return cfg

    def to_parser(self) -> configparser.ConfigParser:
        parser = configparser.ConfigParser()
        mapping = _field_to_param()
        for section in SECTIONS:
            parser.add_section(section)
        for fld in fields(type(self)):
            if fld.name == "source_path":
                continue
            section, param = mapping[fld.name]
            parser.set(section, param, str(getattr(self, fld.name)))
        return parser

    def to_dict(self, *, mask_secrets: bool = True) -> dict:
        """Плоский словарь вида {"server.host": ...} для ответов API."""
        mapping = _field_to_param()
        result: dict[str, object] = {}
        for fld in fields(type(self)):
            if fld.name == "source_path":
                continue
            key = f"{mapping[fld.name][0]}.{mapping[fld.name][1]}"
            value = getattr(self, fld.name)
            if mask_secrets and key in SECRET_PARAMS:
                value = "***" if value else ""
            result[key] = value
        return result


# ----------------------------------------------------------------------
# Расположение файла
# ----------------------------------------------------------------------
def get_default_config_path() -> Path:
    """Путь к config.ini по умолчанию.

    Собранный exe: каталог рядом с exe (sys.executable).
    Запуск из исходников: корень проекта (родитель каталога app/).
    Переменная окружения DOCUMENTATION_EDITOR_CONFIG переопределяет путь.
    """
    env_path = os.environ.get("DOCUMENTATION_EDITOR_CONFIG")
    if env_path:
        return Path(env_path)
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent / "config.ini"
    return Path(__file__).resolve().parent.parent / "config.ini"


# ----------------------------------------------------------------------
# Загрузка и сохранение
# ----------------------------------------------------------------------
def load_config(
    path: Path | None = None, *, create_if_missing: bool = True
) -> tuple[Config, bool]:
    """Прочитать config.ini. Возвращает (конфигурация, файл_создан).

    Если файла нет и create_if_missing — создаёт файл со значениями
    по умолчанию. При ошибке значения параметра поднимает ConfigError
    с именем параметра в сообщении.
    """
    if path is None:
        path = get_default_config_path()
    path = Path(path)
    created = False
    if not path.exists():
        if not create_if_missing:
            raise ConfigError(
                f"Файл настройки не найден: {path}. "
                "Скопируйте config.example.ini в config.ini и заполните его."
            )
        cfg = Config(source_path=None)
        save_config(path, cfg)
        created = True
        cfg.source_path = path
        return cfg, created
    # Комментарии после значения («mode = confirm  # пояснение»)
    # отбрасываются при чтении: config.example.ini поставляется с
    # пояснениями рядом со значениями (шаг 7.2, сквозная проверка).
    parser = configparser.ConfigParser(
        interpolation=None, inline_comment_prefixes=(";", "#")
    )
    try:
        read = parser.read(path, encoding="utf-8")
    except configparser.Error as exc:
        raise ConfigError(f"Не удалось прочитать файл настройки {path}: {exc}") from exc
    except UnicodeDecodeError as exc:
        raise ConfigError(
            f"Файл настройки {path} не является текстом UTF-8: {exc}. "
            "Пересохраните файл в кодировке UTF-8."
        ) from exc
    if not read:
        raise ConfigError(f"Не удалось прочитать файл настройки {path}")
    cfg = Config.from_parser(parser, path)
    return cfg, created


def save_config(path: Path | None, cfg: Config) -> None:
    """Записать конфигурацию в файл (используется и при первом запуске).

    Секции, которыми поля Config не управляют (например, [pdf_docs.<key>]
    с папками PDF-документов), сохраняются как есть: файл читается перед
    записью, и неизвестные секции переносятся в результат без изменений.
    """
    if path is None:
        path = cfg.source_path or get_default_config_path()
    path = Path(path)
    parser = cfg.to_parser()
    if path.exists():
        existing = configparser.ConfigParser(interpolation=None)
        try:
            existing.read(path, encoding="utf-8")
        except (configparser.Error, UnicodeDecodeError, OSError):
            existing = configparser.ConfigParser()  # перезаписать как раньше
        for section in existing.sections():
            if section in SECTIONS or parser.has_section(section):
                continue
            parser.add_section(section)
            for option, value in existing.items(section):
                parser.set(section, option, value)
    with open(path, "w", encoding="utf-8") as fh:
        parser.write(fh)


# ----------------------------------------------------------------------
# Папки PDF-документов: секции [pdf_docs.<key>]
# ----------------------------------------------------------------------
# Каждая папка — своя секция с параметрами path (путь на машине запуска
# сервера) и alias (название для интерфейса). Раздел [pdf] folder остаётся
# для одной папки без имени (совместимость) и попадает в список с ключом
# «default».
PDF_FOLDER_PREFIX = "pdf_docs"
LEGACY_FOLDER_KEY = "default"

# Ключ секции: латиница, цифры, «_», «-» — участвует в адресах API.
FOLDER_KEY_RE = re.compile(r"^[A-Za-z0-9_-]+$")


def _pdf_config_path(path: Path | None) -> Path:
    """Файл настройки для секций папок: заданный, из конфигурации или по умолчанию."""
    if path is not None:
        return Path(path)
    return get_default_config_path()


def _read_config_parser(path: Path) -> configparser.ConfigParser:
    """Прочитать config.ini; файла может не быть — пустой парсер."""
    parser = configparser.ConfigParser(
        interpolation=None, inline_comment_prefixes=(";", "#")
    )
    if path.exists():
        parser.read(path, encoding="utf-8")
    return parser


def _write_config_parser(path: Path, parser: configparser.ConfigParser) -> None:
    """Записать парсер в config.ini, сохранив права на файл при перезаписи."""
    with open(path, "w", encoding="utf-8") as fh:
        parser.write(fh)


def load_pdf_folders(path: Path | None = None) -> list[dict]:
    """Папки PDF из секций [pdf_docs.<key>]: [{Id, Path, Alias}] по возрастанию ключа."""
    parser = _read_config_parser(_pdf_config_path(path))
    prefix = f"{PDF_FOLDER_PREFIX}."
    folders = []
    for section in parser.sections():
        if not section.startswith(prefix):
            continue
        key = section[len(prefix):]
        if not FOLDER_KEY_RE.match(key):
            continue  # раздел не приложения — не трогаем и не показываем
        folders.append({
            "Id": key,
            "Path": parser.get(section, "path", fallback="").strip(),
            "Alias": parser.get(section, "alias", fallback="").strip(),
        })
    folders.sort(key=lambda item: item["Id"])
    return folders


def save_pdf_folder(path: Path | None, key: str, folder: str, alias: str) -> str:
    """Создать или обновить секцию [pdf_docs.<key>]; возвращает ключ.

    Ключ проверяется: латиница, цифры, «_», «-»; ключ «default» занят
    единичной папкой из [pdf] folder.
    """
    key = (key or "").strip()
    if not FOLDER_KEY_RE.match(key):
        raise ConfigError(
            "Ключ папки PDF: допускаются латинские буквы, цифры, «_» и «-», "
            f"получено {key!r}"
        )
    if key == LEGACY_FOLDER_KEY:
        raise ConfigError(
            "Ключ папки PDF «default» занят единичной папкой из параметра "
            "pdf.folder — выберите другой ключ."
        )
    parser = _read_config_parser(_pdf_config_path(path))
    section = f"{PDF_FOLDER_PREFIX}.{key}"
    if not parser.has_section(section):
        parser.add_section(section)
    parser.set(section, "path", (folder or "").strip())
    parser.set(section, "alias", (alias or "").strip())
    _write_config_parser(_pdf_config_path(path), parser)
    return key


def delete_pdf_folder(path: Path | None, key: str) -> None:
    """Удалить секцию [pdf_docs.<key>] (отсутствующая — без ошибки)."""
    parser = _read_config_parser(_pdf_config_path(path))
    section = f"{PDF_FOLDER_PREFIX}.{(key or '').strip()}"
    if parser.has_section(section):
        parser.remove_section(section)
        _write_config_parser(_pdf_config_path(path), parser)


def new_folder_key(path: Path | None = None) -> str:
    """Свободный ключ папки: f1, f2, ..."""
    taken = {item["Id"] for item in load_pdf_folders(path)}
    number = 1
    while f"f{number}" in taken:
        number += 1
    return f"f{number}"


def clean_folder_value(value: str) -> str:
    """Значение параметра с путём → чистый путь.

    Убираются пробелы по краям и кавычки, которые попадают в значение,
    если путь скопирован из адресной строки проводника («"C:\\ТУ"»).
    """
    cleaned = (value or "").strip()
    if len(cleaned) >= 2 and cleaned[0] == cleaned[-1] and cleaned[0] in "\"'":
        cleaned = cleaned[1:-1].strip()
    return cleaned


# ----------------------------------------------------------------------
# Преобразование значений и проверка
# ----------------------------------------------------------------------
def _field_to_param() -> dict[str, tuple[str, str]]:
    """Соответствие "имя поля" -> ("раздел", "параметр")."""
    return {
        "server_host": ("server", "host"),
        "server_port": ("server", "port"),
        "server_open_browser": ("server", "open_browser"),
        "db_host": ("database", "host"),
        "db_port": ("database", "port"),
        "db_name": ("database", "name"),
        "db_user": ("database", "user"),
        "db_password": ("database", "password"),
        "db_charset": ("database", "charset"),
        "db_time_zone": ("database", "time_zone"),
        "db_pool_size": ("database", "pool_size"),
        "user_name": ("user", "name"),
        "github_token": ("github", "token"),
        "github_api_base": ("github", "api_base"),
        "github_request_timeout": ("github", "request_timeout"),
        "github_verify_ssl": ("github", "verify_ssl"),
        "changes_mode": ("changes", "mode"),
        "changes_max_text_length": ("changes", "max_text_length"),
        "limits_max_image_mb": ("limits", "max_image_mb"),
        "pdf_folder": ("pdf", "folder"),
        "pdf_text_search": ("pdf", "text_search"),
        "pdf_render_scale": ("pdf", "render_scale"),
        "auth_enabled": ("auth", "enabled"),
        "auth_session_hours": ("auth", "session_hours"),
        "auth_source": ("auth", "source"),
        "auth_users_table": ("auth", "users_table"),
        "auth_roles_table": ("auth", "roles_table"),
        "auth_admin_role": ("auth", "admin_role"),
    }


def param_to_field() -> dict[str, str]:
    """Обратное соответствие "раздел.параметр" -> "имя поля" (для PUT /api/settings)."""
    mapping = _field_to_param()
    return {f"{section}.{param}": name for name, (section, param) in mapping.items()}


def _convert(fld, key: str, raw: str):
    """Привести строку из файла к типу поля и сообщить об ошибке с именем параметра."""
    annotation = fld.type
    if annotation == "bool":
        low = raw.strip().lower()
        if low in TRUE_VALUES:
            return True
        if low in FALSE_VALUES:
            return False
        raise ConfigError(
            f"Параметр {key}: ожидается true/false (или да/нет), получено {raw!r}"
        )
    if annotation == "int":
        try:
            return int(raw.strip())
        except ValueError:
            raise ConfigError(
                f"Параметр {key}: ожидается целое число, получено {raw!r}"
            ) from None
    return raw


def _validate(cfg: Config) -> None:
    validate_config(cfg)


def validate_config(cfg: Config) -> None:
    """Проверить значения конфигурации; поднимает ConfigError с именем параметра."""
    _check_int_range("server.port", cfg.server_port, 1, 65535)
    _check_int_range("database.port", cfg.db_port, 1, 65535)
    _check_int_range("database.pool_size", cfg.db_pool_size, 1, 50)
    _check_int_range("github.request_timeout", cfg.github_request_timeout, 1, 600)
    _check_int_range("changes.max_text_length", cfg.changes_max_text_length, 1, 65535)
    _check_int_range("limits.max_image_mb", cfg.limits_max_image_mb, 1, 1024)
    _check_int_range("pdf.render_scale", cfg.pdf_render_scale, 1, 6)
    _check_int_range("auth.session_hours", cfg.auth_session_hours, 1, 24 * 30)
    if cfg.auth_source not in ("local", "db"):
        raise ConfigError(
            "Параметр auth.source: допустимы значения local (пользователи "
            f"приложения) или db (таблица «Пользователи» базы), получено {cfg.auth_source!r}"
        )
    for key, value in (
        ("auth.users_table", cfg.auth_users_table),
        ("auth.roles_table", cfg.auth_roles_table),
        ("auth.admin_role", cfg.auth_admin_role),
    ):
        if not str(value).strip():
            raise ConfigError(f"Параметр {key}: имя не может быть пустым")
    if not cfg.server_host:
        raise ConfigError("Параметр server.host: адрес не может быть пустым")
    if not cfg.db_host:
        raise ConfigError("Параметр database.host: адрес сервера не может быть пустым")
    if not cfg.db_name:
        raise ConfigError("Параметр database.name: имя базы не может быть пустым")
    if not cfg.db_user:
        raise ConfigError("Параметр database.user: имя пользователя не может быть пустым")
    if cfg.db_charset != "utf8mb4":
        raise ConfigError(
            "Параметр database.charset: приложение работает только с utf8mb4, "
            f"получено {cfg.db_charset!r}"
        )
    if cfg.changes_mode not in ("confirm", "auto"):
        raise ConfigError(
            "Параметр changes.mode: допустимы значения confirm или auto, "
            f"получено {cfg.changes_mode!r}"
        )
    if not cfg.github_api_base.startswith(("http://", "https://")):
        raise ConfigError(
            f"Параметр github.api_base: должен начинаться с http:// или https://, "
            f"получено {cfg.github_api_base!r}"
        )


def _check_int_range(key: str, value: int, low: int, high: int) -> None:
    if not low <= value <= high:
        raise ConfigError(
            f"Параметр {key}: ожидается число от {low} до {high}, получено {value}"
        )


def is_loopback_host(host: str) -> bool:
    """True, если адрес доступен только с этого компьютера (шаг 9.1).

    Петлевые адреса: 127.0.0.0/8, localhost, ::1. Любой другой адрес
    (0.0.0.0, адрес или имя компьютера в локальной сети) означает общий
    сервер — для него нужен включённый вход по паролю.
    """
    value = (host or "").strip().strip("[]").lower()
    if value in ("localhost", "::1"):
        return True
    return value.startswith("127.")
