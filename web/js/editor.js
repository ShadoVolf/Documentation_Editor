// editor.js — диалог «Редактирование статьи» (шаг 3.4, поддержка 3.5 и 3.7).
//
// Поля Slug, Раздел, Заголовок, Порядок и Вид документации; Slug
// блокируется для существующей статьи. Текстовое поле с живым
// предпросмотром (Текст / Предпросмотр / Рядом), панель «Вставка
// разметки» (H1, H2, H3, Список, Заметка, Код, Картинка — вставка в
// позицию курсора, иначе в конец). Кнопки «Сохранить», «Отмена»,
// «Удалить статью» с подтверждением. Несохранённые изменения
// предупреждаются при закрытии. Ошибки проверки показываются рядом
// с полем; ответ 409 из-за конфликта ревизий открывает диалог
// сравнения (conflict.js), а не сообщение об ошибке.

import { api } from "./api.js";
import { openConflictDialog } from "./conflict.js";
import { confirmBox, dialog, el, insertAtCursor } from "./dom.js";
import { buildImagesBlock } from "./images-block.js";
import { renderMarkdown } from "./markup.js";

/**
 * Открыть редактор.
 *
 * mode: "new" или "edit"; card — карточка статьи (edit);
 * programId и kind — контекст для новой статьи;
 * onSaved(card) — статья сохранена; onDeleted(docId) — статья удалена.
 */
export function openEditor({ mode, card = null, programId = 0, kind = "user", onSaved, onDeleted }) {
  let working = card ? { ...card } : null;      // карточка после сохранений
  let baseRevId = card && card.Revision ? card.Revision.ID : null;
  let dirty = false;
  let closed = false;

  // Поля связаны с подписями (for/id): щелчок по подписи переносит
  // фокус, экранный диктор называет поле; по id их находят сценарии.
  const slugInput = el("input", {
    type: "text", id: "editor-slug", value: card ? card.Slug : "",
    placeholder: "spec_editor/overview", autocomplete: "off", spellcheck: "false",
  });
  if (card) slugInput.disabled = true;  // Slug существующей статьи не редактируется

  const titleInput = el("input", {
    type: "text", id: "editor-title", value: card ? card.Title : "", autocomplete: "off",
  });
  const sectionInput = el("input", {
    type: "text", id: "editor-section", value: card ? card.Section : "Общее", autocomplete: "off",
  });
  const orderInput = el("input", {
    type: "number", id: "editor-order", value: String(card ? card.SortOrder : 0),
  });
  const kindSelect = el("select", { id: "editor-kind" }, [
    el("option", { value: "user", text: "Пользовательская", selected: !card || card.Kind === "user" }),
    el("option", { value: "tech", text: "Техническая", selected: card && card.Kind === "tech" }),
  ]);

  const fields = [
    ["Slug", "Slug", slugInput],
    ["Раздел", "Section", sectionInput],
    ["Заголовок", "Title", titleInput],
    ["Порядок", "SortOrder", orderInput],
    ["Вид документации", "Kind", kindSelect],
  ];
  const errors = {};
  const formRows = [];
  for (const [label, name, input] of fields) {
    const error = el("div", {
      class: "field-error", role: "alert", id: `editor-error-${name.toLowerCase()}`,
    });
    errors[name] = error;
    formRows.push(el("label", { for: input.id, text: label }), input, error);
  }
  const form = el("div", { class: "form-grid" }, formRows);

  // --- Текст с живым предпросмотром ---------------------------------
  const textarea = el("textarea", { spellcheck: "false", id: "editor-text", "aria-label": "Текст статьи" });
  textarea.value = card ? card.Content || "" : "";

  const preview = el("div", { class: "editor-preview", id: "editor-preview" });
  const workspace = el("div", { class: "editor-workspace mode-text" }, [
    el("div", { class: "editor-text" }, [textarea]),
    preview,
  ]);

  let previewMode = "text";
  const switchButtons = {};
  for (const [modeKey, label] of [["text", "Текст"], ["preview", "Предпросмотр"], ["side", "Рядом"]]) {
    switchButtons[modeKey] = el("button", {
      class: modeKey === "text" ? "active" : "", type: "button", text: label,
      onClick: () => setPreviewMode(modeKey),
    });
  }
  const viewSwitch = el("div", { class: "view-switch" }, Object.values(switchButtons));

  function setPreviewMode(modeKey) {
    previewMode = modeKey;
    workspace.className = `editor-workspace mode-${modeKey}`;
    for (const [key, button] of Object.entries(switchButtons)) {
      button.classList.toggle("active", key === modeKey);
    }
    if (modeKey !== "text") updatePreview();
  }

  function updatePreview() {
    preview.replaceChildren();
    preview.appendChild(renderMarkdown(textarea.value, {
      docId: working ? working.ID : null,
      images: working ? working.Images : [],
    }));
  }

  textarea.addEventListener("input", () => {
    dirty = true;
    if (previewMode !== "text") updatePreview();
  });
  for (const input of [titleInput, sectionInput, orderInput, kindSelect, slugInput]) {
    input.addEventListener("input", () => { dirty = true; });
    input.addEventListener("change", () => { dirty = true; });
  }

  // --- Панель «Вставка разметки» ------------------------------------
  const insertButtons = [
    ["H1", () => insertText("# ")],
    ["H2", () => insertText("## ")],
    ["H3", () => insertText("### ")],
    ["Список", () => insertText("- ")],
    ["Заметка", () => insertText("> ")],
    ["Код", insertCode],
    ["Картинка", insertImageMarker],
  ];
  const insertPanel = el("div", { class: "insert-panel" }, [
    el("span", { class: "label", text: "Вставка разметки:" }),
    ...insertButtons.map(([label, action]) => el("button", {
      class: "btn", type: "button", text: label, onClick: action,
    })),
  ]);

  function insertText(text) { insertAtCursor(textarea, text); }
  function insertCode() {
    insertAtCursor(textarea, "```\n\n```");
    const end = textarea.selectionStart;
    textarea.setSelectionRange(end - 4, end - 4);
  }
  function insertImageMarker() {
    insertAtCursor(textarea, "[[img:]]");
    const end = textarea.selectionStart;
    textarea.setSelectionRange(end - 2, end - 2);
  }

  // --- Блок «Изображения» (шаг 3.5) ---------------------------------
  const imagesBlock = buildImagesBlock({
    get card() { return working; },
    ensureSaved: async () => {
      const saved = await save({ keepOpen: true });
      if (!saved) {
        // Статья не сохранилась (пустой Slug или заголовок): загрузка
        // изображения невозможна, но текст пользователя не теряется.
        throw new Error("проверьте поля Slug и Заголовок и сохраните статью.");
      }
      return saved;
    },
    insertMarker: (placeholder) => {
      if (!textarea.value.includes(`[[img:${placeholder}]]`)) {
        insertAtCursor(textarea, `[[img:${placeholder}]]`);
        dirty = true;
      }
    },
    changed: () => { dirty = true; if (previewMode !== "text") updatePreview(); },
  });

  // --- Кнопки --------------------------------------------------------
  const saveButton = el("button", {
    class: "btn btn--primary", type: "button", text: "Сохранить", onClick: () => save({ keepOpen: false }),
  });
  const cancelButton = el("button", { type: "button", text: "Отмена", onClick: closeDialog });
  const deleteButton = el("button", {
    class: "btn btn--danger", type: "button", text: "Удалить статью", onClick: deleteArticle,
  });
  if (!card) deleteButton.style.display = "none";

  const { backdrop, body, footer } = dialog("Редактирование статьи", {
    onClose: closeDialog, id: "editor-dialog",
  });
  const generalError = el("p", { class: "field-error", role: "alert" });
  body.append(form, generalError, insertPanel, viewSwitch, workspace, imagesBlock.block);
  footer.append(
    el("span", { class: "left" }, [deleteButton]),
    cancelButton, saveButton,
  );
  document.body.appendChild(backdrop);
  (card ? titleInput : slugInput).focus();

  // --- Действия -------------------------------------------------------
  function clearErrors() {
    for (const error of Object.values(errors)) error.textContent = "";
    generalError.textContent = "";
  }

  function showFieldError(field, message) {
    if (errors[field]) errors[field].textContent = message;
    else generalError.textContent = message;
  }

  function payload() {
    const base = {
      Kind: kindSelect.value,
      Section: sectionInput.value.trim() || "Общее",
      Title: titleInput.value,
      Content: textarea.value,
      SortOrder: Number.parseInt(orderInput.value, 10) || 0,
    };
    if (working) {
      base.BaseRevID = baseRevId;
      return base;
    }
    base.ProgramID = programId;
    base.Slug = slugInput.value.trim();
    return base;
  }

  async function save({ keepOpen }) {
    clearErrors();
    try {
      const saved = working
        ? await api.updateDoc(working.ID, payload())
        : await api.createDoc(payload());
      working = saved;
      baseRevId = saved.Revision ? saved.Revision.ID : baseRevId;
      dirty = false;
      if (keepOpen) {
        // Статья стала существующей: Slug фиксируется, изображения доступны.
        slugInput.value = saved.Slug;
        slugInput.disabled = true;
        deleteButton.style.display = "";
        imagesBlock.refresh();
        if (previewMode !== "text") updatePreview();
        onSaved(saved, { silent: true });
        return saved;
      }
      closed = true;
      backdrop.remove();
      onSaved(saved);
      return saved;
    } catch (error) {
      if (error.status === 400 && error.field) {
        showFieldError(error.field, error.message);
        return null;
      }
      if (error.status === 409 && error.conflict) {
        openConflictDialog(error.conflict, {
          myText: textarea.value,
          onSaveMine: async (current) => {
            if (!current) return;
            baseRevId = current.ID;  // сохранение поверх текущей версии
            await save({ keepOpen });
          },
          onBack: () => { /* текст пользователя остаётся в редакторе */ },
        });
        return null;
      }
      generalError.textContent = error.message;
      return null;
    }
  }

  async function deleteArticle() {
    if (!working) return;
    const yes = await confirmBox(
      `Удалить статью «${working.Title || working.Slug}» вместе с изображениями и ревизиями?`,
      { title: "Удаление статьи", yes: "Удалить" },
    );
    if (!yes) return;
    try {
      await api.deleteDoc(working.ID);
      closed = true;
      dirty = false;
      backdrop.remove();
      onDeleted(working.ID);
    } catch (error) {
      generalError.textContent = error.message;
    }
  }

  async function closeDialog() {
    if (dirty && !closed) {
      const yes = await confirmBox(
        "Есть несохранённые изменения. Закрыть редактор без сохранения?",
        { title: "Несохранённые изменения", yes: "Закрыть без сохранения" },
      );
      if (!yes) return;
    }
    closed = true;
    backdrop.remove();
  }

  return { backdrop };
}
