# Документация редактора в окне Documentation приложения DashBoard

Материал для правки репозитория DashBoard (шаг 10.2 плана
Documentation Editor). Проверено по ветке `Main_current_work`
репозитория DashBoard_New на 11.12.2026: окно Documentation — это пакет
`Documentation/` (`db.py`, `ui.py`, `seed*.py`), статьи лежат в таблицах
`documentation` и `documentation_image` той же базы MySQL.

## Что меняется

Сейчас `Documentation/db.py` хранит общий список статей без разбора
по программам и видам, а статьи создаются прямо в DashBoard
(`upsert_doc`, `delete_doc`, `save_image`). После включения модуля
окно Documentation читает статьи Documentation Editor — по выбранной
программе и виду, — а создание и правка статей выполняются только в
редакторе.

## Правки DashBoard

1. **Скопировать модуль.** Файл
   `integrations/dashboard/documentation_source.py` из репозитория
   Documentation Editor — в `Documentation/source.py` (модуль
   самостоятельный: нужны только SQLAlchemy и PyMySQL, которые в
   DashBoard уже есть).

2. **Подключение.** В `Documentation/ui.py` заменить
   `from . import db as doc_db` на:

   ```python
   from .source import DocumentationSource

   doc_db = DocumentationSource(
       host="127.0.0.1", port=3306, name="dashboard",
       user="doceditor", password="…",   # из config.ini редактора, [database]
   )
   ```

3. **Список статей (строка `items = doc_db.list_docs(search=search)`).**
   Узнать программу по имени файла и передать её в выборку:

   ```python
   program = doc_db.find_program_by_file(app_data["file"])
   items = doc_db.list_docs(program["ID"], kind="user", search=search)
   ```

   `find_program_by_file` берёт `programs_type.File` — тот же файл, что
   уже выбран в окне программы DashBoard. Общие статьи (без программы)
   входят в любой список.

4. **Чтение статьи.** `doc_db.get_doc(doc_id)` и
   `doc_db.get_image(doc_id, placeholder)` работают как раньше —
   сигнатуры совпадают. Открытие по Slug:
   `doc_db.get_doc_by_slug(program_id, kind, slug)`.

5. **Убрать создание статей из DashBoard.** Вызовы `upsert_doc`,
   `delete_doc`, `save_image`, `delete_image` и `ensure_tables` из
   `ui.py` удалить (вместе с кнопками создания и удаления): статьи
   редактируются в Documentation Editor. `seed.py` и его вызовы больше
   не нужны — заготовки статей переносит `tools/import_seed_docs.py`
   редактора (шаг 2.6).

6. **«Открыть в редакторе».** Кнопка в окне Documentation:

   ```python
   import webbrowser
   webbrowser.open(doc_db.editor_url(program["ID"], "user", doc["ID"]))
   ```

   Открывается полный редактор на этой статье (вход по паролю — как в
   основном интерфейсе).

7. **(Необязательно) Встраиваемая страница.** Если окну DashBoard нужен
   только просмотр без собственного интерфейса, статьи можно показать
   встроенным браузером по адресу
   `doc_db.embed_url(program_id, kind)` — страница `embed.html` на
   сервере редактора: дерево разделов и статьи одной программы, только
   чтение.

## Проверка модуля без правки DashBoard

Модуль проверен на тестовой базе (тесты
`tests/test_dashboard_source.py` в репозитории редактора):
`find_program_by_file` находит программу, `list_docs` не смешивает
программы и виды, `get_doc_by_slug` и `get_image` возвращают статью и
рисунок. Пока правка DashBoard не выполнена, пункт 10.2 плана считается
выполненным наполовину — что и отмечено в дорожной карте плана.
