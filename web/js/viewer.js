// viewer.js — экран просмотра статьи (шаг 3.3).
//
// Заголовок, раздел и метаданные, источник GitHub для импортированных
// статей, текст статьи разметкой модуля (markup.js). Ширина текста —
// 900 px с переносом длинных строк.

import { renderMarkdown } from "./markup.js";

/**
 * Показать статью в области просмотра.
 * card — ответ GET /api/docs/{id} (статья, изображения, ревизия, источник).
 */
export function renderArticle(viewPane, card) {
  viewPane.replaceChildren();
  const article = document.createElement("article");
  article.className = "article";

  const title = document.createElement("h1");
  title.className = "article__title";
  title.textContent = card.Title || "(без названия)";

  const meta = document.createElement("div");
  meta.className = "article__meta";
  meta.append(`Раздел: ${card.Section}`);
  if (card.UpdatedAt) meta.append(separator(), `Обновлено: ${formatDate(card.UpdatedAt)}`);
  if (card.UpdatedBy) meta.append(separator(), card.UpdatedBy);
  if (card.Revision) meta.append(separator(), `Ревизия: №${card.Revision.RevNo}`);

  article.append(title, meta);

  if (card.Source && card.Source.Repo) {
    const source = document.createElement("div");
    source.className = "article__source";
    const repo = document.createElement("a");
    repo.href = `https://github.com/${card.Source.Repo}`;
    repo.target = "_blank";
    repo.rel = "noopener";
    repo.textContent = card.Source.Repo;
    source.append("Источник: ", repo);
    if (card.Source.Path) source.append(` / ${card.Source.Path}`);
    if (card.Source.SyncedAt) source.append(` (импорт: ${formatDate(card.Source.SyncedAt)})`);
    article.appendChild(source);
  }

  article.appendChild(renderMarkdown(card.Content, { docId: card.ID, images: card.Images }));
  viewPane.appendChild(article);
}

/** Заглушка при отсутствии статьи (пустая область просмотра). */
export function renderEmpty(viewPane, message) {
  viewPane.replaceChildren();
  const article = document.createElement("article");
  article.className = "article";
  const hint = document.createElement("p");
  hint.className = "article__meta";
  hint.textContent = message || "Выберите статью в дереве разделов.";
  article.appendChild(hint);
  viewPane.appendChild(article);
}

function separator() {
  const span = document.createElement("span");
  span.className = "sep";
  span.textContent = "·";
  return span;
}

function formatDate(value) {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return String(value);
  return date.toLocaleString("ru-RU", { dateStyle: "short", timeStyle: "short" });
}
