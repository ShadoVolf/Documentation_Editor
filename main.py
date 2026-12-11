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
"""
from __future__ import annotations

import argparse
import socket
import sys
import threading
import time
import webbrowser
from pathlib import Path

import uvicorn

from app import __version__
from app.config import ConfigError, load_config
from app.db import DatabaseError, check_connection, init_engine
from app.server import create_app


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

    try:
        init_engine(cfg)
        state = check_connection()
    except DatabaseError as exc:
        state = None
        print(f"База данных недоступна: {exc}")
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
    url = f"http://{cfg.server_host}:{port}/"
    # Мастер подключения открываем при первом запуске (файл создан) и
    # при недоступной базе — иначе сразу страницу документации.
    if created or state is None:
        url += "#setup"
    print(f"Documentation Editor {__version__}")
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


def main() -> int:
    parser = argparse.ArgumentParser(description="Documentation Editor — сервер документации")
    parser.add_argument("--config", help="путь к config.ini (по умолчанию — рядом с проектом)")
    parser.add_argument("--port", type=int, help="переопределить порт из config.ini")
    args = parser.parse_args()

    config_path = Path(args.config) if args.config else None
    return run(config_path, args.port)


if __name__ == "__main__":
    raise SystemExit(main())
