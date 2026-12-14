// search.js — диалог «Поиск…» (шаг 10.1).
//
// Полнотекстовый поиск по документации (GET /api/search): все слова
// запроса должны встретиться в заголовке, разделе или тексте статьи;
// результаты ранжированы по месту вхождения, рядом — фрагмент текста
// с подсвеченным словом. Щелчок по результату открывает статью.

import { api } from "./api.js";
import { dialog, el } from "./dom.js";

export async function openSearch(query, { programId = null, onOpen = null } = {}) {
  const message = el("p", { class: "field-error", role: "alert" });
  const list = el("div", { class: "search-results" });
  const input = el("input", {
    type: "search", class: "search-box", id: "search-query",
    value: query || "", placeholder: "Что искать", autocomplete: "off",
  });

  const { backdrop, body, footer } = dialog("Поиск по документации", {
    id: "search-dialog",
    onClose: () => backdrop.remove(),
  });
  body.append(
    el("p", {
      class: "tree-empty",
      text: "Ищет по заголовкам, разделам и тексту статей: нужны все слова "
        + "запроса; слова от шести букв ищутся и по основе. Вхождение в "
        + "заголовок весит больше, чем в текст.",
    }),
    input,
    message,
    list,
  );
  footer.append(el("button", {
    class: "btn", type: "button", text: "Закрыть", onClick: () => backdrop.remove(),
  }));
  document.body.appendChild(backdrop);
  input.focus();

  input.addEventListener("keydown", (event) => {
    if (event.key === "Enter") run();
  });

  async function run() {
    const queryText = input.value.trim();
    message.textContent = "";
    list.replaceChildren(el("p", { class: "tree-empty", text: "Поиск…" }));
    try {
      const data = await api.search(queryText, { programId });
      render(queryText, data.results);
    } catch (error) {
      list.replaceChildren();
      message.textContent = error.message;
    }
  }

  function render(queryText, results) {
    const words = queryText.toLowerCase().split(/\s+/).filter(Boolean);
    list.replaceChildren();
    if (!results.length) {
      list.append(el("p", { class: "tree-empty", text: "Ничего не найдено." }));
      return;
    }
    const kinds = { user: "Пользовательская", tech: "Техническая" };
    results.forEach((result) => {
      const title = el("button", {
        class: "btn btn--ghost search-result__title", type: "button",
        text: result.Title,
        onClick: () => {
          backdrop.remove();
          if (onOpen) onOpen(result);
        },
      });
      const meta = el("p", { class: "meta" }, [
        `${result.Section} • ${kinds[result.Kind] || result.Kind}`,
      ]);
      list.append(el("div", { class: "search-result" }, [
        title, meta, el("p", { class: "search-result__snippet" },
          highlight(result.Snippet, words)),
      ]));
    });
  }

  function highlight(text, words) {
    const container = el("span", {});
    // подсвечиваются сами слова и их основы (слова от шести букв)
    const variants = new Set();
    for (const word of words) {
      if (!word) continue;
      variants.add(word);
      if (word.length >= 6) variants.add(word.slice(0, -2));
    }
    const pattern = [...variants]
      .sort((a, b) => b.length - a.length)
      .map((word) => word.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"))
      .join("|");
    if (!pattern) {
      container.textContent = text;
      return container;
    }
    let position = 0;
    for (const match of text.matchAll(new RegExp(pattern, "gi"))) {
      if (match.index > position) {
        container.append(text.slice(position, match.index));
      }
      container.append(el("mark", { text: match[0] }));
      position = match.index + match[0].length;
    }
    if (position < text.length) container.append(text.slice(position));
    return container;
  }

  if (query) run();
}
