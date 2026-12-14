// settings.js — диалог «Настройки» (шаги 4.6, 5.1 и 9.1).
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
//
// Проверка SSL-сертификата GitHub ([github] verify_ssl): включена по
// умолчанию; снимается галочкой в сетях с подменённым сертификатом
// (прокси, антивирус), где соединение падает с CERTIFICATE_VERIFY_FAILED.
//
// Вход по паролю (шаг 9.1): включается здесь, когда в базе есть
// пользователь (иначе сервер отвечает 409). Общий сервер в локальной
// сети: адрес 0.0.0.0 и вход по паролю; адрес и порт сервера
// применяются после перезапуска приложения. С включённым входом
// настройки доступны только администратору.

import { api } from "./api.js";
import { confirmBox, dialog, el } from "./dom.js";

const SESSION_HOURS_MAX = 24 * 30;
const PORT_MAX = 65535;

export function openSettings() {
  const message = el("p", { class: "field-error", role: "alert" });
  const confirmRadio = el("input", { type: "radio", name: "changes-mode", value: "confirm" });
  const autoRadio = el("input", { type: "radio", name: "changes-mode", value: "auto" });
  const tokenInput = el("input", {
    class: "editor-input", type: "password", placeholder: "токен не задан",
    autocomplete: "off",
  });
  const sslCheckbox = el("input", { type: "checkbox", id: "settings-github-ssl" });
  const authCheckbox = el("input", { type: "checkbox", id: "settings-auth" });
  const hoursInput = el("input", {
    class: "editor-input", type: "number", min: "1", max: String(SESSION_HOURS_MAX),
  });
  const hostInput = el("input", { class: "editor-input", type: "text", placeholder: "127.0.0.1" });
  const portInput = el("input", {
    class: "editor-input", type: "number", min: "1", max: String(PORT_MAX), placeholder: "8097",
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
    el("div", { class: "radio-group" }, [
      el("label", {}, [
        sslCheckbox,
        el("span", {}, [
          "Проверять SSL-сертификат сервера GitHub",
          el("span", {
            class: "radio-group__hint",
            text: " — снимите галочку, если соединение падает с ошибкой "
              + "CERTIFICATE_VERIFY_FAILED (сеть или антивирус подменяет "
              + "сертификат); применяется сразу после сохранения",
          }),
        ]),
      ]),
    ]),
    el("p", {
      class: "tree-empty",
      text: "Токен нужен только для приватных репозиториев (право чтения содержимого). "
        + "Хранится в локальном config.ini и не показывается в ответах API. "
        + "Публичные репозитории работают без токена. Пустое поле — прежний токен сохраняется.",
    }),
    el("h4", { text: "Общий сервер и вход по паролю:" }),
    el("div", { class: "radio-group" }, [
      el("label", {}, [
        authCheckbox,
        el("span", {}, [
          "Требовать вход по логину и паролю",
          el("span", {
            class: "radio-group__hint",
            text: " — обязательно для общего сервера в локальной сети; включается, когда есть пользователь",
          }),
        ]),
      ]),
    ]),
    el("div", { class: "source-form" }, [
      el("label", {}, [
        el("span", { text: `Срок действия сеанса, часов (1–${SESSION_HOURS_MAX})` }),
        hoursInput,
      ]),
      el("label", {}, [
        el("span", { text: "Адрес сервера (0.0.0.0 — для компьютеров сети)" }),
        hostInput,
      ]),
      el("label", {}, [
        el("span", { text: "Порт сервера" }),
        portInput,
      ]),
    ]),
    el("p", {
      class: "tree-empty",
      text: "Для общего сервера укажите адрес 0.0.0.0 и включите вход по паролю: "
        + "иначе сервер доступен всем компьютерам сети без защиты. Адрес и порт "
        + "сервера применяются после перезапуска приложения. Логин и пароль "
        + "передаются по сети как есть — для выхода в интернет нужен HTTPS.",
    }),
    message,
  );
  footer.append(saveButton, el("button", {
    type: "button", text: "Закрыть", onClick: () => backdrop.remove(),
  }));
  document.body.appendChild(backdrop);

  // Настройки до сохранения: по ним видно, что именно изменилось.
  let loaded = {};

  load().catch((error) => { message.textContent = error.message; });

  async function load() {
    const { settings } = await api.settings();
    loaded = settings;
    const mode = settings["changes.mode"] === "auto" ? "auto" : "confirm";
    confirmRadio.checked = mode === "confirm";
    autoRadio.checked = mode === "auto";
    // Токен скрыт на сервере: «***» означает, что он задан; значение
    // в поле не подставляется, чтобы не вынести секрет в страницу.
    tokenInput.placeholder = settings["github.token"]
      ? "токен задан (введите новый, чтобы заменить)"
      : "токен не задан";
    sslCheckbox.checked = settings["github.verify_ssl"] !== false;
    authCheckbox.checked = settings["auth.enabled"] === true;
    hoursInput.value = settings["auth.session_hours"] ?? "";
    hostInput.value = settings["server.host"] || "";
    portInput.value = settings["server.port"] ?? "";
  }

  async function save() {
    message.textContent = "";
    const mode = autoRadio.checked ? "auto" : "confirm";
    const updates = { "changes.mode": mode };
    const token = tokenInput.value.trim();
    if (token) updates["github.token"] = token;
    updates["github.verify_ssl"] = sslCheckbox.checked;

    const hours = Number.parseInt(hoursInput.value, 10);
    if (!Number.isInteger(hours) || hours < 1 || hours > SESSION_HOURS_MAX) {
      message.textContent = `Срок действия сеанса: целое число часов от 1 до ${SESSION_HOURS_MAX}.`;
      return;
    }
    const port = Number.parseInt(portInput.value, 10);
    if (portInput.value !== "" && (!Number.isInteger(port) || port < 1 || port > PORT_MAX)) {
      message.textContent = "Порт сервера: целое число от 1 до 65535.";
      return;
    }
    updates["auth.enabled"] = authCheckbox.checked;
    updates["auth.session_hours"] = hours;
    const host = hostInput.value.trim();
    if (host) updates["server.host"] = host;
    if (portInput.value !== "") updates["server.port"] = port;

    saveButton.disabled = true;
    try {
      const result = await api.saveSettings(updates);
      backdrop.remove();
      // Уведомление — только когда нужно действие пользователя: вход
      // включён (другие пользователи должны войти), адрес или порт
      // сервера сменятся после перезапуска, база недоступна.
      const after = result.settings || {};
      const turnedOn = after["auth.enabled"] === true && loaded["auth.enabled"] !== true;
      const restart = after["server.host"] !== loaded["server.host"]
        || after["server.port"] !== loaded["server.port"];
      if (turnedOn || restart || result.database !== "ок") {
        let text = result.note || "Настройки сохранены.";
        if (restart) text += " Адрес или порт сервера применятся после перезапуска приложения.";
        await confirmBox(text, { title: "Настройки", yes: "Понятно", no: null });
      }
    } catch (error) {
      message.textContent = error.message;
    } finally {
      saveButton.disabled = false;
    }
  }
}
