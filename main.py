"""Documentation Editor — точка входа.

Запуск из исходников:
    pip install -r requirements-lock.txt
    python main.py

При первом запуске рядом создаётся config.ini со значениями по умолчанию,
сервер поднимается на 127.0.0.1 и свободном порте (по умолчанию 8097,
если занят — следующий свободный), и в браузере открывается страница
приложения. Состояние соединения с базой видно на странице и по
GET /api/health.
"""
from __future__ import annotations

import argparse
import socket
import threading
import webbrowser
from pathlib import Path

import uvicorn

from app import __version__
from app.config import load_config
from app.db import DatabaseError, check_connection, init_engine
from app.server import create_app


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


def run(config_path: Path | None = None, port_override: int | None = None) -> int:
    cfg, created = load_config(config_path)
    if created:
        print(f"Создан файл настройки со значениями по умолчанию: {cfg.source_path}")
    if port_override:
        cfg.server_port = port_override

    try:
        init_engine(cfg)
        state = check_connection()
    except DatabaseError as exc:
        state = None
        print(f"Предупреждение: соединение с базой не настроено — {exc}")
    if state is None:
        # Сервер всё равно запускается: состояние базы видно на странице,
        # а мастер подключения появится на шаге 6.2.
        print(
            "Предупреждение: база данных недоступна. Проверьте параметры в "
            f"{cfg.source_path} — состояние показано на странице приложения."
        )
    else:
        print(f"База {cfg.db_name} доступна, сервер MySQL {state.get('server_version')}.")

    app = create_app(cfg)
    port = find_free_port(cfg.server_port, cfg.server_host)
    if port != cfg.server_port:
        print(f"Порт {cfg.server_port} занят, используется {port}.")
    url = f"http://{cfg.server_host}:{port}/"
    print(f"Documentation Editor {__version__}")
    print(f"Пользователь: {cfg.user_name}")
    print(f"Страница приложения: {url}")
    if cfg.server_open_browser:
        open_browser_later(url)

    uvicorn.run(app, host=cfg.server_host, port=port, log_level="warning")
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
