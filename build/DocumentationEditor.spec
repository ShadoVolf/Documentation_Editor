# -*- mode: python ; coding: utf-8 -*-
# Спецификация PyInstaller для Documentation Editor (шаг 6.1).
# Составлена по образцу Measure.spec приложения DashBoard:
# один exe-файл, окно консоли включено (в нём видны адрес сервера
# и сообщения об ошибках), каталог интерфейса web/ включён целиком.
#
# Сборка (на Windows):
#     pyinstaller build/DocumentationEditor.spec --noconfirm
#
# Результат: dist/DocumentationEditor.exe

import importlib
import os
import sys

import PyInstaller
from PyInstaller.utils.hooks import collect_submodules

block_cipher = None

# PyInstaller задаёт SPECPATH — каталог, где лежит файл спецификации.
# Корень проекта — на один уровень выше каталога build/.
ROOT = os.path.abspath(os.path.join(SPECPATH, ".."))

# Проверка окружения перед Analysis. PyInstaller не прерывает сборку, если
# импортируемых модулей в окружении нет: он пишет предупреждения в
# warn-DocumentationEditor.txt (который обычно никто не открывает) и
# «успешно» собирает exe из одного интерпретатора — ~10 МБ вместо ~27,
# падающий при запуске с ModuleNotFoundError: No module named 'uvicorn'.
# Так получался неработающий exe, когда pip install выполнялся в другом
# окружении или вовсе не выполнялся. Поэтому каждый нужный пакет
# импортируется здесь, при разборе спецификации: сборка останавливается
# с понятной ошибкой и списком пакетов вместо тихой порчи результата.
# Модуль — имя для импорта, пакет — имя для pip.
REQUIRED_PACKAGES = {
    "fastapi": "fastapi",
    "uvicorn": "uvicorn[standard]",
    "sqlalchemy": "sqlalchemy",
    "pymysql": "pymysql",
    "cryptography": "cryptography",
    "httpx": "httpx",
    "multipart": "python-multipart",
    "pymupdf": "pymupdf",
}
_missing = []
for _module, _package in REQUIRED_PACKAGES.items():
    try:
        importlib.import_module(_module)
    except ImportError:
        _missing.append(f"{_module} (pip install {_package})")
if _missing:
    # Несовпадение версий PyInstaller — верный признак того, что pip
    # install выполнялся в другое окружение: версия зафиксирована в
    # requirements-lock.txt, и в окружении сборки была бы та же. Так,
    # «pip install выполнен, в IDE проект запускается, а сборка ругается
    # на пакеты» означает «командная строка использует другой Python»:
    # IDE запускает проект из своего venv, а pyinstaller в PATH — из
    # другого интерпретатора. Команды ниже привязаны к нему явно.
    _pinned = None
    try:
        with open(os.path.join(ROOT, "requirements-lock.txt"), encoding="utf-8") as _lock:
            for _line in _lock:
                if _line.strip().startswith("pyinstaller=="):
                    _pinned = _line.strip().partition("==")[2]
                    break
    except OSError:
        pass
    _hint = (
        f"Подсказка: здесь PyInstaller {PyInstaller.__version__}, а в\n"
        f"requirements-lock.txt зафиксирован {_pinned}: pip install\n"
        "выполнялся в другое окружение — IDE запускает проект из своего\n"
        "venv, а pyinstaller в командной строке — из другого Python.\n\n"
        if _pinned and _pinned != PyInstaller.__version__
        else ""
    )
    raise SystemExit(
        "Сборка остановлена: в окружении Python, где запущен PyInstaller,\n"
        "нет пакетов:\n"
        + "".join(f"  - {name}\n" for name in _missing)
        + "\n"
        + _hint
        + "PyInstaller использует интерпретатор:\n"
        f"  {sys.executable}\n"
        "Установите зависимости именно в это окружение и повторите:\n"
        f'  "{sys.executable}" -m pip install -r requirements-lock.txt\n'
        f'  "{sys.executable}" -m PyInstaller build/DocumentationEditor.spec --noconfirm'
    )

datas = [
    # Каталог интерфейса: html, css, js и vendor (markdown-it, DOMPurify).
    (os.path.join(ROOT, "web"), "web"),
    # SQL-схема нужна db_init.py при первом запуске exe.
    (os.path.join(ROOT, "sql"), "sql"),
    # Шрифты DejaVu и лицензия для экспорта в PDF (шаг 9.2).
    (os.path.join(ROOT, "assets"), "assets"),
]

hiddenimports = (
    collect_submodules("uvicorn")          # сервер: протоколы, циклы событий, lifespan
    + collect_submodules("sqlalchemy")     # включая диалекты mysql
    + collect_submodules("pymysql")        # драйвер MySQL
    + collect_submodules("httpx")          # клиент GitHub API
    + collect_submodules("pymupdf")        # PDF: ТУ из файлов на сервере
    + [
        "uvicorn.logging",
        "uvicorn.loops.auto",
        "uvicorn.protocols.http.auto",
        "uvicorn.protocols.websockets.auto",
        "uvicorn.lifespan.on",
        "app.config",
        "app.db",
        "app.server",
        # Модули API перечислены явно: срез статьи и мастер — шаги 6.2/7.1,
        # вход по паролю — 9.1, экспорт — 9.2, интеграция с GitHub — этап 10.
        "app.api.settings",
        "app.api.setup",       # мастер первого запуска (шаг 6.2)
        "app.api.auth",        # вход по паролю и пользователи (шаг 9.1)
        "app.api.docs",
        "app.api.revisions",
        "app.api.images",
        "app.api.search",
        "app.api.programs",
        "app.api.changes",
        "app.api.export",      # экспорт в Word, PDF и статический сайт (9.2)
        "app.api.sources",     # источники GitHub: MD из любой ветки, issues
        "app.api.pdfdocs",     # ТУ из PDF-файлов на сервере
        "app.api.issues",      # забор issues в историю обновлений (10.x)
        "app.api.releases",
        "app.api.publish",     # публикация справки на GitHub Pages
        # Служебные модули GitHub-интеграции (этап 10): клиент API, импорт
        # в пользовательскую/техническую документацию, перенос статей.
        "app.services.github",
        "app.services.importer",
        "app.services.issues",
        "app.services.publish",
        "app.services.releases",
        "app.services.sources",
        "app.services.pdfdocs",   # ТУ из PDF-файлов на сервере
        "tools.db_init",       # создание таблиц при первом запуске exe
    ]
)

# Тяжёлые пакеты, которые не нужны в exe.
excludes = [
    "tkinter",
    "matplotlib",
    "numpy",
    "pandas",
    "PyQt5",
    "PySide2",
]

a = Analysis(
    [os.path.join(ROOT, "main.py")],
    pathex=[ROOT],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.zipfiles,
    a.datas,
    [],
    name="DocumentationEditor",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=True,       # окно консоли включено: адрес сервера и ошибки видны
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
