"""Тесты интерфейса (этап 3): статические файлы, макет и контракты модулей.

Интерфейс — статические файлы без сборки; эти проверки фиксируют
макет по разделу 5.1, цвета по разделу 5.2, разметку по разделу 5.4
и строки, которые должны видеть пользователи. Тесты не требуют базы.
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app import db as app_db
from app.config import Config
from app.server import create_app, web_dir

pytestmark = pytest.mark.no_db

# Модули интерфейса (шаг 3.1: ES-модули без сборки; шаг 4.6: изменения,
# настройки; шаг 5.1–5.5: источники и импорт из GitHub; шаг 9.1: вход
# по паролю и пользователи).
JS_MODULES = (
    "api.js", "app.js", "changes.js", "conflict.js", "dom.js", "editor.js",
    "embed.js", "export.js", "history.js", "images-block.js", "login.js",
    "markup.js", "publish.js", "releases.js", "search.js", "settings.js",
    "setup.js", "sources.js", "tree.js", "users.js", "viewer.js",
)


def read_js(name: str) -> str:
    """Текст модуля интерфейса из web/js."""
    return (web_dir() / "js" / name).read_text(encoding="utf-8")


def run_node_function(source: str, name: str, script: str) -> str:
    """Исполнить в Node.js функцию из модуля и вернуть её вывод.

    Функция вырезается из модуля вместе с определением (от строки
    `function name(` до закрывающей скобки в начале строки) и
    запускается вместе с проверочным сценарием. Без Node.js тест
    пропускается — в CI GitHub Actions Node предустановлен.
    """
    import shutil
    import subprocess

    if shutil.which("node") is None:
        pytest.skip("Node.js недоступен: проверка поведения пропущена")
    start = source.index(f"function {name}(")
    end = source.index("\n}\n", start) + 3
    result = subprocess.run(
        ["node", "--input-type=module", "-e", source[start:end] + "\n" + script],
        capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


@pytest.fixture
def client():
    app_db.set_engine(None)
    return TestClient(create_app(Config()), base_url="http://127.0.0.1")


class TestLayout:
    """Макет по разделу 5.1: панель инструментов, строка состояния, дерево, статья."""

    def test_index_has_toolbar_and_panes(self, client):
        html = client.get("/").text
        assert client.get("/").status_code == 200
        for fragment in [
            'id="program-picker"',          # выбор программы (список с поиском)
            'id="program-search"',
            'name="kind"',                   # переключатель вида документации
            'id="search-input"',             # поиск по документации
            'id="refresh-button"',           # кнопка «Обновить»
            'id="edit-button"',              # кнопка «Редактировать»
            'id="move-button"',              # перенос статьи в другой вид
            'id="new-button"',               # кнопка «Новая»
            'id="history-button"',
            'id="sources-button"',         # импорт из GitHub (шаг 5.1)
            'id="changes-button"',         # панель «Изменения» (шаг 4.6)
            'id="changes-badge"',            # счётчик записей на кнопке
            'id="settings-button"',          # настройки (шаг 4.6)
            'id="doc-count"',                # строка состояния «Статей: N»
            'id="tree-pane"',                # дерево слева
            'id="view-pane"',                # область просмотра справа
            'id="tree-toggle"',              # выдвижная панель дерева
            "Поиск по документации",
            "Техническая", "Пользовательская",
        ]:
            assert fragment in html, fragment

    def test_index_references_modules_and_vendor(self, client):
        html = client.get("/").text
        assert '/js/app.js' in html and 'type="module"' in html
        assert "/vendor/markdown-it.min.js" in html
        assert "/vendor/purify.min.js" in html

    def test_all_modules_served(self, client):
        for name in JS_MODULES:
            response = client.get(f"/js/{name}")
            assert response.status_code == 200, name
            assert len(response.text) > 500, name

    def test_css_served_with_module_colors(self, client):
        css = client.get("/css/app.css").text
        assert client.get("/css/app.css").status_code == 200
        # Цвета из раздела 5.2 плана (константы ui.py модуля).
        for color in [
            "rgb(210, 220, 255)",   # COLOR_HEADER
            "rgb(200, 225, 200)",   # COLOR_SECTION
            "rgb(140, 140, 140)",   # COLOR_HINT
            "rgb(220, 160, 120)",   # COLOR_WARN
            "rgb(180, 220, 255)",   # COLOR_CODE
            "rgb(150, 220, 170)",   # SECTION_TREE_COLOR
            "rgb(40, 60, 50)",      # SECTION_BG_NORMAL
            "rgb(55, 80, 65)",      # SECTION_BG_HOVERED
            "rgb(70, 100, 80)",     # SECTION_BG_ACTIVE
        ]:
            assert color in css, color

    def test_css_layout_dimensions(self, client):
        css = client.get("/css/app.css").text
        assert "--tree-width: 320px" in css      # дерево слева шириной 320 px
        assert "--content-width: 900px" in css   # ширина текста 900 px
        assert "max-width: min(900px, 100%)" in css  # изображения не шире 900 px
        assert "font-size: 18px" in css          # заголовки разделов 18 px
        assert "@media (max-width: 900px)" in css  # адаптивность меньше 900 px

    def test_vendor_libraries_are_real(self):
        vendor = web_dir() / "vendor"
        markdown = (vendor / "markdown-it.min.js").read_text(encoding="utf-8")
        purify = (vendor / "purify.min.js").read_text(encoding="utf-8")
        assert "markdown-it" in markdown
        assert "DOMPurify" in purify


class TestModuleContracts:
    """Контракты модулей интерфейса по шагам 3.2–3.7."""

    def read(self, name: str) -> str:
        return (web_dir() / "js" / name).read_text(encoding="utf-8")

    def test_tree_rules(self):
        """Шаг 3.2: раскрытые узлы, «(без названия)», «(нет статей)», пауза 300 мс."""
        tree = self.read("tree.js")
        app_js = self.read("app.js")
        assert "(без названия)" in tree
        assert "(нет статей)" in tree
        assert "collapsedSections" in tree          # состояние раскрытых разделов
        assert "SortOrder" in tree                  # порядок и название
        assert "300" in app_js                      # пауза в вводе 300 мс
        assert "Статей:" in app_js                  # строка состояния

    def test_markup_rules(self):
        """Шаг 3.3: разметка модуля, очистка DOMPurify, заглушки изображений."""
        markup = self.read("markup.js")
        assert "DOMPurify.sanitize" in markup
        assert "markdownit" in markup
        assert "еще не добавлен" in markup          # «[Скриншот имя еще не добавлен]»
        assert "Не удалось загрузить изображение" in markup
        assert "article__figure" in markup          # подпись под изображением

    def test_editor_rules(self):
        """Шаг 3.4: поля, предпросмотр, вставка разметки, предупреждение, 409."""
        editor = self.read("editor.js")
        assert "Редактирование статьи" in editor
        assert "Текст" in editor and "Предпросмотр" in editor and "Рядом" in editor
        assert "Вставка разметки" in editor
        for button in ["H1", "H2", "H3", "Список", "Заметка", "Код", "Картинка"]:
            assert button in editor, button
        assert "disabled = true" in editor          # Slug существующей статьи заблокирован
        assert "несохранённые изменения" in editor.lower() or "Несохранённые" in editor
        assert "409" in editor                      # конфликт ревизии открывает диалог сравнения
        assert "insertAtCursor" in editor           # вставка в позицию курсора
        assert "setRangeText" in self.read("dom.js")

    def test_images_rules(self):
        """Шаг 3.5: плейсхолдер, загрузка, удаление, таблица."""
        images = self.read("images-block.js")
        assert "Плейсхолдер" in images
        assert "Загрузить файл..." in images
        assert "Удалить по плейсхолдеру" in images
        assert "Размер, байт" in images
        assert "ensureSaved" in images              # сначала сохранить, потом загрузить

    def test_history_rules(self):
        """Шаг 3.6: таблица ревизий, сравнение, восстановление."""
        history = self.read("history.js")
        assert "История статьи" in history
        for column in ["№", "Дата", "Автор", "Комментарий"]:
            assert column in history, column
        assert "Восстановить эту версию" in history
        assert "diff" in history                    # GET /api/docs/{id}/diff
        assert "diff-block" in history              # выделение изменений цветом

    def test_conflict_rules(self):
        """Шаг 3.7: диалог конфликта с выбором действия."""
        conflict = self.read("conflict.js")
        assert "Статья была изменена другим пользователем" in conflict
        assert "Сохранить мою версию поверх текущей" in conflict
        assert "Вернуться к редактированию" in conflict
        assert "Исходная версия" in conflict
        assert "Текущая версия" in conflict
        assert "Ваш текст" in conflict

    def test_changes_panel_rules(self):
        """Шаг 4.6: панель «Изменения» и диалог подтверждения."""
        changes = self.read("changes.js")
        # панель: история, ручное добавление, правка/удаление записей редактора
        assert "Изменения программы" in changes
        assert "Записи истории обновлений" in changes
        assert "Добавить запись вручную" in changes
        assert "Изменить" in changes and "Удалить" in changes
        assert "создана вне редактора" in changes
        # диалог: флажки, правка текста, источник записи
        assert "Предлагаемые изменения" in changes
        assert "Записать выбранные" in changes
        assert "Отклонить выбранные" in changes
        assert "из блока изменений" in changes
        assert "по сравнению версий" in changes
        # предупреждение о заменах при нормализации
        assert "заменено или удалено символов" in changes
        # правка текста до записи в базу
        assert "editChangeDraft" in changes
        assert "approveChangeDrafts" in changes

    def test_changes_api_client_rules(self):
        """Шаги 4.1 и 4.5: клиент API обращается ко всем обработчикам."""
        api_js = self.read("api.js")
        for endpoint in [
            "programChanges", "addProgramChange", "updateChange", "deleteChange",
            "changeDrafts", "editChangeDraft", "approveChangeDraft",
            "rejectChangeDraft", "approveChangeDrafts", "settings", "saveSettings",
        ]:
            assert endpoint in api_js, endpoint
        assert "/api/programs/${programId}/changes" in api_js
        assert "/api/programs/${programId}/change-drafts" in api_js
        assert "/api/change-drafts/${draftId}/approve" in api_js
        assert "/api/change-drafts/${draftId}/reject" in api_js

    def test_changes_flow_in_app(self):
        """Шаг 4.6: диалог открывается после сохранения, счётчик на кнопке."""
        app_js = self.read("app.js")
        assert "offerDraftsAfterSave" in app_js      # после сохранения статьи
        assert "refreshChangesBadge" in app_js      # счётчик на кнопке «Изменения»
        assert "openChangesPanel" in app_js         # панель изменений программы
        assert "Выберите программу" in app_js       # у общих статей истории нет
        # после восстановления версии записи тоже предлагаются
        history_handler = app_js.split("elements.historyButton.addEventListener")[1]
        assert "offerDraftsAfterSave" in history_handler

    def test_settings_mode_switcher(self):
        """Шаг 4.6: переключатель режимов в настройках."""
        settings = self.read("settings.js")
        assert "Спрашивать подтверждение" in settings
        assert "Записывать автоматически" in settings
        assert "changes.mode" in settings           # параметр config.ini
        assert "saveSettings" in settings
        css_text = (web_dir() / "css" / "app.css").read_text(encoding="utf-8")
        assert ".badge" in css_text                 # счётчик на кнопке
        assert ".draft-row" in css_text              # строка диалога подтверждения
        assert ".radio-group" in css_text            # переключатели режима
        assert ".changes-table" in css_text          # таблица истории в панели

    def test_state_in_address(self):
        """Шаг 3.1: программа, вид и статья сохраняются в адресе страницы."""
        app_js = self.read("app.js")
        assert "URLSearchParams" in app_js
        assert "history.replaceState" in app_js
        assert "program" in app_js and "kind" in app_js and "doc" in app_js


class TestVerificationFixes:
    """Контракты правок по итогам независимой проверки этапа 3 (11.12.2026).

    Проверка в браузере выявила четыре недочёта; правки зафиксированы
    этими контрактами, чтобы поведение не откатилось.
    """

    def read(self, name: str) -> str:
        return (web_dir() / "js" / name).read_text(encoding="utf-8")

    def test_upload_rejected_when_article_unsaved(self):
        """Шаг 3.5: несохранённая статья — понятное сообщение, текст не теряется.

        Загрузка изображения в ещё не сохранённую статью с пустым Slug или
        заголовком сообщает причину, а не внутреннюю ошибку.
        """
        editor = self.read("editor.js")
        assert "ensureSaved" in editor
        assert "проверьте поля Slug и Заголовок" in editor
        block = self.read("images-block.js")
        assert "Сначала сохраните статью" in block

    def test_new_article_deletable_from_editor(self):
        """Шаг 3.4: удаление статьи, созданной через «Новая», обновляет страницу.

        Статья после первого сохранения существует — удаление из того же
        диалога должно обновить дерево и область просмотра.
        """
        app_js = self.read("app.js")
        assert "не бывает" not in app_js                      # прежняя заглушка удалена
        assert app_js.count('"Статья удалена."') == 2        # оба обработчика onDeleted

    def test_history_shows_selected_revision(self):
        """Шаг 3.6: выбранный номер ревизии показывается, элемент не «мёртвый»."""
        history = self.read("history.js")
        assert "Выберите ревизию в таблице" in history
        assert "Выбрана ревизия №" in history

    def test_js_modules_parse_as_es_modules(self, tmp_path):
        """Все модули интерфейса — синтаксически корректные ES-модули.

        Проверяется Node.js (node --check); при его отсутствии тест
        пропускается — в CI GitHub Actions Node предустановлен.
        """
        import shutil
        import subprocess

        if shutil.which("node") is None:
            pytest.skip("Node.js недоступен: проверка синтаксиса модулей пропущена")
        for name in JS_MODULES:
            module = tmp_path / name.replace(".js", ".mjs")
            module.write_text(self.read(name), encoding="utf-8")
            result = subprocess.run(
                ["node", "--check", str(module)], capture_output=True, text=True
            )
            assert result.returncode == 0, f"{name}: {result.stderr}"

    def test_dom_boolean_attributes(self):
        """Вид документации в редакторе не перепрыгивает на «Техническую».

        Булевы атрибуты (selected) при значении false не ставятся вовсе:
        разметка <option selected="false"> означает ВЫБРАННУЮ опцию, и
        последняя опция («Техническая») вытесняла выбранную пользователем —
        каждое сохранение меняло вид документации статьи.
        """
        dom_js = self.read("dom.js")
        assert "BOOLEAN_ATTRS" in dom_js
        assert '"selected"' in dom_js
        # Проверка поведения на живом конструкторе недоступна без браузера;
        # правило зафиксировано контрактом и проверено в браузере (этап 3).


class TestStage8Fixes:
    """Контракты правок независимой проверки этапов 0–7 (этап 8, 11.12.2026).

    Проверка в браузере (сквозные сценарии Playwright) выявила недочёты
    интерфейса; поведение закреплено в tests/test_e2e_playwright.py, а здесь
    зафиксированы сами правила, чтобы они не откатились без браузера.
    """

    def read(self, name: str) -> str:
        return read_js(name)

    def run_node_functions(self, app_js: str, name: str, script: str) -> str:
        return run_node_function(app_js, name, script)

    def test_picker_listeners_bound_once(self):
        """После щелчка по «Обновить» список программ не закрывался сам:

        слушатели выбора программы добавлялись при каждой перерисовке
        списка; теперь они привязаны один раз, перерисовка только строит список.
        """
        app_js = self.read("app.js")
        assert app_js.count("elements.programButton.addEventListener") == 1
        assert app_js.count("elements.programSearch.addEventListener") == 1
        filter_body = app_js.split("function applyProgramFilter(")[1].split("\nfunction ")[0]
        assert "addEventListener" not in filter_body

    def test_program_count_plural_forms(self):
        """«1 статей» в списке программ → форма слова по числу."""
        app_js = self.read("app.js")
        assert "articlesLabel(option.DocCount)" in app_js
        assert self.run_node_functions(
            app_js, "articlesLabel",
            'console.log([0, 1, 2, 5, 11, 21, 22, 25, 111, 121, 124]'
            '.map((n) => `${n} ${articlesLabel(n)}`).join("; "));',
        ) == ("0 статей; 1 статья; 2 статьи; 5 статей; 11 статей; 21 статья; "
              "22 статьи; 25 статей; 111 статей; 121 статья; 124 статьи")

    def test_non_numeric_address_parameter(self):
        """Адрес #program=abc давал NaN в идентификаторе программы; теперь null."""
        app_js = self.read("app.js")
        assert "parseId(params.get(\"program\"))" in app_js
        assert "parseId(params.get(\"doc\"))" in app_js
        assert self.run_node_functions(
            app_js, "parseId",
            'console.log([null, "", "  ", "abc", "12", "7x", "-3"]'
            '.map((v) => String(parseId(v))).join("; "));',
        ) == "null; null; null; null; 12; 7; -3"

    def test_single_editor_dialog(self):
        """Повторный щелчок по «Новая» при открытом редакторе не наслаивает
        второй диалог поверх первого."""
        app_js = self.read("app.js")
        assert app_js.count("openEditorSingle({") == 2       # «Редактировать» и «Новая»
        assert "editorBackdrop.isConnected" in app_js
        assert "id: \"editor-dialog\"" in self.read("editor.js")

    def test_drafts_dialog_passes_remaining_count(self):
        """Счётчик на кнопке «Изменения» после подтверждения записей
        показывает число ожидающих записей, а не «undefined»; второй
        экземпляр диалога на страницу не открывается."""
        changes_js = self.read("changes.js")
        assert "onDone(rows.length)" in changes_js
        assert "getElementById(\"drafts-dialog\")" in changes_js

    def test_search_field_shrinks_with_toolbar(self):
        """При ширине окна 1280–1366 px кнопка «Обновить» вылезала из блока
        поиска и оказывалась под «Редактировать»: поле поиска сжимается."""
        css_text = (web_dir() / "css" / "app.css").read_text(encoding="utf-8")
        rule = css_text.split(".toolbar__search input {")[1].split("}")[0]
        assert "min-width: 0" in rule
        assert "flex: 1 1 0" in rule

    def test_import_refreshes_tree_and_article(self):
        """После импорта и разрешения конфликта версий дерево и открытая
        статья показывают новый текст без щелчка по «Обновить»; после
        «Взять из GitHub» записи предлагаются в едином диалоге."""
        app_js = self.read("app.js")
        handler = app_js.split("onDocsChanged: async () => {")[1].split("\n    },")[0]
        assert "await loadTree();" in handler
        assert "openDoc(state.card.ID, { silent: true })" in handler
        sources_js = self.read("sources.js")
        assert "onResolved" in sources_js
        assert "openDraftsDialog({ programId, onDone: onDraftsChanged })" in sources_js

    def test_dialog_ids_for_scenarios(self):
        """Диалоги находят по id сценарии и экранные дикторы, а не по
        порядку элементов; у поля «Сравнение» истории тоже есть id."""
        assert 'id: "conflict-dialog"' in self.read("conflict.js")
        assert 'id: "history-diff"' in self.read("history.js")
        dom_js = self.read("dom.js")
        assert "export function dialog(title, { onClose, id } = {})" in dom_js
        editor_js = self.read("editor.js")
        for field_id in ("editor-slug", "editor-title", "editor-text"):
            assert f'id: "{field_id}"' in editor_js

    def test_restore_confirmation_names_revision(self):
        """Подтверждение восстановления версии называет номер новой ревизии
        и обещает сохранить старые, а не «откатывает» статью молча."""
        history_js = self.read("history.js")
        assert "сохранится как новая ревизия №" in history_js
        assert "Старые ревизии не изменятся." in history_js


class TestSourcesContracts:
    """Контракты модулей импорта из GitHub (шаги 5.1–5.6)."""

    def read(self, name: str) -> str:
        return (web_dir() / "js" / name).read_text(encoding="utf-8")

    def test_github_button_wired(self):
        """Шаг 5.1: кнопка «GitHub…» открывает панель источников программы."""
        html = (web_dir() / "index.html").read_text(encoding="utf-8")
        app_js = self.read("app.js")
        assert 'id="sources-button"' in html
        assert "GitHub…" in html
        assert "openSourcesPanel" in app_js
        assert "Выберите программу: источники привязываются к программе." in app_js

    def test_sources_panel_form(self):
        """Шаг 5.1: форма источника — владелец, репозиторий, ветка, папка, маска."""
        sources = self.read("sources.js")
        for fragment in [
            "Владелец", "Репозиторий", "Ветка", "Папка", "Маска файлов",
            "main", "*.md",
        ]:
            assert fragment in sources, fragment
        assert "addSource" in sources and "updateSource" in sources
        assert "deleteSource" in sources

    def test_branches_dropdown(self):
        """Подсказка веток — свой выпадающий список вместо нативного datalist.

        Chrome фильтрует варианты datalist по значению поля, поэтому с
        предзаполненной веткой (например, «main») список открывается
        пустым, хотя ветки загружены и счётчик в подсказке верный.
        Стрелка у поля «Ветка» должна открывать полный список загруженных
        веток без фильтрации; выбор имени подставляет его в поле.
        """
        sources = self.read("sources.js")
        for fragment in [
            "branch-picker", "branch-picker__arrow",
            "branch-choices", "branch-choices__item",
            "showBranchChoices", "hideBranchChoices",
            "branchNames = branches",          # список после загрузки с GitHub
            "branch.value = name",             # выбор ветки подставляет имя
            "Нажмите стрелку у поля «Ветка»",
        ]:
            assert fragment in sources, fragment
        # Нативный datalist больше не используется: в Chrome он пуст
        # при предзаполненном поле (упоминания в комментариях допустимы).
        assert 'el("datalist"' not in sources
        assert "github-branches-list" not in sources
        css = (web_dir() / "css" / "app.css").read_text(encoding="utf-8")
        for fragment in [".branch-picker", ".branch-choices", ".branch-choices[hidden]"]:
            assert fragment in css, fragment

    def test_preview_dialog_rules(self):
        """Шаг 5.3: таблица файлов с флажками, состояния, счётчики."""
        sources = self.read("sources.js")
        assert "previewSource" in sources
        assert "Импортировать выбранные" in sources
        assert "STATE_COLORS" in sources                 # цвета состояний
        for state in ["new", "changed", "unchanged", "conflict", "skipped"]:
            assert state in sources, state
        assert "новых:" in sources and "изменённых:" in sources

    def test_preview_dialog_target_kind(self):
        """Импорт из GitHub — выбор вида документации (tech или user).

        Состояния в диалоге считаются по статьям выбранного вида,
        смена вида перезагружает таблицу, Kind передаётся в импорт.
        """
        sources = self.read("sources.js")
        api_js = self.read("api.js")
        assert "Импортировать в вид документации" in sources
        assert 'value: "tech"' in sources and 'value: "user"' in sources
        assert "loadPreview" in sources          # смена вида перезагружает состояния
        assert "importSource(source.ID, paths, kind)" in sources
        assert "previewSource(source.ID, kindSelect.value)" in sources
        assert "kind=${kind" in api_js           # preview?kind=
        assert "Kind: kind" in api_js            # импорт с выбранным видом

    def test_move_doc_between_kinds(self, client):
        """Перенос статьи между видами без редактора: кнопка «Перенести…»."""
        app_js = self.read("app.js")
        assert "Перенести статью" in app_js
        assert "syncKindSwitch" in app_js        # дерево переключается на новый вид
        assert "BaseRevID" in app_js              # перенос не затирает чужие правки
        html = client.get("/").text
        assert 'id="move-button"' in html
        assert "техническая ↔ пользовательская" in html

    def test_job_progress_rules(self):
        """Шаг 5.4: ход импорта в фоне, итог, единый диалог записей (5.6)."""
        sources = self.read("sources.js")
        assert "importSource" in sources and "job(" in sources
        assert "Обработано" in sources
        assert "Итог: импортировано" in sources
        assert "ошибок" in sources
        # один диалог предлагаемых записей на весь импорт (шаг 5.6)
        assert "openDraftsDialog" in sources
        assert "Предлагаемые записи (" in sources

    def test_conflicts_screen_rules(self):
        """Шаг 5.5: сравнение версий и две кнопки разрешения."""
        sources = self.read("sources.js")
        assert "programConflicts" in sources and "resolveConflict" in sources
        assert "Взять из GitHub" in sources
        assert "Оставить локальную версию" in sources
        assert "Локальная версия" in sources and "Версия из GitHub" in sources

    def test_sources_api_client_rules(self):
        """Шаги 5.1–5.5: клиент API обращается к источникам, заданиям, конфликтам."""
        api_js = self.read("api.js")
        for fragment in [
            "/api/programs/${programId}/sources",
            "/api/sources/${sourceId}",
            "/api/sources/${sourceId}/preview",
            "/api/sources/${sourceId}/import",
            "/api/jobs/${jobId}",
            "/api/programs/${programId}/conflicts",
            "/api/conflicts/${docId}/resolve",
            "/api/github/branches",        # подсказка имён веток (шаг 5.1)
            "/api/settings/token",         # удаление токена GitHub
        ]:
            assert fragment in api_js, fragment

    def test_settings_token_field(self):
        """Шаг 5.1: токен GitHub вводится в настройках и не читается из API."""
        settings = self.read("settings.js")
        assert "github.token" in settings
        assert "type: \"password\"" in settings
        assert "токен задан" in settings          # состояние скрыто, значение не подставляется
        # Сохранённый токен виден маской, убрать — отдельной кнопкой.
        assert "github_token_hint" in settings
        assert "Сохранён токен" in settings
        assert "Убрать токен" in settings
        assert "removeGithubToken" in settings


class TestSetupWizard:
    """Шаг 6.2: мастер первого запуска и подключения к базе."""

    def read(self, name: str) -> str:
        return (web_dir() / "js" / name).read_text(encoding="utf-8")

    def test_statusbar_button(self, client):
        html = client.get("/").text
        assert 'id="setup-button" hidden' in html
        assert "Подключение…" in html

    def test_app_js_opens_wizard(self):
        app_js = self.read("app.js")
        assert 'from "./setup.js"' in app_js
        assert "openSetupWizard" in app_js
        assert 'has("setup")' in app_js            # адрес #setup из main.py
        assert "mandatory: !dbOk" in app_js        # недоступная база — обязательный мастер
        assert 'getElementById("setup-button")' in app_js
        assert 'elements.setupButton.addEventListener' in app_js
        assert 'addEventListener("hashchange"' in app_js  # #setup без перезагрузки

    def test_wizard_module_rules(self):
        setup = self.read("setup.js")
        assert "export function openSetupWizard" in setup
        assert "api.setupCheck" in setup           # «Проверить соединение»
        assert "api.setupSave" in setup            # «Сохранить и открыть»
        assert "Сохранить и открыть" in setup
        assert "Проверить соединение" in setup
        assert "пароль сохранён" in setup          # сохранённый пароль не показывается
        assert "location.reload" in setup          # после сохранения открывается документация
        assert "Имя автора" in setup               # user.name в мастере
        assert "Порт приложения" in setup

    def test_api_client_setup_endpoints(self):
        api_js = self.read("api.js")
        for fragment in ["/api/setup/check", "/api/setup/save"]:
            assert fragment in api_js, fragment

    def test_setup_css(self, client):
        css = client.get("/css/app.css").text
        assert ".setup-grid" in css
        assert ".setup-messages" in css
        assert ".setup-dialog" in css


class TestAuthUi:
    """Контракты интерфейса входа по паролю (шаг 9.1).

    Страница входа, имя пользователя и «Выйти» в строке состояния, диалог
    «Пользователи…», поля входа в настройках. Права проверяет сервер; здесь
    закреплены элементы, строки и переход на страницу входа.
    """

    def test_login_page_is_served(self):
        app_db.set_engine(None)
        client = TestClient(create_app(Config(auth_enabled=True)), base_url="http://127.0.0.1")
        html = client.get("/login.html").text
        assert client.get("/login.html").status_code == 200
        for fragment in [
            'id="login-form"', 'id="login"', 'id="password"', 'id="login-submit"',
            'id="setup-form"', 'id="setup-login"', 'id="setup-name"',
            'id="setup-password"', 'id="setup-confirm"', 'id="setup-submit"',
            'id="login-error"', 'id="setup-button"',
            "Войти", "Создать администратора", "Подключение к базе…",
            '/js/login.js', 'name="viewport"',
        ]:
            assert fragment in html, fragment
        # страница входа общедоступна и без сеанса
        assert 'id="setup-form" class="form-grid login-form" hidden' in html

    def test_index_has_session_controls(self, client):
        html = client.get("/").text
        for fragment in [
            'id="current-user"',     # имя вошедшего
            'id="logout-button"',    # «Выйти»
            'id="users-button"',     # диалог «Пользователи…»
        ]:
            assert fragment in html, fragment
        for control in ("current-user", "logout-button", "users-button"):
            rest = html.split(f'id="{control}"', 1)[1].split(">", 1)[0]
            assert "hidden" in rest, control       # до входа скрыты

    def test_login_module_rules(self):
        login_js = read_js("login.js")
        for fragment in [
            "api.me()", "api.login(", "api.firstAdmin(", "openSetupWizard",
            'document.getElementById("login-form")',
            "Пароли не совпадают.",
            "База данных недоступна",   # без базы вход невозможен — сообщение и мастер
        ]:
            assert fragment in login_js, fragment
        assert "location.replace(`/${location.hash}`)" in login_js   # возврат адреса после входа
        assert "me.setup" in login_js      # первый администратор — только пока нет пользователей

    def test_api_client_auth_endpoints(self):
        api_js = read_js("api.js")
        for fragment in [
            "/api/auth/me", "/api/auth/login", "/api/auth/logout", "/api/auth/setup",
            "/api/users",
        ]:
            assert fragment in api_js, fragment
        # без сеанса (401) интерфейс уходит на страницу входа
        assert "if (response.status === 401) redirectToLogin();" in api_js
        assert "login.html" in api_js and "location.replace" in api_js

    def test_app_js_session_rules(self):
        app_js = read_js("app.js")
        for fragment in [
            "applySession(await api.me())", "function applySession(",
            "api.logout()", "openUsers()",
            "elements.settingsButton.hidden = !state.admin",
            "elements.usersButton.hidden = !state.admin",
        ]:
            assert fragment in app_js, fragment
        # мастер подключения и #setup — только администратору
        assert "state.admin && new URLSearchParams(location.hash.slice(1)).has(\"setup\")" in app_js

    def test_apply_session_behaviour(self):
        """Без сеанса — страница входа с сохранением адреса; редактору
        закрыты настройки, подключение и пользователи; локальный режим
        (вход выключен) открыт всем."""
        app_js = read_js("app.js")
        output = run_node_function(
            app_js, "applySession",
            'const state = { user: null, admin: true };\n'
            'const elements = { currentUser: {}, logoutButton: {}, settingsButton: {}, usersButton: {},'
            ' editButton: {}, moveButton: {}, newButton: {}, sourcesButton: {},'
            ' publishButton: {}, changesButton: {} };\n'
            'const moves = [];\n'
            'const location = { hash: "#program=1", replace: (url) => moves.push(url) };\n'
            'const snap = () => ({ admin: state.admin, settings: elements.settingsButton.hidden,'
            ' users: elements.usersButton.hidden, logout: elements.logoutButton.hidden,'
            ' edit: elements.editButton.hidden, move: elements.moveButton.hidden,'
            ' newDoc: elements.newButton.hidden, sources: elements.sourcesButton.hidden,'
            ' publish: elements.publishButton.hidden, changes: elements.changesButton.hidden,'
            ' name: elements.currentUser.textContent, userHidden: elements.currentUser.hidden });\n'
            'const anonymous = applySession({ required: true, user: null });\n'
            'const editor = applySession({ required: true, user: { Name: "Анна", Login: "anna", Role: "editor" } });\n'
            'const afterEditor = snap();\n'
            'const admin = applySession({ required: true, user: { Name: "", Login: "admin", Role: "admin" } });\n'
            'const afterAdmin = snap();\n'
            'const local = applySession({ required: false, user: { Name: "Иван", Role: "admin" } });\n'
            'console.log(JSON.stringify({ anonymous, moves, editor, admin, local,'
            ' afterEditor, afterAdmin, afterLocal: snap() }));',
        )
        import json

        result = json.loads(output)
        assert result["anonymous"] is False                 # уход на страницу входа
        assert result["moves"] == ["/login.html#program=1"]  # адрес сохранён
        assert result["editor"] is True and result["admin"] is True and result["local"] is True
        editor = result["afterEditor"]
        assert editor == {
            "admin": False, "settings": True, "users": True,   # редактору закрыты
            "logout": False, "name": "Анна", "userHidden": False,
            # шаг 11.1: кнопки, изменяющие документацию, скрыты — роль
            # editor работает с документацией в режиме чтения
            "edit": True, "move": True, "newDoc": True,
            "sources": True, "publish": True, "changes": True,
        }
        admin = result["afterAdmin"]
        assert admin["admin"] is True and admin["settings"] is False
        assert admin["users"] is False and admin["logout"] is False
        assert admin["name"] == "admin"       # пустое имя — логин
        # шаг 11.1: администратору видны все кнопки редактирования
        assert admin["edit"] is False and admin["newDoc"] is False
        assert admin["move"] is False and admin["publish"] is False
        assert admin["sources"] is False and admin["changes"] is False
        local = result["afterLocal"]
        assert local == {
            "admin": True, "settings": False, "users": False,
            "logout": False, "name": "Иван", "userHidden": False,
            "edit": False, "move": False, "newDoc": False,
            "sources": False, "publish": False, "changes": False,
        }

    def test_users_module_rules(self):
        users_js = read_js("users.js")
        for fragment in [
            "api.users()", "api.addUser(", "api.updateUser(", "api.deleteUser(",
            'id: "users-dialog"', 'id: "users-form"', 'id: "user-login"', 'id: "user-name"',
            'id: "user-password"', 'id: "user-role"', 'id: "user-save"', 'id: "user-cancel"',
            "Изменить", "Удалить", "confirmBox",      # удаление — с подтверждением
            "чтобы не менять",                        # пустой пароль при изменении
        ]:
            assert fragment in users_js, fragment
        date = run_node_function(
            users_js, "formatDate",
            'console.log([formatDate("2026-12-11T10:20:30"), formatDate(""), formatDate(null)].join("|"));',
        )
        assert date == "11.12.2026||"

    def test_settings_auth_fields(self):
        settings_js = read_js("settings.js")
        for fragment in [
            "auth.enabled", "auth.session_hours", "server.host", "server.port",
            "id: \"settings-auth\"", "Требовать вход по логину и паролю",
            "0.0.0.0", "Срок действия сеанса",
        ]:
            assert fragment in settings_js, fragment

    def test_auth_css(self, client):
        css = client.get("/css/app.css").text
        for rule in (".login-page", ".login-card", ".form-grid__control", ".statusbar__user", ".users-table"):
            assert rule in css, rule
        assert "clamp(" in css.split(".login-card h1")[1].split("}")[0]   # размер заголовка страницы входа

    def test_logout_uses_api(self):
        app_js = read_js("app.js")
        block = app_js.split('elements.logoutButton.addEventListener("click"')[1].split("\n});")[0]
        assert "await api.logout()" in block
        assert 'location.replace("/login.html")' in block     # после выхода — страница входа


class TestExportUi:
    """Диалог «Экспорт…» (шаг 9.2)."""

    def test_index_has_export_button(self, client):
        html = client.get("/").text
        assert 'id="export-button"' in html
        assert "Экспорт…" in html

    def test_export_module_rules(self):
        export_js = read_js("export.js")
        for fragment in [
            "export function buildUrl", "export function openExport",
            "export-scope", "export-format", "export-download",
            "Word (DOCX)", "PDF", "Сайт (архив ZIP)",
            "Статья", "Документация программы — оба вида",
            "window.location.assign(buildUrl(",   # скачивание по адресу API
        ]:
            assert fragment in export_js, fragment

    def test_build_url_variants(self):
        export_js = read_js("export.js")
        result = run_node_function(
            export_js, "buildUrl",
            'const state = { docId: 5, programId: 2, kind: "tech" };'
            "console.log(["
            'buildUrl("doc", "pdf", state),'
            'buildUrl("kind", "docx", state),'
            'buildUrl("program", "html", state)'
            "].join(\"\\n\"));",
        )
        assert result == (
            "/api/docs/5/export/pdf\n"
            "/api/programs/2/export/docx?kind=tech\n"
            "/api/programs/2/export/html"
        )

    def test_app_js_opens_export(self):
        app_js = read_js("app.js")
        block = app_js.split('elements.exportButton.addEventListener("click"')[1].split("\n});")[0]
        assert "openExport({" in block
        assert "state.card.ID" in block and "state.programId" in block


class TestPublishUi:
    """Диалог «Опубликовать в GitHub…» (шаг 9.3)."""

    def test_index_has_publish_button(self, client):
        html = client.get("/").text
        assert 'id="publish-button"' in html
        assert "Опубликовать…" in html

    def test_publish_module_rules(self):
        publish_js = read_js("publish.js")
        for fragment in [
            "export async function openPublish",
            'id: "publish-source"', 'id: "publish-path"', 'id: "publish-branch"',
            'id: "publish-message"', 'id: "publish-overwrite"', 'id: "publish-diff"',
            "publishInfo(", "Токен GitHub не введён",
            "Перезаписать изменённый", "api.publishDoc",
            "error.status === 409",
        ]:
            assert fragment in publish_js, fragment

    def test_api_client_publish_endpoints(self):
        api_js = read_js("api.js")
        assert "publishInfo: (docId) => request(\"GET\", `/api/docs/${docId}/publish-info`)" in api_js
        assert "publishDoc: (docId, payload)" in api_js
        # 409 публикации: текст из репозитория и статья доступны в ошибке
        assert "error.remote = data && data.remote" in api_js
        assert "error.article = data && data.article" in api_js

    def test_app_js_opens_publish(self):
        app_js = read_js("app.js")
        block = app_js.split('elements.publishButton.addEventListener("click"')[1].split("\n});")[0]
        assert "openPublish({ card: state.card })" in block
        assert "showStatusError(error.message)" in block


class TestReleasesUi:
    """Диалог «Релизы GitHub…» (шаг 9.4)."""

    def test_releases_module_rules(self):
        releases_js = read_js("releases.js")
        for fragment in [
            "export async function openReleases",
            'id: "releases-dialog"', 'id: "releases-propose"',
            "programReleases(", "proposeReleases(", "уже предложено",
            "Предложить выбранные",
        ]:
            assert fragment in releases_js, fragment

    def test_sources_panel_has_releases_button(self):
        sources_js = read_js("sources.js")
        assert 'text: "Релизы GitHub…"' in sources_js
        assert 'id: "sources-releases"' in sources_js
        assert "openReleases({" in sources_js

    def test_release_origin_title(self):
        changes_js = read_js("changes.js")
        assert 'release: "Релиз GitHub"' in changes_js

    def test_api_client_releases_endpoints(self):
        api_js = read_js("api.js")
        assert "programReleases: (programId) =>" in api_js
        assert "proposeReleases: (programId, entries) =>" in api_js


class TestSearchUi:
    """Диалог «Поиск…» (шаг 10.1)."""

    def test_search_module_rules(self):
        search_js = read_js("search.js")
        for fragment in [
            "export async function openSearch",
            'id: "search-dialog"', 'id: "search-query"',
            "api.search(", "Ничего не найдено", "mark",
        ]:
            assert fragment in search_js, fragment

    def test_enter_opens_search_dialog(self):
        app_js = read_js("app.js")
        block = app_js.split(
            'elements.searchInput.addEventListener("keydown"')[1].split("\n});")[0]
        assert 'event.key !== "Enter"' in block
        assert "openSearch(query, {" in block
        assert "state.programId" in block
        # переход к найденной статье: дерево перерисовывается и статья открывается
        assert "await loadTree({ keepSelection: false })" in block
        assert "await openDoc(result.ID)" in block

    def test_api_client_search_endpoint(self):
        api_js = read_js("api.js")
        assert 'search: (q, { programId = null, kind = null, limit = 30 } = {}) =>' in api_js
        assert 'request("GET", "/api/search"' in api_js


class TestEmbedUi:
    """Встраиваемая страница документации (шаг 10.2)."""

    def test_embed_page_is_served(self, client):
        app_db.set_engine(None)
        from app.config import Config
        from app.server import create_app

        browser = TestClient(create_app(Config()), base_url="http://127.0.0.1")
        html = browser.get("/embed.html").text
        for fragment in ['id="embed-title"', 'id="embed-tree"', 'id="embed-view"',
                         'id="embed-open"', "/js/embed.js", "Открыть в редакторе"]:
            assert fragment in html, fragment
        # только чтение: кнопок редактора нет
        assert 'id="edit-button"' not in html
        assert 'id="new-button"' not in html

    def test_embed_module_rules(self):
        embed_js = read_js("embed.js")
        for fragment in [
            "new URLSearchParams(location.search)",
            'programId, kind', "renderTree(", "renderArticle(",
            'api.get(`/api/programs/${programId}`)', "api.docs({ programId, kind })",
            "api.doc(id)", "/#program=${programId}&kind=${kind}&doc=${id}",
        ]:
            assert fragment in embed_js, fragment
