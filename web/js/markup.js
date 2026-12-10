// markup.js — отображение текста статьи (раздел 5.4 плана).
//
// Разметка модуля Documentation: заголовки #, ##, ###, списки, заметки
// «> », блоки кода в тройных обратных кавычках, маркеры [[img:имя]],
// пустая строка — вертикальный отступ. Для остального Markdown
// (таблицы, ссылки, вложенные списки — статьи из GitHub) используется
// локальная копия markdown-it; итоговый HTML очищается DOMPurify.
//
// Изображения: ширина не более 900 px, подпись под изображением; если
// изображение с указанным именем не загружено — текст
// «[Скриншот имя еще не добавлен]»; ошибка загрузки — сообщение.

const MARKER_RE = /\[\[img:([^\s\]]+)\]\]/g;

/** Экземпляр markdown-it: исходный HTML в статьях не исполняется. */
const md = window.markdownit({ html: false, breaks: false, linkify: false });

/**
 * Отрисовать текст статьи в контейнер.
 *
 * content — текст статьи; images — список {Placeholder, Caption, ...}
 * (может быть пустым или null, тогда все маркеры считаются отсутствующими);
 * docId — идентификатор статьи для адресов изображений.
 * Возвращает готовый элемент div.article__content.
 */
export function renderMarkdown(content, { docId = null, images = null } = {}) {
  const known = new Map();
  for (const image of images || []) known.set(image.Placeholder, image);

  const container = document.createElement("div");
  container.className = "article__content";
  const html = md.render(content || "");
  container.innerHTML = window.DOMPurify.sanitize(html, {
    FORBID_TAGS: ["script", "style", "iframe", "object", "embed", "form"],
    FORBID_ATTR: ["onerror", "onload", "onclick", "onmouseover"],
  });

  replaceMarkers(container, known, docId);
  return container;
}

/** Заменить маркеры [[img:...]] на изображения или заглушки. */
function replaceMarkers(root, known, docId) {
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
  const targets = [];
  while (walker.nextNode()) {
    if (MARKER_RE.test(walker.currentNode.nodeValue)) targets.push(walker.currentNode);
    MARKER_RE.lastIndex = 0;
  }
  for (const node of targets) {
    const parts = [];
    let lastIndex = 0;
    let match;
    MARKER_RE.lastIndex = 0;
    while ((match = MARKER_RE.exec(node.nodeValue)) !== null) {
      if (match.index > lastIndex) {
        parts.push(document.createTextNode(node.nodeValue.slice(lastIndex, match.index)));
      }
      parts.push(buildFigure(match[1], known, docId));
      lastIndex = match.index + match[0].length;
    }
    if (lastIndex < node.nodeValue.length) {
      parts.push(document.createTextNode(node.nodeValue.slice(lastIndex)));
    }
    node.replaceWith(...parts);
  }
}

/** Элемент изображения по маркеру: картинка, заглушка или ошибка. */
function buildFigure(name, known, docId) {
  const figure = document.createElement("figure");
  figure.className = "article__figure";

  const image = known.get(name);
  if (!image || docId === null) {
    const missing = document.createElement("span");
    missing.className = "missing";
    missing.textContent = `[Скриншот ${name} еще не добавлен]`;
    figure.appendChild(missing);
    return figure;
  }

  const img = document.createElement("img");
  img.src = `/api/docs/${docId}/images/${encodeURIComponent(name)}`;
  img.alt = image.Caption || name;
  const error = document.createElement("span");
  error.className = "load-error";
  error.textContent = `Не удалось загрузить изображение «${name}» с сервера.`;
  img.addEventListener("error", () => figure.replaceChild(error, img));
  figure.appendChild(img);

  const caption = document.createElement("span");
  caption.className = "caption";
  caption.textContent = image.Caption || name;
  figure.appendChild(caption);
  return figure;
}
