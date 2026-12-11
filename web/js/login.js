// login.js — страница входа по паролю (шаг 9.1).
//
// Состояние страницы узнаётся из GET /api/auth/me:
//   * вход не требуется (auth.enabled = false) или сеанс уже есть —
//     сразу открывается документация;
//   * пользователей ещё нет — форма создания первого администратора
//     (POST /api/auth/setup);
//   * иначе — форма входа (POST /api/auth/login): логин и пароль.
//
// После входа возвращается адрес, с которого ушли на эту страницу
// (#program=…&kind=…&doc=…): его приносит js/api.js. Когда база
// недоступна, вход невозможен — на странице предлагается мастер
// подключения (js/setup.js); им можно пользоваться на самом сервере.

import { api } from "./api.js";
import { openSetupWizard } from "./setup.js";

const elements = {
  lead: document.getElementById("login-lead"),
  loginForm: document.getElementById("login-form"),
  login: document.getElementById("login"),
  password: document.getElementById("password"),
  loginSubmit: document.getElementById("login-submit"),
  setupForm: document.getElementById("setup-form"),
  setupLogin: document.getElementById("setup-login"),
  setupName: document.getElementById("setup-name"),
  setupPassword: document.getElementById("setup-password"),
  setupConfirm: document.getElementById("setup-confirm"),
  setupSubmit: document.getElementById("setup-submit"),
  error: document.getElementById("login-error"),
  setupButton: document.getElementById("setup-button"),
};

function showError(message) {
  elements.error.textContent = message || "";
}

function goHome() {
  location.replace(`/${location.hash}`);
}

async function boot() {
  let me;
  try {
    me = await api.me();
  } catch (error) {
    showError(`Сервер недоступен: ${error.message}`);
    return;
  }
  if (!me.required || me.user) {
    goHome();
    return;
  }
  if (me.database === "недоступна") {
    showError(
      `База данных недоступна: ${me.detail || ""} Вход невозможен, пока `
      + "база не отвечает.",
    );
    elements.setupButton.hidden = false;
  }
  if (me.setup) {
    elements.lead.textContent = "Пользователей ещё нет: создайте администратора.";
    elements.loginForm.hidden = true;
    elements.setupForm.hidden = false;
  }
}

elements.loginForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  showError("");
  elements.loginSubmit.disabled = true;
  try {
    await api.login(elements.login.value.trim(), elements.password.value);
    goHome();
  } catch (error) {
    showError(error.message);
    elements.password.value = "";
    elements.password.focus();
  } finally {
    elements.loginSubmit.disabled = false;
  }
});

elements.setupForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  showError("");
  const login = elements.setupLogin.value.trim();
  const name = elements.setupName.value.trim();
  const password = elements.setupPassword.value;
  if (!name) {
    showError("Имя: укажите имя — им подписываются статьи и решения.");
    return;
  }
  if (password !== elements.setupConfirm.value) {
    showError("Пароли не совпадают.");
    return;
  }
  elements.setupSubmit.disabled = true;
  try {
    await api.firstAdmin({ Login: login, Password: password, Name: name });
    goHome();
  } catch (error) {
    showError(error.message);
  } finally {
    elements.setupSubmit.disabled = false;
  }
});

// Мастер подключения: открыт, когда база недоступна.
elements.setupButton.addEventListener("click", () => {
  openSetupWizard({ mandatory: false });
});

boot();
