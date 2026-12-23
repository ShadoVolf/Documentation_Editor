// sources.js — импорт документации из GitHub (шаги 5.1–5.6).
//
// Панель «GitHub…» выбранной программы:
//   * список источников (репозиторий, ветка, папка, маска, последняя
//     синхронизация) с добавлением, правкой и удалением (шаг 5.1);
//     у поля «Ветка» — подсказка имён веток с GitHub: имя вводится
//     как на GitHub, посимвольно, включая регистр букв;
//   * диалог просмотра файлов перед импортом: таблица с флажками и
//     состояниями «новый», «изменён», «без изменений», «конфликт»
//     (шаг 5.3). Вид документации для импорта выбирается в диалоге
//     (техническая по умолчанию или пользовательская); состояния
//     считаются по статьям выбранного вида;
//   * ход импорта в фоне и итог: импортировано, обновлено, пропущено,
//     ошибок, предложенных записей об обновлениях (шаги 5.4 и 5.6);
//   * экран конфликтов: сравнение локальной версии и версии из GitHub,
//     кнопки «Взять из GitHub» и «Оставить локальную версию» (шаг 5.5);
//   * диалог «Релизы GitHub…»: описания релизов источника как записи
//     истории обновлений программы (шаг 9.4);
//   * диалог «Issues GitHub…»: открытые и закрытые задачи источника
//     как записи истории обновлений программы.
//
// Токен GitHub вводится в диалоге «Настройки» и хранится только
// в локальном config.ini (см. settings.js).

import { api } from "./api.js";
import { confirmBox, dialog, el } from "./dom.js";
import { openDraftsDialog } from "./changes.js";
import { openIssues } from "./issues.js";
import { openReleases } from "./releases.js";

const STATE_COLORS = {
  new: "var(--color-section)",
  changed: "var(--color-warn)",
  unchanged: "var(--color-hint)",
  conflict: "var(--color-warn)",
  skipped: "var(--color-hint)",
};

function formatDate(value) {
  if (!value) return "";
  const parsed = new Date(value);
  if (Number.isNaN(parsed.getTime())) return String(value);
  return parsed.toLocaleString("ru-RU");
}

// ----------------------------------------------------------------------
// Панель «GitHub…»: источники программы (шаг 5.1)
// ----------------------------------------------------------------------
/** Открыть панель источников программы.
 * onDocsChanged() — обновить дерево после импорта;
 * onDraftsChanged(count) — обновить счётчик предлагаемых записей. */
export function openSourcesPanel({ programId, programName, onDocsChanged, onDraftsChanged }) {
  const message = el("p", { class: "field-error", role: "alert" });
  const listWrap = el("div", {});
  const formWrap = el("div", {});
  const conflictsButton = el("button", {
    class: "btn", type: "button", text: "Конфликты версий…",
    onClick: () => openConflictsPanel({
      programId, programName,
      onResolved: () => {
        reload();
        if (onDocsChanged) onDocsChanged();
      },
      onDraftsChanged,
    }),
  });
  const releasesButton = el("button", {
    class: "btn", type: "button", text: "Релизы GitHub…", id: "sources-releases",
    onClick: () => openReleases({
      programId,
      onDraftsChanged: () => { if (onDraftsChanged) onDraftsChanged(); },
    }),
  });
  const issuesButton = el("button", {
    class: "btn", type: "button", text: "Issues GitHub…", id: "sources-issues",
    onClick: () => openIssues({
      programId,
      onDraftsChanged: () => { if (onDraftsChanged) onDraftsChanged(); },
    }),
  });

  const { backdrop, body, footer } = dialog(
    `GitHub — ${programName || `Программа №${programId}`}`,
    { onClose: () => backdrop.remove(), id: "sources-panel" },
  );
  body.append(
    el("h4", { text: "Источники технической документации:" }),
    listWrap,
    el("h4", { text: "Добавить источник:" }),
    formWrap,
    message,
  );
  footer.append(conflictsButton, releasesButton, issuesButton, el("button", {
    type: "button", text: "Закрыть", onClick: () => backdrop.remove(),
  }));
  document.body.appendChild(backdrop);

  let editingId = null;

  function reload() {
    message.textContent = "";
    load().catch((error) => { message.textContent = error.message; });
  }

  async function load() {
    const { sources } = await api.programSources(programId);
    renderList(sources);
    renderForm();
  }

  function renderList(sources) {
    listWrap.replaceChildren();
    if (!sources.length) {
      listWrap.appendChild(el("p", {
        class: "tree-empty",
        text: "Источников нет. Заполните форму ниже: файлы из репозитория станут технической документацией программы.",
      }));
      conflictsButton.disabled = true;
      return;
    }
    conflictsButton.disabled = false;
    const rows = sources.map((source) => el("tr", {}, [
      el("td", {}, [
        el("div", { class: "source-name", text: source.RepoFull }),
        el("div", {
          class: "source-hint",
          text: source.Path
            ? `ветка ${source.Branch} · папка ${source.Path} · ${source.Include}`
            : `ветка ${source.Branch} · корень · ${source.Include}`,
        }),
      ]),
      el("td", { text: source.LastSyncAt ? formatDate(source.LastSyncAt) : "ещё не импортировался" }),
      el("td", {}, [
        el("button", {
          class: "btn btn--primary", type: "button", text: "Просмотреть…",
          onClick: () => openPreview({ source, programId, onDocsChanged, onDraftsChanged, onChanged: reload }),
        }),
        el("button", {
          class: "btn btn--ghost", type: "button", text: "Изменить",
          onClick: () => { editingId = source.ID; renderForm(source); },
        }),
        el("button", {
          class: "btn btn--ghost", type: "button", text: "Удалить",
          onClick: () => removeSource(source),
        }),
      ]),
    ]));
    listWrap.appendChild(el("table", { class: "changes-table sources-table" }, [
      el("thead", {}, [el("tr", {}, [
        el("th", { text: "Источник" }),
        el("th", { text: "Синхронизация" }),
        el("th", { text: "" }),
      ])]),
      el("tbody", {}, rows),
    ]));
  }

  function renderForm(source) {
    formWrap.replaceChildren();
    if (editingId && !source) {
      editingId = null;  // источник удалён из списка — возврат к добавлению
    }
    const owner = el("input", { class: "editor-input", type: "text", placeholder: "Владелец (например, ShadoVolf)" });
    const repo = el("input", { class: "editor-input", type: "text", placeholder: "Репозиторий (например, MeasureJ2)" });
    // Подсказка имён веток: список загружается с GitHub по кнопке ниже и
    // открывается стрелкой у поля «Ветка». Свой выпадающий список вместо
    // нативного datalist: Chrome фильтрует варианты datalist по значению
    // поля, и с предзаполненным именем ветки (например, «main») список
    // открывается пустым, хотя ветки загружены и счётчик в подсказке
    // верный. Свой список всегда показывает все ветки; имя совпадает
    // с GitHub посимвольно, включая регистр (Main_test и main_test —
    // разные ветки).
    // Имена веток последней загрузки с GitHub — источник выпадающего списка.
    let branchNames = [];
    const branch = el("input", {
      class: "editor-input", type: "text",
      value: source ? source.Branch : "main",
    });
    const branchChoice = el("div", { class: "branch-choices", hidden: true });
    const branchArrow = el("button", {
      class: "btn branch-picker__arrow", type: "button", text: "▾",
      title: "Ветки не загружены: нажмите «Ветки с GitHub…»",
      "aria-expanded": "false", disabled: true,
      onClick: () => (branchChoice.hidden ? showBranchChoices() : hideBranchChoices()),
    });
    const branchPicker = el("div", { class: "branch-picker" }, [branch, branchArrow, branchChoice]);
    const branchHint = el("div", {
      class: "source-hint",
      text: "Имя ветки — как на GitHub, включая регистр букв.",
    });
    const path = el("input", { class: "editor-input", type: "text", placeholder: "Папка (пусто — корень репозитория)" });
    const include = el("input", { class: "editor-input", type: "text", value: source ? source.Include : "*.md" });
    const loadBranchesButton = el("button", {
      class: "btn", type: "button", text: "Ветки с GitHub…", onClick: loadBranches,
    });
    const submitButton = el("button", {
      class: "btn btn--primary", type: "button",
      text: source ? "Сохранить источник" : "Добавить источник",
      onClick: submit,
    });
    if (source) {
      owner.value = source.Owner;
      repo.value = source.Repo;
      path.value = source.Path;
    }
    formWrap.append(
      el("div", { class: "source-form" }, [
        el("label", {}, [el("span", { text: "Владелец" }), owner]),
        el("label", {}, [el("span", { text: "Репозиторий" }), repo]),
        el("label", {}, [el("span", { text: "Ветка" }), branchPicker, branchHint]),
        el("label", {}, [el("span", { text: "Папка" }), path]),
        el("label", {}, [el("span", { text: "Маска файлов" }), include]),
      ]),
      el("div", { class: "images-block__controls", style: "margin-top:6px" }, [
        loadBranchesButton,
        submitButton,
        source ? el("button", {
          class: "btn", type: "button", text: "Отменить правку",
          onClick: () => { editingId = null; renderForm(); },
        }) : "",
      ]),
    );

    // Клик мимо списка и Esc закрывают его: слушатели висят на backdrop,
    // поэтому уходят вместе с диалогом и не влияют на другие формы.
    backdrop.addEventListener("mousedown", (event) => {
      if (!branchPicker.contains(event.target)) hideBranchChoices();
    });
    backdrop.addEventListener("keydown", (event) => {
      if (event.key === "Escape") hideBranchChoices();
    });

    function showBranchChoices() {
      // Список собирается при каждом открытии — всегда все ветки, без
      // фильтрации по значению поля (в отличие от нативного datalist).
      branchChoice.replaceChildren(
        ...branchNames.map((name) => el("button", {
          class: "branch-choices__item", type: "button", text: name,
          onClick: () => { branch.value = name; hideBranchChoices(); branch.focus(); },
        })),
      );
      branchChoice.hidden = false;
      branchArrow.setAttribute("aria-expanded", "true");
    }

    function hideBranchChoices() {
      branchChoice.hidden = true;
      branchArrow.setAttribute("aria-expanded", "false");
    }

    async function loadBranches() {
      message.textContent = "";
      const ownerValue = owner.value.trim();
      const repoValue = repo.value.trim();
      if (!ownerValue || !repoValue) {
        message.textContent = "Заполните владельца и репозиторий, чтобы загрузить ветки.";
        return;
      }
      loadBranchesButton.disabled = true;
      try {
        const { branches } = await api.githubBranches(ownerValue, repoValue);
        branchNames = branches;
        hideBranchChoices();
        branchArrow.disabled = branches.length === 0;
        branchArrow.title = branches.length
          ? `Показать загруженные ветки (${branches.length})`
          : "Ветки не загружены";
        branchHint.textContent = branches.length === 0
          ? "В репозитории нет веток."
          : branches.length === 1
            ? `На GitHub только ветка ${branches[0]} — возможно, остальные не отправлены (git push).`
            : `Веток на GitHub: ${branches.length}. Нажмите стрелку у поля «Ветка» и выберите имя из списка.`;
      } catch (error) {
        message.textContent = error.message;
      } finally {
        loadBranchesButton.disabled = false;
      }
    }

    async function submit() {
      message.textContent = "";
      const payload = {
        Owner: owner.value.trim(), Repo: repo.value.trim(),
        Branch: branch.value.trim() || "main", Path: path.value.trim(),
        Include: include.value.trim() || "*.md",
      };
      try {
        if (editingId) await api.updateSource(editingId, payload);
        else await api.addSource(programId, payload);
        editingId = null;
        renderForm();
        reload();
      } catch (error) {
        message.textContent = error.message;
      }
    }
  }

  async function removeSource(source) {
    const yes = await confirmBox(
      `Удалить источник ${source.RepoFull}? Импортированные статьи останутся.`,
      { title: "Удаление источника", yes: "Удалить" },
    );
    if (!yes) return;
    try {
      await api.deleteSource(source.ID);
      reload();
    } catch (error) {
      message.textContent = error.message;
    }
  }

  reload();
}

// ----------------------------------------------------------------------
// Просмотр файлов перед импортом (шаг 5.3)
// ----------------------------------------------------------------------
function openPreview({ source, programId, onDocsChanged, onDraftsChanged, onChanged }) {
  const message = el("p", { class: "field-error", role: "alert" });
  const tableWrap = el("div", {});
  const countLine = el("p", { class: "tree-empty" });
  // Вид документации, в которую импортируются файлы: техническая —
  // как раньше, пользовательская — «экспорт из GitHub» в неё. Смена
  // вида перезагружает состояния: один и тот же файл в другом виде
  // считается «новым».
  const kindSelect = el("select", { class: "editor-input", id: "import-kind" }, [
    el("option", { value: "tech", text: "Техническая", selected: true }),
    el("option", { value: "user", text: "Пользовательская" }),
  ]);
  kindSelect.addEventListener("change", loadPreview);
  const importButton = el("button", {
    class: "btn btn--primary", type: "button", text: "Импортировать выбранные",
    onClick: startImport,
  });
  importButton.disabled = true;

  const { backdrop, body, footer } = dialog(
    `Импорт из GitHub — ${source.RepoFull}`,
    { onClose: () => backdrop.remove(), id: "import-preview" },
  );
  body.append(
    el("div", { class: "source-form" }, [
      el("label", {}, [
        el("span", { text: "Импортировать в вид документации" }),
        kindSelect,
      ]),
    ]),
    el("p", {
      class: "tree-empty",
      text: "Файлы, которые станут статьями выбранного вида документации. "
        + "Новые и изменённые включены; «без изменений» и конфликты не импортируются.",
    }),
    tableWrap,
    countLine,
    message,
  );
  footer.append(importButton, el("button", {
    type: "button", text: "Закрыть", onClick: () => backdrop.remove(),
  }));
  document.body.appendChild(backdrop);

  tableWrap.replaceChildren(el("p", { class: "tree-empty", text: "Загрузка списка файлов…" }));
  loadPreview().catch((error) => {
    tableWrap.replaceChildren();
    message.textContent = error.message;
  });

  let rows = [];

  async function loadPreview() {
    message.textContent = "";
    importButton.disabled = true;
    importButton.textContent = "Импортировать выбранные";
    tableWrap.replaceChildren(
      el("p", { class: "tree-empty", text: "Загрузка списка файлов…" }),
    );
    const preview = await api.previewSource(source.ID, kindSelect.value);
    renderFiles(preview);
  }

  function renderFiles(preview) {
    rows = preview.files.map((file) => {
      const checked = file.Status === "new" || file.Status === "changed";
      const checkbox = el("input", { type: "checkbox", checked, disabled: file.Status === "skipped" });
      checkbox.checked = checked;
      const state = el("span", {
        class: "source-state",
        text: file.State,
        style: `color: ${STATE_COLORS[file.Status] || "inherit"}`,
      });
      if (file.Reason) state.title = file.Reason;
      const row = el("tr", { class: `source-row source-row--${file.Status}` }, [
        el("td", {}, [checkbox]),
        el("td", {}, [
          el("div", { text: file.Path }),
          el("div", {
            class: "source-hint",
            text: `раздел: ${file.Section} · размер: ${file.Size} Б${file.Reason ? ` · ${file.Reason}` : ""}`,
          }),
        ]),
        el("td", {}, [state]),
      ]);
      checkbox.addEventListener("change", updateCount);
      return { file, checkbox, row };
    });
    tableWrap.replaceChildren();
    tableWrap.appendChild(el("table", { class: "changes-table sources-table" }, [
      el("thead", {}, [el("tr", {}, [
        el("th", { text: "" }), el("th", { text: "Файл" }), el("th", { text: "Состояние" }),
      ])]),
      el("tbody", {}, rows.map((row) => row.row)),
    ]));
    updateCount();
  }

  function updateCount() {
    const counts = {};
    for (const row of rows) {
      counts[row.file.Status] = (counts[row.file.Status] || 0) + 1;
    }
    const parts = [];
    if (counts.new) parts.push(`новых: ${counts.new}`);
    if (counts.changed) parts.push(`изменённых: ${counts.changed}`);
    if (counts.unchanged) parts.push(`без изменений: ${counts.unchanged}`);
    if (counts.conflict) parts.push(`конфликтов: ${counts.conflict}`);
    if (counts.skipped) parts.push(`пропущено: ${counts.skipped}`);
    countLine.textContent = parts.join(" · ") || "файлов нет";
    const selected = rows.filter((row) => row.checkbox.checked);
    importButton.disabled = !selected.length;
    importButton.textContent = selected.length
      ? `Импортировать выбранные (${selected.length})`
      : "Импортировать выбранные";
  }

  async function startImport() {
    message.textContent = "";
    const kind = kindSelect.value;
    const paths = rows.filter((row) => row.checkbox.checked).map((row) => row.file.Path);
    if (!paths.length) return;
    importButton.disabled = true;
    try {
      const { job_id } = await api.importSource(source.ID, paths, kind);
      backdrop.remove();
      openJobDialog(job_id, {
        programId,
        onFinished: () => {
          if (onDocsChanged) onDocsChanged();
          if (onChanged) onChanged();
        },
        onDraftsChanged,
      });
    } catch (error) {
      message.textContent = error.message;
      importButton.disabled = false;
    }
  }
}

// ----------------------------------------------------------------------
// Ход импорта и итог (шаги 5.4 и 5.6)
// ----------------------------------------------------------------------
function openJobDialog(jobId, { programId, onFinished, onDraftsChanged }) {
  const message = el("p", { class: "field-error", role: "alert" });
  const progressLine = el("p", { class: "source-progress", text: "Импорт запущен…" });
  const resultWrap = el("div", {});
  // Единый на весь импорт диалог предложенных записей (шаг 5.6): после
  // завершения импорта он открывается сам, а кнопка ниже открывает его
  // снова, если пользователь закрыл диалог, не решив все записи.
  const draftsOptions = {
    programId,
    onDone: (count) => {
      draftsButton.textContent = count > 0 ? `Предлагаемые записи (${count})…` : "Предлагаемые записи…";
      draftsButton.hidden = count === 0;
      if (onDraftsChanged) onDraftsChanged(count);
    },
  };
  const draftsButton = el("button", {
    class: "btn btn--primary", type: "button", text: "Предлагаемые записи…",
    onClick: () => openDraftsDialog(draftsOptions),
    hidden: true,
  });

  const { backdrop, body, footer } = dialog("Импорт из GitHub", {
    onClose: () => { clearInterval(timer); backdrop.remove(); },
    id: "import-dialog",
  });
  body.append(progressLine, resultWrap, message);
  footer.append(draftsButton, el("button", {
    type: "button", text: "Закрыть", onClick: () => { clearInterval(timer); backdrop.remove(); },
  }));
  document.body.appendChild(backdrop);

  let timer = setInterval(poll, 700);
  poll();

  async function poll() {
    let job;
    try {
      job = await api.job(jobId);
    } catch (error) {
      clearInterval(timer);
      message.textContent = error.message;
      return;
    }
    if (job.Status === "running") {
      progressLine.textContent = `Обработано ${job.Processed} из ${job.Total}…`
        + ` (импортировано: ${job.Imported}, обновлено: ${job.Updated}, пропущено: ${job.Skipped})`;
      return;
    }
    clearInterval(timer);
    progressLine.textContent = "";
    renderResult(job);
    if (job.DraftsProposed > 0) {
      draftsButton.hidden = false;
      draftsButton.textContent = `Предлагаемые записи (${job.DraftsProposed})…`;
      openDraftsDialog(draftsOptions);
    }
    if (onFinished) onFinished();
  }

  function renderResult(job) {
    resultWrap.replaceChildren();
    if (job.Status === "error") {
      message.textContent = job.Error || "Импорт завершился ошибкой.";
    }
    resultWrap.appendChild(el("p", { class: "source-summary", text:
      `Итог: импортировано ${job.Imported}, обновлено ${job.Updated}, `
      + `пропущено ${job.Skipped} из ${job.Total}, ошибок ${job.Errors.length}.`
      + (job.DraftsProposed ? ` Предложено записей об обновлениях: ${job.DraftsProposed}.` : ""),
    }));
    for (const problem of [...job.Errors, ...job.Warnings]) {
      resultWrap.appendChild(el("p", { class: "source-problem", text: `${problem.path}: ${problem.error}` }));
    }
  }
}

// ----------------------------------------------------------------------
// Конфликты версий (шаг 5.5)
// ----------------------------------------------------------------------
/** Экран конфликтов: локальная версия против версии из GitHub.
 * onResolved() — после разрешения конфликта (обновить дерево и список источников);
 * onDraftsChanged(count) — обновить счётчик записей, ожидающих подтверждения. */
export function openConflictsPanel({ programId, programName, onResolved, onDraftsChanged }) {
  const message = el("p", { class: "field-error", role: "alert" });
  const listWrap = el("div", {});

  const { backdrop, body, footer } = dialog(
    `Конфликты версий — ${programName || `Программа №${programId}`}`,
    { onClose: () => backdrop.remove(), id: "conflicts-panel" },
  );
  body.append(
    el("p", {
      class: "tree-empty",
      text: "Статьи, изменённые локально после импорта, когда файл в репозитории тоже изменился. "
        + "Выберите версию для каждой статьи.",
    }),
    listWrap,
    message,
  );
  footer.append(el("button", {
    type: "button", text: "Закрыть", onClick: () => backdrop.remove(),
  }));
  document.body.appendChild(backdrop);

  load().catch((error) => { message.textContent = error.message; });

  async function load() {
    message.textContent = "";
    const { conflicts } = await api.programConflicts(programId);
    renderConflicts(conflicts);
  }

  function renderConflicts(conflicts) {
    listWrap.replaceChildren();
    if (!conflicts.length) {
      listWrap.appendChild(el("p", { class: "tree-empty", text: "Конфликтов нет." }));
      return;
    }
    for (const conflict of conflicts) {
      listWrap.appendChild(renderConflict(conflict));
    }
  }

  function renderConflict(conflict) {
    const localView = el("pre", { class: "conflict-text", text: conflict.LocalContent || "(пусто)" });
    const remoteView = el("pre", { class: "conflict-text", text: conflict.RemoteContent || "(не удалось загрузить)" });
    const item = el("div", { class: "conflict-item" }, [
      el("div", { class: "conflict-item__head" }, [
        el("span", { text: conflict.DocTitle || conflict.Slug }),
        el("span", {
          class: "source-hint",
          text: `${conflict.Source} · ${conflict.Path} · ${conflict.Reason}`,
        }),
      ]),
      el("div", { class: "conflict-compare" }, [
        el("div", { class: "conflict-compare__pane" }, [
          el("h4", { text: "Локальная версия" }), localView,
        ]),
        el("div", { class: "conflict-compare__pane" }, [
          el("h4", { text: "Версия из GitHub" }), remoteView,
        ]),
      ]),
      el("div", { class: "images-block__controls" }, [
        el("button", {
          class: "btn btn--primary", type: "button", text: "Взять из GitHub",
          onClick: () => resolve(conflict, "take_github"),
        }),
        el("button", {
          class: "btn", type: "button", text: "Оставить локальную версию",
          onClick: () => resolve(conflict, "keep_local"),
        }),
      ]),
    ]);
    return item;
  }

  async function resolve(conflict, action) {
    message.textContent = "";
    try {
      const { drafts: before } = await api.changeDrafts(programId);
      await api.resolveConflict(conflict.DocID, action);
      await load();
      if (onResolved) onResolved();
      // «Взять из GitHub» обновляет статью и предлагает записи об
      // обновлениях: единый диалог открывается, как после импорта (шаг 5.6).
      if (action === "take_github") {
        const { drafts } = await api.changeDrafts(programId);
        if (drafts.length > before.length) {
          openDraftsDialog({ programId, onDone: onDraftsChanged });
        }
      }
    } catch (error) {
      message.textContent = error.message;
    }
  }
}
