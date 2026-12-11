// setup.js — мастер подключения при первом запуске (шаг 6.2).
//
// Открывается автоматически, когда база недоступна или config.ini создан
// при первом запуске (в адресе страницы есть #setup — его добавляет
// main.py). Позволяет проверить параметры соединения
// (POST /api/setup/check) и сохранить их в config.ini
// (POST /api/setup/save), после чего страница перезагружается
// и открывается документация.
//
// Сохранённый пароль не показывается: пустое поле пароля означает
// «использовать сохранённый пароль» — так же, как в диалоге «Настройки».

import { api } from "./api.js";
import { el } from "./dom.js";

export function openSetupWizard({ mandatory = false } = {}) {
  // Один экземпляр мастера: повторный вызов заменяет панель.
  const existing = document.querySelector(".setup-backdrop");
  if (existing) existing.remove();

  const message = el("p", { class: "field-error", role: "alert" });
  const hint = el("p", {
    class: "tree-empty",
    text: "Укажите параметры сервера MySQL и нажмите «Проверить соединение». "
      + "Если таблицы приложения ещё не созданы, они появятся при первом "
      + "запуске сервера или скриптом tools/db_init.py.",
  });
  const messages = el("ul", { class: "setup-messages" });

  const fields = {
    host: input("text", "127.0.0.1", "адрес сервера MySQL"),
    port: input("text", "3306", "порт сервера"),
    name: input("text", "dashboard", "имя базы"),
    user: input("text", "doceditor", "имя пользователя базы"),
    password: input("password", "", "пароль базы"),
    author: input("text", "unknown", "подпись статей и ревизий"),
    appPort: input("text", "8097", "порт сервера приложения"),
  };
  fields.port.inputMode = "numeric";
  fields.appPort.inputMode = "numeric";

  function input(type, placeholder, title) {
    return el("input", { type, placeholder, autocomplete: "off", title });
  }

  function labeled(text, control) {
    return el("label", {}, [el("span", { text }), control]);
  }

  const checkButton = el("button", {
    class: "btn", type: "button", text: "Проверить соединение", onClick: check,
  });
  const saveButton = el("button", {
    class: "btn btn--primary", type: "button", text: "Сохранить и открыть", onClick: save,
  });

  const backdrop = el("div", { class: "dialog-backdrop setup-backdrop" });
  const box = el("div", { class: "dialog setup-dialog", role: "dialog", "aria-modal": "true", id: "setup-dialog" });
  const headerChildren = [el("h2", { text: "Подключение к базе данных" })];
  if (!mandatory) {
    headerChildren.push(el("button", {
      class: "btn btn--ghost", type: "button", text: "✕", onClick: () => backdrop.remove(),
    }));
  }
  const body = el("div", { class: "dialog__body" }, [
    hint,
    el("div", { class: "setup-grid" }, [
      labeled("Сервер базы данных", fields.host),
      labeled("Порт", fields.port),
      labeled("Имя базы", fields.name),
      labeled("Пользователь базы", fields.user),
      labeled("Пароль базы", fields.password),
      labeled("Имя автора", fields.author),
      labeled("Порт приложения", fields.appPort),
    ]),
    el("p", {
      class: "tree-empty",
      text: "Пустое поле пароля — использовать сохранённый пароль "
        + "(сохранённый пароль не показывается).",
    }),
    messages,
    message,
  ]);
  const footer = el("div", { class: "dialog__footer" }, [checkButton, saveButton]);
  box.append(el("div", { class: "dialog__header" }, headerChildren), body, footer);
  backdrop.appendChild(box);
  document.body.appendChild(backdrop);

  load().catch((error) => {
    // Настройки прочитать не удалось (например, база недоступна при
    // включённом входе): поля остаются пустыми, параметры можно ввести.
    message.textContent = `Текущие настройки прочитать не удалось: ${error.message} `
      + "Заполните поля вручную; пустой пароль оставит сохранённый.";
  });

  function payload() {
    return {
      host: fields.host.value.trim(),
      port: Number(fields.port.value) || 3306,
      name: fields.name.value.trim(),
      user: fields.user.value.trim(),
      password: fields.password.value,
    };
  }

  function renderMessages(list) {
    messages.textContent = "";
    for (const line of list || []) messages.appendChild(el("li", { text: line }));
  }

  async function load() {
    const { settings } = await api.settings();
    fields.host.value = settings["database.host"] || "";
    fields.port.value = settings["database.port"] || "";
    fields.name.value = settings["database.name"] || "";
    fields.user.value = settings["database.user"] || "";
    fields.author.value = settings["user.name"] || "";
    fields.appPort.value = settings["server.port"] || "";
    fields.password.placeholder = settings["database.password"]
      ? "пароль сохранён — оставьте поле пустым"
      : "пароль базы";
  }

  async function check() {
    message.textContent = "";
    checkButton.disabled = true;
    renderMessages([]);
    try {
      const result = await api.setupCheck(payload());
      if (result.ok === false) {
        // Ошибка соединения приходит с кодом 200: показываем подробность.
        message.textContent = result.detail || "Не удалось проверить соединение.";
      } else {
        renderMessages(result.messages);
      }
    } catch (error) {
      message.textContent = error.message;
    } finally {
      checkButton.disabled = false;
    }
  }

  async function save() {
    message.textContent = "";
    saveButton.disabled = true;
    renderMessages([]);
    try {
      const result = await api.setupSave({
        ...payload(),
        user_name: fields.author.value.trim(),
        server_port: Number(fields.appPort.value) || null,
      });
      renderMessages(result.messages);
      messages.appendChild(el("li", { text: result.note || "Параметры сохранены." }));
      // Сохранённые параметры применяются при перезагрузке страницы:
      // открывается документация (критерий шага 6.2).
      setTimeout(() => {
        location.hash = "";
        location.reload();
      }, 1200);
    } catch (error) {
      message.textContent = error.message;
      saveButton.disabled = false;
    }
  }
}
