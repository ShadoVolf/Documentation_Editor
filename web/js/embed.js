// embed.js — встраиваемая страница документации одной программы (шаг 10.2).
//
// Адрес: /embed.html?program=ID&kind=user|tech&doc=ID. Только чтение:
// дерево разделов и статья программы без панели инструментов редактора;
// ссылка «Открыть в редакторе» ведёт в полный интерфейс. Параметр doc
// не обязателен — без него открывается первая статья списка.

import { api } from "./api.js";
import { renderArticle, renderEmpty } from "./viewer.js";
import { renderTree } from "./tree.js";

const params = new URLSearchParams(location.search);
const programId = Number(params.get("program")) || 0;
const kind = params.get("kind") === "tech" ? "tech" : "user";
let docId = Number(params.get("doc")) || null;

const elements = {
  title: document.getElementById("embed-title"),
  openLink: document.getElementById("embed-open"),
  tree: document.getElementById("embed-tree"),
  view: document.getElementById("embed-view"),
};

let docs = [];

boot();

async function boot() {
  if (!programId) {
    elements.title.textContent = "Программа не выбрана";
    renderEmpty(elements.view, "Программа не указана: откройте страницу из DashBoard.");
    return;
  }
  try {
    const program = await api.get(`/api/programs/${programId}`);
    elements.title.textContent = program.Name;
    const data = await api.docs({ programId, kind });
    docs = data.docs;
    renderTree(elements.tree, docs, {
      selectedId: docId,
      onSelect: (doc) => open(doc.ID),
    });
    if (docId && docs.some((doc) => doc.ID === docId)) {
      await open(docId);
    } else if (docs.length) {
      await open(docs[0].ID);
    } else {
      renderEmpty(elements.view, "У этой программы ещё нет документации.");
    }
  } catch (error) {
    renderEmpty(elements.view, error.message);
  }
}

async function open(id) {
  docId = id;
  const card = await api.doc(id);
  renderArticle(elements.view, card);
  elements.openLink.href = `/#program=${programId}&kind=${kind}&doc=${id}`;
  // дерево перерисовывается с отметкой выбранной статьи
  renderTree(elements.tree, docs, {
    selectedId: id,
    onSelect: (doc) => open(doc.ID),
  });
}
