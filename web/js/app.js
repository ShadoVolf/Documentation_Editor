// app.js — главный модуль интерфейса (шаг 3.1 и связывание шагов 3.2–3.7).
//
// Макет по разделу 5.1 плана: панель инструментов, строка состояния,
// дерево разделов слева (320 px), область просмотра справа. Выбранная
// программа и вид документации сохраняются в адресе страницы и
// восстанавливаются при перезагрузке (#program=1&kind=user&doc=5).
// При ширине окна менее 900 px дерево скрывается в выдвижную панель.

import { api } from "./api.js";
import { el } from "./dom.js";
import { openEditor } from "./editor.js";
import { openHistory } from "./history.js";
import { renderTree } from "./tree.js";
import { renderArticle, renderEmpty } from "./viewer.js";

const state = {
  programs: [],
  programId: null,   // null — все программы; 0 — общие статьи; >0 — программа
  kind: "user",
  query: "",
  docs: [],
  card: null,        // открытая статья
};

const elements = {
  programPicker: document.getElementById("program-picker"),
  programButton: document.getElementById("program-button"),
  programName: document.getElementById("program-name"),
  programPanel: document.getElementById("program-panel"),
  programSearch: document.getElementById("program-search"),
  programOptions: document.getElementById("program-options"),
  kindSwitch: document.getElementById("kind-switch"),
  searchInput: document.getElementById("search-input"),
  refreshButton: document.getElementById("refresh-button"),
  editButton: document.getElementById("edit-button"),
  newButton: document.getElementById("new-button"),
  historyButton: document.getElementById("history-button"),
  docCount: document.getElementById("doc-count"),
  dbState: document.getElementById("db-state"),
  statusError: document.getElementById("status-error"),
  treePane: document.getElementById("tree-pane"),
  viewPane: document.getElementById("view-pane"),
  treeToggle: document.getElementById("tree-toggle"),
};

// ----------------------------------------------------------------------
// Адрес страницы: программа, вид документации и открытая статья
// ----------------------------------------------------------------------
function readLocation() {
  const params = new URLSearchParams(location.hash.slice(1));
  const program = params.get("program");
  const kind = params.get("kind");
  const doc = params.get("doc");
  state.programId = program === null ? null : Number.parseInt(program, 10);
  state.kind = kind === "tech" ? "tech" : "user";
  return doc ? Number.parseInt(doc, 10) : null;
}

function writeLocation() {
  const params = new URLSearchParams();
  if (state.programId !== null) params.set("program", String(state.programId));
  params.set("kind", state.kind);
  if (state.card) params.set("doc", String(state.card.ID));
  const suffix = params.toString();
  const next = suffix ? `#${suffix}` : location.pathname;
  if (next !== location.hash) history.replaceState(null, "", next);
}

// ----------------------------------------------------------------------
// Загрузка данных
// ----------------------------------------------------------------------
async function loadPrograms() {
  state.programs = await api.programs();
  renderProgramPicker();
}

async function loadTree({ keepSelection = true } = {}) {
  const loading = el("div", { class: "tree-loading", text: "Загрузка…" });
  elements.treePane.replaceChildren(loading);
  try {
    const { docs } = await api.docs({
      programId: state.programId === null ? undefined : state.programId,
      kind: state.kind,
      q: state.query || undefined,
    });
    state.docs = docs;
  } catch (error) {
    state.docs = [];
    showStatusError(error.message);
    return;
  }
  const count = renderTree(elements.treePane, state.docs, {
    selectedId: state.card && keepSelection ? state.card.ID : null,
    onSelect: (doc) => openDoc(doc.ID),
  });
  elements.docCount.textContent = `Статей: ${count}`;

  // При пустой области просмотра открывается первая статья списка.
  if (!state.card && state.docs.length) {
    await openDoc(state.docs[0].ID, { silent: true });
    markSelected(state.docs[0].ID);
  }
}

async function openDoc(docId, { silent = false } = {}) {
  try {
    state.card = await api.doc(docId);
  } catch (error) {
    state.card = null;
    renderEmpty(elements.viewPane, "Статья не найдена.");
    showStatusError(error.message);
    return;
  }
  renderArticle(elements.viewPane, state.card);
  writeLocation();
  // Подсветка выбранной статьи в дереве без перезагрузки списка.
  if (!silent) markSelected(docId);
  document.body.classList.remove("tree-open");  // на узких экранах дерево закрывается
}

function markSelected(docId) {
  renderTree(elements.treePane, state.docs, {
    selectedId: docId,
    onSelect: (doc) => openDoc(doc.ID),
  });
}

function showStatusError(message) {
  elements.statusError.textContent = message || "";
}

// ----------------------------------------------------------------------
// Выбор программы (список с поиском)
// ----------------------------------------------------------------------
function renderProgramPicker() {
  const allOption = { ID: null, Name: "Все программы", DocCount: null };
  const options = [allOption, ...state.programs];
  applyProgramFilter("");

  elements.programButton.addEventListener("click", () => {
    const open = elements.programPicker.classList.toggle("open");
    elements.programButton.setAttribute("aria-expanded", String(open));
    if (open) {
      elements.programSearch.value = "";
      applyProgramFilter("");
      elements.programSearch.focus();
    }
  });
  elements.programSearch.addEventListener("input", () => {
    applyProgramFilter(elements.programSearch.value);
  });
  document.addEventListener("click", (event) => {
    if (!elements.programPicker.contains(event.target)) {
      elements.programPicker.classList.remove("open");
    }
  });

  function applyProgramFilter(filter) {
    const needle = (filter || "").trim().toLowerCase();
    elements.programOptions.replaceChildren();
    for (const option of options) {
      if (needle && !option.Name.toLowerCase().includes(needle)) continue;
      const row = el("div", {
        class: "program-picker__option" + (option.ID === state.programId ? " selected" : ""),
        role: "option", tabindex: "0",
        onClick: () => selectProgram(option.ID),
      }, [
        el("span", { text: option.Name }),
        option.DocCount === null ? "" : el("span", { class: "count", text: `${option.DocCount} статей` }),
      ]);
      elements.programOptions.appendChild(row);
    }
    updateProgramName();
  }

  function updateProgramName() {
    if (state.programId === null) {
      elements.programName.textContent = "Все программы";
      return;
    }
    if (state.programId === 0) {
      elements.programName.textContent = "Общие статьи";
      return;
    }
    const found = state.programs.find((program) => program.ID === state.programId);
    elements.programName.textContent = found ? found.Name : `Программа №${state.programId}`;
  }

  function selectProgram(programId) {
    state.programId = programId;
    state.card = null;
    elements.programPicker.classList.remove("open");
    updateProgramName();
    writeLocation();
    loadTree({ keepSelection: false }).then(() => {
      if (state.card) renderArticle(elements.viewPane, state.card);
      else renderEmpty(elements.viewPane);
    });
  }
}

// ----------------------------------------------------------------------
// Панель инструментов
// ----------------------------------------------------------------------
elements.kindSwitch.addEventListener("change", (event) => {
  if (event.target.name !== "kind") return;
  state.kind = event.target.value;
  state.card = null;
  writeLocation();
  loadTree({ keepSelection: false }).then(() => {
    if (state.card) renderArticle(elements.viewPane, state.card);
    else renderEmpty(elements.viewPane);
  });
});

// Поиск: перезагрузка дерева после паузы в вводе 300 мс.
let searchTimer = null;
elements.searchInput.addEventListener("input", () => {
  clearTimeout(searchTimer);
  searchTimer = setTimeout(() => {
    state.query = elements.searchInput.value.trim();
    loadTree({ keepSelection: false });
  }, 300);
});

elements.refreshButton.addEventListener("click", () => {
  loadPrograms().catch((error) => showStatusError(error.message));
  loadTree().catch((error) => showStatusError(error.message));
});

elements.editButton.addEventListener("click", () => {
  if (!state.card) return;
  openEditor({
    mode: "edit",
    card: state.card,
    onSaved: (card) => {
      state.card = card;
      renderArticle(elements.viewPane, card);
      loadTree();
      writeLocation();
    },
    onDeleted: () => {
      state.card = null;
      renderEmpty(elements.viewPane, "Статья удалена.");
      loadTree({ keepSelection: false }).then(() => {
        if (state.card) renderArticle(elements.viewPane, state.card);
      });
      writeLocation();
    },
  });
});

elements.newButton.addEventListener("click", () => {
  openEditor({
    mode: "new",
    programId: state.programId === null ? 0 : state.programId,
    kind: state.kind,
    onSaved: (card) => {
      state.card = card;
      renderArticle(elements.viewPane, card);
      loadTree();
      writeLocation();
    },
    // После первого сохранения статья существует и может быть удалена
    // из того же диалога: дерево и область просмотра обновляются.
    onDeleted: () => {
      state.card = null;
      renderEmpty(elements.viewPane, "Статья удалена.");
      loadTree({ keepSelection: false }).then(() => {
        if (state.card) renderArticle(elements.viewPane, state.card);
      });
      writeLocation();
    },
  });
});

elements.historyButton.addEventListener("click", () => {
  if (!state.card) return;
  openHistory({
    card: state.card,
    onRestored: async () => {
      await loadTree();
      await openDoc(state.card.ID, { silent: true });
    },
  });
});

// Выдвижная панель дерева (ширина окна менее 900 px).
elements.treeToggle.addEventListener("click", () => {
  document.body.classList.toggle("tree-open");
});

// ----------------------------------------------------------------------
// Запуск
// ----------------------------------------------------------------------
async function boot() {
  renderEmpty(elements.viewPane, "Загрузка…");
  try {
    const health = await api.health();
    elements.dbState.textContent = health.database === "ок"
      ? `База: ок (${health.server_version || "?"})`
      : "База: недоступна";
  } catch { /* состояние базы не критично для загрузки */ }

  const docId = readLocation();
  for (const radio of elements.kindSwitch.querySelectorAll("input[name=kind]")) {
    radio.checked = radio.value === state.kind;
  }
  await loadPrograms();
  await loadTree();
  if (docId !== null && state.docs.some((doc) => doc.ID === docId)) {
    await openDoc(docId);
  } else if (!state.card) {
    renderEmpty(elements.viewPane, state.docs.length ? "Выберите статью в дереве разделов." : "Статей нет. Нажмите «Новая», чтобы создать первую.");
  }
}

boot();
