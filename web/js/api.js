// api.js — обращение к API сервера.
// Все запросы, изменяющие данные, отправляются с заголовком
// X-Requested-With (требование защиты сервера). Ошибки приходят
// в виде {detail: "сообщение на русском"} и показываются пользователю.

const XRW = { "X-Requested-With": "XMLHttpRequest" };

/** Запрос JSON с обработкой ошибок. Бросает ApiError с сообщением. */
async function request(method, url, { body, params, raw } = {}) {
  let target = url;
  if (params) {
    const query = new URLSearchParams();
    for (const [key, value] of Object.entries(params)) {
      if (value !== undefined && value !== null) query.set(key, value);
    }
    const suffix = query.toString();
    if (suffix) target += (url.includes("?") ? "&" : "?") + suffix;
  }
  const options = { method, headers: { ...XRW } };
  if (body !== undefined) {
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(body);
  }
  const response = await fetch(target, options);
  if (raw) return response;
  if (!response.ok) {
    let detail = `Сервер ответил ${response.status}`;
    let data;
    let field, conflict;
    try {
      data = await response.json();
      if (data && data.detail) detail = data.detail;
      field = data && data.field;
      conflict = data && data.conflict;
    } catch { /* ответ без тела JSON */ }
    if (response.status === 401) redirectToLogin();
    const error = new ApiError(detail, response.status);
    error.field = field;
    error.conflict = conflict;
    error.remote = data && data.remote;   // публикация 409: текст из репозитория (9.3)
    error.article = data && data.article;
    throw error;
  }
  if (response.status === 204) return null;
  return response.json();
}

export class ApiError extends Error {
  constructor(message, status) {
    super(message);
    this.status = status;
  }
}

/** Истёк сеанс или вход обязателен (шаг 9.1): уйти на страницу входа.
 *  Адрес (#program=…&doc=…) сохраняется и возвращается на место после входа. */
function redirectToLogin() {
  if (location.pathname.endsWith("/login.html")) return;
  location.replace(`/login.html${location.hash}`);
}

export const api = {
  get: (url, params) => request("GET", url, { params }),
  post: (url, body) => request("POST", url, { body }),
  put: (url, body) => request("PUT", url, { body }),
  delete: (url) => request("DELETE", url),

  health: () => request("GET", "/api/health"),
  programs: () => request("GET", "/api/programs"),

  docs: ({ programId, kind, q } = {}) =>
    request("GET", "/api/docs", { params: { program_id: programId, kind, q } }),
  doc: (id) => request("GET", `/api/docs/${id}`),
  createDoc: (payload) => request("POST", "/api/docs", { body: payload }),
  updateDoc: (id, payload) => request("PUT", `/api/docs/${id}`, { body: payload }),
  deleteDoc: (id) => request("DELETE", `/api/docs/${id}`),

  revisions: (docId) => request("GET", `/api/docs/${docId}/revisions`),
  revision: (revId) => request("GET", `/api/revisions/${revId}`),
  diff: (docId, fromRev, toRev) =>
    request("GET", `/api/docs/${docId}/diff`, { params: { from_rev: fromRev, to_rev: toRev } }),
  restore: (revId) => request("POST", `/api/revisions/${revId}/restore`, { body: {} }),

  images: (docId) => request("GET", `/api/docs/${docId}/images`),
  imageUrl: (docId, placeholder) => `/api/docs/${docId}/images/${encodeURIComponent(placeholder)}`,
  uploadImage: (docId, file, placeholder) => {
    const form = new FormData();
    form.append("file", file, file.name);
    if (placeholder) form.append("placeholder", placeholder);
    return fetch(`/api/docs/${docId}/images`, { method: "POST", headers: XRW, body: form })
      .then(async (response) => {
        if (!response.ok) {
          let detail = `Сервер ответил ${response.status}`;
          try {
            const data = await response.json();
            if (data && data.detail) detail = data.detail;
          } catch { /* пустое тело */ }
          throw new ApiError(detail, response.status);
        }
        return response.json();
      });
  },
  deleteImage: (docId, placeholder) =>
    request("DELETE", `/api/docs/${docId}/images/${encodeURIComponent(placeholder)}`),

  // История обновлений программы и предложенные записи (шаг 4.1).
  programChanges: (programId) =>
    request("GET", `/api/programs/${programId}/changes`),
  addProgramChange: (programId, text) =>
    request("POST", `/api/programs/${programId}/changes`, { body: { Text: text } }),
  updateChange: (changeId, text) =>
    request("PUT", `/api/changes/${changeId}`, { body: { Text: text } }),
  deleteChange: (changeId) => request("DELETE", `/api/changes/${changeId}`),

  changeDrafts: (programId) =>
    request("GET", `/api/programs/${programId}/change-drafts`),
  editChangeDraft: (draftId, text) =>
    request("PUT", `/api/change-drafts/${draftId}`, { body: { Text: text } }),
  approveChangeDraft: (draftId) =>
    request("POST", `/api/change-drafts/${draftId}/approve`, { body: {} }),
  rejectChangeDraft: (draftId) =>
    request("POST", `/api/change-drafts/${draftId}/reject`, { body: {} }),
  approveChangeDrafts: (programId, ids) =>
    request("POST", `/api/programs/${programId}/change-drafts/approve`, { body: { IDs: ids } }),

  settings: () => request("GET", "/api/settings"),
  saveSettings: (settings) =>
    request("PUT", "/api/settings", { body: { settings } }),
  removeGithubToken: () => request("DELETE", "/api/settings/token"),

  // Мастер первого запуска (шаг 6.2): проверка соединения и
  // сохранение параметров подключения в config.ini.
  setupCheck: (payload) => request("POST", "/api/setup/check", { body: payload }),
  setupSave: (payload) => request("POST", "/api/setup/save", { body: payload }),

  // Вход по паролю и пользователи (шаги 9.1 и 11.1).
  me: () => request("GET", "/api/auth/me"),
  login: (login, password) =>
    request("POST", "/api/auth/login", { body: { Login: login, Password: password } }),
  logout: () => request("POST", "/api/auth/logout", { body: {} }),
  firstAdmin: (payload) => request("POST", "/api/auth/setup", { body: payload }),
  users: () => request("GET", "/api/users"),
  addUser: (payload) => request("POST", "/api/users", { body: payload }),
  updateUser: (userId, payload) => request("PUT", `/api/users/${userId}`, { body: payload }),
  deleteUser: (userId) => request("DELETE", `/api/users/${userId}`),
  // Готовность общей таблицы «Пользователи» (auth.source = db); параметры —
  // значения из формы настроек ещё до сохранения.
  dbCheck: (params) => request("GET", "/api/auth/db-check", { params }),

  // Источники документации и импорт из GitHub (шаги 5.1–5.5).
  programSources: (programId) =>
    request("GET", `/api/programs/${programId}/sources`),
  githubBranches: (owner, repo) =>
    request("GET", "/api/github/branches", { params: { owner, repo } }),
  addSource: (programId, payload) =>
    request("POST", `/api/programs/${programId}/sources`, { body: payload }),
  updateSource: (sourceId, payload) =>
    request("PUT", `/api/sources/${sourceId}`, { body: payload }),
  deleteSource: (sourceId) =>
    request("DELETE", `/api/sources/${sourceId}`),
  // kind — вид документации, в который импортируются файлы (tech/user):
  // по нему считаются состояния при просмотре и создаётся статья.
  previewSource: (sourceId, kind) =>
    request("POST", `/api/sources/${sourceId}/preview?kind=${kind || "tech"}`, { body: {} }),
  importSource: (sourceId, paths, kind) =>
    request("POST", `/api/sources/${sourceId}/import`, {
      body: { Paths: paths, Kind: kind || "tech" },
    }),
  job: (jobId) => request("GET", `/api/jobs/${jobId}`),
  programConflicts: (programId) =>
    request("GET", `/api/programs/${programId}/conflicts`),
  resolveConflict: (docId, action) =>
    request("POST", `/api/conflicts/${docId}/resolve`, { body: { Action: action } }),

  // Публикация статей в GitHub (шаг 9.3).
  publishInfo: (docId) => request("GET", `/api/docs/${docId}/publish-info`),
  publishDoc: (docId, payload) =>
    request("POST", `/api/docs/${docId}/publish`, { body: payload }),

  // Релизы GitHub (шаг 9.4).
  programReleases: (programId) =>
    request("GET", `/api/programs/${programId}/releases`),
  proposeReleases: (programId, entries) =>
    request("POST", `/api/programs/${programId}/releases`, { body: { Entries: entries } }),

  // Задачи GitHub (issues) — открытые и закрытые.
  programIssues: (programId, state) =>
    request("GET", `/api/programs/${programId}/issues`, { params: { state } }),
  proposeIssues: (programId, entries) =>
    request("POST", `/api/programs/${programId}/issues`, { body: { Entries: entries } }),

  // Полнотекстовый поиск (шаг 10.1).
  search: (q, { programId = null, kind = null, limit = 30 } = {}) =>
    request("GET", "/api/search", {
      params: { q, program_id: programId, kind, limit },
    }),

  // Документы ТУ из PDF-файлов на сервере: папки с алиасами, поиск по
  // текстовым слоям, текст и изображение страницы.
  pdfDocs: () => request("GET", "/api/pdfdocs"),
  pdfAddFolder: (path, alias) =>
    request("POST", "/api/pdfdocs/folders", { body: { path, alias } }),
  pdfUpdateFolder: (key, path, alias) =>
    request("PUT", `/api/pdfdocs/folders/${encodeURIComponent(key)}`, { body: { path, alias } }),
  pdfDeleteFolder: (key) =>
    request("DELETE", `/api/pdfdocs/folders/${encodeURIComponent(key)}`),
  pdfSearch: (q, limit = 30) =>
    request("GET", "/api/pdfdocs/search", { params: { q, limit } }),
  pdfFileInfo: (folderId, name) =>
    request("GET", `/api/pdfdocs/${encodeURIComponent(folderId)}/info/${encodeURIComponent(name)}`),
  pdfFileText: (folderId, name) =>
    request("GET", `/api/pdfdocs/${encodeURIComponent(folderId)}/text/${encodeURIComponent(name)}`),
  pdfPageText: (folderId, name, page) =>
    request("GET", `/api/pdfdocs/${encodeURIComponent(folderId)}/pages/${encodeURIComponent(name)}/${page}/text`),
  pdfPageImageUrl: (folderId, name, page, scale) =>
    `/api/pdfdocs/${encodeURIComponent(folderId)}/pages/${encodeURIComponent(name)}/${page}/image`
    + (scale ? `?scale=${scale}` : ""),
};
