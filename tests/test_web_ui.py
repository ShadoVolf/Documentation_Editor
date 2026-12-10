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

# Модули интерфейса (шаг 3.1: ES-модули без сборки).
JS_MODULES = (
    "api.js", "app.js", "conflict.js", "dom.js", "editor.js",
    "history.js", "images-block.js", "markup.js", "tree.js", "viewer.js",
)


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
            'id="new-button"',               # кнопка «Новая»
            'id="history-button"',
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

    def test_state_in_address(self):
        """Шаг 3.1: программа, вид и статья сохраняются в адресе страницы."""
        app_js = self.read("app.js")
        assert "URLSearchParams" in app_js
        assert "history.replaceState" in app_js
        assert "program" in app_js and "kind" in app_js and "doc" in app_js
