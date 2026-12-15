"""Модульные тесты правил импорта и проверки источников (шаги 5.1, 5.3–5.5).

Без базы и сети проверяются чистые правила:

* проверка полей источника (владелец, репозиторий, ветка, папка, маска);
* декодирование UTF-8 с удалением BOM и откат к cp1251 (раздел 8.3);
* сопоставление «файл — статья»: Slug, заголовок, раздел, маска,
  относительный путь;
* разрешение ссылок на изображения (раздел 8.4): относительный путь,
  абсолютный адрес, путь от корня, недопустимый тип.
"""
from __future__ import annotations

import pytest

from app.services.github import GitHubError
from app.services.importer import (
    _download_images,
    decode_markdown,
    file_section,
    file_slug,
    file_title,
    matches_masks,
    relative_path,
    resolve_image_path,
)
from app.services.sources import validate_source_fields

pytestmark = pytest.mark.no_db


class TestSourceFields:
    """Проверка полей формы «Источник GitHub» (шаг 5.1)."""

    def test_defaults(self):
        fields = validate_source_fields(
            owner="ShadoVolf", repo="MeasureJ2", branch=None, path=None, include=None
        )
        assert fields["branch"] == "main"
        assert fields["path"] == ""
        assert fields["include"] == "*.md"

    def test_normalization(self):
        fields = validate_source_fields(
            owner=" ShadoVolf ", repo="P_Switcher", branch="  ",
            path="/docs/", include=" *.md , *.markdown ",
        )
        assert fields["owner"] == "ShadoVolf"
        assert fields["branch"] == "main"
        assert fields["path"] == "docs"
        assert fields["include"] == "*.md, *.markdown"

    def test_branch_with_slash(self):
        fields = validate_source_fields(
            owner="ShadoVolf", repo="DashBoard_New", branch="feature/stage-5",
            path="", include="*.md",
        )
        assert fields["branch"] == "feature/stage-5"

    def test_invalid_owner(self):
        with pytest.raises(Exception, match="Владелец"):
            validate_source_fields(owner="владелец", repo="docs", branch=None, path=None, include=None)

    def test_invalid_repo(self):
        with pytest.raises(Exception, match="репозитория"):
            validate_source_fields(owner="a", repo="repo/with/slash", branch=None, path=None, include=None)

    def test_invalid_branch(self):
        with pytest.raises(Exception, match="Ветка"):
            validate_source_fields(owner="a", repo="b", branch="main fix", path=None, include=None)

    def test_invalid_path(self):
        with pytest.raises(Exception, match="Папка"):
            validate_source_fields(owner="a", repo="b", branch=None, path="/a b/", include=None)

    def test_invalid_include(self):
        with pytest.raises(Exception, match="[Мм]аска"):
            validate_source_fields(owner="a", repo="b", branch=None, path=None, include="docs/*.md")

    def test_long_fields(self):
        with pytest.raises(Exception, match="длиннее"):
            validate_source_fields(owner="a" * 101, repo="b", branch=None, path=None, include=None)


class TestDecode:
    def test_utf8(self):
        assert decode_markdown("# Заголовок\n".encode("utf-8")) == "# Заголовок\n"

    def test_utf8_bom_removed(self):
        assert decode_markdown(b"\xef\xbb\xbf" + "# Текст".encode("utf-8")) == "# Текст"

    def test_cp1251_fallback(self):
        cp1251_bytes = "Параметры измерения".encode("cp1251")
        assert decode_markdown(cp1251_bytes) == "Параметры измерения"

    def test_cp1251_invalid_bytes_replaced(self):
        # байт 0x98 не определён в cp1251 — заменяется, файл не теряется
        assert "\ufffd" in decode_markdown(b"\x98")


class TestFileToArticle:
    """Правила «файл — статья» из раздела 8.3."""

    def test_slug_from_relative_path(self):
        assert file_slug("guide/install.md") == "guide/install"
        assert file_slug("overview.md") == "overview"

    def test_slug_lowercase(self):
        assert file_slug("Install/Windows.md") == "install/windows"

    def test_slug_invalid_for_spaces_and_cyrillic(self):
        assert file_slug("мой файл.md") is None
        assert file_slug("папка/файл.md") is None

    def test_slug_too_long(self):
        assert file_slug("a" * 200 + ".md") is None

    def test_title_from_first_h1(self):
        text = "Вступление\n\n# Установка программы\n\nТекст\n\n## Ещё заголовок\n"
        assert file_title(text, "docs/install.md") == "Установка программы"

    def test_title_from_h2_not_used(self):
        text = "## Подзаголовок\n\nТекст"
        assert file_title(text, "docs/file.md") == "file"

    def test_title_falls_back_to_filename(self):
        assert file_title("", "docs/ReleaseNotes.md") == "ReleaseNotes"
        assert file_title(None, "docs/ReleaseNotes.md") == "ReleaseNotes"

    def test_section_from_folder(self):
        assert file_section("guide/install.md") == "guide"
        assert file_section("a/b/file.md") == "b"

    def test_section_default_for_root(self):
        assert file_section("overview.md") == "Общее"

    def test_relative_path(self):
        assert relative_path("docs/guide/install.md", "docs") == "guide/install.md"
        assert relative_path("docs/overview.md", "docs") == "overview.md"
        assert relative_path("docs/overview.md", "") == "docs/overview.md"

    def test_relative_path_outside_folder(self):
        assert relative_path("README.md", "docs") is None
        assert relative_path("other/file.md", "docs") is None

    def test_matches_masks(self):
        assert matches_masks("docs/a.md", "*.md")
        assert matches_masks("docs/a.markdown", "*.md, *.markdown")
        assert not matches_masks("docs/a.txt", "*.md")
        assert matches_masks("docs/README", "README")
        assert matches_masks("docs/spec_v2.md", "spec_*.md")


class TestImageRefs:
    """Разрешение ссылок на изображения (раздел 8.4)."""

    def test_relative_to_markdown_file(self):
        assert resolve_image_path("images/shot.png", "docs/guide/install.md") == "docs/guide/images/shot.png"

    def test_parent_folder(self):
        assert resolve_image_path("../common/logo.png", "docs/guide/file.md") == "docs/common/logo.png"

    def test_same_folder(self):
        assert resolve_image_path("./schema.png", "docs/file.md") == "docs/schema.png"

    def test_repo_root(self):
        assert resolve_image_path("/assets/pic.png", "docs/guide/file.md") == "assets/pic.png"

    def test_absolute_untouched(self):
        for url in (
            "https://example.com/pic.png",
            "http://example.com/pic.png",
            "//cdn.example.com/pic.png",
            "mailto:someone@example.com",
            "#anchor",
        ):
            assert resolve_image_path(url, "docs/file.md") is None

    def test_anchor_and_query_stripped(self):
        assert resolve_image_path("pic.png#fragment", "docs/file.md") == "docs/pic.png"
        assert resolve_image_path("pic.png?raw=true", "docs/file.md") == "docs/pic.png"

    def test_angle_brackets(self):
        assert resolve_image_path("<pic.png>", "docs/file.md") == "docs/pic.png"

    def test_percent_escapes_decoded(self):
        """GitHub-редакторы пишут пробелы в ссылках как %20: путь
        декодируется до настоящего имени файла, иначе при запросе к API
        он кодируется повторно и файл в репозитории не находится.
        """
        assert resolve_image_path("images/shot%201.png", "docs/guide.md") == "docs/images/shot 1.png"
        assert resolve_image_path(
            "images/%D1%81%D0%BD%D0%B8%D0%BC%D0%BE%D0%BA.png", "docs/guide.md"
        ) == "docs/images/снимок.png"

    def test_only_query_or_fragment_is_none(self):
        """Ссылка из одного запроса или якоря — не изображение."""
        assert resolve_image_path("?raw=true", "docs/file.md") is None
        assert resolve_image_path("", "docs/file.md") is None


# Минимальный корректный PNG (сигнатура + заголовок IHDR).
PNG_1PX = (
    b"\x89PNG\r\n\x1a\n"
    b"\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00"
    b"\x1f\x15\xc4\x89"
)


class _FakeClient:
    """Клиент GitHub, отдающий файлы по пути в репозитории."""

    def __init__(self, files: dict[str, bytes]):
        self.files = files

    def get_file(self, owner: str, repo: str, path: str, branch: str, size_hint: int = 0) -> bytes:
        if path not in self.files:
            raise GitHubError(f"Нет файла {path}")
        return self.files[path]


class TestDownloadImages:
    """Загрузка изображений по ссылкам: плейсхолдер из имени файла (8.4)."""

    SOURCE = {"Owner": "o", "Repo": "r", "Branch": "main"}
    LIMIT = 4 * 1024 * 1024

    def test_placeholder_normalized(self):
        """Имя файла с пробелами нормализуется как при загрузке: маркер
        [[img:…]] с пробелом не находится предпросмотром статьи. Путь
        с пробелами в Markdown записывается в угловых скобках (CommonMark).
        """
        text = "Текст\n\n![подпись](<images/Снимок экрана 1.png>)\n"
        client = _FakeClient({"docs/images/Снимок экрана 1.png": PNG_1PX})
        content, images, warnings = _download_images(
            text, "docs/guide.md", self.SOURCE, client, set(), self.LIMIT
        )
        assert warnings == []
        assert [image.placeholder for image in images] == ["Снимок_экрана_1"]
        assert content == "Текст\n\n[[img:Снимок_экрана_1]]\n"

    def test_percent_path_resolved(self):
        """Ссылка с %20 указывает на файл с пробелом в имени: путь
        декодируется, файл находится и загружается.
        """
        text = "![подпись](images/shot%201.png)\n"
        client = _FakeClient({"docs/images/shot 1.png": PNG_1PX})
        content, images, warnings = _download_images(
            text, "docs/guide.md", self.SOURCE, client, set(), self.LIMIT
        )
        assert warnings == []
        assert [image.placeholder for image in images] == ["shot_1"]
        assert content == "[[img:shot_1]]\n"

    def test_unique_suffix_after_normalization(self):
        """Разные имена, одинаковые после нормализации, получают _2."""
        client = _FakeClient({
            "docs/shot 1.png": PNG_1PX,
            "docs/shot_1.png": PNG_1PX,
        })
        content, images, _warnings = _download_images(
            "![a](shot%201.png)\n![b](shot_1.png)\n", "docs/guide.md",
            self.SOURCE, client, set(), self.LIMIT,
        )
        assert [image.placeholder for image in images] == ["shot_1", "shot_1_2"]
        assert content == "[[img:shot_1]]\n[[img:shot_1_2]]\n"
