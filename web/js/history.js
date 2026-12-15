// history.js — диалог «История статьи» (шаг 3.6).
//
// Таблица ревизий (номер, дата, автор, комментарий), просмотр текста
// выбранной ревизии только для чтения, сравнение двух ревизий по
// GET /api/docs/{id}/diff: добавленные блоки выделены одним цветом,
// удалённые — другим. Кнопка «Восстановить эту версию» с подтверждением.

import { api } from "./api.js";
import { confirmBox, dialog, el } from "./dom.js";

/** Открыть историю статьи. card — карточка статьи. onRestored() — после
 *  восстановления. canRestore — показывать ли «Восстановить эту версию»
 *  (право редактирования, шаг 11.1; сервер повторно проверяет права). */
export function openHistory({ card, onRestored, canRestore = true }) {
  const docId = card.ID;

  const selectedId = el("span", { class: "tree-empty", text: "Выберите ревизию в таблице" });
  const fromSelect = el("select");
  const toSelect = el("select");
  const revisionViewer = el("div", { class: "history-viewer", "aria-readonly": "true" });
  const diffArea = el("div", { id: "history-diff" });
  const message = el("p", { class: "field-error", role: "alert" });

  const restoreButton = el("button", {
    class: "btn btn--primary", type: "button", text: "Восстановить эту версию",
    hidden: !canRestore,
    onClick: restoreSelected,
  });
  const compareButton = el("button", {
    class: "btn", type: "button", text: "Сравнить выбранные",
    onClick: compare,
  });
  const closeButton = el("button", { type: "button", text: "Закрыть", onClick: () => backdrop.remove() });

  const tableWrap = el("div", {});
  const { backdrop, body, footer } = dialog(`История статьи — ${card.Title || card.Slug}`, {
    onClose: () => backdrop.remove(), id: "history-dialog",
  });
  body.append(
    tableWrap,
    el("div", { class: "images-block__controls", style: "margin-top:12px" }, [
      el("span", { class: "label", text: "Сравнить:" }),
      fromSelect, el("span", { text: "→" }), toSelect, compareButton,
      selectedId,
    ]),
    el("h4", { text: "Выбранная ревизия (только чтение):" }),
    revisionViewer,
    diffArea,
    message,
  );
  footer.append(restoreButton, closeButton);
  document.body.appendChild(backdrop);

  let revisions = [];
  let selectedRevId = null;

  load().catch((error) => { message.textContent = error.message; });

  async function load() {
    const { revisions: list } = await api.revisions(docId);
    revisions = list;
    renderTable();
    fillSelects();
    if (list.length) showRevision(list[0]);
  }

  function renderTable() {
    tableWrap.replaceChildren();
    if (!revisions.length) {
      tableWrap.appendChild(el("p", { class: "tree-empty", text: "Ревизий нет." }));
      return;
    }
    const rows = revisions.map((rev) => el("tr", {
      class: rev.ID === selectedRevId ? "selected" : "",
      onClick: () => showRevision(rev),
    }, [
      el("td", { class: "num", text: String(rev.RevNo) }),
      el("td", { text: formatDate(rev.SavedAt) }),
      el("td", { text: rev.SavedBy || "" }),
      el("td", { text: rev.Comment || "" }),
    ]));
    tableWrap.appendChild(el("table", { class: "revisions-table" }, [
      el("thead", {}, [el("tr", {}, [
        el("th", { text: "№" }), el("th", { text: "Дата" }),
        el("th", { text: "Автор" }), el("th", { text: "Комментарий" }),
      ])]),
      el("tbody", {}, rows),
    ]));
  }

  function fillSelects() {
    for (const select of [fromSelect, toSelect]) select.replaceChildren();
    for (const rev of revisions) {
      fromSelect.appendChild(el("option", { value: String(rev.RevNo), text: `№${rev.RevNo}` }));
      toSelect.appendChild(el("option", { value: String(rev.RevNo), text: `№${rev.RevNo}` }));
    }
    if (revisions.length >= 2) {
      fromSelect.value = String(revisions[revisions.length - 1].RevNo);  // старая
      toSelect.value = String(revisions[0].RevNo);                       // свежая
    }
  }

  async function showRevision(rev) {
    selectedRevId = rev.ID;
    restoreButton.disabled = false;
    selectedId.textContent = `Выбрана ревизия №${rev.RevNo}`;
    renderTable();
    try {
      const full = await api.revision(rev.ID);
      revisionViewer.textContent = full.Content || "(пусто)";
    } catch (error) {
      message.textContent = error.message;
    }
  }

  async function compare() {
    message.textContent = "";
    diffArea.replaceChildren();
    const fromRev = Number.parseInt(fromSelect.value, 10);
    const toRev = Number.parseInt(toSelect.value, 10);
    if (!fromRev || !toRev) return;
    try {
      const result = await api.diff(docId, fromRev, toRev);
      diffArea.appendChild(el("h4", { text: `Изменения №${fromRev} → №${toRev}:` }));
      if (!result.blocks.length) {
        diffArea.appendChild(el("p", { class: "tree-empty", text: "Изменившихся блоков нет." }));
        return;
      }
      for (const block of result.blocks) {
        const titles = { added: "добавлен", removed: "удалён", changed: "изменён" };
        diffArea.appendChild(el("div", { class: `diff-block ${block.status}` }, [
          el("span", { class: "status", text: `${titles[block.status] || block.status} (${block.kind})` }),
          document.createTextNode(
            block.status === "added" ? (block.new_text || "")
              : block.status === "removed" ? (block.old_text || "")
                : `${block.old_text || ""}\n→\n${block.new_text || ""}`,
          ),
        ]));
      }
    } catch (error) {
      message.textContent = error.message;
    }
  }

  async function restoreSelected() {
    if (!selectedRevId) return;
    const rev = revisions.find((item) => item.ID === selectedRevId);
    // Список — от новой ревизии к старой: следующая на единицу больше первой.
    const nextRevNo = revisions.length ? revisions[0].RevNo + 1 : null;
    const yes = await confirmBox(
      `Восстановить версию №${rev ? rev.RevNo : "?"}? Текст выбранной версии станет текущим `
      + `текстом статьи${nextRevNo ? ` и сохранится как новая ревизия №${nextRevNo}` : ""}. `
      + "Старые ревизии не изменятся.",
      { title: "Восстановление версии", yes: "Восстановить" },
    );
    if (!yes) return;
    try {
      await api.restore(selectedRevId);
      message.textContent = "";
      backdrop.remove();
      onRestored();
    } catch (error) {
      message.textContent = error.message;
    }
  }

  function formatDate(value) {
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return String(value);
    return date.toLocaleString("ru-RU", { dateStyle: "short", timeStyle: "short" });
  }
}
