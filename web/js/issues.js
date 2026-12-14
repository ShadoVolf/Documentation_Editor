// issues.js — диалог «Issues GitHub…».
//
// Задачи (issues) источника программы — открытые и закрытые
// (GET/POST /api/programs/{id}/issues). Каждая задача — одна запись
// «Задача #N: заголовок» с датой закрытия (открытые — датой создания).
// Выбранные задачи становятся предложенными и попадают в историю
// обновлений после обычного подтверждения; уже предложенные подсвечены.
// Переключатель «Все / Открытые / Закрытые» меняет выборку на сервере.

import { api } from "./api.js";
import { confirmBox, dialog, el } from "./dom.js";

const STATE_FILTERS = [
  { key: "all", label: "Все" },
  { key: "open", label: "Открытые" },
  { key: "closed", label: "Закрытые" },
];

export async function openIssues({ programId, onDraftsChanged }) {
  const message = el("p", { class: "field-error", role: "alert" });
  const filterWrap = el("div", { class: "images-block__controls" });
  const listWrap = el("div", { class: "table-scroll" });

  const { backdrop, body, footer } = dialog("Issues GitHub", {
    id: "issues-dialog",
    onClose: () => backdrop.remove(),
  });
  body.append(
    el("p", {
      class: "tree-empty",
      text: "Задачи репозитория источника — открытые и закрытые. Отметьте их — "
        + "они станут предложенными записями и попадут в историю обновлений "
        + "после обычного подтверждения.",
    }),
    filterWrap,
    message,
    listWrap,
  );
  footer.append(
    el("button", {
      class: "btn", type: "button", text: "Закрыть", onClick: () => backdrop.remove(),
    }),
    el("button", {
      class: "btn btn--primary", type: "button", id: "issues-propose",
      text: "Предложить выбранные", onClick: propose,
    }),
  );
  document.body.appendChild(backdrop);

  let issues = [];
  let state = "all";
  let sourceLine = "";
  const filterButtons = [];

  for (const item of STATE_FILTERS) {
    const button = el("button", {
      class: "btn", type: "button", text: item.label,
      onClick: () => { state = item.key; load(); },
    });
    button.dataset.state = item.key;
    filterButtons.push(button);
    filterWrap.append(button);
  }

  function markActive() {
    for (const button of filterButtons) {
      button.classList.toggle("btn--primary", button.dataset.state === state);
    }
  }

  async function load() {
    markActive();
    message.textContent = "";
    listWrap.replaceChildren(el("p", { class: "tree-empty", text: "Загрузка…" }));
    try {
      const data = await api.programIssues(programId, state);
      issues = data.issues;
      sourceLine = data.source ? `${data.source.RepoFull} (${data.source.Branch})` : "";
      render();
    } catch (error) {
      issues = [];
      listWrap.replaceChildren();
      message.textContent = error.message;
    }
  }

  function render() {
    const container = el("div", {}, [
      el("p", { class: "tree-empty", text: `Источник: ${sourceLine}` }),
    ]);
    if (!issues.length) {
      container.append(el("p", {
        class: "tree-empty",
        text: state === "closed" ? "Закрытых задач нет." : "Задач нет.",
      }));
      listWrap.replaceChildren(container);
      return;
    }
    issues.forEach((issue, index) => {
      const checkbox = el("input", {
        type: "checkbox", "data-issue": String(index),
        checked: issue.known ? null : true, disabled: issue.known || undefined,
      });
      if (issue.known) checkbox.removeAttribute("checked");
      const stateBadge = el("span", {
        class: "source-state",
        text: issue.state === "closed" ? "закрыта" : "открыта",
        style: `color: ${issue.state === "closed" ? "var(--color-hint)" : "var(--color-warn)"}`,
      });
      const hint = el("div", { class: "source-hint" });
      hint.textContent = issueDateLine(issue)
        + (issue.labels.length ? ` · метки: ${issue.labels.join(", ")}` : "")
        + (issue.known ? " (уже предложено)" : "");
      container.append(el("div", { class: "release" }, [
        el("label", {}, [
          checkbox,
          el("span", { text: `#${issue.number} ${issue.title}` }),
          stateBadge,
        ]),
        hint,
      ]));
    });
    listWrap.replaceChildren(container);
  }

  async function propose() {
    const chosen = [];
    for (const checkbox of listWrap.querySelectorAll("input[type=checkbox]:checked")) {
      const issue = issues[Number(checkbox.dataset.issue)];
      if (issue) chosen.push({ Text: issue.text, Date: issue.date });
    }
    if (!chosen.length) {
      message.textContent = "Отметьте хотя бы одну задачу.";
      return;
    }
    message.textContent = "";
    try {
      const result = await api.proposeIssues(programId, chosen);
      await load();
      confirmBox(
        `Предложено записей: ${result.proposed}.`
        + (result.duplicates ? ` Пропущено повторов: ${result.duplicates}.` : ""),
        { title: "Issues GitHub", yes: "Закрыть", no: null },
      );
      if (onDraftsChanged) onDraftsChanged();
    } catch (error) {
      message.textContent = error.message;
    }
  }

  load();
}

function issueDateLine(issue) {
  const value = issue.state === "closed" ? issue.closed_at : issue.created_at;
  const parsed = value ? new Date(value) : null;
  const date = parsed && !Number.isNaN(parsed.getTime())
    ? parsed.toLocaleDateString("ru-RU")
    : "";
  if (issue.state === "closed") return `закрыта ${date}`;
  return `создана ${date || ""}`.trim();
}
