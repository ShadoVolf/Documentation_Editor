// releases.js — диалог «Релизы GitHub…» (шаг 9.4).
//
// Релизы источника программы с разобранными записями для истории
// обновлений: непустые строки описания, каждая начинается с
// «Версия тег: ». Выбранные записи становятся предложенными
// (GET/POST /api/programs/{id}/releases) и попадают в историю после
// обычного подтверждения; уже предложенные подсвечены.

import { api } from "./api.js";
import { confirmBox, dialog, el } from "./dom.js";

export async function openReleases({ programId, onDraftsChanged }) {
  const message = el("p", { class: "field-error", role: "alert" });
  const listWrap = el("div", { class: "table-scroll" });

  const { backdrop, body, footer } = dialog("Релизы GitHub", {
    id: "releases-dialog",
    onClose: () => backdrop.remove(),
  });
  body.append(
    el("p", {
      class: "tree-empty",
      text: "Описания релизов репозитория источника. Отметьте записи — "
        + "они станут предложенными и попадут в историю обновлений "
        + "после обычного подтверждения.",
    }),
    message,
    listWrap,
  );
  footer.append(
    el("button", {
      class: "btn", type: "button", text: "Закрыть", onClick: () => backdrop.remove(),
    }),
    el("button", {
      class: "btn btn--primary", type: "button", id: "releases-propose",
      text: "Предложить выбранные", onClick: propose,
    }),
  );
  document.body.appendChild(backdrop);

  let releases = [];

  async function load() {
    message.textContent = "";
    listWrap.replaceChildren(el("p", { class: "tree-empty", text: "Загрузка…" }));
    try {
      const data = await api.programReleases(programId);
      releases = data.releases;
      render(data.source ? `${data.source.RepoFull} (${data.source.Branch})` : "");
    } catch (error) {
      listWrap.replaceChildren();
      message.textContent = error.message;
    }
  }

  function render(sourceLine) {
    const container = el("div", {}, [
      el("p", { class: "tree-empty", text: `Источник: ${sourceLine}` }),
    ]);
    if (!releases.length) {
      container.append(el("p", { class: "tree-empty", text: "Релизов нет." }));
      listWrap.replaceChildren(container);
      return;
    }
    releases.forEach((release, index) => {
      const block = el("div", { class: "release" }, [
        el("h4", { text: `${release.tag}${release.name && release.name !== release.tag ? ` — ${release.name}` : ""}` }),
        el("p", { class: "tree-empty", text: formatDate(release.published_at) }),
      ]);
      release.entries.forEach((entry, entryIndex) => {
        const checkbox = el("input", {
          type: "checkbox", "data-release": String(index), "data-entry": String(entryIndex),
          checked: entry.known ? null : true, disabled: entry.known || undefined,
        });
        if (entry.known) checkbox.removeAttribute("checked");
        block.append(el("label", {}, [
          checkbox,
          el("span", { text: entry.known ? `${entry.text} (уже предложено)` : entry.text }),
        ]));
      });
      container.append(block);
    });
    listWrap.replaceChildren(container);
  }

  async function propose() {
    const chosen = [];
    for (const checkbox of listWrap.querySelectorAll("input[type=checkbox]:checked")) {
      const release = releases[Number(checkbox.dataset.release)];
      const entry = release && release.entries[Number(checkbox.dataset.entry)];
      if (entry) chosen.push({ Text: entry.text, Date: release.published_at });
    }
    if (!chosen.length) {
      message.textContent = "Отметьте хотя бы одну запись.";
      return;
    }
    message.textContent = "";
    try {
      const result = await api.proposeReleases(programId, chosen);
      await load();
      confirmBox(
        `Предложено записей: ${result.proposed}.`
        + (result.duplicates ? ` Пропущено повторов: ${result.duplicates}.` : ""),
        { title: "Релизы GitHub", yes: "Закрыть", no: null },
      );
      if (onDraftsChanged) onDraftsChanged();
    } catch (error) {
      message.textContent = error.message;
    }
  }

  load();
}

function formatDate(value) {
  if (!value) return "";
  const parsed = new Date(value);
  return Number.isNaN(parsed.getTime())
    ? String(value)
    : parsed.toLocaleDateString("ru-RU");
}
