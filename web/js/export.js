// export.js — диалог «Экспорт…» (шаг 9.2).
//
// Выбор объёма (статья или документация программы) и формата (Word,
// PDF, статический сайт архивом ZIP). Файл скачивается по адресу API:
// GET /api/docs/{id}/export/{format} или
// GET /api/programs/{id}/export/{format}?kind=user|tech; имя файла
// задаёт сервер в заголовке Content-Disposition.

import { dialog, el } from "./dom.js";

const FORMATS = [
  ["docx", "Word (DOCX)"],
  ["pdf", "PDF"],
  ["html", "Сайт (архив ZIP)"],
];

/** Адрес скачивания по выбранному объёму (проверяется тестами). */
export function buildUrl(scope, format, state) {
  if (scope === "doc") return `/api/docs/${state.docId}/export/${format}`;
  const params = scope === "kind" ? `?kind=${state.kind}` : "";
  return `/api/programs/${state.programId}/export/${format}${params}`;
}

export function openExport(state) {
  const message = el("p", { class: "field-error", role: "alert" });
  const scopeRadios = [
    { value: "doc", title: state.docTitle ? `Статья «${state.docTitle}»` : "Статья",
      hint: "открытая статья со скриншотами", disabled: !state.docId },
    { value: "kind", title: "Документация программы — текущий вид",
      hint: state.kindTitle, disabled: !state.programId },
    { value: "program", title: "Документация программы — оба вида",
      hint: "пользовательская и техническая", disabled: !state.programId },
  ];
  const formatRadios = FORMATS.map(([value, title], index) => ({ value, title, checked: index === 0 }));

  const download = el("button", {
    class: "btn btn--primary", type: "button", text: "Скачать", id: "export-download",
    onClick: () => submit(),
  });

  const { backdrop, body, footer } = dialog("Экспорт документации", {
    id: "export-dialog",
    onClose: () => backdrop.remove(),
  });
  body.append(
    el("p", {
      class: "tree-empty",
      text: "Файл скачивается на этот компьютер: Word и PDF — для печати, "
        + "архив сайта — для публикации без сервера. Имя файла задаёт сервер.",
    }),
    fieldset("Что выгружать", "export-scope", scopeRadios),
    fieldset("Формат", "export-format", formatRadios),
    message,
  );
  footer.append(
    el("button", { class: "btn", type: "button", text: "Закрыть", onClick: () => backdrop.remove() }),
    download,
  );
  document.body.appendChild(backdrop);

  function fieldset(title, name, radios) {
    return el("div", { class: "radio-group" }, [
      el("h4", { text: title }),
      ...radios.map((radio, index) => el("label", {}, [
        el("input", {
          type: "radio", name, value: radio.value,
          checked: radio.checked || index === 0, disabled: radio.disabled || false,
        }),
        el("span", {}, [radio.title,
          el("span", { class: "radio-group__hint", text: ` — ${radio.hint}` })]),
      ])),
    ]);
  }

  function submit() {
    const scope = body.querySelector(`input[name="export-scope"]:not(:disabled):checked`);
    const format = body.querySelector(`input[name="export-format"]:checked`);
    if (!scope || !format) {
      message.textContent = "Выберите, что выгружать и в каком формате.";
      return;
    }
    message.textContent = "";
    window.location.assign(buildUrl(scope.value, format.value, state));
  }
}
