// settings.js — диалог «Настройки» (шаги 4.6 и 5.1).
//
// Переключатель режимов работы с записями истории программы:
// «Спрашивать подтверждение» (по умолчанию) и «Записывать
// автоматически» — для пунктов блока изменений. Значение хранится
// в config.ini в разделе [changes] (параметр mode), сохраняется
// через PUT /api/settings.
//
// Токен GitHub (шаг 5.1): нужен только для приватных репозиториев;
// хранится в config.ini ([github] token) и не возвращается ответами
// API. Пустое поле при сохранении означает «оставить прежний токен».

import { api } from "./api.js";
import { dialog, el } from "./dom.js";

export function openSettings() {
  const message = el("p", { class: "field-error", role: "alert" });
  const confirmRadio = el("input", { type: "radio", name: "changes-mode", value: "confirm" });
  const autoRadio = el("input", { type: "radio", name: "changes-mode", value: "auto" });
  const tokenInput = el("input", {
    class: "editor-input", type: "password", placeholder: "токен не задан",
    autocomplete: "off",
  });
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
    el("h4", { text: "GitHub:" }),
    el("div", { class: "source-form" }, [
      el("label", {}, [
        el("span", { text: "Токен доступа (для приватных репозиториев)" }),
        tokenInput,
      ]),
    ]),
    el("p", {
      class: "tree-empty",
      text: "Токен нужен только для приватных репозиториев (право чтения содержимого). "
        + "Хранится в локальном config.ini и не показывается в ответах API. "
        + "Публичные репозитории работают без токена. Пустое поле — прежний токен сохраняется.",
    }),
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
    // Токен скрыт на сервере: «***» означает, что он задан; значение
    // в поле не подставляется, чтобы не выносить секрет в страницу.
    tokenInput.placeholder = settings["github.token"]
      ? "токен задан (введите новый, чтобы заменить)"
      : "токен не задан";
  }

  async function save() {
    message.textContent = "";
    const mode = autoRadio.checked ? "auto" : "confirm";
    const updates = { "changes.mode": mode };
    const token = tokenInput.value.trim();
    if (token) updates["github.token"] = token;
    try {
      await api.saveSettings(updates);
      backdrop.remove();
    } catch (error) {
      message.textContent = error.message;
    }
  }
}
