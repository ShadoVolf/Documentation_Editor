# Documentation Editor

Редактор документации по программам с веб-интерфейсом. Документация хранится в базе MySQL; для каждой программы ведутся два вида документации — **техническая** (устройство программы, алгоритмы, сборка) и **пользовательская** (работа с интерфейсом, окна, меню, скриншоты). Приложение само извлекает из статей сведения об обновлениях и заносит их в существующую таблицу `programs_changes`; техническую документацию можно выгружать из репозиториев GitHub.

План разработки: [plan.md](plan.md) (8 этапов, 41 шаг). Сервер — Python (FastAPI + SQLAlchemy + PyMySQL), интерфейс — статические файлы HTML/CSS/JS без сборки (Node.js не требуется), сборка — PyInstaller в один exe.

## Запуск из исходников

Требуется Python 3.11 или новее.

```bash
# 1. Создать виртуальное окружение (по желанию)
python -m venv .venv
.venv\Scripts\activate        # Windows
source .venv/bin/activate     # Linux

# 2. Установить зависимости
pip install -r requirements-lock.txt

# 3. Запустить сервер
python main.py
```

При первом запуске рядом с проектом создаётся `config.ini` со значениями по умолчанию (образец с комментариями — `config.example.ini`). Заполните параметры базы в разделе `[database]` и перезапустите. Сервер слушает `127.0.0.1` на свободном порте (по умолчанию 8097, если занят — следующий свободный) и открывает браузер. Состояние базы видно на странице и по `GET /api/health`.

Таблицы приложения создаются при первом запуске сервера или скриптом:

```bash
python tools/db_init.py
```

Существующие таблицы программ (`programs_type`, `programs_changes`) приложение не изменяет.

## Структура репозитория

```text
.
├── main.py                        точка входа: настройка, запуск сервера, открытие браузера
├── app/
│   ├── config.py                  чтение и создание config.ini, проверка значений
│   ├── db.py                      соединение с MySQL, кодировки, обёртки запросов
│   ├── server.py                  приложение FastAPI, статические файлы, /api/health
│   ├── api/                       обработчики HTTP-запросов (settings, programs, docs, revisions, images, changes)
│   └── services/                  логика без HTTP: ревизии, сравнение блоков, нормализация и извлечение записей (этапы 2–5)
├── web/                           интерфейс: статические файлы
│   ├── index.html, css/, js/
│   └── vendor/                    локальные копии markdown-it, DOMPurify
├── sql/                           001_init.sql — новые таблицы; 002 — тестовая схема существующих
├── tests/                         тесты pytest (+ данные примеров change-format)
├── tools/                         db_init.py, db_audit.py, import_seed_docs.py
├── build/DocumentationEditor.spec спецификация PyInstaller
├── docs/                          руководства и результаты аудитов
├── config.example.ini
├── pyproject.toml
└── requirements-lock.txt
```

## Тесты

Тесты выполняются без подготовки: модульные — без базы, интеграционные — на тестовой базе. Адрес тестовой базы задаётся переменной `DE_TEST_DATABASE_URL`; по умолчанию `mysql+pymysql://root@127.0.0.1:3307/doceditor_test?charset=utf8mb4`, при недоступности интеграционные тесты пропускаются.

```bash
# все тесты с покрытием (локальная СУБД на порту 3307)
DE_TEST_DATABASE_URL="mysql+pymysql://root@127.0.0.1:3307/doceditor_test?charset=utf8mb4" \
    pytest --cov=app --cov=tools --cov-report=term-missing

# только модульные (без базы)
pytest -m no_db

# проверка стиля кода
ruff check .
```

Текущее покрытие кода `app/` и `tools/` — **100 %**, 419 тестов (модульные, интеграционные на реальной СУБД, сквозные проверки `tools/db_init.py` / `tools/db_audit.py` запуском отдельным процессом и статические контрактные проверки интерфейса, включая синтаксис ES-модулей через Node.js). Тесты совместимы с MySQL 8.0 и MariaDB (имена колонок `information_schema` запрашиваются через алиасы). В CI (`.github/workflows/tests.yml`) ruff и pytest с покрытием выполняются на каждой ветке на MySQL 8.

## Сборка exe

Сборка выполняется на Windows (PyInstaller не собирает Windows-exe на других системах):

```bash
pip install -r requirements-lock.txt
pyinstaller build/DocumentationEditor.spec --noconfirm
```

Результат: `dist/DocumentationEditor.exe` — один файл с сервером, библиотеками и каталогом `web/`. Окно консоли включено: в нём видны адрес сервера и сообщения об ошибках. Конфигурация (`config.ini`) создаётся рядом с exe при первом запуске. Автоматическая сборка в GitHub Actions — шаг 6.3 плана.

## Аудиты этапа 0

- [docs/db-audit.md](docs/db-audit.md) — параметры сервера MySQL и состояние таблиц `programs_type`/`programs_changes`; инструмент `tools/db_audit.py`.
- [docs/github-sources.md](docs/github-sources.md) — репозитории с технической документацией, кодировки, размеры, токены.
- [docs/change-format.md](docs/change-format.md) — формат блока изменений и 10 образцов «статья → записи» (данные: `tests/data/change_examples.json`).

## Документация

- [docs/architecture.md](docs/architecture.md) — архитектура приложения и принятые решения.
- [docs/admin-guide.md](docs/admin-guide.md) — установка, `config.ini`, права пользователя базы, инициализация, резервное копирование.
- [docs/plan-progress.md](docs/plan-progress.md) — статус шагов плана.

## Безопасность локального сервера

Сервер принимает запросы только с того же компьютера: заголовок `Host` должен быть `127.0.0.1`, `localhost` или `[::1]` (иначе — 403). Запросы, изменяющие данные (POST/PUT/DELETE/PATCH), принимаются только с заголовком `X-Requested-With: XMLHttpRequest`, который ставит интерфейс приложения. CORS не настроен. Пароль базы и токен GitHub хранятся только в локальном `config.ini` и никогда не возвращаются в ответах API.
