// pdfdocs.js — панель «ТУ (PDF)…»: документы ТУ из PDF-файлов на сервере.
//
// Папка с PDF задаётся в настройках на машине запуска сервера
// (config.ini, раздел [pdf], параметр folder). Панель показывает список
// файлов папки и просмотрщик:
//   * страница файла — изображение PNG, которое готовит сервер
//     (PyMuPDF): сканы без текстового слоя показываются всегда так,
//     у файлов с текстовым слоем картинки тоже остаются основой показа;
//   * у файла с текстовым слоем доступен текст страницы и поиск
//     по всем файлам папки; преобразование в текст отключаемо в
//     настройках сервера (pdf.text_search = false) — тогда остаётся
//     только просмотр картинками;
//   * поиск ищет страницы, где встречаются все слова запроса, и
//     показывает фрагмент текста с вхождением; щелчок по результату
//     открывает страницу файла.

import { api } from "./api.js";
import { dialog, el } from "./dom.js";

// Доступные масштабы страницы (высота рендера растёт с масштабом).
const SCALES = [1, 1.5, 2, 3];

function formatSize(bytes) {
  if (bytes >= 1024 * 1024) return `${(bytes / 1024 / 1024).toFixed(1)} МБ`;
  if (bytes >= 1024) return `${Math.round(bytes / 1024)} КБ`;
  return `${bytes} Б`;
}

/** Открыть панель документов ТУ из PDF. */
export function openPdfPanel() {
  const message = el("p", { class: "field-error", role: "alert" });
  const hint = el("p", { class: "tree-empty", hidden: true });

  // Левая колонка: поиск по PDF и список файлов (или результаты поиска).
  const searchInput = el("input", {
    class: "editor-input", type: "text",
    placeholder: "Поиск по тексту PDF", autocomplete: "off",
  });
  const searchButton = el("button", {
    class: "btn", type: "button", text: "Найти", onClick: runSearch,
  });
  const listWrap = el("div", { class: "pdf-list" });

  // Правая колонка: просмотрщик страницы.
  const viewerTitle = el("div", { class: "pdf-viewer__title", text: "Выберите файл слева" });
  const viewerBadge = el("span", { class: "pdf-badge", hidden: true });
  const prevButton = el("button", {
    class: "btn", type: "button", text: "◀", title: "Предыдущая страница",
    onClick: () => goPage(page - 1), disabled: true,
  });
  const nextButton = el("button", {
    class: "btn", type: "button", text: "▶", title: "Следующая страница",
    onClick: () => goPage(page + 1), disabled: true,
  });
  const pageInput = el("input", {
    class: "pdf-page-input", type: "number", min: "1", value: "1",
    title: "Номер страницы", onKeyDown: (event) => {
      if (event.key === "Enter") {
        const number = Number.parseInt(pageInput.value, 10);
        if (Number.isFinite(number)) goPage(number);
      }
    },
  });
  const pagesLabel = el("span", { class: "pdf-viewer__meta", text: "из —" });
  const scaleSelect = el("select", {
    class: "pdf-scale", title: "Масштаб страницы",
    onChange: () => { if (currentName) showPage(); },
  }, SCALES.map((value) => el("option", {
    value: String(value), text: `×${value}`,
    selected: value === 2,
  })));
  const textButton = el("button", {
    class: "btn btn--ghost", type: "button", text: "Текст страницы",
    title: "Показать текст страницы (если у файла есть текстовый слой)",
    onClick: toggleText, hidden: true,
  });
  const imageWrap = el("div", { class: "pdf-page-wrap" });
  const textWrap = el("pre", { class: "pdf-page-text", hidden: true });
  const viewerMeta = el("div", { class: "source-hint" });

  const { backdrop, body, footer } = dialog("Документы ТУ (PDF)", {
    onClose: () => backdrop.remove(),
    id: "pdf-panel",
  });
  body.append(el("div", { class: "pdf-panel" }, [
    el("div", { class: "pdf-side" }, [
      el("div", { class: "pdf-search-row" }, [searchInput, searchButton]),
      hint,
      listWrap,
    ]),
    el("div", { class: "pdf-viewer" }, [
      el("div", { class: "pdf-viewer__head" }, [viewerTitle, viewerBadge]),
      el("div", { class: "pdf-viewer__toolbar" }, [
        prevButton,
        el("span", { class: "pdf-viewer__pages" }, [
          el("span", { text: "Стр." }),
          pageInput,
          pagesLabel,
        ]),
        nextButton,
        el("span", { class: "pdf-viewer__spacer" }),
        el("span", { class: "pdf-viewer__meta", text: "Масштаб:" }),
        scaleSelect,
        textButton,
      ]),
      imageWrap,
      textWrap,
      viewerMeta,
    ]),
  ]), message);
  footer.append(el("button", {
    type: "button", text: "Закрыть", onClick: () => backdrop.remove(),
  }));
  document.body.appendChild(backdrop);

  let files = [];          // список файлов папки
  let textSearch = true;   // преобразование в текст включено в настройках
  let currentName = null;  // открытый файл
  let page = 1;            // открытая страница (нумерация с 1)
  let pageCount = 0;       // страниц в открытом файле
  let textVisible = false; // показан текст страницы вместо картинки

  load().catch((error) => { message.textContent = error.message; });

  // ----------------------------------------------------------------------
  // Список файлов и поиск
  // ----------------------------------------------------------------------
  async function load() {
    message.textContent = "";
    const data = await api.pdfDocs();
    files = data.files || [];
    textSearch = data.text_search !== false;
    hint.textContent = data.hint || "";
    hint.hidden = !data.hint;
    renderFiles();
  }

  function renderFiles() {
    listWrap.replaceChildren();
    if (!files.length) {
      listWrap.appendChild(el("p", {
        class: "tree-empty",
        text: hint.hidden ? "В папке нет PDF-файлов." : "",
      }));
      return;
    }
    const rows = files.map((file) => el("div", {
      class: "pdf-file" + (file.Name === currentName ? " selected" : ""),
      onClick: () => openFile(file.Name),
    }, [
      el("div", { class: "pdf-file__name", text: file.Name }),
      el("div", { class: "pdf-file__meta" }, [
        el("span", {
          text: file.Error
            ? file.Error
            : `${file.Pages} стр. · ${formatSize(file.Size)}`,
        }),
        badge(file),
      ]),
    ]));
    listWrap.append(...rows);
  }

  /** Метка файла: «текст» — есть текстовый слой, «скан» — только картинки. */
  function badge(file) {
    if (file.Error) return el("span");
    const label = file.HasText ? "текст" : "скан";
    const title = file.HasText
      ? "Есть текстовый слой: доступен поиск по тексту"
      : "Скан без текстового слоя: страницы показываются как изображения";
    return el("span", { class: `pdf-badge${file.HasText ? "" : " pdf-badge--scan"}`, text: label, title });
  }

  async function runSearch() {
    message.textContent = "";
    const query = searchInput.value.trim();
    if (!query) return;
    searchButton.disabled = true;
    try {
      const data = await api.pdfSearch(query);
      renderResults(data.results || [], query);
    } catch (error) {
      message.textContent = error.message;
    } finally {
      searchButton.disabled = false;
    }
  }

  function renderResults(results, query) {
    listWrap.replaceChildren();
    listWrap.appendChild(el("button", {
      class: "btn btn--ghost", type: "button", text: "← К списку файлов",
      onClick: renderFiles,
    }));
    if (!results.length) {
      listWrap.appendChild(el("p", {
        class: "tree-empty",
        text: "Ничего не найдено: сканы без текстового слоя не ищутся — "
          + "у ищемых файлов должен быть текстовый слой.",
      }));
      return;
    }
    for (const result of results) {
      listWrap.appendChild(el("div", {
        class: "pdf-file",
        onClick: () => openFile(result.Name, result.Page),
      }, [
        el("div", { class: "pdf-file__name", text: result.Name }),
        el("div", { class: "pdf-file__meta" }, [
          el("span", { text: `стр. ${result.Page} из ${result.Pages}` }),
        ]),
        el("div", { class: "pdf-file__snippet", text: result.Snippet }),
      ]));
    }
    void query;
  }

  // ----------------------------------------------------------------------
  // Просмотр файла
  // ----------------------------------------------------------------------
  async function openFile(name, pageNumber = 1) {
    message.textContent = "";
    try {
      const info = await api.pdfFileInfo(name);
      currentName = name;
      pageCount = info.Pages;
      page = Math.min(Math.max(1, pageNumber), Math.max(1, pageCount));
      viewerTitle.textContent = name;
      viewerBadge.textContent = info.HasText ? "текст" : "скан";
      viewerBadge.className = `pdf-badge${info.HasText ? "" : " pdf-badge--scan"}`;
      viewerBadge.hidden = false;
      viewerBadge.title = info.HasText
        ? "Есть текстовый слой: доступен текст страницы и поиск"
        : "Скан без текстового слоя: страницы показываются как изображения";
      textButton.hidden = !info.Searchable;
      // Скан и отключённый в настройках текст одинаково означают: только картинки.
      viewerMeta.textContent = info.Searchable
        ? "Есть текстовый слой: доступен текст страницы и поиск по файлу."
        : "Текст недоступен: страницы показываются как изображения."
          + (info.HasText && !textSearch
            ? " Преобразование в текст отключено в настройках сервера (pdf.text_search = false)."
            : "");
      textVisible = false;
      textWrap.hidden = true;
      imageWrap.hidden = false;
      syncNav();
      renderFiles();
      await showPage();
    } catch (error) {
      message.textContent = error.message;
    }
  }

  function syncNav() {
    pagesLabel.textContent = `из ${pageCount}`;
    pageInput.value = String(page);
    pageInput.max = String(Math.max(1, pageCount));
    prevButton.disabled = page <= 1;
    nextButton.disabled = page >= pageCount;
  }

  async function showPage() {
    if (!currentName) return;
    message.textContent = "";
    syncNav();
    const placeholder = el("div", { class: "pdf-loading", text: "Загрузка страницы…" });
    imageWrap.replaceChildren(placeholder);
    const image = el("img", {
      alt: `Страница ${page} файла ${currentName}`,
      src: api.pdfPageImageUrl(currentName, page, scaleSelect.value),
      onLoad: () => placeholder.remove(),
    });
    image.addEventListener("error", () => {
      placeholder.textContent = "Страница не загрузилась.";
    });
    imageWrap.appendChild(image);
  }

  function goPage(number) {
    if (!currentName) return;
    const target = Math.min(Math.max(1, number), Math.max(1, pageCount));
    if (target === page && !textVisible) return;
    page = target;
    if (textVisible) {
      // Текст следуем за страницей: снова показываем картинку и текст.
      textVisible = true;
      showPage();
      showText();
    } else {
      showPage();
    }
  }

  /** Показать текст страницы вместо картинки (или вернуть картинку). */
  async function toggleText() {
    message.textContent = "";
    if (textVisible) {
      textVisible = false;
      textWrap.hidden = true;
      imageWrap.hidden = false;
      textButton.classList.remove("btn--primary");
      return;
    }
    await showText();
  }

  async function showText() {
    textButton.disabled = true;
    try {
      const data = await api.pdfPageText(currentName, page);
      textWrap.textContent = (data.text || "").trim()
        || "На этой странице нет текста (пустая страница или скан).";
      textVisible = true;
      textWrap.hidden = false;
      imageWrap.hidden = true;
      textButton.classList.add("btn--primary");
      syncNav();
    } catch (error) {
      message.textContent = error.message;
    } finally {
      textButton.disabled = false;
    }
  }
}
