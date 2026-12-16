// app.js — главный модуль интерфейса (шаг 3.1 и связывание шагов 3.2–3.7).
//
// Макет по разделу 5.1 плана: панель инструментов, строка состояния,
// дерево разделов слева (320 px), область просмотра справа. Выбранная
// программа и вид документации сохраняются в адресе страницы и
// восстанавливаются при перезагрузке (#program=1&kind=user&doc=5).
// При ширине окна менее 900 px дерево скрывается в выдвижную панель.

import { api } from "./api.js";
import { openChangesPanel, openDraftsDialog } from "./changes.js";
import { confirmBox, el } from "./dom.js";
import { openEditor } from "./editor.js";
import { openHistory } from "./history.js";
import { openExport } from "./export.js";
import { openPublish } from "./publish.js";
import { openSearch } from "./search.js";
import { openSettings } from "./settings.js";
import { openSetupWizard } from "./setup.js";
import { openSourcesPanel } from "./sources.js";
import { openPdfPanel } from "./pdfdocs.js";
import { renderTree } from "./tree.js";
import { openUsers } from "./users.js";
import { renderArticle, renderEmpty } from "./viewer.js";

const state = {
  programs: [],
  programId: null,   // null — все программы; 0 — общие статьи; >0 — программа
  kind: "user",
  query: "",
  docs: [],
  card: null,        // открытая статья
  user: null,        // вошедший пользователь (шаг 9.1); null — локальный режим
  admin: true,       // права администратора: настройки, подключение, пользователи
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
  moveButton: document.getElementById("move-button"),
  newButton: document.getElementById("new-button"),
  historyButton: document.getElementById("history-button"),
  exportButton: document.getElementById("export-button"),
  sourcesButton: document.getElementById("sources-button"),
  pdfButton: document.getElementById("pdf-button"),
  publishButton: document.getElementById("publish-button"),
  changesButton: document.getElementById("changes-button"),
  changesBadge: document.getElementById("changes-badge"),
  settingsButton: document.getElementById("settings-button"),
  docCount: document.getElementById("doc-count"),
  currentUser: document.getElementById("current-user"),
  usersButton: document.getElementById("users-button"),
  logoutButton: document.getElementById("logout-button"),
  dbState: document.getElementById("db-state"),
  setupButton: document.getElementById("setup-button"),
  statusError: document.getElementById("status-error"),
  treePane: document.getElementById("tree-pane"),
  viewPane: document.getElementById("view-pane"),
  treeToggle: document.getElementById("tree-toggle"),
};

// ----------------------------------------------------------------------
// Адрес страницы: программа, вид документации и открытая статья
// ----------------------------------------------------------------------
/** Число из адреса; пустое или нечисловое значение (например program=abc) — null. */
function parseId(value) {
  if (value === null || value.trim() === "") return null;
  const number = Number.parseInt(value, 10);
  return Number.isFinite(number) ? number : null;
}

function readLocation() {
  const params = new URLSearchParams(location.hash.slice(1));
  const kind = params.get("kind");
  state.programId = parseId(params.get("program"));
  state.kind = kind === "tech" ? "tech" : "user";
  return parseId(params.get("doc"));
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

// ----------------------------------------------------------------------
// Записи об обновлениях программы (шаг 4.6)
// ----------------------------------------------------------------------
/** Показать число записей, ожидающих подтверждения, на кнопке «Изменения».
 * Счётчик относится к выбранной программе (у общих статей программы нет). */
async function refreshChangesBadge() {
  if (!state.programId || state.programId <= 0) {
    elements.changesBadge.hidden = true;
    return;
  }
  try {
    const { drafts } = await api.changeDrafts(state.programId);
    elements.changesBadge.textContent = String(drafts.length);
    elements.changesBadge.hidden = drafts.length === 0;
  } catch {
    elements.changesBadge.hidden = true;  // база недоступна — счётчик не мешает
  }
}

/** После сохранения статьи: открыть диалог подтверждения, если есть
 * предложенные записи (шаг 4.6). */
async function offerDraftsAfterSave() {
  if (!state.programId || state.programId <= 0) return;
  try {
    const { drafts } = await api.changeDrafts(state.programId);
    if (drafts.length) {
      openDraftsDialog({ programId: state.programId, onDone: refreshChangesBadge });
    }
  } catch { /* недоступная база уже показана строкой состояния */ }
}

function programName() {
  const found = state.programs.find((program) => program.ID === state.programId);
  return found ? found.Name : `Программа №${state.programId}`;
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
// Слушатели выбора программы привязываются один раз: список перерисовывается
// при каждой загрузке программ, а привязка внутри перерисовки (после щелчка
// по «Обновить») добавляла кнопке вторую пару слушателей, и список,
// открывшись, тут же закрывался.
function renderProgramPicker() {
  elements.programSearch.value = "";
  applyProgramFilter("");
}

function applyProgramFilter(filter) {
  const needle = (filter || "").trim().toLowerCase();
  const options = [{ ID: null, Name: "Все программы", DocCount: null }, ...state.programs];
  elements.programOptions.replaceChildren();
  for (const option of options) {
    if (needle && !option.Name.toLowerCase().includes(needle)) continue;
    const row = el("div", {
      class: "program-picker__option" + (option.ID === state.programId ? " selected" : ""),
      role: "option", tabindex: "0",
      onClick: () => selectProgram(option.ID),
    }, [
      el("span", { text: option.Name }),
      option.DocCount === null ? "" : el("span", {
        class: "count",
        text: `${option.DocCount} ${articlesLabel(option.DocCount)}`,
      }),
    ]);
    elements.programOptions.appendChild(row);
  }
  updateProgramName();
}

/** Форма слова по числу: 1 статья, 2 статьи, 5 статей. */
function articlesLabel(count) {
  const mod10 = count % 10;
  const mod100 = count % 100;
  if (mod10 === 1 && mod100 !== 11) return "статья";
  if (mod10 >= 2 && mod10 <= 4 && (mod100 < 12 || mod100 > 14)) return "статьи";
  return "статей";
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
  elements.programButton.setAttribute("aria-expanded", "false");
  updateProgramName();
  writeLocation();
  loadTree({ keepSelection: false }).then(() => {
    if (state.card) renderArticle(elements.viewPane, state.card);
    else renderEmpty(elements.viewPane);
  });
  refreshChangesBadge();
}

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
    elements.programButton.setAttribute("aria-expanded", "false");
  }
});

// ----------------------------------------------------------------------
// Редактор статьи
// ----------------------------------------------------------------------
// Открыт один редактор: повторный вызов («Новая» при открытом редакторе)
// наслаивал второй диалог на первый. Ссылка хранится на панель: если
// редактор уже закрыт (удалён из документа), открывается новый.
let editorBackdrop = null;

function openEditorSingle(options) {
  if (editorBackdrop && editorBackdrop.isConnected) return;
  ({ backdrop: editorBackdrop } = openEditor(options));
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

// Полнотекстовый поиск (шаг 10.1): Enter в поле поиска открывает
// диалог с результатами по заголовкам, разделам и тексту статей.
elements.searchInput.addEventListener("keydown", async (event) => {
  if (event.key !== "Enter") return;
  const query = elements.searchInput.value.trim();
  if (!query) return;
  try {
    await openSearch(query, {
      programId: state.programId,
      onOpen: async (result) => {
        // переход к найденной статье: дерево перерисовывается под её
        // программу и вид, статья открывается в области просмотра
        if (result.ProgramID > 0) state.programId = result.ProgramID;
        state.kind = result.Kind;
        renderProgramPicker();
        await loadTree({ keepSelection: false });
        await openDoc(result.ID);
      },
    });
  } catch (error) {
    showStatusError(error.message);
  }
});

elements.refreshButton.addEventListener("click", () => {
  loadPrograms().catch((error) => showStatusError(error.message));
  loadTree().catch((error) => showStatusError(error.message));
});

// Переключатель вида документации в панели инструментов отмечает
// текущий вид статьи (после переноса статьи в другой вид).
function syncKindSwitch() {
  for (const radio of elements.kindSwitch.querySelectorAll("input[name=kind]")) {
    radio.checked = radio.value === state.kind;
  }
}

elements.editButton.addEventListener("click", () => {
  if (!state.card) return;
  openEditorSingle({
    mode: "edit",
    card: state.card,
    onSaved: async (card) => {
      state.card = card;
      // Смена вида в редакторе переносит статью: дерево переключается
      // на её новый вид, иначе статья исчезает из показанного списка.
      state.kind = card.Kind;
      syncKindSwitch();
      renderArticle(elements.viewPane, card);
      loadTree();
      writeLocation();
      await offerDraftsAfterSave();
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

// Перенос статьи в другой вид документации (техническая ↔
// пользовательская) без открытия редактора: смена Kind с сохранением
// всех полей и записи в историю. Занятый Slug в целевом виде —
// понятная ошибка, содержимое статьи не затрагивается.
elements.moveButton.addEventListener("click", async () => {
  if (!state.card) return;
  const card = state.card;
  const target = card.Kind === "tech" ? "user" : "tech";
  const targetTitle = target === "tech" ? "техническую" : "пользовательскую";
  const currentTitle = card.Kind === "tech" ? "технической" : "пользовательской";
  const yes = await confirmBox(
    `Перенести статью «${card.Title}» из ${currentTitle} в ${targetTitle} документацию? `
    + "Slug и содержимое не меняются; в истории статьи появится запись о переносе.",
    { title: "Перенос статьи" },
  );
  if (!yes) return;
  try {
    const moved = await api.updateDoc(card.ID, {
      Kind: target,
      Section: card.Section,
      Title: card.Title,
      Content: card.Content,
      SortOrder: card.SortOrder || 0,
      BaseRevID: card.Revision ? card.Revision.ID : null,
    });
    state.card = moved;
    state.kind = moved.Kind;
    syncKindSwitch();
    renderArticle(elements.viewPane, moved);
    await loadTree({ keepSelection: false });
    markSelected(moved.ID);
    writeLocation();
  } catch (error) {
    showStatusError(error.message);
  }
});

elements.newButton.addEventListener("click", () => {
  openEditorSingle({
    mode: "new",
    programId: state.programId === null ? 0 : state.programId,
    kind: state.kind,
    onSaved: async (card) => {
      state.card = card;
      // Вид новой статьи мог быть изменён в редакторе — дерево
      // переключается на её вид.
      state.kind = card.Kind;
      syncKindSwitch();
      renderArticle(elements.viewPane, card);
      loadTree();
      writeLocation();
      await offerDraftsAfterSave();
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

elements.publishButton.addEventListener("click", async () => {
  if (!state.card) return;
  try {
    await openPublish({ card: state.card });
  } catch (error) {
    showStatusError(error.message);
  }
});

elements.exportButton.addEventListener("click", () => {
  // Экспорт (шаг 9.2): статья или документация программы в Word, PDF
  // и статический сайт. Без выбранной программы доступна только статья.
  openExport({
    docId: state.card ? state.card.ID : null,
    docTitle: state.card ? state.card.Title : null,
    programId: state.programId,
    kind: state.kind,
    kindTitle: state.kind === "tech" ? "техническая" : "пользовательская",
  });
});

elements.historyButton.addEventListener("click", () => {
  if (!state.card) return;
  openHistory({
    card: state.card,
    // Восстановление ревизии меняет статью: право редактирования (шаг 11.1).
    canRestore: state.admin,
    onRestored: async () => {
      await loadTree();
      await openDoc(state.card.ID, { silent: true });
      await offerDraftsAfterSave();
    },
  });
});

// Панель «GitHub…»: источники и импорт технической документации (шаг 5.1).
// Импорт создаёт статьи вида «Техническая», поэтому кнопка работает
// при выбранной программе (у общих статей программы нет).
elements.sourcesButton.addEventListener("click", () => {
  if (!state.programId || state.programId <= 0) {
    showStatusError("Выберите программу: источники привязываются к программе.");
    return;
  }
  showStatusError("");
  openSourcesPanel({
    programId: state.programId,
    programName: programName(),
    // Импорт и разрешение конфликта версий меняют статьи: дерево и
    // открытая статья показывают новый текст без щелчка по «Обновить» (этап 8).
    onDocsChanged: async () => {
      await loadTree();
      if (state.card) await openDoc(state.card.ID, { silent: true });
      refreshChangesBadge();
    },
    onDraftsChanged: (count) => {
      elements.changesBadge.textContent = String(count);
      elements.changesBadge.hidden = count === 0;
    },
  });
});

// Панель «ТУ (PDF)…»: документы ТУ из PDF-файлов в папках на машине
// запуска сервера. Чтение — доступно любой роли, кнопка не скрывается;
// управление списком папок — только администратор.
elements.pdfButton.addEventListener("click", () => {
  showStatusError("");
  openPdfPanel({ admin: state.admin });
});

// Панель «Изменения» выбранной программы (шаг 4.6).
elements.changesButton.addEventListener("click", () => {
  if (!state.programId || state.programId <= 0) {
    showStatusError("Выберите программу: у общих статей истории обновлений нет.");
    return;
  }
  showStatusError("");
  openChangesPanel({
    programId: state.programId,
    programName: programName(),
    onDraftsChanged: (count) => {
      elements.changesBadge.textContent = String(count);
      elements.changesBadge.hidden = count === 0;
    },
  });
});

// Настройки: режим работы с записями истории (шаг 4.6).
elements.settingsButton.addEventListener("click", () => {
  openSettings();
});

// Мастер подключения (шаг 6.2): открыт из строки состояния, когда база
// недоступна, или по желанию пользователя.
elements.setupButton.addEventListener("click", () => {
  openSetupWizard({ mandatory: false });
});

// Выдвижная панель дерева (ширина окна менее 900 px).
elements.treeToggle.addEventListener("click", () => {
  document.body.classList.toggle("tree-open");
});

// ----------------------------------------------------------------------
// Вход по паролю (шаг 9.1)
// ----------------------------------------------------------------------
/** Кто вошёл и что ему доступно (ответ GET /api/auth/me). Возвращает false,
 *  когда без действующего сеанса нужно уйти на страницу входа. */
function applySession(me) {
  if (me.required && !me.user) {
    location.replace(`/login.html${location.hash}`);
    return false;
  }
  state.user = me.user;
  state.admin = !me.user || me.user.Role === "admin";
  if (me.user) {
    elements.currentUser.textContent = me.user.Name || me.user.Login;
    elements.currentUser.hidden = false;
    elements.logoutButton.hidden = false;
  }
  // Настройки, подключение к базе и управление пользователями — только
  // администратору. В локальном режиме (вход выключен) они открыты всем.
  elements.settingsButton.hidden = !state.admin;
  elements.usersButton.hidden = !state.admin;
  // Права ролей (шаг 11.1): чтение — любая роль, редактирование —
  // администратор. Кнопки, изменяющие документацию, скрываются; сервер
  // повторно проверяет права в каждом запросе.
  elements.editButton.hidden = !state.admin;
  elements.moveButton.hidden = !state.admin;
  elements.newButton.hidden = !state.admin;
  elements.sourcesButton.hidden = !state.admin;
  elements.publishButton.hidden = !state.admin;
  elements.changesButton.hidden = !state.admin;
  return true;
}

// Диалог «Пользователи…»: управление входом (администратор).
elements.usersButton.addEventListener("click", () => {
  openUsers();
});

// Выход: сеанс удаляется на сервере, открывается страница входа.
elements.logoutButton.addEventListener("click", async () => {
  try {
    await api.logout();
  } catch (error) {
    // Сеанс не завершён (например, база недоступна) — остаёмся в приложении.
    showStatusError(error.message);
    return;
  }
  location.replace("/login.html");
});

// ----------------------------------------------------------------------
// Запуск
// ----------------------------------------------------------------------
async function boot() {
  renderEmpty(elements.viewPane, "Загрузка…");
  let dbOk = false;
  try {
    const health = await api.health();
    dbOk = health.database === "ок";
    elements.dbState.textContent = dbOk
      ? `База: ок (${health.server_version || "?"})`
      : "База: недоступна";
  } catch { /* состояние базы не критично для загрузки */ }

  // Вход по паролю (шаг 9.1): без действующего сеанса открывается страница
  // входа. Если сервер не ответил, права неизвестны — их проверит сам
  // сервер в каждом запросе, а ошибки видны в строке состояния.
  try {
    if (!applySession(await api.me())) return;
  } catch { /* права каждого запроса проверяет сервер */ }

  // Мастер подключения (шаг 6.2): при недоступной базе открывается
  // обязательно и закрывает интерфейс; через #setup (адрес, который
  // печатает main.py при первом запуске) — поверх работающего приложения.
  const wantsWizard = state.admin && new URLSearchParams(location.hash.slice(1)).has("setup");
  if (!dbOk && state.admin) elements.setupButton.hidden = false;
  if (state.admin && (!dbOk || wantsWizard)) {
    openSetupWizard({ mandatory: !dbOk });
    if (!dbOk) return; // без базы документация не загрузится
  }

  const docId = readLocation();
  syncKindSwitch();
  await loadPrograms();
  await loadTree();
  refreshChangesBadge();
  if (docId !== null && state.docs.some((doc) => doc.ID === docId)) {
    await openDoc(docId);
  } else if (!state.card) {
    renderEmpty(elements.viewPane, state.docs.length ? "Выберите статью в дереве разделов." : "Статей нет. Нажмите «Новая», чтобы создать первую.");
  }
}

boot();

// Повторное открытие мастера без перезагрузки страницы: пользователь
// дописал #setup в адрес работающего приложения (шаг 6.2).
window.addEventListener("hashchange", () => {
  if (state.admin && new URLSearchParams(location.hash.slice(1)).has("setup")) {
    openSetupWizard({ mandatory: false });
  }
});
