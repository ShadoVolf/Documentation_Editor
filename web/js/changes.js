// changes.js — панель «Изменения программы» и диалог «Предлагаемые
// изменения» (шаг 4.6).
//
// Панель показывает записи истории обновлений выбранной программы,
// форму добавления записи вручную и правку/удаление записей, созданных
// редактором (у таких записей CanEdit = true; записи, созданные вне
// редактора, не трогаются).
//
// Диалог «Предлагаемые изменения» открывается после сохранения статьи:
// список записей с флажками, текст каждой записи можно исправить до
// записи в базу, у записи показывается источник («из блока изменений»
// или «по сравнению версий»), дата и предупреждение, если при
// нормализации символы были заменены или удалены.

import { api } from "./api.js";
import { confirmBox, dialog, el } from "./dom.js";

const ORIGIN_TITLES = {
  changelog: "из блока изменений",
  diff: "по сравнению версий",
  manual: "добавлена вручную",
  release: "Релиз GitHub",
};

function formatDate(value) {
  if (!value) return "";
  const parsed = new Date(value);
  if (Number.isNaN(parsed.getTime())) return String(value);
  return parsed.toLocaleDateString("ru-RU");
}

/** Открыть панель «Изменения программы».
 * programId — выбранная программа; onDraftsChanged(count) — обновить
 * счётчик ожидающих записей на кнопке панели инструментов. */
export function openChangesPanel({ programId, programName, onDraftsChanged }) {
  const draftButton = el("button", {
    class: "btn btn--primary", type: "button", text: "Предлагаемые изменения…",
    onClick: () => openDraftsDialog({ programId, onDone: reload }),
  });
  const draftWrap = el("div", { class: "images-block__controls" });
  const historyWrap = el("div", {});
  const message = el("p", { class: "field-error", role: "alert" });
  const manualText = el("textarea", {
    class: "editor-input", rows: "2", placeholder: "Текст записи об обновлении",
  });
  const addButton = el("button", {
    class: "btn", type: "button", text: "Добавить запись",
    onClick: addManual,
  });

  const { backdrop, body, footer } = dialog(
    `Изменения программы — ${programName || `№${programId}`}`,
    { onClose: () => backdrop.remove(), id: "changes-panel" },
  );
  body.append(
    draftWrap,
    el("h4", { text: "Записи истории обновлений:" }),
    historyWrap,
    el("h4", { text: "Добавить запись вручную:" }),
    manualText,
    el("div", { class: "images-block__controls", style: "margin-top:6px" }, [addButton]),
    message,
  );
  footer.append(el("button", {
    type: "button", text: "Закрыть", onClick: () => backdrop.remove(),
  }));
  document.body.appendChild(backdrop);

  reload().catch((error) => { message.textContent = error.message; });

  async function reload() {
    message.textContent = "";
    const [{ changes }, { drafts }] = await Promise.all([
      api.programChanges(programId),
      api.changeDrafts(programId),
    ]);
    if (onDraftsChanged) onDraftsChanged(drafts.length);
    renderDrafts(drafts);
    renderHistory(changes);
  }

  function renderDrafts(drafts) {
    draftWrap.replaceChildren();
    if (!drafts.length) {
      draftButton.disabled = true;
      return;
    }
    draftButton.disabled = false;
    draftButton.textContent = `Предлагаемые изменения (${drafts.length})…`;
    draftWrap.append(
      el("p", { class: "tree-empty", text: "После сохранения статьи есть записи, ожидающие подтверждения." }),
      draftButton,
    );
  }

  function renderHistory(changes) {
    historyWrap.replaceChildren();
    if (!changes.length) {
      historyWrap.appendChild(el("p", { class: "tree-empty", text: "Записей истории нет." }));
      return;
    }
    const rows = changes.map((change) => el("tr", {}, [
      el("td", { text: formatDate(change.Date) }),
      el("td", { text: change.Text }),
      el("td", {}, change.CanEdit ? [
        el("button", {
          class: "btn btn--ghost", type: "button", text: "Изменить",
          onClick: () => editHistoryRow(change),
        }),
        el("button", {
          class: "btn btn--ghost", type: "button", text: "Удалить",
          onClick: () => removeHistoryRow(change),
        }),
      ] : [
        el("span", { class: "tree-empty", text: "создана вне редактора" }),
      ]),
    ]));
    historyWrap.appendChild(el("table", { class: "changes-table" }, [
      el("thead", {}, [el("tr", {}, [
        el("th", { text: "Дата" }), el("th", { text: "Запись" }), el("th", { text: "" }),
      ])]),
      el("tbody", {}, rows),
    ]));
  }

  async function addManual() {
    message.textContent = "";
    try {
      await api.addProgramChange(programId, manualText.value);
      manualText.value = "";
      await reload();
    } catch (error) {
      message.textContent = error.message;
    }
  }

  async function editHistoryRow(change) {
    const text = window.prompt("Текст записи истории:", change.Text);
    if (text === null || text.trim() === "" || text === change.Text) return;
    try {
      await api.updateChange(change.ID, text);
      await reload();
    } catch (error) {
      message.textContent = error.message;
    }
  }

  async function removeHistoryRow(change) {
    const yes = await confirmBox("Удалить запись из истории программы?", {
      title: "Удаление записи", yes: "Удалить",
    });
    if (!yes) return;
    try {
      await api.deleteChange(change.ID);
      await reload();
    } catch (error) {
      message.textContent = error.message;
    }
  }
}

/** Открыть диалог «Предлагаемые изменения».
 * onDone(count) вызывается после каждого действия: count — сколько записей
 * ещё ожидают подтверждения (по нему обновляется счётчик). */
export function openDraftsDialog({ programId, onDone }) {
  // Один экземпляр: диалог уже открыт (например, сам открылся после
  // импорта) — второй такой же не наслаивается.
  if (document.getElementById("drafts-dialog")) return;

  const listWrap = el("div", {});
  const message = el("p", { class: "field-error", role: "alert" });
  const approveButton = el("button", {
    class: "btn btn--primary", type: "button", text: "Записать выбранные",
    onClick: () => applySelected("approve"),
  });
  const rejectButton = el("button", {
    class: "btn", type: "button", text: "Отклонить выбранные",
    onClick: () => applySelected("reject"),
  });

  const { backdrop, body, footer } = dialog("Предлагаемые изменения", {
    onClose: () => backdrop.remove(), id: "drafts-dialog",
  });
  body.append(
    el("p", {
      class: "tree-empty",
      text: "Записи, которые приложение добавит в историю обновлений программы. Текст можно исправить до записи.",
    }),
    listWrap,
    message,
  );
  footer.append(approveButton, rejectButton, el("button", {
    type: "button", text: "Закрыть", onClick: () => backdrop.remove(),
  }));
  document.body.appendChild(backdrop);

  let rows = [];

  load().catch((error) => { message.textContent = error.message; });

  async function load() {
    const { drafts } = await api.changeDrafts(programId);
    rows = drafts.map((draft) => {
      const checkbox = el("input", { type: "checkbox", checked: true });
      const text = el("textarea", { class: "editor-input", rows: "2" });
      text.value = draft.Text;
      const row = el("div", { class: "draft-row" }, [
        el("label", { class: "draft-row__check" }, [checkbox]),
        el("div", { class: "draft-row__body" }, [
          el("div", { class: "draft-row__meta" }, [
            el("span", {
              class: "draft-row__origin",
              text: ORIGIN_TITLES[draft.Origin] || draft.Origin,
            }),
            draft.Date
              ? el("span", { class: "draft-row__date", text: `дата: ${formatDate(draft.Date)}` })
              : el("span", { class: "draft-row__date", text: "дата: текущая" }),
            draft.DocTitle
              ? el("span", { class: "draft-row__doc", text: `статья: ${draft.DocTitle}` })
              : "",
            draft.Replaced > 0
              ? el("span", {
                  class: "draft-row__warning",
                  text: `заменено или удалено символов: ${draft.Replaced}`,
                })
              : "",
          ]),
          text,
        ]),
      ]);
      return { draft, checkbox, text, row };
    });
    render();
  }

  function render() {
    listWrap.replaceChildren();
    if (!rows.length) {
      listWrap.appendChild(el("p", { class: "tree-empty", text: "Записей, ожидающих подтверждения, нет." }));
      approveButton.disabled = true;
      rejectButton.disabled = true;
      return;
    }
    approveButton.disabled = false;
    rejectButton.disabled = false;
    for (const row of rows) listWrap.appendChild(row.row);
  }

  async function applySelected(kind) {
    message.textContent = "";
    const errors = [];
    const readyIds = [];
    for (const row of rows) {
      if (!row.checkbox.checked) continue;
      if (kind === "approve" && row.text.value.trim() !== row.draft.Text) {
        try {
          await api.editChangeDraft(row.draft.ID, row.text.value);
        } catch (error) {
          errors.push(`№${row.draft.ID}: ${error.message}`);
          continue;
        }
      }
      readyIds.push(row.draft.ID);
    }
    if (readyIds.length) {
      try {
        if (kind === "approve") {
          const result = await api.approveChangeDrafts(programId, readyIds);
          for (const failure of result.failed) errors.push(`№${failure.ID}: ${failure.error}`);
        } else {
          for (const id of readyIds) {
            try {
              await api.rejectChangeDraft(id);
            } catch (error) {
              errors.push(`№${id}: ${error.message}`);
            }
          }
        }
      } catch (error) {
        errors.push(error.message);
      }
    }
    message.textContent = errors.join("; ");
    await load();
    // Число ожидающих записей — после перезагрузки списка: без него
    // счётчик на кнопке панели инструментов показывал «undefined».
    if (onDone) onDone(rows.length);
    if (!rows.length && !errors.length) backdrop.remove();  // всё решено — закрыть
  }
}
