"""Генератор статического сайта (шаг 9.2).

Архив ZIP: оглавление с программами, страница каждой программы с
оглавлением по видам и разделам, страница на статью, изображения,
стили и страница поиска. Сайт работает из архива без сервера: ссылки
относительные, индекс поиска подключается сценарием (не fetch).
"""
from __future__ import annotations

import io
import re
import zipfile

from app.services import markdown as md
from app.services.export.media import image_kind

KIND_TITLES = {"user": "Пользовательская", "tech": "Техническая"}

_CSS = """
:root { color-scheme: light; }
* { box-sizing: border-box; }
body { margin: 0; font-family: "Segoe UI", system-ui, sans-serif; color: #1c1c1c;
  line-height: 1.55; background: #fcfcfc; }
main { max-width: 900px; margin: 0 auto; padding: 24px 18px 60px; }
a { color: #1155cc; }
h1 { font-size: 1.6rem; margin: 1.2rem 0 .8rem; }
h2 { font-size: 1.25rem; margin: 1.4rem 0 .5rem; border-bottom: 1px solid #ddd; padding-bottom: .2rem; }
h3 { font-size: 1.08rem; margin: 1.1rem 0 .4rem; }
h4, h5, h6 { font-size: 1rem; margin: .9rem 0 .3rem; }
code { font-family: "DejaVu Sans Mono", monospace; background: #f0f0f0; padding: 0 4px; }
pre { background: #f4f4f4; border: 1px solid #e2e2e2; padding: 10px; overflow-x: auto; }
pre code { background: none; padding: 0; }
blockquote { margin: .8rem 0; padding: .4rem .9rem; border-left: 4px solid #bbb;
  background: #f6f6f6; color: #333; }
table { border-collapse: collapse; width: 100%; margin: .8rem 0; }
th, td { border: 1px solid #bbb; padding: 6px 9px; text-align: left; vertical-align: top; }
th { background: #efefef; }
figure { margin: .9rem 0; text-align: center; }
figure img { max-width: 100%; height: auto; }
figcaption { color: #666; font-size: .85rem; margin-top: .3rem; }
hr { border: none; border-top: 1px solid #ccc; margin: 1.4rem 0; }
.meta { color: #666; font-size: .9rem; }
.toc { list-style: none; padding-left: 0; }
.toc ul { list-style: none; padding-left: 1.2rem; }
.missing { color: #a05a00; }
.search-box { width: 100%; font-size: 1rem; padding: 8px 10px; margin: 10px 0 18px; }
@media (max-width: 640px) { main { padding: 16px 12px 48px; } th, td { padding: 4px 6px; } }
"""


def _esc(text: str) -> str:
    return (text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;"))


def _inline_html(inlines: list, images: dict[str, str] | None = None) -> str:
    parts = []
    for node in inlines:
        if isinstance(node, md.Text):
            parts.append(_esc(node.text))
        elif isinstance(node, md.CodeSpan):
            parts.append(f"<code>{_esc(node.text)}</code>")
        elif isinstance(node, md.Strong):
            parts.append(f"<strong>{_inline_html(node.children, images)}</strong>")
        elif isinstance(node, md.Em):
            parts.append(f"<em>{_inline_html(node.children, images)}</em>")
        elif isinstance(node, md.Link):
            url = node.url if re.match(r"^(https?://|mailto:|#|/)", node.url) else "#"
            parts.append(f'<a href="{_esc(url)}">{_inline_html(node.children, images)}</a>')
        elif isinstance(node, md.Marker) and images is not None and node.name in images:
            parts.append(f'<img src="{_esc(images[node.name])}" alt="{_esc(node.name)}">')
        elif isinstance(node, md.Marker):
            parts.append(f'<span class="missing">[Скриншот {_esc(node.name)} '
                         "еще не добавлен]</span>")
    return "".join(parts)


def _blocks_html(blocks: list, images: dict[str, str] | None = None) -> str:
    out = []
    for block in blocks:
        if isinstance(block, md.Heading):
            out.append(f"<h{block.level}>{_inline_html(block.inlines, images)}</h{block.level}>")
        elif isinstance(block, md.Paragraph):
            out.append(f"<p>{_inline_html(block.inlines, images)}</p>")
        elif isinstance(block, md.Quote):
            out.append(f"<blockquote>{_blocks_html(block.items, images)}</blockquote>")
        elif isinstance(block, md.CodeBlock):
            out.append(f"<pre><code>{_esc(block.text)}</code></pre>")
        elif isinstance(block, md.ListBlock):
            tag = "ol" if block.ordered else "ul"
            items = "".join(
                f"<li>{_blocks_html(item, images)}</li>" for item in block.items
            )
            out.append(f"<{tag}>{items}</{tag}>")
        elif isinstance(block, md.Table):
            rows = []
            for number, row in enumerate(block.rows):
                tag = "th" if number == 0 else "td"
                cells = "".join(
                    f"<{tag}>{_inline_html(cell, images)}</{tag}" for cell in row
                )
                rows.append(f"<tr>{cells}</tr>")
            out.append(f"<table>{''.join(rows)}</table>")
        elif isinstance(block, md.Rule):
            out.append("<hr>")
        elif isinstance(block, md.Image):
            name = block.name
            if images and name in images:
                out.append(f'<figure><img src="{_esc(images[name])}" '
                           f'alt="{_esc(name)}"></figure>')
            else:
                out.append(f'<p class="missing">[Скриншот {_esc(name)} еще не добавлен]</p>')
    return "".join(out)


def _page(title: str, body: str, back: str = "index.html") -> str:
    return f"""<!DOCTYPE html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{_esc(title)}</title>
<link rel="stylesheet" href="css/site.css">
</head>
<body>
<main>
<nav class="meta"><a href="{back}">К оглавлению</a></nav>
{body}
</main>
</body>
</html>
"""


def _figure_images(doc: dict) -> tuple[dict[str, str], list[tuple[str, bytes]]]:
    """Адреса изображений статьи и файлы для записи в архив."""
    links: dict[str, str] = {}
    files: list[tuple[str, bytes]] = []
    for name, entry in (doc.get("images") or {}).items():
        caption, data = entry
        kind = image_kind(data)
        if kind is None:
            continue
        safe = re.sub(r"\W", "_", name, flags=re.UNICODE)
        path = f"img/doc{doc['ID']}-{safe}.{kind}"
        links[name] = path
        files.append((path, data))
    return links, files


def build_site(sections: list[dict], site_title: str = "Документация") -> bytes:
    """Собрать ZIP статического сайта (шаг 9.2).

    sections: [{"program": {"id", "name", "file", "note"} | None,
                "docs": [{"ID", "Title", "Section", "Kind", "Content",
                          "images": {имя: (подпись, данные)}}]}].
    """
    pages: list[tuple[str, str]] = []      # имя файла → HTML
    files: list[tuple[str, bytes]] = []     # прочие файлы (стили, изображения)
    index: list[dict] = []                  # записи поиска

    for section in sections:
        program = section.get("program")
        docs = section["docs"]
        program_name = program["name"] if program else "Статьи"
        program_file = f"program-{program['id']}.html" if program else None

        # страница программы: оглавление по видам и разделам
        if program_file:
            entries = []
            by_kind: dict[tuple[str, str], list[dict]] = {}
            for doc in docs:
                by_kind.setdefault((doc["Kind"], doc["Section"]), []).append(doc)
            for (kind, section_name), group in sorted(
                    by_kind.items(), key=lambda item: (item[0][0], item[0][1])):
                entries.append(
                    f"<h2>{KIND_TITLES.get(kind, kind)} — {_esc(section_name)}</h2>")
                entries.append('<ul class="toc">')
                for doc in group:
                    entries.append(
                        f'<li><a href="doc-{doc["ID"]}.html">{_esc(doc["Title"])}</a></li>')
                entries.append("</ul>")
            note = f"<p class=\"meta\">{_esc(program.get('note') or '')}</p>" if program.get("note") else ""
            body = (f"<h1>{_esc(program['name'])}</h1>"
                    f"<p class=\"meta\">{_esc(program.get('file') or '')}</p>{note}"
                    f"{''.join(entries)}")
            pages.append((program_file, _page(program["name"], body)))

        # страницы статей
        for doc in docs:
            links, image_files = _figure_images(doc)
            files.extend(image_files)
            blocks = md.parse(doc["Content"] or "")
            meta = [program_name, doc["Section"], KIND_TITLES.get(doc["Kind"], doc["Kind"])]
            body = (f"<h1>{_esc(doc['Title'])}</h1>"
                    f"<p class=\"meta\">{_esc(' • '.join(part for part in meta if part))}</p>"
                    f"{_blocks_html(blocks, links)}")
            back = program_file or "index.html"
            pages.append((f"doc-{doc['ID']}.html", _page(doc["Title"], body, back)))
            text = md.plain_blocks_text(md.parse(doc["Content"] or ""))
            index.append({
                "t": doc["Title"], "u": f"doc-{doc['ID']}.html",
                "c": f"{program_name} • {doc['Section']}", "x": text[:20000],
            })

    # главная страница
    items = []
    for section in sections:
        program = section.get("program")
        if program is None:
            continue
        counts = {}
        for doc in section["docs"]:
            counts[doc["Kind"]] = counts.get(doc["Kind"], 0) + 1
        kinds = ", ".join(
            f"{KIND_TITLES.get(kind, kind)}: {count}" for kind, count in sorted(counts.items())
        )
        note = f" — {_esc(program['note'])}" if program.get("note") else ""
        items.append(
            f'<li><a href="program-{program["id"]}.html">{_esc(program["name"])}</a>'
            f"<span class=\"meta\">{_esc(program.get('file') or '')}{note}. "
            f"{kinds}</span></li>"
        )
    body = (f"<h1>{_esc(site_title)}</h1><p>Экспорт редактора документации "
            f"<a href=\"search.html\">поиск по сайту</a></p><ul class=\"toc\">"
            f"{''.join(items)}</ul>")
    pages.append(("index.html", _page(site_title, body, "index.html")))

    # страница поиска: индекс подключается сценарием, работает из архива
    search = f"""<!DOCTYPE html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Поиск — {_esc(site_title)}</title>
<link rel="stylesheet" href="css/site.css">
</head>
<body>
<main>
<nav class="meta"><a href="index.html">К оглавлению</a></nav>
<h1>Поиск по документации</h1>
<input type="search" id="q" class="search-box" placeholder="Что искать" autofocus>
<ul class="toc" id="results"></ul>
<script src="search-index.js"></script>
<script>
var input = document.getElementById("q");
var results = document.getElementById("results");
function render() {{
  var query = input.value.trim().toLowerCase();
  results.replaceChildren();
  var found = 0;
  for (var i = 0; i < SITE_INDEX.length && found < 200; i++) {{
    var entry = SITE_INDEX[i];
    if (!query || entry.t.toLowerCase().indexOf(query) >= 0 ||
        entry.x.toLowerCase().indexOf(query) >= 0) {{
      var li = document.createElement("li");
      var link = document.createElement("a");
      link.href = entry.u;
      link.textContent = entry.t;
      li.appendChild(link);
      var meta = document.createElement("div");
      meta.className = "meta";
      meta.textContent = entry.c;
      li.appendChild(meta);
      results.appendChild(li);
      found++;
    }}
  }}
  if (!found) {{
    var empty = document.createElement("li");
    empty.textContent = "Ничего не найдено";
    results.appendChild(empty);
  }}
}}
input.addEventListener("input", render);
render();
</script>
</main>
</body>
</html>
"""
    pages.append(("search.html", search))
    entries = ",\n".join(
        "{" + ", ".join(
            f"{key}: {json_value(value)}" for key, value in entry.items()
        ) + "}"
        for entry in index
    )
    pages.append(("search-index.js", f"var SITE_INDEX = [\n{entries}\n];\n"))
    files.append(("css/site.css", _CSS.encode("utf-8")))

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as package:
        for name, html in pages:
            package.writestr(name, html.encode("utf-8"))
        for name, data in files:
            package.writestr(name, data)
    return buffer.getvalue()


def json_value(value: str) -> str:
    """Строка в записи JSON: без модуля json, чтобы индекс читался и как JS."""
    escaped = (value.replace("\\", "\\\\").replace('"', '\\"')
               .replace("\n", "\\n").replace("\r", "").replace("\t", " ")
               .replace("</", "<\\/"))
    return f'"{escaped}"'


__all__ = ["build_site"]
