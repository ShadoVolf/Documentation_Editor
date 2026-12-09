// Модуль каркаса интерфейса (шаг 1.5): показывает состояние приложения.
// Дерево статей, редактор и предпросмотр подключаются на этапах 2–5.

async function loadHealth() {
  const version = document.getElementById("health-version");
  const database = document.getElementById("health-database");
  const mysql = document.getElementById("health-mysql");
  const user = document.getElementById("health-user");
  const errorLine = document.getElementById("health-error");
  try {
    const response = await fetch("/api/health", {
      headers: { "X-Requested-With": "XMLHttpRequest" },
    });
    if (!response.ok) throw new Error(`Сервер ответил ${response.status}`);
    const data = await response.json();
    version.textContent = data.version;
    user.textContent = data.user || "—";
    mysql.textContent = data.server_version || "—";
    database.textContent = data.database;
    database.classList.toggle("ok", data.database === "ок");
    database.classList.toggle("bad", data.database !== "ок");
    errorLine.textContent = "";
  } catch (error) {
    version.textContent = "—";
    database.textContent = "недоступна";
    database.classList.add("bad");
    errorLine.textContent = `Не удалось получить состояние: ${error.message}`;
  }
}

loadHealth();
setInterval(loadHealth, 30000);
