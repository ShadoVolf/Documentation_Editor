// dom.js — компактный конструктор элементов.
//
// el("button", {class: "btn", type: "button", onClick: fn}, ["Текст"])
// создаёт элемент, расставляет атрибуты и добавляет потомков.

// Булевы атрибуты HTML: присутствие атрибута означает «истина», значения
// «false» у них нет (selected="false" — всё равно selected). При значении
// false атрибут не ставится вовсе, иначе <option selected="false">
// превращается в выбранную опцию и вытесняет нужную.
const BOOLEAN_ATTRS = new Set([
  "selected", "checked", "disabled", "hidden", "readonly", "multiple", "autofocus",
]);

export function el(tag, attrs = {}, children = []) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (value === undefined || value === null) continue;
    if (key === "class") node.className = value;
    else if (key === "text") node.textContent = value;
    else if (key.startsWith("on") && typeof value === "function") {
      node.addEventListener(key.slice(2).toLowerCase(), value);
    } else if (key === "dataset") Object.assign(node.dataset, value);
    else if (BOOLEAN_ATTRS.has(key)) {
      if (value) node.setAttribute(key, "");
    } else node.setAttribute(key, value);
  }
  for (const child of [children].flat()) {
    if (child === null || child === undefined) continue;
    node.append(child);
  }
  return node;
}

/** Панель диалога: каркас «шапка — тело — подвал».
 * id (необязательно) ставится на панель: по нему сценарии находят диалог. */
export function dialog(title, { onClose, id } = {}) {
  const backdrop = el("div", { class: "dialog-backdrop" });
  const box = el("div", { class: "dialog", role: "dialog", "aria-modal": "true" });
  if (id) box.id = id;
  const header = el("div", { class: "dialog__header" }, [
    el("h2", { text: title }),
    el("button", { class: "btn btn--ghost", type: "button", text: "✕", onClick: onClose }),
  ]);
  const body = el("div", { class: "dialog__body" });
  const footer = el("div", { class: "dialog__footer" });
  box.append(header, body, footer);
  backdrop.appendChild(box);
  return { backdrop, box, body, footer };
}

/** Спросить подтверждение (обещание, true — «да»).
 *  no: null убирает кнопку «Отмена» — остаётся уведомление с одной кнопкой. */
export function confirmBox(message, { title = "Подтверждение", yes = "Да", no = "Отмена" } = {}) {
  return new Promise((resolve) => {
    const { backdrop, body, footer } = dialog(title, { onClose: close });
    body.appendChild(el("p", { text: message }));
    const yesButton = el("button", {
      class: "btn btn--primary", type: "button", text: yes, onClick: () => finish(true),
    });
    const buttons = [yesButton];
    if (no !== null) {
      buttons.push(el("button", { type: "button", text: no, onClick: () => finish(false) }));
    }
    footer.append(...buttons);

    function close() { finish(false); }
    function finish(value) {
      backdrop.remove();
      resolve(value);
    }
    document.body.appendChild(backdrop);
    yesButton.focus();
  });
}

/** Вставить текст в textarea в позицию курсора; если курсор недоступен — в конец. */
export function insertAtCursor(textarea, text) {
  const position = typeof textarea.selectionStart === "number"
    ? textarea.selectionStart
    : textarea.value.length;
  const end = typeof textarea.selectionEnd === "number"
    ? textarea.selectionEnd
    : textarea.value.length;
  textarea.setRangeText(text, position, end, "end");
  textarea.focus();
  textarea.dispatchEvent(new Event("input", { bubbles: true }));
}
