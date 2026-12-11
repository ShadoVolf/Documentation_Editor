"""Упаковщик DOCX без внешних библиотек (шаг 9.2).

Файл Word собирается вручную как пакет OOXML: document.xml со стилями
заголовков, многоуровневой нумерацией списков, таблицами и кодом,
styles.xml, numbering.xml, изображения в word/media. Тот же список
документов рисует и PDF (app/services/export/pdf.py).
"""
from __future__ import annotations

import io
import zipfile

from app.services import markdown as md
from app.services.export.media import image_info

CONTENT_W_EMU = 6120000  # полоса набора A4 с полями 2 см
CONTENT_W_TWIPS = 9638
PX_TO_EMU = 9525  # 96 точек на дюйм

_W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_WP = "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
_A = "http://schemas.openxmlformats.org/drawingml/2006/main"
_PIC = "http://schemas.openxmlformats.org/drawingml/2006/picture"

_STYLES = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:styles xmlns:w="{_W}">
 <w:docDefaults><w:rPrDefault><w:rPr>
  <w:rFonts w:ascii="Calibri" w:hAnsi="Calibri" w:cs="Calibri"/><w:sz w:val="22"/>
  <w:szCs w:val="22"/><w:lang w:val="ru-RU"/>
 </w:rPr></w:rPrDefault></w:docDefaults>
 <w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/><w:qFormat/></w:style>
 <w:style w:type="paragraph" w:styleId="Title"><w:name w:val="Title"/><w:basedOn w:val="Normal"/>
  <w:pPr><w:spacing w:before="4800" w:after="240"/><w:jc w:val="center"/></w:pPr>
  <w:rPr><w:b/><w:sz w:val="52"/><w:szCs w:val="52"/></w:rPr></w:style>
 <w:style w:type="paragraph" w:styleId="Subtitle"><w:name w:val="Subtitle"/><w:basedOn w:val="Normal"/>
  <w:pPr><w:spacing w:after="120"/><w:jc w:val="center"/></w:pPr>
  <w:rPr><w:color w:val="595959"/><w:sz w:val="24"/><w:szCs w:val="24"/></w:rPr></w:style>
 <w:style w:type="paragraph" w:styleId="Meta"><w:name w:val="Meta"/><w:basedOn w:val="Normal"/>
  <w:rPr><w:color w:val="595959"/><w:sz w:val="19"/><w:szCs w:val="19"/></w:rPr></w:style>
 <w:style w:type="paragraph" w:styleId="Heading1"><w:name w:val="heading 1"/><w:basedOn w:val="Normal"/>
  <w:pPr><w:keepNext/><w:spacing w:before="320" w:after="160"/><w:outlineLvl w:val="0"/></w:pPr>
  <w:rPr><w:b/><w:sz w:val="40"/><w:szCs w:val="40"/></w:rPr></w:style>
 <w:style w:type="paragraph" w:styleId="Heading2"><w:name w:val="heading 2"/><w:basedOn w:val="Normal"/>
  <w:pPr><w:keepNext/><w:spacing w:before="260" w:after="120"/><w:outlineLvl w:val="1"/></w:pPr>
  <w:rPr><w:b/><w:sz w:val="30"/><w:szCs w:val="30"/></w:rPr></w:style>
 <w:style w:type="paragraph" w:styleId="Heading3"><w:name w:val="heading 3"/><w:basedOn w:val="Normal"/>
  <w:pPr><w:keepNext/><w:spacing w:before="220" w:after="100"/><w:outlineLvl w:val="2"/></w:pPr>
  <w:rPr><w:b/><w:sz w:val="26"/><w:szCs w:val="26"/></w:rPr></w:style>
 <w:style w:type="paragraph" w:styleId="Heading4"><w:name w:val="heading 4"/><w:basedOn w:val="Normal"/>
  <w:pPr><w:keepNext/><w:spacing w:before="200" w:after="80"/><w:outlineLvl w:val="3"/></w:pPr>
  <w:rPr><w:b/><w:sz w:val="24"/><w:szCs w:val="24"/></w:rPr></w:style>
 <w:style w:type="paragraph" w:styleId="Code"><w:name w:val="Code"/><w:basedOn w:val="Normal"/>
  <w:pPr><w:shd w:val="clear" w:fill="F4F4F4"/><w:spacing w:after="0"/><w:ind w:left="284"/></w:pPr>
  <w:rPr><w:rFonts w:ascii="DejaVu Sans Mono" w:hAnsi="DejaVu Sans Mono" w:cs="DejaVu Sans Mono"/>
   <w:sz w:val="19"/><w:szCs w:val="19"/></w:rPr></w:style>
 <w:style w:type="paragraph" w:styleId="Caption"><w:name w:val="Caption"/><w:basedOn w:val="Normal"/>
  <w:pPr><w:spacing w:before="40" w:after="120"/><w:jc w:val="center"/></w:pPr>
  <w:rPr><w:color w:val="595959"/><w:sz w:val="17"/><w:szCs w:val="17"/></w:rPr></w:style>
</w:styles>
"""


def _esc(text: str) -> str:
    return (text.replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&quot;"))


class _Docx:
    """Тело документа, связи, нумерация и изображения."""

    def __init__(self):
        self.body: list[str] = []
        self.numberings: list[str] = []
        self.relations: list[str] = []  # rId10+ — изображения, rId100+ — ссылки
        self.media: list[tuple[str, bytes]] = []
        self.abstract_count = 0
        self.image_count = 0

    # -- инфраструктура ----------------------------------------------
    def _relation(self, target: str, kind: str, external: bool = False) -> str:
        if kind == "image":
            rid = f"rId{10 + len([r for r in self.relations if 'image' in r])}"
        else:
            rid = f"rId{100 + len([r for r in self.relations if 'hyperlink' in r])}"
        mode = ' TargetMode="External"' if external else ""
        self.relations.append(
            f'<Relationship Id="{rid}" Type="http://schemas.openxmlformats.org/'
            f'officeDocument/2006/relationships/{kind}" Target="{_esc(target)}"{mode}/>'
        )
        return rid

    def _new_list(self, ordered: bool, start: int) -> int:
        self.abstract_count += 1
        levels = []
        for level in range(3):
            if ordered:
                fmt = ("decimal", "lowerLetter", "lowerRoman")[level]
                text = f"%{level + 1}."
            else:
                fmt, text = "bullet", ("•", "◦", "▪")[level]
            levels.append(
                f'<w:lvl w:ilvl="{level}"><w:start w:val="1"/><w:numFmt w:val="{fmt}"/>'
                f'<w:lvlText w:val="{text}"/><w:lvlJc w:val="left"/>'
                f'<w:pPr><w:ind w:left="{567 * (level + 1) + 284}" w:hanging="284"/></w:pPr>'
                f"</w:lvl>"
            )
        self.numberings.append(
            f'<w:abstractNum w:abstractNumId="{self.abstract_count}">'
            f'<w:multiLevelType w:val="hybridMultilevel"/>{"".join(levels)}</w:abstractNum>'
        )
        override = ""
        if start > 1:
            override = (f'<w:lvlOverride w:ilvl="0">'
                        f'<w:startOverride w:val="{start}"/></w:lvlOverride>')
        self.numberings.append(
            f'<w:num w:numId="{self.abstract_count}">'
            f'<w:abstractNumId w:val="{self.abstract_count}"/>{override}</w:num>'
        )
        return self.abstract_count

    # -- строки и абзацы ----------------------------------------------
    def _run(self, text: str, *, bold: bool = False, italic: bool = False,
             mono: bool = False, link: bool = False) -> str:
        props = []
        if bold:
            props.append("<w:b/>")
        if italic:
            props.append("<w:i/>")
        if mono:
            props.append('<w:rFonts w:ascii="DejaVu Sans Mono" w:hAnsi="DejaVu Sans Mono"/>')
        if link:
            props.append('<w:color w:val="1155CC"/><w:u w:val="single"/>')
        rpr = f"<w:rPr>{''.join(props)}</w:rPr>" if props else ""
        return f'<w:r>{rpr}<w:t xml:space="preserve">{_esc(text)}</w:t></w:r>'

    def _runs(self, inlines: list, *, bold: bool = False, italic: bool = False,
              mono: bool = False, markers: list[str] | None = None) -> str:
        parts = []
        for node in inlines:
            if isinstance(node, md.Text):
                parts.append(self._run(node.text, bold=bold, italic=italic, mono=mono))
            elif isinstance(node, md.CodeSpan):
                parts.append(self._run(node.text, mono=True))
            elif isinstance(node, md.Strong):
                parts.append(self._runs(node.children, bold=True, italic=italic,
                                        mono=mono, markers=markers))
            elif isinstance(node, md.Em):
                parts.append(self._runs(node.children, bold=bold, italic=True,
                                        mono=mono, markers=markers))
            elif isinstance(node, md.Link):
                rid = self._relation(node.url, "hyperlink", external=True)
                inner = self._runs(node.children, bold=bold, italic=italic,
                                   mono=mono, markers=markers)
                parts.append(f'<w:hyperlink r:id="{rid}">{inner}</w:hyperlink>')
            elif isinstance(node, md.Marker) and markers is not None:
                markers.append(node.name)
        return "".join(parts)

    def _paragraph(self, inlines: list, ppr: str = "", **run_flags):
        markers: list[str] = []
        runs = self._runs(inlines, markers=markers, **run_flags)
        self.body.append(f"<w:p>{ppr}{runs}</w:p>")
        for name in markers:
            self._image(name, self._current_images or {})

    # -- блоки --------------------------------------------------------
    def title_page(self, title: str, subtitle: str):
        self.body.append(
            f'<w:p><w:pPr><w:pStyle w:val="Title"/></w:pPr>'
            f"<w:r><w:t xml:space=\"preserve\">{_esc(title)}</w:t></w:r></w:p>"
        )
        if subtitle:
            for line in subtitle.split("\n"):
                self.body.append(
                    f'<w:p><w:pPr><w:pStyle w:val="Subtitle"/></w:pPr>'
                    f'<w:r><w:t xml:space="preserve">{_esc(line)}</w:t></w:r></w:p>'
                )

    def heading(self, inlines, level: int):
        style = f"Heading{min(level, 4)}"
        runs = self._runs(inlines)
        self.body.append(
            f'<w:p><w:pPr><w:pStyle w:val="{style}"/></w:pPr>{runs}</w:p>'
        )

    def meta_line(self, text: str):
        self.body.append(
            f'<w:p><w:pPr><w:pStyle w:val="Meta"/></w:pPr>'
            f'<w:r><w:t xml:space="preserve">{_esc(text)}</w:t></w:r></w:p>'
        )

    def quote(self, items: list):
        for block in items:
            if isinstance(block, md.Paragraph):
                ppr = ('<w:pPr><w:ind w:left="567"/>'
                       '<w:shd w:val="clear" w:fill="F7F7F7"/></w:pPr>')
                self._paragraph(block.inlines, ppr)
            else:
                self.render_block(block)

    def code(self, block: md.CodeBlock):
        for line in (block.text.split("\n") or [""]):
            self.body.append(
                f'<w:p><w:pPr><w:pStyle w:val="Code"/></w:pPr>'
                f'<w:r><w:t xml:space="preserve">{_esc(line)}</w:t></w:r></w:p>'
            )
        self.body.append("<w:p/>")

    def rule(self):
        self.body.append(
            "<w:p><w:pPr><w:pBdr>"
            '<w:bottom w:val="single" w:sz="6" w:space="1" w:color="999999"/>'
            "</w:pBdr></w:pPr></w:p>"
        )

    def list_block(self, block: md.ListBlock, depth: int = 0):
        num_id = self._new_list(block.ordered, block.start)
        for item in block.items:
            for sub in item:
                if isinstance(sub, md.Paragraph):
                    ppr = (
                        f"<w:pPr><w:numPr><w:ilvl w:val=\"{min(depth, 2)}\"/>"
                        f'<w:numId w:val="{num_id}"/></w:numPr></w:pPr>'
                    )
                    self._paragraph(sub.inlines, ppr)
                elif isinstance(sub, md.ListBlock):
                    self.list_block(sub, depth + 1)
                else:
                    self.render_block(sub)

    def table(self, block: md.Table):
        if not block.rows:
            return
        columns = len(block.rows[0])
        weights = [
            max(len(md.plain_text(row[column])) if column < len(row) else 0
                for row in block.rows)
            for column in range(columns)
        ]
        widths = [max(6, weight) for weight in weights]
        scale = CONTENT_W_TWIPS / sum(widths)
        widths = [max(800, int(width * scale)) for width in widths]
        borders = "<w:tblBorders>" + "".join(
            f'<w:{side} w:val="single" w:sz="4" w:space="0" w:color="999999"/>'
            for side in ("top", "left", "bottom", "right", "insideH", "insideV")
        ) + "</w:tblBorders>"
        rows_xml = []
        for number, row in enumerate(block.rows):
            header = number == 0
            cells = []
            for column in range(columns):
                inlines = row[column] if column < len(row) else []
                runs = self._runs(inlines, bold=header)
                shd = '<w:shd w:val="clear" w:fill="EFEFEF"/>' if header else ""
                cells.append(
                    f'<w:tc><w:tcPr><w:tcW w:w="{widths[column]}" w:type="dxa"/>{shd}</w:tcPr>'
                    f'<w:p><w:pPr><w:spacing w:after="40"/></w:pPr>{runs}</w:p></w:tc>'
                )
            rows_xml.append(f"<w:tr>{''.join(cells)}</w:tr>")
        grid = "".join(f'<w:gridCol w:w="{width}"/>' for width in widths)
        self.body.append(
            f'<w:tbl><w:tblPr><w:tblW w:w="{sum(widths)}" w:type="dxa"/>{borders}</w:tblPr>'
            f"<w:tblGrid>{grid}</w:tblGrid>{''.join(rows_xml)}</w:tbl>"
        )
        self.body.append("<w:p/>")

    def _image(self, name: str, images: dict):
        entry = images.get(name)
        if entry is not None:
            caption, data = entry
            info = image_info(data)
        else:
            info = None
        if entry is None or info is None:
            self.body.append(
                '<w:p><w:pPr><w:ind w:left="284"/></w:pPr><w:r><w:rPr>'
                '<w:color w:val="595959"/></w:rPr>'
                f'<w:t xml:space="preserve">[Скриншот {_esc(name)} еще не добавлен]'
                "</w:t></w:r></w:p>"
            )
            return
        caption, data = entry
        self.image_count += 1
        media_name = f"image{self.image_count}.{info['kind']}"
        self.media.append((media_name, data))
        rid = self._relation(f"media/{media_name}", "image")
        width = int(info["width"] * PX_TO_EMU)
        height = int(info["height"] * PX_TO_EMU)
        if width > CONTENT_W_EMU:
            height = int(height * CONTENT_W_EMU / width)
            width = CONTENT_W_EMU
        drawing = (
            f'<w:drawing><wp:inline distT="0" distB="0" distL="0" distR="0">'
            f'<wp:extent cx="{width}" cy="{height}"/>'
            f'<wp:docPr id="{self.image_count}" name="{media_name}"/>'
            f"<a:graphic><a:graphicData "
            f'uri="http://schemas.openxmlformats.org/drawingml/2006/picture"><pic:pic>'
            f"<pic:nvPicPr><pic:cNvPr id=\"{self.image_count}\" name=\"{media_name}\"/>"
            f"<pic:cNvPicPr/></pic:nvPicPr><pic:blipFill>"
            f'<a:blip r:embed="{rid}"/><a:stretch><a:fillRect/></a:stretch></pic:blipFill>'
            f'<pic:spPr><a:xfrm><a:off x="0" y="0"/>'
            f'<a:ext cx="{width}" cy="{height}"/></a:xfrm>'
            f'<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></pic:spPr>'
            f"</pic:pic></a:graphicData></a:graphic></wp:inline></w:drawing>"
        )
        self.body.append(
            f'<w:p><w:pPr><w:jc w:val="center"/></w:pPr><w:r>{drawing}</w:r></w:p>'
        )
        if caption:
            self.body.append(
                f'<w:p><w:pPr><w:pStyle w:val="Caption"/></w:pPr>'
                f'<w:r><w:t xml:space="preserve">{_esc(caption)}</w:t></w:r></w:p>'
            )

    def page_break(self):
        self.body.append("<w:p><w:r><w:br w:type=\"page\"/></w:r></w:p>")

    def render_block(self, block):
        if isinstance(block, md.Heading):
            self.heading(block.inlines, block.level)
        elif isinstance(block, md.Paragraph):
            self._paragraph(block.inlines)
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

    # -- пакет --------------------------------------------------------
    def finish(self) -> bytes:
        sect = (
            '<w:sectPr><w:pgSz w:w="11906" w:h="16838"/>'
            '<w:pgMar w:top="1134" w:right="1134" w:bottom="1134" w:left="1134" '
            'w:header="708" w:footer="708" w:gutter="0"/><w:cols w:space="708"/></w:sectPr>'
        )
        document = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            f'<w:document xmlns:w="{_W}" xmlns:r="{_R}" xmlns:wp="{_WP}" '
            f'xmlns:a="{_A}" xmlns:pic="{_PIC}"><w:body>'
            f"{''.join(self.body)}{sect}</w:body></w:document>"
        )
        numbering = (
            f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            f'<w:numbering xmlns:w="{_W}">{"".join(self.numberings)}</w:numbering>'
        )
        defaults = (
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Default Extension="png" ContentType="image/png"/>'
            '<Default Extension="jpeg" ContentType="image/jpeg"/>'
            '<Default Extension="bmp" ContentType="image/bmp"/>'
        )
        overrides = (
            '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
            '<Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>'
            '<Override PartName="/word/numbering.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.numbering+xml"/>'
        )
        content_types = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            f"<Types xmlns=\"http://schemas.openxmlformats.org/package/2006/content-types\">"
            f"{defaults}{overrides}</Types>"
        )
        root_rels = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
            'Target="word/document.xml"/></Relationships>'
        )
        document_rels = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" '
            'Target="styles.xml"/>'
            '<Relationship Id="rId2" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/numbering" '
            'Target="numbering.xml"/>'
            f"{''.join(self.relations)}</Relationships>"
        )
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as package:
            package.writestr("[Content_Types].xml", content_types)
            package.writestr("_rels/.rels", root_rels)
            package.writestr("word/document.xml", document)
            package.writestr("word/styles.xml", _STYLES)
            package.writestr("word/numbering.xml", numbering)
            package.writestr("word/_rels/document.xml.rels", document_rels)
            for name, data in self.media:
                package.writestr(f"word/media/{name}", data)
        return buffer.getvalue()


def build_docx(documents: list[dict]) -> bytes:
    """Собрать DOCX из последовательности документов (как build_pdf)."""
    docx = _Docx()
    for index, item in enumerate(documents):
        if index:
            docx.page_break()
        if item.get("title_page"):
            docx.title_page(item["title"], item.get("subtitle", ""))
            continue
        if item.get("title"):
            docx.heading(
                md.parse_inlines(item["title"]), 1)
        if item.get("subtitle"):
            docx.meta_line(item["subtitle"])
        docx.render(item["blocks"], item.get("images") or {})
    return docx.finish()


__all__ = ["build_docx"]
