// settings.js — диалог «Настройки» (шаги 4.6, 5.1, 9.1 и 11.1).
//
// Переключатель режимов работы с записями истории программы:
// «Спрашивать подтверждение» (по умолчанию) и «Записывать
// автоматически» — для пунктов блока изменений. Значение хранится
// в config.ini в разделе [changes] (параметр mode), сохраняется
// через PUT /api/settings.
//
// Токен GitHub (шаг 5.1): нужен для приватных репозиториев; с токеном
// лимит запросов GitHub — 5 000 в час вместо 60. Хранится в config.ini
// ([github] token) и не возвращается ответами API целиком: сохранённый
// токен виден маской «ghp_••••••0Dly» (первые и последние символы),
// а убирается кнопкой «Убрать токен». Пустое поле при сохранении
// означает «оставить прежний токен».
//
// Доступ по сети (шаг 11.1): одной галочкой «Доступ с других компьютеров
// сети» — адрес сервера 0.0.0.0 и обязательный вход по паролю; отдельно
// править config.ini не нужно. Адрес и порт применяются после перезапуска.
//
// Источник входа (шаг 11.1): «Пользователи приложения» (таблица app_user,
// создаются в разделе «Пользователи» ниже) или общая таблица «Пользователи»
// базы данных — как в RoketBot: логин и пароль проверяются в общей базе,
// роль «Администратор» даёт право редактирования, остальные роли работают
// в режиме чтения. Кнопка «Проверить таблицу» показывает, найдена ли
// таблица и сколько в ней пользователей и администраторов.
//
// С включённым входом настройки доступны только администратору.

import { api } from "./api.js";
import { confirmBox, dialog, el } from "./dom.js";
import { mountUsersPanel } from "./users.js";

const SESSION_HOURS_MAX = 24 * 30;
const PORT_MAX = 65535;
const LOOPBACK_HOST = "127.0.0.1";
const NETWORK_HOST = "0.0.0.0";

/** Адрес не петлевой: сервер отвечает другим компьютерам сети. */
function isNetworkHost(host) {
  const value = String(host || "").trim().toLowerCase().replace(/^\[|\]$/g, "");
  if (!value || value === "localhost" || value === "::1") return false;
  return !value.startsWith("127.");
}

export function openSettings() {
  const message = el("p", { class: "field-error", role: "alert" });
  const confirmRadio = el("input", { type: "radio", name: "changes-mode", value: "confirm" });
  const autoRadio = el("input", { type: "radio", name: "changes-mode", value: "auto" });
  const tokenInput = el("input", {
    class: "editor-input", type: "password", placeholder: "токен не задан",
    autocomplete: "off",
  });
  // Статус сохранённого токена: маска вида «ghp_••••••0Dly» — видно,
  // что токен сохранён и какой именно, не раскрывая секрет целиком.
  const tokenStatus = el("div", { class: "source-hint", text: "Токен не задан." });
  const removeTokenButton = el("button", {
    class: "btn", type: "button", text: "Убрать токен", hidden: true,
    onClick: removeToken,
  });
  const sslCheckbox = el("input", { type: "checkbox", id: "settings-github-ssl" });
  const networkCheckbox = el("input", {
    type: "checkbox", id: "settings-network",
    onChange: () => applyNetworkSwitch(),
  });
  const authCheckbox = el("input", { type: "checkbox", id: "settings-auth" });
  const localRadio = el("input", {
    type: "radio", name: "auth-source", value: "local",
    onChange: () => applySourceSwitch(),
  });
  const dbRadio = el("input", {
    type: "radio", name: "auth-source", value: "db",
    onChange: () => applySourceSwitch(),
  });
  const checkDbButton = el("button", {
    class: "btn", type: "button", text: "Проверить таблицу", onClick: checkDbTable,
  });
  const dbCheckStatus = el("p", { class: "tree-empty", text: "" });
  const usersTableInput = el("input", {
    class: "editor-input", type: "text", placeholder: "пользователи", maxlength: "64",
  });
  const adminRoleInput = el("input", {
    class: "editor-input", type: "text", placeholder: "Администратор", maxlength: "64",
  });
  const hoursInput = el("input", {
    class: "editor-input", type: "number", min: "1", max: String(SESSION_HOURS_MAX),
  });
  const hostInput = el("input", { class: "editor-input", type: "text", placeholder: LOOPBACK_HOST });
  const portInput = el("input", {
    class: "editor-input", type: "number", min: "1", max: String(PORT_MAX), placeholder: "8097",
  });
  // Документы ТУ (PDF): папка на машине запуска сервера и отключаемое
  // преобразование в текст для поиска.
  const pdfFolderInput = el("input", {
    class: "editor-input", type: "text",
    placeholder: "например, C:\\ТУ\\pdf или /srv/tu",
  });
  const pdfTextCheckbox = el("input", { type: "checkbox", id: "settings-pdf-text" });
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
        tokenStatus,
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
      text: "Токен нужен для приватных репозиториев; с ним и публичные "
        + "работают надёжнее — лимит запросов 5 000 в час вместо 60. "
        + "Хранится в локальном config.ini, в настройках виден маской "
        + "(например, ghp_••••••0Dly). Пустое поле при сохранении — прежний "
        + "токен не меняется; кнопка «Убрать токен» удаляет его.",
    }),
    el("h4", { text: "Общий доступ и вход по паролю:" }),
    el("div", { class: "radio-group" }, [
      el("label", {}, [
        networkCheckbox,
        el("span", {}, [
          "Доступ с других компьютеров сети",
          el("span", {
            class: "radio-group__hint",
            text: " — сервер слушает адрес 0.0.0.0 и требует вход по логину "
              + "и паролю; адрес применяется после перезапуска приложения",
          }),
        ]),
      ]),
      el("label", {}, [
        authCheckbox,
        el("span", {}, [
          "Требовать вход по логину и паролю",
          el("span", {
            class: "radio-group__hint",
            text: " — обязательно при доступе по сети; на этом компьютере вход можно отключить",
          }),
        ]),
      ]),
    ]),
    el("div", { class: "radio-group", style: "margin-top:8px" }, [
      el("label", {}, [
        localRadio,
        el("span", {}, [
          "Пользователи приложения",
          el("span", {
            class: "radio-group__hint",
            text: " — логин и пароль хранятся здесь, создаются в разделе «Пользователи» ниже",
          }),
        ]),
      ]),
      el("label", {}, [
        dbRadio,
        el("span", {}, [
          "Таблица «Пользователи» базы данных",
          el("span", {
            class: "radio-group__hint",
            text: " — как в RoketBot: логин и пароль проверяются в общей базе; "
              + "роль «Администратор» редактирует документацию, остальные роли — только чтение",
          }),
        ]),
      ]),
    ]),
    el("div", { class: "source-form", id: "settings-db-params" }, [
      el("label", {}, [
        el("span", { text: "Таблица пользователей (в базе приложения)" }),
        usersTableInput,
      ]),
      el("label", {}, [
        el("span", { text: "Роль администратора (полный доступ)" }),
        adminRoleInput,
      ]),
      el("div", { class: "users-form__buttons" }, [checkDbButton]),
      dbCheckStatus,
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
      text: "Галочка «Доступ с других компьютеров сети» сама ставит адрес 0.0.0.0 "
        + "и включает вход по паролю — править config.ini не нужно. Если сеть "
        + "блокирует порт, разрешите его в брандмауэре Windows. Адрес и порт "
        + "сервера применяются после перезапуска приложения. Логин и пароль "
        + "передаются по сети как есть — для выхода в интернет нужен HTTPS.",
    }),
    el("h4", { text: "Документы ТУ (PDF):"}),
    el("div", { class: "source-form" }, [
      el("label", {}, [
        el("span", { text: "Папка PDF на этом компьютере (сервере) — одна, для совместимости" }),
        pdfFolderInput,
      ]),
    ]),
    el("div", { class: "radio-group" }, [
      el("label", {}, [
        pdfTextCheckbox,
        el("span", {}, [
          "Преобразовывать PDF с текстовым слоем в текст для поиска",
          el("span", {
            class: "radio-group__hint",
            text: " — снимите галочку, чтобы всегда показывать страницы как "
              + "изображения без текста; у сканов текста нет в любом случае",
          }),
        ]),
      ]),
    ]),
    el("p", {
      class: "tree-empty",
      text: "Файлы открываются кнопкой «ТУ (PDF)…». Список папок с названиями "
        + "(алиасами) ведётся в самой панели «ТУ (PDF)…» кнопкой «Добавить папку…» "
        + "(администратор) — папки сохраняются в config.ini на этом компьютере "
        + "секциями [pdf_docs.*]; это поле остаётся для одной папки без названия. "
        + "У файла с текстовым слоем текст используется для поиска и показывается "
        + "по кнопке «Текст страницы»; сканы без текстового слоя показываются "
        + "только как изображения.",
    }),
    message,
    el("h4", { text: "Пользователи входа" }),
    el("p", {
      class: "tree-empty",
      text: "Администратор редактирует документацию, меняет настройки и управляет "
        + "пользователями; остальные роли читают документацию. Создайте "
        + "администратора, прежде чем включать доступ по сети.",
    }),
  );
  mountUsersPanel(body);
  footer.append(saveButton, removeTokenButton, el("button", {
    type: "button", text: "Закрыть", onClick: () => backdrop.remove(),
  }));
  document.body.appendChild(backdrop);

  // Настройки до сохранения: по ним видно, что именно изменилось.
  let loaded = {};

  load().catch((error) => { message.textContent = error.message; });

  async function load() {
    const data = await api.settings();
    const settings = data.settings;
    loaded = settings;
    const mode = settings["changes.mode"] === "auto" ? "auto" : "confirm";
    confirmRadio.checked = mode === "confirm";
    autoRadio.checked = mode === "auto";
    // Токен скрыт на сервере: видна только маска «ghp_••••••0Dly»
    // (github_token_hint); значение в поле не подставляется, чтобы
    // не вынести секрет в страницу.
    applyTokenStatus(data.github_token_hint || "");
    sslCheckbox.checked = settings["github.verify_ssl"] !== false;
    authCheckbox.checked = settings["auth.enabled"] === true;
    hoursInput.value = settings["auth.session_hours"] ?? "";
    hostInput.value = settings["server.host"] || "";
    portInput.value = settings["server.port"] ?? "";
    networkCheckbox.checked = isNetworkHost(settings["server.host"]);
    const source = settings["auth.source"] === "db" ? "db" : "local";
    localRadio.checked = source === "local";
    dbRadio.checked = source === "db";
    usersTableInput.value = settings["auth.users_table"] || "";
    adminRoleInput.value = settings["auth.admin_role"] || "";
    pdfFolderInput.value = settings["pdf.folder"] || "";
    pdfTextCheckbox.checked = settings["pdf.text_search"] !== false;
    applySourceSwitch();
  }

  /** Галочка «Доступ по сети»: адрес 0.0.0.0 и вход по паролю — вместе. */
  function applyNetworkSwitch() {
    if (networkCheckbox.checked) {
      if (!isNetworkHost(hostInput.value)) hostInput.value = NETWORK_HOST;
      authCheckbox.checked = true;
    } else {
      hostInput.value = LOOPBACK_HOST;
    }
    message.textContent = "";
  }

  /** Источник входа: параметры общей таблицы видны только в режиме «db». */
  function applySourceSwitch() {
    const dbMode = dbRadio.checked;
    for (const control of document.querySelectorAll(
      "#settings-db-params > label, #settings-db-params > div, #settings-db-params > p",
    )) {
      control.hidden = !dbMode;
    }
    if (!dbMode) dbCheckStatus.textContent = "";
  }

  /** Проверка общей таблицы «Пользователи» (GET /api/auth/db-check). */
  async function checkDbTable() {
    message.textContent = "";
    dbCheckStatus.textContent = "Проверка…";
    dbCheckButton.disabled = true;
    try {
      // Проверяются значения из полей — ещё до сохранения настроек.
      const result = await api.dbCheck({
        users_table: usersTableInput.value.trim() || "пользователи",
        admin_role: adminRoleInput.value.trim() || "Администратор",
      });
      if (result.ok) {
        dbCheckStatus.textContent = `Таблица «${result.users_table}» найдена: вход готов. `
          + `Колонки: ${result.login_col} / ${result.password_col}`
          + `${result.role_col ? " / " + result.role_col : ""}; `
          + `пользователей: ${result.users}, администраторов: ${result.admins}.`;
      } else {
        dbCheckStatus.textContent = `Таблица не готова: ${result.detail}`;
      }
    } catch (error) {
      dbCheckStatus.textContent = "";
      message.textContent = error.message;
    } finally {
      dbCheckButton.disabled = false;
    }
  }

  /** Показать состояние сохранённого токена: маска или «не задан». */
  function applyTokenStatus(hint) {
    tokenStatus.textContent = hint
      ? `Сохранён токен ${hint} — введите новый, чтобы заменить.`
      : "Токен не задан.";
    tokenInput.placeholder = hint
      ? "токен задан (введите новый, чтобы заменить)"
      : "токен не задан";
    removeTokenButton.hidden = !hint;
  }

  async function removeToken() {
    message.textContent = "";
    const yes = await confirmBox(
      "Убрать сохранённый токен GitHub? Приватные репозитории станут "
      + "недоступны, а лимит запросов без токена — 60 в час.",
      { title: "Убрать токен" },
    );
    if (!yes) return;
    removeTokenButton.disabled = true;
    try {
      const result = await api.removeGithubToken();
      tokenInput.value = "";
      applyTokenStatus(result.github_token_hint || "");
    } catch (error) {
      message.textContent = error.message;
    } finally {
      removeTokenButton.disabled = false;
    }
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
    if (networkCheckbox.checked && !authCheckbox.checked) {
      // Сервер всё равно откажется запускаться с внешним адресом без входа:
      // сообщаем сразу, без обращения к настройкам.
      message.textContent = "Для доступа с других компьютеров сети вход по паролю "
        + "обязателен — включите «Требовать вход по логину и паролю».";
      return;
    }
    updates["auth.enabled"] = authCheckbox.checked;
    updates["auth.session_hours"] = hours;
    updates["auth.source"] = dbRadio.checked ? "db" : "local";
    updates["auth.users_table"] = usersTableInput.value.trim() || "пользователи";
    updates["auth.admin_role"] = adminRoleInput.value.trim() || "Администратор";
    const host = hostInput.value.trim();
    if (host) updates["server.host"] = host;
    if (portInput.value !== "") updates["server.port"] = port;
    // Документы ТУ (PDF): пустая папка — функция не задана (панель
    // сообщит об этом); галочка текста применяется как есть.
    updates["pdf.folder"] = pdfFolderInput.value.trim();
    updates["pdf.text_search"] = pdfTextCheckbox.checked;

    saveButton.disabled = true;
    try {
      const result = await api.saveSettings(updates);
      const after = result.settings || {};
      const turnedOn = after["auth.enabled"] === true && loaded["auth.enabled"] !== true;
      const restart = after["server.host"] !== loaded["server.host"]
        || after["server.port"] !== loaded["server.port"];
      if (turnedOn || restart || result.database !== "ок") {
        let text = result.note || "Настройки сохранены.";
        if (restart) text += " Адрес или порт сервера применятся после перезапуска приложения.";
        if (turnedOn) text += " Чтобы применить вход для этого компьютера, обновите страницу.";
        await confirmBox(text, { title: "Настройки", yes: "Понятно", no: null });
        loaded = after;  // настройки теперь совпадают с сохранёнными
      } else {
        loaded = after;
        message.textContent = result.note || "Настройки сохранены.";
      }
    } catch (error) {
      message.textContent = error.message;
    } finally {
      saveButton.disabled = false;
    }
  }
}
