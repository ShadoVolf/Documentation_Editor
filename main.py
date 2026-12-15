"""Documentation Editor — точка входа.

Запуск из исходников:
    pip install -r requirements-lock.txt
    python main.py

При первом запуске рядом создаётся config.ini со значениями по умолчанию,
сервер поднимается на 127.0.0.1 и свободном порте (по умолчанию 8097,
если занят — следующий свободный), и в браузере открывается приложение:
мастер подключения (шаг 6.2), если база ещё не подключена, иначе страница
документации. Состояние соединения с базой видно на странице и по
GET /api/health.

Сервер останавливается нажатием Enter в окне консоли.

Общий сервер в локальной сети (шаги 9.1 и 11.1): с включённым входом
по паролю (``[auth] enabled = true``) сервер слушает заданный адрес —
например, ``0.0.0.0`` — и отвечает на обращения по адресу или имени
компьютера. Проще всего включить доступ по сети в настройках приложения
(«Настройки…» → «Доступ с других компьютеров сети»). Пользователи входа
создаются в диалоге «Пользователи…» или командами:

    python main.py user-add ЛОГИН [--name ИМЯ] [--role admin] [--config …]
    python main.py user-passwd ЛОГИН [--config …]
    python main.py user-list [--config …]

Вход можно взять и из общей таблицы «Пользователи» базы данных, как в
RoketBot: ``[auth] source = db`` (таблица ``пользователи`` из той же базы,
администратор — роль «Администратор», остальные роли — только чтение;
чтение доступно любой роли).

В собранном exe те же команды: ``DocumentationEditor.exe user-add ЛОГИН``.
С внешним адресом и выключенным входом сервер не запускается.
"""
from __future__ import annotations

import argparse
import getpass
import socket
import sys
import threading
import time
import webbrowser
from pathlib import Path

import uvicorn

from app import __version__
from app.config import Config, ConfigError, is_loopback_host, load_config
from app.db import DatabaseError, check_connection, init_engine
from app.server import create_app
from app.services import auth as auth_service
from app.services.auth import AuthError


def configure_console() -> None:
    """Перевести вывод консоли в UTF-8 (шаг 6.2: понятные ошибки запуска).

    На Windows с англоязычным кодовым страницей (cp1252) первая строка
    с кириллицей падала UnicodeEncodeError, и exe закрывался до окна
    браузера. reconfigure меняет кодировку и подставляет замену
    недопустимых символов, чтобы печать не прерывалась никогда.
    """
    for name in ("stdout", "stderr"):
        stream = getattr(sys, name, None)
        if stream is not None and hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")


def find_free_port(start: int, host: str = "127.0.0.1", attempts: int = 20) -> int:
    """Вернуть первый свободный порт, начиная с start.

    Если start занят, проверяются следующие порты. Если ни один не
    освободился — возвращается start (сервер сообщит ошибку при запуске).
    """
    for port in range(start, start + attempts):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            try:
                sock.bind((host, port))
            except OSError:
                continue
        return port
    return start


def open_browser_later(url: str, delay: float = 1.5) -> threading.Timer:
    """Открыть браузер после запуска сервера (в отдельном потоке)."""
    timer = threading.Timer(delay, webbrowser.open, args=(url,))
    timer.daemon = True
    timer.start()
    return timer


def wait_for_enter(message: str) -> None:
    """Ждать нажатия Enter; закрытый ввод (EOF) и Ctrl+C не считаются ошибкой.

    Ожидание нужно в окне консоли собранного exe: без него окно закрывается
    вместе с сообщением об ошибке, и пользователь его не увидит.
    """
    try:
        input(message)
    except EOFError:
        pass
    except KeyboardInterrupt:
        pass


def external_host_refusal(cfg: Config) -> list[str]:
    """Строки объяснения, если сервер нельзя запускать с этим адресом.

    Внешний адрес (не петлевой) с выключенным входом по паролю означает
    сервер, открытый всем компьютерам сети, — запуск останавливается
    (шаг 9.1). Пустой список — запуск разрешён.
    """
    if is_loopback_host(cfg.server_host) or cfg.auth_enabled:
        return []
    return [
        f"Сервер не запущен: в config.ini задан внешний адрес "
        f"server.host = {cfg.server_host}, а вход по паролю выключен "
        "([auth] enabled = false).",
        "Без входа по паролю сервер был бы открыт всем компьютерам сети.",
        "Для общего сервера в локальной сети:",
        "  1. Создайте первого администратора командой  user-add ЛОГИН",
        "     (или выберите источником общую таблицу «Пользователи» БД:",
        "      [auth] source = db)",
        "  2. В config.ini включите вход по паролю:  [auth] enabled = true",
        "  3. Запустите приложение снова и войдите по логину и паролю.",
        "Проще всего: откройте «Настройки…», включите «Доступ с других "
        "компьютеров сети» и создайте пользователя в разделе «Пользователи».",
        "Для работы только на этом компьютере верните server.host = 127.0.0.1.",
    ]


def lan_address() -> str | None:
    """Адрес компьютера в локальной сети — для подсказки при общем сервере.

    Адрес берётся из маршрута по умолчанию (пакеты не отправляются);
    если сети нет — None, подсказка просто не печатается.
    """
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("8.8.8.8", 80))
            address = sock.getsockname()[0]
    except OSError:
        return None
    return None if address.startswith("127.") else address


def page_host(cfg: Config) -> str:
    """Адрес для страницы приложения: 0.0.0.0 и :: заменяются на 127.0.0.1."""
    if cfg.server_host in ("0.0.0.0", "::", "[::]"):
        return "127.0.0.1"
    return cfg.server_host


def run(config_path: Path | None = None, port_override: int | None = None) -> int:
    """Загрузить настройку, поднять сервер и ждать Enter (шаг 6.2)."""
    configure_console()
    try:
        cfg, created = load_config(config_path)
    except ConfigError as exc:
        # Понятная ошибка вместо трассировки: в окне консоли exe видно,
        # какой параметр config.ini заполнен неправильно.
        print(f"Ошибка в файле настройки: {exc}")
        print("Исправьте config.ini и запустите приложение снова.")
        wait_for_enter("Нажмите Enter для выхода.")
        return 1
    if created:
        print(f"Создан файл настройки со значениями по умолчанию: {cfg.source_path}")
    if port_override:
        cfg.server_port = port_override

    # Общий сервер без входа по паролю открыт всей сети — не запускаем (9.1).
    refusal = external_host_refusal(cfg)
    if refusal:
        for line in refusal:
            print(line)
        wait_for_enter("Нажмите Enter для выхода.")
        return 1

    try:
        init_engine(cfg)
        state = check_connection()
    except DatabaseError as exc:
        state = None
        print(f"База данных недоступна: {exc}")
    if state is not None:
        # Таблицы приложения создаются при первом запуске и дополняются
        # при обновлении версии (шаг 1.4); повторный запуск ничего не меняет.
        # Не хватило прав — сервер работает с готовыми таблицами, а сообщение
        # объясняет, что должен сделать администратор базы.
        from tools.db_init import InitError, run_init

        try:
            _created_tables, actions = run_init(cfg)
        except InitError as exc:
            print(f"Инициализация таблиц не выполнена: {exc}")
        else:
            for action in actions:
                print(f"Обновление таблицы documentation: {action}")
    if state is None:
        # Сервер всё равно запускается: состояние базы видно на странице,
        # а мастер подключения подскажет параметры соединения.
        print(f"База данных недоступна по параметрам из {cfg.source_path}.")
        print(
            "Откроется мастер подключения: заполните параметры базы и нажмите "
            "«Проверить соединение», затем «Сохранить и открыть»."
        )
    else:
        print(f"База {cfg.db_name} доступна, сервер MySQL {state.get('server_version')}.")

    app = create_app(cfg)
    port = find_free_port(cfg.server_port, cfg.server_host)
    if port != cfg.server_port:
        print(f"Порт {cfg.server_port} занят, используется {port}.")
    url = f"http://{page_host(cfg)}:{port}/"
    # Мастер подключения открываем при первом запуске (файл создан) и
    # при недоступной базе — иначе сразу страницу документации.
    if created or state is None:
        url += "#setup"
    print(f"Documentation Editor {__version__}")
    if cfg.auth_enabled:
        print("Вход по паролю включён: для работы нужно войти по логину и паролю.")
        if not is_loopback_host(cfg.server_host):
            address = lan_address()
            if address:
                print(f"Другие компьютеры сети открывают: http://{address}:{port}/")
    print(f"Пользователь: {cfg.user_name}")
    print(f"Страница приложения: {url}")
    if cfg.server_open_browser:
        open_browser_later(url)
    return serve_and_wait_for_enter(app, cfg, port, url)


def serve_and_wait_for_enter(app, cfg, port: int, url: str) -> int:
    """Запустить сервер в фоновом потоке и ждать Enter в консоли.

    Сервер останавливается по Enter (критерий шага 6.2: без диспетчера
    задач). Если старт не удался (например, порт занят другим процессом
    между проверкой и запуском), печатается понятное сообщение.
    """
    server = uvicorn.Server(
        uvicorn.Config(app, host=cfg.server_host, port=port, log_level="warning")
    )
    thread = threading.Thread(target=server.run, daemon=True, name="uvicorn")
    thread.start()
    deadline = time.monotonic() + 15
    while thread.is_alive() and not server.started and time.monotonic() < deadline:
        time.sleep(0.05)
    if not thread.is_alive() and not server.started:
        print("Не удалось запустить сервер. Проверьте порт и настройки, "
              "подробнее — в журнале выше.")
        wait_for_enter("Нажмите Enter для выхода.")
        return 1
    wait_for_enter(f"Нажмите Enter, чтобы остановить сервер ({url})")
    server.should_exit = True
    thread.join(timeout=10)
    return 0


def _read_password(confirm: bool) -> str | None:
    """Пароль из консоли без эха; None — пустой ввод, несовпадение или отказ.

    Пароль вводится только с клавиатуры и не принимается параметром
    команды: аргумент командной строки виден другим процессам.
    """
    try:
        first = getpass.getpass("Пароль: ")
        if not first:
            print("Пустой пароль не задаётся.")
            return None
        if confirm:
            second = getpass.getpass("Повторите пароль: ")
            if first != second:
                print("Пароли не совпадают.")
                return None
        return first
    except (EOFError, KeyboardInterrupt):
        print()
        return None


def run_user_command(
    config_path: Path | None,
    command: str,
    login: str | None = None,
    *,
    name: str = "",
    role: str | None = None,
) -> int:
    """Команды управления пользователями входа (шаг 9.1).

    ``user-add ЛОГИН`` — создать пользователя (первый получает роль
    администратора, если роль не задана); ``user-passwd ЛОГИН`` — задать
    новый пароль и завершить сеансы пользователя; ``user-list`` — список.
    Таблицы приложения при необходимости создаются, как в tools/db_init.py.
    """
    from tools.db_init import InitError, run_init

    configure_console()
    try:
        cfg, _created = load_config(config_path, create_if_missing=False)
    except ConfigError as exc:
        print(f"Ошибка в файле настройки: {exc}")
        return 2
    try:
        init_engine(cfg)
        run_init(cfg)
    except InitError as exc:
        print(f"Команда не выполнена: {exc}")
        return 1
    try:
        if command == "user-list":
            _print_users(cfg)
            return 0
        if command == "user-add":
            user_role = role or (
                auth_service.ROLE_ADMIN
                if auth_service.user_count() == 0
                else auth_service.ROLE_EDITOR
            )
            password = _read_password(confirm=True)
            if password is None:
                return 1
            user = auth_service.create_user(login, password, name or login, user_role)
            print(
                f"Создан пользователь {user['Login']} ({user['Name']}), "
                f"роль: {_role_title(user['Role'])}."
            )
            if not cfg.auth_enabled:
                print("Вход по паролю пока выключен ([auth] enabled = false): "
                      "включите его в config.ini, чтобы требовать вход.")
            return 0
        if command == "user-passwd":
            row = auth_service.find_user_by_login((login or "").strip())
            if row is None:
                print(f"Пользователь {login!r} не найден.")
                return 1
            password = _read_password(confirm=True)
            if password is None:
                return 1
            auth_service.set_password(row["ID"], password)
            print(f"Пароль пользователя {row['Login']} изменён, его сеансы завершены.")
            return 0
    except AuthError as exc:
        print(str(exc))
        return 1
    print(f"Неизвестная команда: {command}")
    return 2


def _role_title(role: str) -> str:
    return auth_service.ROLE_TITLES.get(role, role)


def _print_users(cfg: Config) -> None:
    users = auth_service.list_users()
    if not users:
        print("Пользователей нет.")
    width = max(len(user["Login"]) for user in users) if users else 0
    for user in users:
        print(f"{user['Login']:<{width}}  {user['Name']}  ({_role_title(user['Role'])})")
    state = "включён" if cfg.auth_enabled else "выключен"
    print(f"Вход по паролю {state} ([auth] enabled = {str(cfg.auth_enabled).lower()}).")


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Documentation Editor — сервер документации",
        epilog="Без команды запускается сервер.",
    )
    parser.add_argument("--config", help="путь к config.ini (по умолчанию — рядом с проектом)")
    parser.add_argument("--port", type=int, help="переопределить порт из config.ini")
    subparsers = parser.add_subparsers(
        dest="command", metavar="КОМАНДА",
        help="управление пользователями входа (шаг 9.1); без команды — запуск сервера",
    )
    add_parser = subparsers.add_parser("user-add", help="создать пользователя")
    add_parser.add_argument("login", help="логин: латинские буквы, цифры, ._@-")
    add_parser.add_argument("--name", default="", help="имя (подпись статей); по умолчанию — логин")
    add_parser.add_argument(
        "--role", choices=auth_service.ROLES,
        help="admin (администратор) или editor (только чтение); "
             "по умолчанию admin, если пользователей нет, иначе editor",
    )
    add_parser.add_argument("--config", help="путь к config.ini (по умолчанию — рядом с проектом)")
    passwd_parser = subparsers.add_parser("user-passwd", help="задать новый пароль")
    passwd_parser.add_argument("login", help="логин пользователя")
    passwd_parser.add_argument("--config", help="путь к config.ini (по умолчанию — рядом с проектом)")
    list_parser = subparsers.add_parser("user-list", help="список пользователей")
    list_parser.add_argument("--config", help="путь к config.ini (по умолчанию — рядом с проектом)")
    args = parser.parse_args()

    if args.command:
        return run_user_command(
            Path(args.config) if args.config else None,
            args.command,
            getattr(args, "login", None),
            name=getattr(args, "name", ""),
            role=getattr(args, "role", None),
        )

    config_path = Path(args.config) if args.config else None
    return run(config_path, args.port)


if __name__ == "__main__":
    raise SystemExit(main())
