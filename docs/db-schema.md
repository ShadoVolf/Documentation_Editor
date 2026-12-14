# Схема базы данных — Documentation Editor

Полная схема таблиц, используемых программой, с назначением каждого поля. Документ соответствует `sql/001_init.sql`, `sql/002_existing_tables_test.sql` и коду приложения по состоянию на этапы 0–9 плана. Наглядная ER-диаграмма — [db-schema-er.png](db-schema-er.png).

## Обзор

Приложение работает поверх **одной базы MySQL** (5.7+ или совместимая MariaDB), в которой живут **девять таблиц** двух типов:

| Группа | Таблицы | Движок / кодировка | Кто создаёт |
| --- | --- | --- | --- |
| Существующие таблицы программ | `programs_type`, `programs_changes` | MyISAM, cp1251 | уже существуют в рабочей базе; приложение их не создаёт; недостающие обязательные столбцы добавляет автоматически (`ALTER TABLE ADD COLUMN`) |
| Таблицы приложения (7 шт.) | `documentation`, `documentation_image`, `documentation_revision`, `doc_change_entry`, `program_repo`, `app_user`, `app_session` | InnoDB, utf8mb4 | `sql/001_init.sql` (выполняет `tools/db_init.py` при первом запуске) |

Тестовая копия определений таблиц программ для тестов и аудита — `sql/002_existing_tables_test.sql`; рабочую базу этот файл не создаёт и не меняет.

**Связи с таблицами программ логические**: внешние ключи между таблицами разных движков MySQL не поддерживает, поэтому FK заданы только внутри группы InnoDB-таблиц, а ссылки на `programs_type.ID` и `programs_changes.ID` поддерживаются кодом приложения.

Соединение всегда открывается в `utf8mb4` и с часовым поясом из `config.ini` (`database.time_zone`); при чтении и записи столбцов cp1251 сервер перекодирует данные (`app/db.py`).

## Существующие таблицы программ

### programs_type — программы

Справочник программ; приложение читает список и карточки, но не изменяет данные таблицы. Недостающие обязательные столбцы (`ID`, `Name`, `File`, `Note`, `History`) `tools/db_init.py` добавляет автоматически при инициализации. Определения — раздел 2.2 плана, тестовая копия — `sql/002_existing_tables_test.sql`.

| Поле | Тип | Null | Ключ | Назначение |
| --- | --- | --- | --- | --- |
| `ID` | INTEGER(11) UNSIGNED, AUTO_INCREMENT | нет | PK | идентификатор программы; на него ссылаются `ProgramID` всех таблиц приложения |
| `Name` | CHAR(30), cp1251_general_ci | да | — | название программы; ограничения длины 30 символов выявлены аудитом (шаг 0.1) — более длинные имена не сохраняются |
| `File` | CHAR(30) | да | — | имя исполняемого файла; используется при экспорте (`app/services/export/`) |
| `Note` | CHAR(50) | да | — | краткое описание; показывается в списке и карточке |
| `History` | LONGTEXT | да | — | длинное описание истории; только для чтения в карточке программы (`app/api/programs.py`) |
| `Soft_ID` | INTEGER(11) | да | — | внешний идентификатор из старой системы; приложением не используется |

### programs_changes — история обновлений программ

Записи об обновлениях, которые видит пользователь в списке «История обновлений». Приложение читает, вставляет и правит текст созданных им самим записей (два шага, раздел 7.7 плана).

| Поле | Тип | Null | Ключ | Назначение |
| --- | --- | --- | --- | --- |
| `ID` | INTEGER(10) UNSIGNED, AUTO_INCREMENT | нет | PK | идентификатор записи; после утверждения сохраняется в `doc_change_entry.ChangeID` |
| `ProgramID` | INTEGER(11) | да | — | программа (`programs_type.ID`); индекса нет; возможны записи без программы (аудит нашёл 2 шт.) |
| `Text` | TEXT, cp1251_general_ci | да | — | текст записи; перед записью нормализуется для cp1251 (`app/services/normalize.py`), сравнение — через `CONVERT(... USING cp1251)` |
| `Date` | TIMESTAMP NULL, без DEFAULT, с `ON UPDATE CURRENT_TIMESTAMP` | да | — | дата записи; **не заполняется при вставке** (поэтому приложение всегда задаёт её явно: из блока изменений, даты релиза или `NOW()`), а при правке строки без указания даты **перезаписывается текущим временем** — поэтому UPDATE всегда содержит `Date = Date` |

Особенность MyISAM: таблица не транзакционная, запись из `doc_change_entry` выполняется в два шага с повторной попыткой (раздел 7.7 плана).

## Таблицы приложения

### documentation — статьи

Статьи пользовательской и технической документации. Унаследована от модуля Documentation (DashBoard); `tools/db_init.py` добавляет недостающие столбцы и меняет уникальный ключ, если таблица уже была создана старым модулем.

| Поле | Тип | Null / Default | Ключ | Назначение |
| --- | --- | --- | --- | --- |
| `ID` | INT UNSIGNED, AUTO_INCREMENT | нет | PK | идентификатор статьи |
| `ProgramID` | INT UNSIGNED | нет, 0 | KEY `idx_doc_program` | программа (`programs_type.ID`); **0 = общая статья** |
| `Kind` | ENUM('user','tech') | нет, 'user' | KEY `idx_doc_program` | вид документации: пользовательская / техническая |
| `Section` | VARCHAR(100) | нет, 'Общее' | KEY `idx_doc_section` | раздел каталога |
| `Title` | VARCHAR(255) | нет | — | заголовок статьи |
| `Slug` | VARCHAR(150) | нет | **UQ** `uq_doc_slug` (ProgramID, Kind, Slug) | адрес статьи; уникален внутри программы и вида — одинаковые Slug допустимы у разных программ |
| `Content` | MEDIUMTEXT | да | — | текст статьи в Markdown с маркерами изображений `[[img:имя]]` |
| `SortOrder` | INT | нет, 0 | KEY `idx_doc_order` | порядок статей в разделе |
| `CreatedAt` | DATETIME | нет, CURRENT_TIMESTAMP | — | время создания |
| `UpdatedAt` | DATETIME | нет, обновляется сам | — | время последнего изменения |
| `CreatedBy` | VARCHAR(255) | да | — | подпись автора (имя из config.ini или имя вошедшего пользователя) |
| `UpdatedBy` | VARCHAR(255) | да | — | подпись последнего редактора |
| `SourceRepo` | VARCHAR(200) | да | — | репозиторий GitHub, из которого импортирована статья (шаг 5) |
| `SourcePath` | VARCHAR(500) | да | — | путь файла в репозитории |
| `SourceSha` | CHAR(40) | да | — | SHA коммита, из которого импортирован файл |
| `SourceSyncedAt` | DATETIME | да | — | время последней синхронизации с GitHub |

### documentation_image — изображения статей

Скриншоты, хранящиеся в базе (схема совпадает с модулем Documentation).

| Поле | Тип | Null / Default | Ключ | Назначение |
| --- | --- | --- | --- | --- |
| `ID` | INT UNSIGNED, AUTO_INCREMENT | нет | PK | идентификатор изображения |
| `DocID` | INT UNSIGNED | нет | **FK** → `documentation.ID` (ON DELETE CASCADE); **UQ** `uq_doc_img` (DocID, Placeholder) | статья, к которой относится изображение |
| `Placeholder` | VARCHAR(100) | нет | UQ (вместе с DocID) | имя плейсхолдера; в тексте статьи — `[[img:плейсхолдер]]`; alt-текст из Markdown сохраняется в `Caption` |
| `MimeType` | VARCHAR(50) | да, 'image/png' | — | тип содержимого (PNG/BMP/JPEG) |
| `Data` | LONGBLOB | нет | — | байты изображения; лимит загрузки — из `config.ini` (`limits.max_image_mb`, по умолчанию 4 МБ) |
| `Caption` | VARCHAR(255) | да | — | подпись из alt-текста Markdown |
| `CreatedAt` | DATETIME | нет, CURRENT_TIMESTAMP | — | время загрузки |

### documentation_revision — ревизии статей

Каждое сохранение статьи добавляет строку; по двум ревизиям вычисляются записи об обновлениях (шаги 4.4–4.5); восстановление и просмотр истории — по этим же строкам.

| Поле | Тип | Null / Default | Ключ | Назначение |
| --- | --- | --- | --- | --- |
| `ID` | INT UNSIGNED, AUTO_INCREMENT | нет | PK | идентификатор ревизии; сохраняется в `doc_change_entry.RevID` |
| `DocID` | INT UNSIGNED | нет | **FK** → `documentation.ID` (ON DELETE CASCADE); **UQ** `uq_rev` (DocID, RevNo) | статья |
| `RevNo` | INT | нет | UQ (вместе с DocID) | номер ревизии внутри статьи, растёт с каждым сохранением |
| `Title` | VARCHAR(255) | нет, '' | — | заголовок на момент сохранения |
| `Section` | VARCHAR(100) | нет, 'Общее' | — | раздел на момент сохранения |
| `Content` | MEDIUMTEXT | да | — | полный текст ревизии |
| `Comment` | VARCHAR(255) | да | — | комментарий к сохранению |
| `Origin` | ENUM('edit','github','restore') | нет, 'edit' | — | как появилась ревизия: правка, импорт из GitHub или восстановление |
| `SavedAt` | DATETIME | нет, CURRENT_TIMESTAMP | — | время сохранения |
| `SavedBy` | VARCHAR(255) | да | — | подпись сохранившего |

### doc_change_entry — предложенные записи об обновлениях

Очередь записей истории обновлений: каждая предложенная запись хранится здесь до подтверждения, после чего переносится в `programs_changes` (шаг 4.5). Защита от повторов — уникальность `(ProgramID, TextHash)`.

| Поле | Тип | Null / Default | Ключ | Назначение |
| --- | --- | --- | --- | --- |
| `ID` | INT UNSIGNED, AUTO_INCREMENT | нет | PK | идентификатор предложенной записи |
| `ProgramID` | INT UNSIGNED | нет | KEY `idx_change_status`; логическая связь → `programs_type.ID` | программа, к которой относится запись |
| `DocID` | INT UNSIGNED | да | **FK** → `documentation.ID` (ON DELETE CASCADE) | статья-источник; заполнен для записей из блока изменений и diff |
| `RevID` | INT UNSIGNED | да | — | ревизия (`documentation_revision.ID`), из которой извлечена запись; показывается в диалоге подтверждения (без FK — только ссылка) |
| `Text` | TEXT | да | — | текст записи; уже нормализован для cp1251 |
| `TextHash` | CHAR(32) | нет | **UQ** `uq_change_hash` (ProgramID, TextHash) | MD5 от строки «ProgramID:text» (`app/services/changes.py`); защищает от повторов |
| `Origin` | ENUM('changelog','diff','manual','release','issue') | нет, 'diff' | — | откуда пришла запись: блок изменений статьи, сравнение ревизий, ручной ввод, описание релиза GitHub (шаг 9.4), задача GitHub (issues, открытые и закрытые) |
| `Status` | ENUM('pending','approved','rejected') | нет, 'pending' | KEY `idx_change_status` | состояние: ожидает решения / подтверждена / отклонена |
| `ChangeID` | INT UNSIGNED | да | логическая связь → `programs_changes.ID` | строка истории, в которую запись перенесена после подтверждения |
| `Replaced` | INT | нет, 0 | — | число символов, заменённых или удалённых нормализацией cp1251; показывается в диалоге подтверждения |
| `EntryDate` | DATETIME | да | — | дата записи: из блока изменений, дата релиза GitHub (шаг 9.4), закрытие или создание задачи GitHub (issues) или NULL (= NOW() при переносе); столбец добавляется миграцией `tools/db_init.py` для таблиц, созданных до шага 9.4 |
| `CreatedAt` | DATETIME | нет, CURRENT_TIMESTAMP | — | время появления записи |
| `CreatedBy` | VARCHAR(255) | да | — | кто предложил |
| `DecidedAt` | DATETIME | да | — | время решения (подтверждение/отклонение) |
| `DecidedBy` | VARCHAR(255) | да | — | кто решил |

### program_repo — источники технической документации

Привязки «программа — репозиторий GitHub» для импорта технической документации (этап 5). Токен доступа хранится **только** в локальном `config.ini` (`[github] token`), в базе его нет.

| Поле | Тип | Null / Default | Ключ | Назначение |
| --- | --- | --- | --- | --- |
| `ID` | INT UNSIGNED, AUTO_INCREMENT | нет | PK | идентификатор источника |
| `ProgramID` | INT UNSIGNED | нет | KEY `idx_repo_program`; логическая связь → `programs_type.ID` | программа, к которой привязан репозиторий |
| `Owner` | VARCHAR(100) | нет | — | владелец репозитория GitHub |
| `Repo` | VARCHAR(100) | нет | — | имя репозитория |
| `Branch` | VARCHAR(100) | нет, 'main' | — | ветка для импорта |
| `Path` | VARCHAR(500) | нет, '' | — | папка внутри репозитория (пустая = весь репозиторий) |
| `Include` | VARCHAR(255) | нет, '*.md' | — | маска файлов для импорта |
| `LastCommitSha` | CHAR(40) | да | — | SHA последнего обработанного коммита; точка продолжения инкрементального импорта |
| `LastSyncAt` | DATETIME | да | — | время последней синхронизации |
| `CreatedAt` | DATETIME | нет, CURRENT_TIMESTAMP | — | время добавления источника |

### app_user — пользователи входа

Пользователи входа по паролю (шаг 9.1). Первый администратор создаётся на странице входа или командой `python main.py user-add admin`.

| Поле | Тип | Null / Default | Ключ | Назначение |
| --- | --- | --- | --- | --- |
| `ID` | INT UNSIGNED, AUTO_INCREMENT | нет | PK | идентификатор пользователя |
| `Login` | VARCHAR(64) | нет | **UQ** `uq_user_login` | логин для входа |
| `PasswordHash` | VARCHAR(255) | нет | — | хеш пароля в формате `scrypt$N$r$p$соль$digest` (base64; N=16384, r=8, p=1, соль 16 байт, ключ 32 байта); если scrypt недоступна — `pbkdf2$600000$соль$digest` (SHA-256) |
| `Name` | VARCHAR(255) | нет | — | имя-подпись: подставляется в `CreatedBy`/`SavedBy`/`DecidedBy` статей, ревизий и записей |
| `Role` | ENUM('admin','editor') | нет, 'editor' | — | роль: администратор (настройки, мастер подключения, пользователи) или редактор (документация) |
| `CreatedAt` | DATETIME | нет, CURRENT_TIMESTAMP | — | время создания учётной записи |

### app_session — сеансы входа

Активные сеансы (шаг 9.1). В базе хранится **только SHA-256-хеш токена сеанса**; сам токен находится в cookie `de_session` браузера. Срок действия — `config.ini` (`[auth] session_hours`, по умолчанию 12 часов); истёкшие строки удаляются при каждом входе.

| Поле | Тип | Null / Default | Ключ | Назначение |
| --- | --- | --- | --- | --- |
| `TokenHash` | CHAR(64) | нет | PK | SHA-256 токена сеанса (сами токены в базе не хранятся) |
| `UserID` | INT UNSIGNED | нет | KEY `idx_session_user`; **FK** → `app_user.ID` (ON DELETE CASCADE) | пользователь сеанса |
| `CreatedAt` | DATETIME | нет, CURRENT_TIMESTAMP | — | время создания сеанса |
| `ExpiresAt` | DATETIME | нет | — | срок действия; истёкшие сеансы удаляются |

## Связи между таблицами

Внешние ключи (реальные, InnoDB):

| Откуда | Куда | Поведение |
| --- | --- | --- |
| `documentation_image.DocID` | `documentation.ID` | ON DELETE CASCADE |
| `documentation_revision.DocID` | `documentation.ID` | ON DELETE CASCADE |
| `doc_change_entry.DocID` | `documentation.ID` | ON DELETE CASCADE |
| `app_session.UserID` | `app_user.ID` | ON DELETE CASCADE |

Логические связи (внешних ключей между разными движками MySQL не поддерживает; целостность поддерживает код):

| Откуда | Куда | Смысл |
| --- | --- | --- |
| `documentation.ProgramID` | `programs_type.ID` | статья принадлежит программе (0 — общая) |
| `documentation_revision.RevID`-ссылки из `doc_change_entry.RevID` | `documentation_revision.ID` | из какой ревизии извлечена запись |
| `doc_change_entry.ProgramID` | `programs_type.ID` | программа предложенной записи |
| `doc_change_entry.ChangeID` | `programs_changes.ID` | в какую строку истории перенесена подтверждённая запись |
| `program_repo.ProgramID` | `programs_type.ID` | репозиторий привязан к программе |
| `programs_changes.ProgramID` | `programs_type.ID` | запись истории принадлежит программе |

Поток данных при подтверждении записи: `documentation` → `documentation_revision` → `doc_change_entry` (pending) → подтверждение → `programs_changes`; в `doc_change_entry` сохраняются `ChangeID`, `Status = approved`, `DecidedAt`, `DecidedBy`.

## Индексы

| Таблица | Индекс | Столбцы | Тип |
| --- | --- | --- | --- |
| `documentation` | `uq_doc_slug` | ProgramID, Kind, Slug | UNIQUE |
| `documentation` | `idx_doc_section` | Section | обычный |
| `documentation` | `idx_doc_order` | SortOrder | обычный |
| `documentation` | `idx_doc_program` | ProgramID, Kind | обычный |
| `documentation_image` | `uq_doc_img` | DocID, Placeholder | UNIQUE |
| `documentation_revision` | `uq_rev` | DocID, RevNo | UNIQUE |
| `doc_change_entry` | `uq_change_hash` | ProgramID, TextHash | UNIQUE |
| `doc_change_entry` | `idx_change_status` | Status, ProgramID | обычный |
| `program_repo` | `idx_repo_program` | ProgramID | обычный |
| `app_user` | `uq_user_login` | Login | UNIQUE |
| `app_session` | `idx_session_user` | UserID | обычный |
| `programs_type` | PRIMARY, `ID` (UNIQUE) | ID | PK + UNIQUE |
| `programs_changes` | PRIMARY | ID | PK |

## Создание и миграции

1. `tools/db_init.py` (запускается и вручную, и при старте сервера): проверяет, что `programs_type` и `programs_changes` существуют; недостающие обязательные столбцы в них (например, `Date`) добавляются автоматически `ALTER TABLE ADD COLUMN`; создаёт недостающие таблицы из `sql/001_init.sql`; для таблицы `documentation` старого формата (модуль DashBoard) добавляет столбцы `ProgramID`, `Kind`, `SourceRepo`, `SourcePath`, `SourceSha`, `SourceSyncedAt` и заменяет ключ `uq_doc_slug` на (ProgramID, Kind, Slug); для `doc_change_entry`, созданной до шага 9.4, добавляет `EntryDate` и значения `release` и `issue` перечисления `Origin` (описания релизов и задачи GitHub). Общий механизм: фактические столбцы всех таблиц приложения сверяются с эталонной схемой `sql/001_init.sql`, и недостающие столбцы добавляются автоматически — если в таблице в базе не хватает каких-то колонок для работы программы, они добавляются в неё при инициализации; данные существующих строк не затрагиваются.
2. Повторный запуск безопасен: `CREATE TABLE IF NOT EXISTS`, уже созданные таблицы пропускаются; без права `CREATE` печатается инструкция администратору с путём к `sql/001_init.sql`; без права `ALTER` (добавление столбцов) — ошибка с готовыми командами `ALTER TABLE` для администратора базы.
3. `sql/002_existing_tables_test.sql` — тестовые определения `programs_type` и `programs_changes` для тестов и аудита; рабочую базу не трогает.
4. `tools/db_audit.py` — аудит рабочей базы (`SHOW CREATE TABLE`, объёмы, поведение `Date` на временной копии); результаты — [db-audit.md](db-audit.md).
