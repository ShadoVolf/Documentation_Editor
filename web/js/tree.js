// tree.js — дерево разделов со статьями (шаг 3.2).
//
// Разделы — раскрывающиеся узлы, открытые по умолчанию; имя раздела
// выделено цветом, полужирным шрифтом 18 px и мягким фоном. Статьи
// без заголовка показываются как «(без названия)». Состояние раскрытых
// разделов сохраняется при обновлении дерева (поиск, «Обновить»):
// разделы, которые пользователь не сворачивал, остаются открытыми.

/** Свёрнутые разделы (имена); всё прочее открыто по умолчанию. */
const collapsedSections = new Set();

/**
 * Отрисовать дерево статей.
 *
 * docs — ответ GET /api/docs (массив статей); selectedId — выбранная
 * статья; onSelect(doc) вызывается при щелчке по статье.
 * Возвращает число статей (для строки состояния).
 */
export function renderTree(treePane, docs, { selectedId, onSelect }) {
  treePane.replaceChildren();

  if (!docs.length) {
    treePane.appendChild(el("div", { class: "tree-empty", text: "(нет статей)" }));
    return 0;
  }

  // Группировка по разделам; статьи внутри — по порядку и названию.
  const sections = new Map();
  for (const doc of docs) {
    if (!sections.has(doc.Section)) sections.set(doc.Section, []);
    sections.get(doc.Section).push(doc);
  }
  const sorted = [...sections.entries()].sort((a, b) => a[0].localeCompare(b[0], "ru"));

  for (const [section, articles] of sorted) {
    articles.sort((a, b) => (a.SortOrder - b.SortOrder) || a.Title.localeCompare(b.Title, "ru"));
    treePane.appendChild(buildSection(section, articles, selectedId, onSelect));
  }
  return docs.length;
}

function el(tag, attrs = {}, children = []) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (key === "class") node.className = value;
    else if (key === "text") node.textContent = value;
  }
  node.append(...[children].flat().filter(Boolean));
  return node;
}

function buildSection(section, articles, selectedId, onSelect) {
  const wrap = el("div", { class: "tree-section" });

  const expanded = !collapsedSections.has(section);

  const header = el("button", { class: "tree-section__header" + (expanded ? " active" : "") });
  header.type = "button";
  header.setAttribute("aria-expanded", String(expanded));

  const marker = el("span", { class: "tree-section__marker", text: expanded ? "▾" : "▸" });
  const title = el("span", { class: "tree-section__title", text: section });
  header.append(marker, title);

  const list = el("div", { class: "tree-section__list" });
  list.hidden = !expanded;

  header.addEventListener("click", () => {
    const nowOpen = list.hidden;
    list.hidden = !nowOpen;
    marker.textContent = nowOpen ? "▾" : "▸";
    header.classList.toggle("active", nowOpen);
    header.setAttribute("aria-expanded", String(nowOpen));
    if (nowOpen) collapsedSections.delete(section);
    else collapsedSections.add(section);
  });

  for (const doc of articles) {
    const item = el("button", {
      class: "tree-article" + (doc.ID === selectedId ? " selected" : ""),
      text: doc.Title || "(без названия)",
    });
    item.type = "button";
    item.addEventListener("click", () => onSelect(doc));
    list.appendChild(item);
  }

  wrap.append(header, list);
  return wrap;
}
