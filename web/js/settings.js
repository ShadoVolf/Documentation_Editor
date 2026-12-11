// settings.js — диалог «Настройки» (шаг 4.6).
//
// Переключатель режимов работы с записями истории программы:
// «Спрашивать подтверждение» (по умолчанию) и «Записывать
// автоматически» — для пунктов блока изменений. Значение хранится
// в config.ini в разделе [changes] (параметр mode), сохраняется
// через PUT /api/settings.

import { api } from "./api.js";
import { dialog, el } from "./dom.js";

export function openSettings() {
  const message = el("p", { class: "field-error", role: "alert" });
  const confirmRadio = el("input", { type: "radio", name: "changes-mode", value: "confirm" });
  const autoRadio = el("input", { type: "radio", name: "changes-mode", value: "auto" });
  const saveButton = el("button", {
    class: "btn btn--primary", type: "button", text: "Сохранить",
    onClick: save,
  });

  const { backdrop, body, footer } = dialog("Настройки", {
    onClose: () => backdrop.remove(),
  });
  body.append(
    el("h4", { text: "Записи об обновлениях программы:" }),
    el("div", { class: "radio-group" }, [
      el("label", {}, [
        confirmRadio,
        el("span", {}, [
          "Спрашивать подтверждение",
          el("span", {
            class: "radio-group__hint",
            text: " — записи попадают в историю только после подтверждения",
          }),
        ]),
      ]),
      el("label", {}, [
        autoRadio,
        el("span", {}, [
          "Записывать автоматически",
          el("span", {
            class: "radio-group__hint",
            text: " — пункты блока изменений записываются сразу, записи по сравнению ревизий требуют подтверждения",
          }),
        ]),
      ]),
    ]),
    message,
  );
  footer.append(saveButton, el("button", {
    type: "button", text: "Закрыть", onClick: () => backdrop.remove(),
  }));
  document.body.appendChild(backdrop);

  load().catch((error) => { message.textContent = error.message; });

  async function load() {
    const { settings } = await api.settings();
    const mode = settings["changes.mode"] === "auto" ? "auto" : "confirm";
    confirmRadio.checked = mode === "confirm";
    autoRadio.checked = mode === "auto";
  }

  async function save() {
    message.textContent = "";
    const mode = autoRadio.checked ? "auto" : "confirm";
    try {
      await api.saveSettings({ "changes.mode": mode });
      backdrop.remove();
    } catch (error) {
      message.textContent = error.message;
    }
  }
}
