// users.js — диалог «Пользователи…» (шаг 9.1).
//
// Список пользователей входа, добавление, изменение имени, роли и пароля,
// удаление (GET/POST /api/users, PUT/DELETE /api/users/{id}). Диалог
// открывает администратор — кнопку прячет js/app.js, а права повторно
// проверяет сервер. Пароли API не возвращает: пустое поле пароля при
// изменении означает «не менять пароль».

import { api } from "./api.js";
import { confirmBox, dialog, el } from "./dom.js";

const ROLE_TITLES = { admin: "администратор", editor: "редактор" };

/** Дата вида 2026-12-11T10:20:30 — как 11.12.2026. */
function formatDate(value) {
  const date = String(value || "").slice(0, 10).split("-");
  return date.length === 3 ? date.reverse().join(".") : String(value || "");
}

export function openUsers() {
  const message = el("p", { class: "field-error", role: "alert" });
  const note = el("p", { class: "tree-empty", text: "Загрузка…" });
  const table = el("table", { class: "users-table" });
  const list = el("div", { class: "table-scroll" }, [table]);

  const loginInput = el("input", {
    type: "text", autocomplete: "off", maxlength: "64", required: true, id: "user-login",
  });
  const nameInput = el("input", {
    type: "text", autocomplete: "off", maxlength: "255", required: true, id: "user-name",
  });
  const passwordInput = el("input", {
    type: "password", autocomplete: "new-password", required: true, id: "user-password",
  });
  const roleSelect = el("select", { id: "user-role" }, [
    el("option", { value: "editor", selected: true, text: "редактор" }),
    el("option", { value: "admin", text: "администратор" }),
  ]);
  const formTitle = el("h4", { text: "Новый пользователь" });
  const saveButton = el("button", {
    class: "btn btn--primary", type: "submit", text: "Добавить", id: "user-save",
  });
  const cancelButton = el("button", {
    class: "btn", type: "button", text: "Отмена", id: "user-cancel", onClick: () => resetForm(),
  });
  const form = el("form", { class: "source-form users-form", id: "users-form", onSubmit: submit }, [
    field("Логин", loginInput),
    field("Имя", nameInput),
    field("Пароль (не меньше 8 символов)", passwordInput),
    field("Роль", roleSelect),
    el("div", { class: "users-form__buttons" }, [saveButton, cancelButton]),
  ]);

  const { backdrop, body, footer } = dialog("Пользователи", {
    id: "users-dialog",
    onClose: () => backdrop.remove(),
  });
  body.append(
    el("p", {
      class: "tree-empty",
      text: "Пользователи входа в редактор. Администратор управляет настройками, "
        + "подключением к базе и пользователями; редактор работает с документацией. "
        + "Имя пользователя — подпись статей, ревизий и решений.",
    }),
    note,
    list,
    formTitle,
    form,
    message,
  );
  footer.append(el("button", {
    type: "button", text: "Закрыть", onClick: () => backdrop.remove(),
  }));
  document.body.appendChild(backdrop);

  let editing = null;   // изменяемый пользователь; null — добавление нового

  load().catch((error) => { message.textContent = error.message; });

  function field(text, control) {
    return el("label", {}, [el("span", { text }), control]);
  }

  function showError(text) {
    message.textContent = text || "";
  }

  async function load() {
    const { users, auth_enabled: authEnabled } = await api.users();
    renderTable(users);
    if (!users.length) {
      note.textContent = "Пользователей нет.";
    } else if (!authEnabled) {
      note.textContent = "Вход по паролю выключен: пользователи нужны только для подписи "
        + "статей. Включите вход в настройках, чтобы требовать пароль.";
    } else {
      note.textContent = "";
    }
  }

  function renderTable(users) {
    const header = el("tr", {}, [
      "Логин", "Имя", "Роль", "Создан", "Действия",
    ].map((text) => el("th", { text })));
    const rows = el("tbody");
    for (const user of users) {
      rows.appendChild(el("tr", {}, [
        el("td", { text: user.Login }),
        el("td", { text: user.Name }),
        el("td", { text: ROLE_TITLES[user.Role] || user.Role }),
        el("td", { text: formatDate(user.CreatedAt) }),
        el("td", {}, [
          el("button", {
            class: "btn", type: "button", text: "Изменить", onClick: () => startEdit(user),
          }),
          el("button", {
            class: "btn btn--danger", type: "button", text: "Удалить",
            onClick: () => removeUser(user),
          }),
        ]),
      ]));
    }
    table.replaceChildren(el("thead", {}, [header]), rows);
  }

  function startEdit(user) {
    editing = user;
    formTitle.textContent = `Изменение: ${user.Login}`;
    loginInput.value = user.Login;
    loginInput.disabled = true;
    nameInput.value = user.Name;
    roleSelect.value = user.Role;
    passwordInput.value = "";
    passwordInput.required = false;
    passwordInput.placeholder = "оставьте пустым, чтобы не менять";
    saveButton.textContent = "Сохранить";
    cancelButton.hidden = false;
    showError("");
    nameInput.focus();
  }

  function resetForm() {
    editing = null;
    formTitle.textContent = "Новый пользователь";
    form.reset();
    loginInput.disabled = false;
    passwordInput.required = true;
    passwordInput.placeholder = "";
    saveButton.textContent = "Добавить";
    cancelButton.hidden = true;
    showError("");
  }

  async function submit(event) {
    event.preventDefault();
    showError("");
    const password = passwordInput.value;
    const payload = { Name: nameInput.value.trim(), Role: roleSelect.value };
    if (editing) {
      if (password) payload.Password = password;
    } else {
      payload.Login = loginInput.value.trim();
      payload.Password = password;
    }
    saveButton.disabled = true;
    try {
      if (editing) {
        await api.updateUser(editing.ID, payload);
      } else {
        await api.addUser(payload);
      }
      resetForm();
      await load();
    } catch (error) {
      showError(error.message);
    } finally {
      saveButton.disabled = false;
    }
  }

  async function removeUser(user) {
    showError("");
    const yes = await confirmBox(
      `Удалить пользователя ${user.Login} (${user.Name})? Его сеансы будут завершены.`,
      { yes: "Удалить" },
    );
    if (!yes) return;
    try {
      await api.deleteUser(user.ID);
      if (editing && editing.ID === user.ID) resetForm();
      await load();
    } catch (error) {
      showError(error.message);
    }
  }
}
