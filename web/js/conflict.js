// conflict.js — диалог «Статья была изменена другим пользователем» (шаг 3.7).
//
// Открывается при ответе 409 на PUT /api/docs/{id}: статья изменена
// другим пользователем с момента начала редактирования. Показывает
// исходный текст (версия, с которой начал работать пользователь),
// текущую версию и текст пользователя. Выбор: сохранить свою версию
// поверх текущей или вернуться к редактированию — в обоих случаях
// текст пользователя не теряется (редактор остаётся открытым).

import { el } from "./dom.js";

/**
 * Открыть диалог конфликта.
 *
 * conflict — данные из ответа 409: {base: ревизия|null, current: ревизия};
 * myText — текст пользователя в редакторе;
 * onSaveMine(currentRevision) — сохранить мою версию поверх текущей;
 * onBack() — вернуться к редактированию.
 */
export function openConflictDialog(conflict, { myText, onSaveMine, onBack }) {
  const current = conflict && conflict.current;
  const base = conflict && conflict.base;

  const panes = el("div", { class: "conflict-panes" }, [
    pane("Исходная версия (с которой вы начали)", base ? base.Content : "", ""),
    pane(
      `Текущая версия${current ? ` (№${current.RevNo}, ${current.SavedBy || "неизвестный"})` : ""}`,
      current ? current.Content : "",
      "",
    ),
    pane("Ваш текст", myText || "", "mine"),
  ]);

  const warning = el("p", { class: "field-error", text: "Статья была изменена другим пользователем, пока вы её редактировали." });

  const { backdrop, body, footer } = dialogFrame();
  body.append(warning, panes);

  const saveMine = el("button", {
    class: "btn btn--primary", type: "button", text: "Сохранить мою версию поверх текущей",
    onClick: () => {
      cleanup();
      onSaveMine(current);
    },
  });
  const back = el("button", {
    type: "button", text: "Вернуться к редактированию",
    onClick: () => {
      cleanup();
      onBack();
    },
  });
  footer.append(saveMine, back);

  function cleanup() { backdrop.remove(); }
  document.body.appendChild(backdrop);
  saveMine.focus();

  function pane(title, text, extra) {
    return el("div", { class: `conflict-pane ${extra}`.trim() }, [
      el("h4", { text: title }),
      document.createTextNode(text || "(пусто)"),
    ]);
  }
}

function dialogFrame() {
  const backdrop = el("div", { class: "dialog-backdrop" });
  const box = el("div", { class: "dialog", role: "dialog", "aria-modal": "true", id: "conflict-dialog" });
  const header = el("div", { class: "dialog__header" }, [
    el("h2", { text: "Статья была изменена другим пользователем" }),
  ]);
  const body = el("div", { class: "dialog__body" });
  const footer = el("div", { class: "dialog__footer" });
  box.append(header, body, footer);
  backdrop.appendChild(box);
  return { backdrop, body, footer };
}
