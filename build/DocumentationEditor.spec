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

import os

from PyInstaller.utils.hooks import collect_submodules

block_cipher = None

# PyInstaller задаёт SPECPATH — каталог, где лежит файл спецификации.
# Корень проекта — на один уровень выше каталога build/.
ROOT = os.path.abspath(os.path.join(SPECPATH, ".."))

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
    + [
        "uvicorn.logging",
        "uvicorn.loops.auto",
        "uvicorn.protocols.http.auto",
        "uvicorn.protocols.websockets.auto",
        "uvicorn.lifespan.on",
        "app.config",
        "app.db",
        "app.server",
        "app.api.settings",
        "app.api.setup",       # мастер первого запуска (шаг 6.2)
        "app.api.auth",        # вход по паролю и пользователи (шаг 9.1)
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
