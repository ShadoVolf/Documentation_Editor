"""Издатель PDF без внешних библиотек (шаг 9.2).

Минимальный писатель PDF 1.4: шрифты DejaVu встраиваются как CIDFontType2
с кодированием Identity-H (текст задаётся номерами глифов) и таблицей
ToUnicode (кириллица выделяется и копируется), изображения PNG и BMP
проходят как RGB с FlateDecode, JPEG — как есть через DCTDecode,
таблицы рисуются линиями, внизу каждой страницы — её номер.

Система координат внутри модуля: y — расстояние от верха страницы,
растёт вниз; при выводе в файл переводится в координаты PDF
(начало в левом нижнем углу): pdf_y = PAGE_H - y.

Шрифты лежат в assets/fonts/ и входят в сборку exe (лицензия — там же).
"""
from __future__ import annotations

import sys
import zlib
from pathlib import Path

from app.services import markdown as md
from app.services.export.media import image_info, rgb_pixels

PAGE_W, PAGE_H = 595.28, 841.89  # A4 в пунктах
MARGIN_X, MARGIN_TOP, MARGIN_BOTTOM = 56, 60, 58
CONTENT_W = PAGE_W - 2 * MARGIN_X

BODY_SIZE, BODY_LEADING = 11, 15.5
CODE_SIZE, CODE_LEADING = 9.5, 12.5
HEADING = {  # уровень: (размер, междустрочный, отступ до, отступ после)
    1: (22, 26, 14, 8), 2: (16, 20, 12, 6), 3: (13.5, 17, 10, 5),
    4: (12, 15.5, 8, 4), 5: (11, 15.5, 8, 4), 6: (11, 15.5, 8, 4),
}
LIST_INDENT, LIST_COLUMN = 14, 12
TABLE_PAD = 4


def _asset(name: str) -> Path:
    """Файл шрифта: в исходниках — assets/, в exe — распакованные данные."""
    base = getattr(sys, "_MEIPASS", None) or Path(__file__).resolve().parents[3]
    return Path(base) / "assets" / "fonts" / name


# ----------------------------------------------------------------------
# Шрифт TrueType: таблицы head, hhea, hmtx, cmap
# ----------------------------------------------------------------------
class PdfFont:
    """Встраиваемый шрифт: кодовая карта и ширины глифов."""

    def __init__(self, base_name: str, file_name: str):
        self.base_name = base_name
        self.data = _asset(file_name).read_bytes()
        if self.data[:4] not in (b"\x00\x01\x00\x00", b"true"):
            raise ValueError(f"Не TrueType-шрифт: {file_name}")
        tables = {}
        for index in range(int.from_bytes(self.data[4:6], "big")):
            offset = 12 + 16 * index
            tag = self.data[offset : offset + 4].decode("latin-1")
            tables[tag] = int.from_bytes(self.data[offset + 8 : offset + 12], "big")
        head = tables["head"]
        self.units = int.from_bytes(self.data[head + 18 : head + 20], "big")
        self.bbox = tuple(
            int.from_bytes(self.data[head + at : head + at + 2], "big", signed=True)
            for at in (36, 38, 40, 42)
        )
        hhea = tables["hhea"]
        self.ascent = int.from_bytes(self.data[hhea + 4 : hhea + 6], "big", signed=True)
        self.descent = int.from_bytes(self.data[hhea + 6 : hhea + 8], "big", signed=True)
        self._load_widths(tables["hmtx"], int.from_bytes(
            self.data[hhea + 34 : hhea + 36], "big"))
        self.charmap = self._load_cmap(tables["cmap"])
        self.used: set[int] = {self.charmap.get(ord(" "), 0)}  # 0 — .notdef

    def _load_widths(self, hmtx: int, count: int) -> None:
        advances = [
            int.from_bytes(self.data[hmtx + 4 * i : hmtx + 4 * i + 2], "big")
            for i in range(count)
        ]
        self.advances = advances
        self.last_advance = advances[-1] if advances else 500

    def width_units(self, gid: int) -> int:
        if gid < len(self.advances):
            return self.advances[gid]
        return self.last_advance

    def gid(self, char: str) -> int:
        return self.charmap.get(ord(char), 0)

    def _load_cmap(self, cmap: int) -> dict[int, int]:
        num = int.from_bytes(self.data[cmap + 2 : cmap + 4], "big")
        best = None
        for index in range(num):
            record = cmap + 4 + 8 * index
            platform = int.from_bytes(self.data[record : record + 2], "big")
            encoding = int.from_bytes(self.data[record + 2 : record + 4], "big")
            offset = int.from_bytes(self.data[record + 4 : record + 8], "big")
            order = {(3, 10): 0, (0, 6): 1, (0, 4): 2, (3, 1): 3, (0, 3): 4, (0, 1): 5}
            if (platform, encoding) in order and (best is None or
                                                  order[(platform, encoding)] < best[0]):
                best = (order[(platform, encoding)], cmap + offset)
        if best is None:
            return {}
        sub = best[1]
        fmt = int.from_bytes(self.data[sub : sub + 2], "big")
        if fmt == 4:
            return self._cmap_format4(sub)
        if fmt == 12:
            return self._cmap_format12(sub)
        return {}

    def _cmap_format4(self, sub: int) -> dict[int, int]:
        seg_count = int.from_bytes(self.data[sub + 6 : sub + 8], "big") // 2
        end_base = sub + 14
        start_base = end_base + 2 * seg_count + 2  # +2 — зарезервированное поле
        delta_base = start_base + 2 * seg_count
        range_base = delta_base + 2 * seg_count
        charmap: dict[int, int] = {}
        for segment in range(seg_count):
            start = int.from_bytes(self.data[start_base + 2 * segment :
                                              start_base + 2 * segment + 2], "big")
            end = int.from_bytes(self.data[end_base + 2 * segment :
                                           end_base + 2 * segment + 2], "big")
            delta = int.from_bytes(self.data[delta_base + 2 * segment :
                                            delta_base + 2 * segment + 2], "big", signed=True)
            range_pos = int.from_bytes(self.data[range_base + 2 * segment :
                                                 range_base + 2 * segment + 2], "big")
            for char in range(start, min(end, 0xFFFD) + 1):
                if range_pos == 0:
                    gid = (char + delta) & 0xFFFF
                else:
                    address = (range_base + 2 * segment + range_pos
                               + 2 * (char - start))
                    if address + 2 > len(self.data):
                        continue
                    gid = int.from_bytes(self.data[address : address + 2], "big")
                    if gid:
                        gid = (gid + delta) & 0xFFFF
                if gid:
                    charmap[char] = gid
        return charmap

    def _cmap_format12(self, sub: int) -> dict[int, int]:
        groups = int.from_bytes(self.data[sub + 12 : sub + 16], "big")
        charmap: dict[int, int] = {}
        for group in range(groups):
            at = sub + 16 + 12 * group
            start = int.from_bytes(self.data[at : at + 4], "big")
            end = int.from_bytes(self.data[at + 4 : at + 8], "big")
            gid = int.from_bytes(self.data[at + 8 : at + 12], "big")
            for char in range(start, min(end, 0x10FFFD) + 1):
                charmap[char] = gid + char - start
        return charmap


_FONTS: dict[str, PdfFont] = {}


def load_fonts() -> dict[str, PdfFont]:
    """Три начертания: обычный, полужирный, моноширинный."""
    if not _FONTS:
        for key, base, file_name in (
            ("r", "DejaVuSans", "DejaVuSans.ttf"),
            ("b", "DejaVuSans-Bold", "DejaVuSans-Bold.ttf"),
            ("m", "DejaVuSansMono", "DejaVuSansMono.ttf"),
        ):
            _FONTS[key] = PdfFont(base, file_name)
    return _FONTS


# ----------------------------------------------------------------------
# Сборка файла
# ----------------------------------------------------------------------
class _Builder:
    """Объекты PDF и таблица перекрёстных ссылок."""

    def __init__(self):
        self.bodies: list[bytes] = []

    def add(self, body: bytes) -> int:
        self.bodies.append(body)
        return len(self.bodies)

    def stream(self, extra: str, data: bytes, compress: bool = True) -> int:
        if compress:
            data = zlib.compress(data)
            extra = f"{extra} /Filter /FlateDecode"
        return self.add(f"<< {extra} /Length {len(data)} >>\nstream\n".encode("latin-1")
                        + data + b"\nendstream")

    def build(self, root: int) -> bytes:
        out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
        offsets = [0]
        for number, body in enumerate(self.bodies, start=1):
            offsets.append(len(out))
            out += f"{number} 0 obj\n".encode("latin-1") + body + b"\nendobj\n"
        xref = len(out)
        out += f"xref\n0 {len(self.bodies) + 1}\n".encode("latin-1")
        out += b"0000000000 65535 f \n"
        for offset in offsets[1:]:
            out += f"{offset:010d} 00000 n \n".encode("latin-1")
        out += (f"trailer\n<< /Size {len(self.bodies) + 1} /Root {root} 0 R >>\n"
                f"startxref\n{xref}\n%%EOF\n").encode("latin-1")
        return bytes(out)


# ----------------------------------------------------------------------
# Документ
# ----------------------------------------------------------------------
class PdfDocument:
    """Страницы, шрифты и изображения одного файла PDF."""

    def __init__(self):
        self.builder = _Builder()
        self.fonts = load_fonts()
        self.images: dict[bytes, tuple[int, dict]] = {}  # данные → (номер, сведения)
        self.pages: list[dict] = []
        self.ops: list[str] = []
        self.page_images: set[bytes] = set()
        self.y = MARGIN_TOP  # расстояние от верха страницы
        self.indent = 0
        self.number = 0

    # -- страницы ------------------------------------------------------
    def _close_page(self):
        if self.ops or self.page_images:
            self.number += 1
            center = PAGE_W / 2 - self._measure("r", 9, str(self.number)) / 2
            self.ops.append(self._text_op(
                center, PAGE_H - 30, "r", 9, str(self.number), "0.45 0.45 0.45"))
            ops = "\n".join(self.ops).encode("latin-1")
            content = self.builder.stream("", ops)
            self.pages.append({"content": content, "images": set(self.page_images)})

    def new_page(self):
        self._close_page()
        self.ops, self.page_images, self.y = [], set(), MARGIN_TOP

    page_break = new_page

    def ensure(self, height: float):
        """Хватит ли места до нижнего поля для строки высотой height."""
        if self.y + height > PAGE_H - MARGIN_BOTTOM:
            self.new_page()

    # -- текст ---------------------------------------------------------
    def _measure(self, font_key: str, size: float, text: str) -> float:
        font = self.fonts[font_key]
        units = sum(font.width_units(font.gid(ch)) for ch in text)
        return units / font.units * size

    _text_width = _measure

    def _text_op(self, x: float, y: float, font_key: str, size: float,
                 text: str, color: str = "0 0 0") -> str:
        """Текст: x — от левого края, y — от верха страницы."""
        font = self.fonts[font_key]
        for char in text:
            font.used.add(font.gid(char))
        hexes = "".join(f"{font.gid(ch):04x}" for ch in text)
        return (f"{color} rg BT /{font_key} {size:.2f} Tf {x:.2f} "
                f"{PAGE_H - y:.2f} Td <{hexes}> Tj ET")

    # -- блоки ---------------------------------------------------------
    def heading(self, inlines_or_text, level: int):
        text = (inlines_or_text if isinstance(inlines_or_text, str)
                else md.plain_text(inlines_or_text))
        size, leading, before, after = HEADING[min(level, 6)]
        self.ensure(before + leading + after)
        self.y += before
        for line in self._wrap_plain(text, "b", size, self._width()):
            self.y += leading
            self.ops.append(self._text_op(MARGIN_X + self.indent, self.y, "b", size, line))
        self.y += after

    def meta_line(self, text: str):
        self.ensure(BODY_LEADING + 4)
        self.y += BODY_LEADING + 4
        self.ops.append(self._text_op(MARGIN_X, self.y, "r", 9.5, text, "0.4 0.4 0.4"))

    def title_page(self, title: str, subtitle: str):
        self.new_page()
        self.y = PAGE_H * 0.34
        size = 26 if self._measure("b", 26, title) < CONTENT_W else 20
        for line in self._wrap_plain(title, "b", size, CONTENT_W):
            self.y += size * 1.25
            width = self._measure("b", size, line)
            self.ops.append(self._text_op((PAGE_W - width) / 2, self.y, "b", size, line))
        if subtitle:
            self.y += 18
            for line in self._wrap_plain(subtitle, "r", 12, CONTENT_W):
                self.y += 16
                width = self._measure("r", 12, line)
                self.ops.append(
                    self._text_op((PAGE_W - width) / 2, self.y, "r", 12, line,
                                  "0.35 0.35 0.35"))

    def _width(self) -> float:
        return CONTENT_W - self.indent

    def paragraph(self, inlines: list, *, font_key: str = "r", size: float = BODY_SIZE,
                  leading: float = BODY_LEADING, color: str = "0 0 0"):
        markers: list[str] = []
        for line in self._wrap_inlines(inlines, font_key, size, self._width(), markers):
            self.ensure(leading)
            self.y += leading
            x = MARGIN_X + self.indent
            for font, part, url in line:
                color_used = "0 0 0.75" if url else color
                self.ops.append(self._text_op(x, self.y, font, size, part, color_used))
                x += self._measure(font, size, part)
        self.y += 2
        for name in markers:
            self._image(name, self._current_images or {})

    def quote(self, items: list):
        self.indent += LIST_INDENT
        for block in items:
            if isinstance(block, md.Paragraph):
                self.y += 2
                top = self.y
                self.paragraph(block.inlines, color="0.25 0.25 0.25")
                # серая черта слева от всей заметки
                bar_x = MARGIN_X + self.indent - 8
                self.ops.append(
                    f"q 0.6 w 0.55 0.55 0.55 RG {bar_x:.2f} {PAGE_H - top - 4:.2f} m "
                    f"{bar_x:.2f} {PAGE_H - self.y:.2f} l S Q")
                self.y += 2
            else:
                self.render_block(block)
        self.indent -= LIST_INDENT

    def code(self, block: md.CodeBlock):
        width = self._width()
        wrapped: list[str] = []
        for text in (block.text.split("\n") or [""]):
            wrapped.extend(self._wrap_plain(text or " ", "m", CODE_SIZE, width) or [""])
        self.y += 3
        for line in wrapped:
            self.ensure(CODE_LEADING + 3)
            self.y += CODE_LEADING
            line_width = self._measure("m", CODE_SIZE, line)
            top = self.y - CODE_LEADING + 2
            self.ops.append(
                f"0.96 0.96 0.96 rg {MARGIN_X + self.indent:.2f} "
                f"{PAGE_H - top - CODE_LEADING - 2:.2f} "
                f"{min(line_width + 6, self._width()):.2f} {CODE_LEADING + 2:.2f} re f")
            self.ops.append(self._text_op(
                MARGIN_X + self.indent + 3, self.y, "m", CODE_SIZE, line))
        self.y += 6

    def rule(self):
        self.ensure(14)
        self.y += 8
        self.ops.append(
            f"0.8 w 0.6 0.6 0.6 RG {MARGIN_X + self.indent:.2f} {PAGE_H - self.y:.2f} m "
            f"{PAGE_W - MARGIN_X:.2f} {PAGE_H - self.y:.2f} l S")
        self.y += 6

    def list_block(self, block: md.ListBlock, depth: int = 0):
        for index, item in enumerate(block.items):
            marker = (str(block.start + index) + "." if block.ordered else "•")
            x = MARGIN_X + self.indent + depth * LIST_INDENT
            text_x = x + LIST_COLUMN
            paragraphs = [b for b in item if isinstance(b, md.Paragraph)]
            nested = [b for b in item if isinstance(b, md.ListBlock)]
            markers: list[str] = []
            # первый абзац пункта — в строку с маркером
            if paragraphs:
                lines = self._wrap_inlines(
                    paragraphs[0].inlines, "r", BODY_SIZE,
                    CONTENT_W - (text_x - MARGIN_X) - 4, markers)
                for line_number, line in enumerate(lines):
                    self.ensure(BODY_LEADING)
                    self.y += BODY_LEADING
                    if line_number == 0:
                        self.ops.append(self._text_op(x, self.y, "r", BODY_SIZE, marker))
                    for font, part, url in line:
                        color = "0 0 0.75" if url else "0 0 0"
                        self.ops.append(self._text_op(
                            text_x, self.y, font, BODY_SIZE, part, color))
            for extra in paragraphs[1:]:
                self.paragraph(extra.inlines)
            for name in markers:
                self._image(name, self._current_images or {})
            for sub in nested:
                self.list_block(sub, depth + 1)
            for sub in [b for b in item
                        if not isinstance(b, (md.Paragraph, md.ListBlock))]:
                self.render_block(sub)

    def table(self, block: md.Table):
        if not block.rows:
            return
        columns = len(block.rows[0])
        if not columns:
            return
        # ширины: максимум по ячейкам, но не меньше 40 пунктов
        widths = []
        for column in range(columns):
            cells = [md.plain_text(row[column]) if column < len(row) else ""
                     for row in block.rows]
            natural = max(
                (self._measure("b", BODY_SIZE - 1, cell) for cell in cells), default=40)
            widths.append(max(40, natural))
        scale = (self._width() - 4) / sum(widths)
        widths = [w * scale for w in widths]
        self.y += 4
        for row_number, row in enumerate(block.rows):
            header = row_number == 0
            cells = []
            for column in range(columns):
                text = md.plain_text(row[column]) if column < len(row) else ""
                font = "b" if header else "r"
                cells.append(self._wrap_plain(text, font, BODY_SIZE - 1,
                                              widths[column] - 2 * TABLE_PAD))
            height = (max(len(lines) for lines in cells) * (BODY_LEADING - 3.5)
                      + 2 * TABLE_PAD)
            self.ensure(height + 6)
            top = self.y
            self.y += height
            x = MARGIN_X + self.indent
            if header:
                self.ops.append(
                    f"0.93 0.93 0.93 rg {x:.2f} {PAGE_H - self.y:.2f} "
                    f"{sum(widths):.2f} {height:.2f} re f")
            for column, lines in enumerate(cells):
                cell_x = x + TABLE_PAD
                line_y = top + TABLE_PAD + 9
                for line in lines:
                    font = "b" if header else "r"
                    if block.aligns and column < len(block.aligns) and block.aligns[column]:
                        align = block.aligns[column]
                        line_w = self._measure(font, BODY_SIZE - 1, line)
                        if align == "right":
                            cell_x = x + widths[column] - TABLE_PAD - line_w
                        elif align == "center":
                            cell_x = x + (widths[column] - line_w) / 2
                    self.ops.append(
                        self._text_op(cell_x, line_y, font, BODY_SIZE - 1, line))
                    line_y += BODY_LEADING - 3.5
                    cell_x = x + TABLE_PAD
                x += widths[column]
            # рамка строки
            self.ops.append(
                f"0.5 w 0.55 0.55 0.55 RG {MARGIN_X + self.indent:.2f} "
                f"{PAGE_H - self.y:.2f} {sum(widths):.2f} {height:.2f} re S")
        self.y += 6

    def _image(self, name: str, images: dict):
        entry = images.get(name)
        info = image_info(entry[1]) if entry is not None else None
        if entry is None or info is None:
            self._missing_image(name)
            return
        caption, data = entry
        width = min(self._width(), float(info["width"]))
        scale = width / info["width"]
        height = info["height"] * scale
        if height > PAGE_H - MARGIN_TOP - MARGIN_BOTTOM - 10:
            height = PAGE_H - MARGIN_TOP - MARGIN_BOTTOM - 10
            scale = height / info["height"]
            width = info["width"] * scale
        self.ensure(height + (14 if caption else 6))
        if data not in self.images:
            self.images[data] = (self._add_image_object(data, info), info)
        number, _ = self.images[data]
        if number < 0:  # формат рисунка не поддерживается
            self._missing_image(name)
            return
        self.page_images.add(data)
        name_ref = f"Im{number}"
        x = MARGIN_X + self.indent + (self._width() - width) / 2
        self.y += height
        self.ops.append(
            f"q {width:.2f} 0 0 {height:.2f} {x:.2f} {PAGE_H - self.y:.2f} cm "
            f"/{name_ref} Do Q")
        if caption:
            self.y += 12
            for line in self._wrap_plain(caption, "r", 8.5, self._width()):
                self.ops.append(self._text_op(
                    MARGIN_X + self.indent, self.y, "r", 8.5, line, "0.35 0.35 0.35"))
        self.y += 4

    def _missing_image(self, name: str):
        self.ensure(BODY_LEADING + 4)
        self.y += BODY_LEADING
        self.ops.append(self._text_op(
            MARGIN_X + self.indent, self.y, "r", BODY_SIZE - 1,
            f"[Скриншот {name} еще не добавлен]", "0.45 0.45 0.45"))

    def _add_image_object(self, data: bytes, info: dict) -> int:
        if info["kind"] == "jpeg":
            components = info.get("components", 3)
            space = {1: "/DeviceGray", 3: "/DeviceRGB", 4: "/DeviceCMYK"}.get(components)
            if space is None:
                return -1
            extra = (f"/Type /XObject /Subtype /Image /Width {info['width']} "
                     f"/Height {info['height']} /ColorSpace {space} "
                     f"/BitsPerComponent 8 /Filter /DCTDecode")
            if components == 4:
                extra += " /Decode [1 0 1 0 1 0 1 0]"
            return self.builder.stream(extra, data, compress=False)
        pixels = rgb_pixels(data)
        if pixels is None:
            return -1
        width, height, rgb = pixels
        extra = (f"/Type /XObject /Subtype /Image /Width {width} /Height {height} "
                 f"/ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /FlateDecode")
        return self.builder.stream(extra, rgb)

    # -- перенос строк -------------------------------------------------
    def _wrap_plain(self, text: str, font_key: str, size: float,
                    width: float) -> list[str]:
        words = text.split() or [""]
        lines, current = [], ""
        for word in words:
            candidate = f"{current} {word}".strip() if current else word
            if current and self._measure(font_key, size, candidate) > width:
                lines.append(current)
                current = word
            else:
                current = candidate
        if current:
            lines.append(current)
        return lines

    def _wrap_inlines(self, inlines: list, font_key: str, size: float, width: float,
                      markers: list[str]) -> list[list[tuple[str, str, str | None]]]:
        """Строки из кусков (шрифт, текст, адрес ссылки).

        Маркеры [[img:…]] из текста убираются и возвращаются отдельно
        списком markers — рисунок выводится после абзаца.
        """
        pieces = self._flatten(inlines, font_key, None, markers)
        words: list[tuple[str, str, str | None]] = []
        for font, text, url in pieces:
            for part in text.split(" "):
                if part:
                    words.append((font, part, url))
        lines: list[list[tuple[str, str, str | None]]] = []
        current: list[tuple[str, str, str | None]] = []
        used = 0.0
        for font, word, url in words:
            word_w = self._measure(font, size, word)
            space_w = self._measure(font, size, " ") if current else 0.0
            if current and used + space_w + word_w > width:
                lines.append(current)
                current, used = [], 0.0
                space_w = 0.0
            if current:
                # пробел присоединяется к последнему куску того же шрифта
                if current[-1][0] == font and current[-1][2] == url:
                    current[-1] = (font, current[-1][1] + " ", url)
                else:
                    current.append((font, " ", url))
                used += space_w
            current.append((font, word, url))
            used += word_w
        if current:
            lines.append(current)
        return lines

    def _flatten(self, inlines: list, font_key: str, url: str | None,
                 markers: list[str]) -> list[tuple[str, str, str | None]]:
        runs: list[tuple[str, str, str | None]] = []
        for node in inlines:
            if isinstance(node, md.Text):
                runs.append((font_key, node.text, url))
            elif isinstance(node, md.CodeSpan):
                runs.append(("m", node.text, url))
            elif isinstance(node, md.Strong):
                runs.extend(self._flatten(node.children, "b", url, markers))
            elif isinstance(node, md.Em):
                runs.extend(self._flatten(node.children, font_key, url, markers))
            elif isinstance(node, md.Link):
                runs.extend(self._flatten(node.children, font_key, node.url, markers))
            elif isinstance(node, md.Marker):
                markers.append(node.name)
        return runs

    # -- сборка -------------------------------------------------------
    def render_block(self, block):
        if isinstance(block, md.Heading):
            self.heading(block.inlines, block.level)
        elif isinstance(block, md.Paragraph):
            self.paragraph(block.inlines)
        elif isinstance(block, md.Quote):
            self.quote(block.items)
        elif isinstance(block, md.CodeBlock):
            self.code(block)
        elif isinstance(block, md.ListBlock):
            self.list_block(block)
        elif isinstance(block, md.Table):
            self.table(block)
        elif isinstance(block, md.Rule):
            self.rule()
        elif isinstance(block, md.Image):
            self._image(block.name, self._current_images or {})

    _current_images: dict = {}

    def render(self, blocks: list, images: dict):
        self._current_images = images
        for block in blocks:
            self.render_block(block)

    def finish(self) -> bytes:
        self._close_page()
        if not self.pages:
            self.number += 1
            self.pages.append({"content": self.builder.stream("", b""), "images": set()})
        font_refs = {}
        for key, font in self.fonts.items():
            if not font.used:
                continue
            font_refs[key] = self._font_objects(key, font)
        page_numbers = []
        for page in self.pages:
            images = " ".join(
                f"/Im{self.images[data][0]} {self.images[data][0]} 0 R"
                for data in page["images"] if self.images[data][0] > 0
            )
            resources = f"/Font {self._font_dict(font_refs)}"
            if images:
                resources += f" /XObject << {images} >>"
            body = (f"<< /Type /Page /Parent {{pages}} /MediaBox [0 0 {PAGE_W} {PAGE_H}] "
                    f"/Resources << {resources} >> /Contents {page['content']} 0 R >>")
            page_numbers.append(self.builder.add(body.encode("latin-1")))
        kids = " ".join(f"{number} 0 R" for number in page_numbers)
        pages_object = self.builder.add(
            f"<< /Type /Pages /Kids [{kids}] /Count {len(page_numbers)} >>".encode("latin-1"))
        for number in page_numbers:
            self.builder.bodies[number - 1] = self.builder.bodies[number - 1].replace(
                b"{pages}", str(pages_object).encode("latin-1"))
        catalog = self.builder.add(
            f"<< /Type /Catalog /Pages {pages_object} 0 R >>".encode("latin-1"))
        return self.builder.build(catalog)

    def _font_dict(self, font_refs: dict) -> str:
        if not font_refs:
            return "<< >>"
        inner = " ".join(f"/{key} {number} 0 R" for key, number in font_refs.items())
        return f"<< {inner} >>"

    def _font_objects(self, key: str, font: PdfFont) -> int:
        """Type0 + потомок + дескриптор + файл + ToUnicode; вернёт Type0."""
        file_object = self.builder.stream(
            f"/Length1 {len(font.data)}", font.data, compress=False)
        reverse: dict[int, str] = {}
        for code, gid in font.charmap.items():
            if gid in font.used and gid not in reverse:
                reverse[gid] = chr(code)
        entries = "\n".join(
            f"<{gid:04X}> <{reverse[gid].encode('utf-16-be').hex().upper()}>"
            for gid in sorted(reverse))
        tounicode = (
            "/CIDInit /ProcSet findresource begin\n12 dict begin\nbegincmap\n"
            "/CIDSystemInfo << /Registry (Adobe) /Ordering (UCS) /Supplement 0 >> def\n"
            "/CMapName /Adobe-Identity-UCS def\n/CMapType 2 def\n"
            "1 begincodespacerange\n<0000> <FFFF>\nendcodespacerange\n"
            f"{len(reverse)} beginbfchar\n{entries}\nendbfchar\n"
            "endcmap\nCMapName currentdict /CMap defineresource pop\nend\nend"
        )
        tounicode_object = self.builder.stream("", tounicode.encode("latin-1"))
        # /W, /DW и метрики дескриптора записываются в тысячных эм
        scale = 1000 / font.units
        descriptor = self.builder.add(
            f"<< /Type /FontDescriptor /FontName /{font.base_name} /Flags 4 "
            f"/FontBBox [{int(font.bbox[0] * scale)} {int(font.bbox[1] * scale)} "
            f"{int(font.bbox[2] * scale)} {int(font.bbox[3] * scale)}] "
            f"/ItalicAngle 0 /Ascent {int(font.ascent * scale)} "
            f"/Descent {int(font.descent * scale)} "
            f"/CapHeight {int(font.ascent * scale)} /StemV 80 "
            f"/FontFile2 {file_object} 0 R >>".encode("latin-1"))
        widths = " ".join(
            f"{gid} [{round(font.width_units(gid) * scale)}]" for gid in sorted(font.used))
        default = round(font.width_units(0) * scale)
        descendant = self.builder.add(
            f"<< /Type /Font /Subtype /CIDFontType2 /BaseFont /{font.base_name} "
            f"/CIDSystemInfo << /Registry (Adobe) /Ordering (Identity) /Supplement 0 >> "
            f"/FontDescriptor {descriptor} 0 R /DW {default} /W [{widths}] "
            f"/CIDToGIDMap /Identity >>".encode("latin-1"))
        return self.builder.add(
            f"<< /Type /Font /Subtype /Type0 /BaseFont /{font.base_name} "
            f"/Encoding /Identity-H /DescendantFonts [{descendant} 0 R] "
            f"/ToUnicode {tounicode_object} 0 R >>".encode("latin-1"))


def build_pdf(documents: list[dict]) -> bytes:
    """Собрать PDF из последовательности документов (шаг 9.2).

    Каждый элемент: title, subtitle, blocks (app.services.markdown),
    images — имя → (подпись, данные); title_page — титульный лист.
    """
    document = PdfDocument()
    for index, item in enumerate(documents):
        if index:
            document.new_page()
        if item.get("title_page"):
            document.title_page(item["title"], item.get("subtitle", ""))
            continue
        if item.get("title"):
            document.heading(item["title"], 1)
        if item.get("subtitle"):
            document.meta_line(item["subtitle"])
        document.render(item["blocks"], item.get("images") or {})
    return document.finish()


__all__ = ["PdfDocument", "build_pdf", "load_fonts"]
