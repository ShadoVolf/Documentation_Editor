// pdfdocs.js — панель «ТУ (PDF)…»: документы ТУ из PDF-файлов на сервере.
//
// Папки с PDF задаются на машине запуска сервера: единичная папка —
// в настройках (config.ini, [pdf] folder), остальные — кнопкой
// «Добавить папку…» в самой панели (только администратор; секции
// [pdf_docs.<ключ>] в config.ini с path и alias — названием папки
// в интерфейсе). Панель показывает:
//   * список папок (выбор в выпадающем списке) и файлы выбранной папки:
//     имя и размер — сразу, страницы и метка «текст»/«скан» добираются
//     в фоне (сервер не открывает PDF при составлении списка, поэтому
//     большая папка видна мгновенно);
//   * страница файла — изображение PNG, которое готовит сервер
//     (PyMuPDF): сканы без текстового слоя показываются всегда так,
//     у файлов с текстовым слоем картинки тоже остаются основой показа;
//   * у файла с текстовым слоем доступен текст страницы; преобразование
//     в текст отключаемо в настройках сервера (pdf.text_search = false) —
//     тогда остаётся только просмотр картинками;
//   * поиск по всем папкам: страницы, где встречаются все слова запроса,
//     с фрагментом текста; щелчок по результату открывает страницу файла.

import { api } from "./api.js";
import { confirmBox, dialog, el } from "./dom.js";

// Доступные масштабы страницы (высота рендера растёт с масштабом).
const SCALES = [1, 1.5, 2, 3];

// Сколько файлов параллельно добирают сведения о страницах и тексте.
const INFO_CONCURRENCY = 3;

function formatSize(bytes) {
  if (bytes >= 1024 * 1024) return `${(bytes / 1024 / 1024).toFixed(1)} МБ`;
  if (bytes >= 1024) return `${Math.round(bytes / 1024)} КБ`;
  return `${bytes} Б`;
}

/** Открыть панель документов ТУ из PDF. admin — права администратора
 *  (добавление и удаление папок). */
export function openPdfPanel({ admin = false } = {}) {
  const message = el("p", { class: "field-error", role: "alert" });
  const hint = el("p", { class: "tree-empty", hidden: true });

  // Выбор папки и управление папками.
  const folderSelect = el("select", {
    class: "pdf-folder-select",
    title: "Папка с PDF на сервере",
    onChange: () => showFolder(),
  });
  const addFolderButton = el("button", {
    class: "btn", type: "button", text: "Добавить папку…",
    title: "Добавить папку с PDF (config.ini на сервере)",
    onClick: () => showFolderForm(null),
  });
  const editFolderButton = el("button", {
    class: "btn btn--ghost", type: "button", text: "Править…",
    title: "Путь или название выбранной папки",
    onClick: () => showFolderForm(currentFolderId()),
  });
  const deleteFolderButton = el("button", {
    class: "btn btn--ghost", type: "button", text: "Удалить",
    title: "Убрать папку из настроек (файлы не удаляются)",
    onClick: removeCurrentFolder,
  });
  const folderForm = el("div", { class: "pdf-folder-form", hidden: true });

  // Левая колонка: поиск по всем папкам и список файлов выбранной папки.
  const searchInput = el("input", {
    class: "editor-input", type: "text",
    placeholder: "Поиск по тексту всех папок", autocomplete: "off",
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
      el("div", { class: "pdf-folder-row" }, [folderSelect]),
      admin ? el("div", { class: "pdf-folder-actions" }, [
        addFolderButton, editFolderButton, deleteFolderButton,
      ]) : el("span"),
      folderForm,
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

  let folders = [];        // папки из GET /api/pdfdocs
  let textSearch = true;   // преобразование в текст включено в настройках
  let currentFolder = null;   // ключ выбранной папки
  let currentName = null;     // открытый файл
  let page = 1;               // открытая страница (нумерация с 1)
  let pageCount = 0;          // страниц в открытом файле
  let textVisible = false;    // показан текст страницы вместо картинки
  let infoGeneration = 0;     // отменяет фоновое добирание сведений прежней папки
  let filesShown = false;     // в списке — файлы папки (не результаты поиска)

  load().catch((error) => { message.textContent = error.message; });

  // ----------------------------------------------------------------------
  // Папки, список файлов, фоновое добирание сведений
  // ----------------------------------------------------------------------
  async function load() {
    message.textContent = "";
    const data = await api.pdfDocs();
    folders = data.folders || [];
    textSearch = data.text_search !== false;
    hint.textContent = data.hint || "";
    hint.hidden = !data.hint;
    renderFolderOptions();
    const previous = currentFolder;
    currentFolder = folders.some((item) => item.Id === previous)
      ? previous
      : (folders[0] ? folders[0].Id : null);
    syncFolderControls();
    showFolder();
  }

  function renderFolderOptions() {
    folderSelect.replaceChildren();
    if (!folders.length) {
      folderSelect.appendChild(el("option", { value: "", text: "Папки не заданы" }));
      folderSelect.disabled = true;
      return;
    }
    folderSelect.disabled = false;
    for (const folder of folders) {
      folderSelect.appendChild(el("option", {
        value: folder.Id,
        text: folder.Exists
          ? `${folder.Alias} (${folder.Files.length})`
          : `${folder.Alias} — папка не найдена`,
        title: folder.Path,
      }));
    }
  }

  function currentFolderId() {
    return folderSelect.value || null;
  }

  function selectedFolder() {
    return folders.find((item) => item.Id === currentFolderId()) || null;
  }

  function syncFolderControls() {
    const folder = selectedFolder();
    editFolderButton.disabled = !folder;
    deleteFolderButton.disabled = !folder;
  }

  /** Показать файлы выбранной папки (или состояние пустоты). */
  function showFolder() {
    filesShown = true;
    syncFolderControls();
    const folder = selectedFolder();
    listWrap.replaceChildren();
    if (!folder) {
      listWrap.replaceChildren(el("p", {
        class: "tree-empty",
        text: folders.length ? "" : "Добавьте папку с PDF-файлами.",
      }));
      return;
    }
    const rows = new Map();
    for (const file of folder.Files) {
      const meta = el("span", { text: formatSize(file.Size) });
      const row = el("div", { class: "pdf-file", onClick: () => openFile(folder.Id, file.Name) }, [
        el("div", { class: "pdf-file__name", text: file.Name }),
        el("div", { class: "pdf-file__meta" }, [meta]),
      ]);
      rows.set(file.Name, { row, meta });
      listWrap.appendChild(row);
    }
    if (!folder.Files.length) {
      listWrap.appendChild(el("p", { class: "tree-empty", text: folder.Hint || "" }));
    }
    loadInfoInBackground(folder.Id, rows);
  }

  /** Число страниц и метка «текст»/«скан» — в фоне, по одному файлу. */
  async function loadInfoInBackground(folderId, rows) {
    const generation = ++infoGeneration;
    const names = [...rows.keys()];
    let index = 0;
    async function worker() {
      while (index < names.length) {
        const name = names[index];
        index += 1;
        if (generation !== infoGeneration || !rows.has(name)) return;
        try {
          const info = await api.pdfFileInfo(folderId, name);
          const entry = rows.get(name);
          if (!entry || generation !== infoGeneration) return;
          entry.meta.replaceChildren(
            el("span", { text: `${info.Pages} стр. · ${formatSize(info.Size)}` }),
            badge(info.HasText, info.Searchable),
          );
        } catch { /* сведения не получены — остаётся размер */ }
      }
    }
    await Promise.all(
      Array.from({ length: Math.min(INFO_CONCURRENCY, names.length) }, worker),
    );
  }

  /** Метка файла: «текст» — есть текстовый слой, «скан» — только картинки. */
  function badge(hasText, searchable) {
    const title = hasText
      ? (searchable
        ? "Есть текстовый слой: доступен текст страницы и поиск"
        : "Текстовый слой есть, но поиск отключён в настройках сервера")
      : "Скан без текстового слоя: страницы показываются как изображения";
    return el("span", {
      class: `pdf-badge${searchable ? "" : " pdf-badge--scan"}`,
      text: hasText ? "текст" : "скан",
      title,
    });
  }

  // ----------------------------------------------------------------------
  // Управление папками (администратор)
  // ----------------------------------------------------------------------
  function showFolderForm(folderId) {
    const folder = folderId ? selectedFolder() : null;
    const pathInput = el("input", {
      class: "editor-input", type: "text",
      placeholder: "Путь к папке на сервере, например C:\\ТУ\\pdf",
      value: folder ? folder.Path : "",
    });
    const aliasInput = el("input", {
      class: "editor-input", type: "text", placeholder: "Название (необязательно)",
      value: folder ? folder.Alias : "",
    });
    const saveButton = el("button", {
      class: "btn btn--primary", type: "button", text: "Сохранить",
    });
    const cancelButton = el("button", {
      class: "btn btn--ghost", type: "button", text: "Отмена",
      onClick: () => { folderForm.hidden = true; },
    });
    saveButton.addEventListener("click", async () => {
      message.textContent = "";
      saveButton.disabled = true;
      try {
        if (folderId) await api.pdfUpdateFolder(folderId, pathInput.value, aliasInput.value);
        else await api.pdfAddFolder(pathInput.value, aliasInput.value);
        folderForm.hidden = true;
        await load();
      } catch (error) {
        message.textContent = error.message;
      } finally {
        saveButton.disabled = false;
      }
    });
    folderForm.replaceChildren(
      el("label", {}, [
        el("span", { text: folderId ? "Новый путь папки" : "Путь к папке на сервере" }),
        pathInput,
      ]),
      el("label", {}, [
        el("span", { text: "Название папки (алиас)" }),
        aliasInput,
      ]),
      el("div", { class: "pdf-folder-form__buttons" }, [saveButton, cancelButton]),
    );
    folderForm.hidden = false;
    pathInput.focus();
  }

  async function removeCurrentFolder() {
    const folder = selectedFolder();
    if (!folder) return;
    const confirmed = await confirmBox(
      `Убрать папку «${folder.Alias}» из настроек? Файлы на диске удалены не будут.`,
      { title: "Удаление папки PDF" },
    );
    if (!confirmed) return;
    message.textContent = "";
    try {
      await api.pdfDeleteFolder(folder.Id);
      currentFolder = null;
      await load();
    } catch (error) {
      message.textContent = error.message;
    }
  }

  // ----------------------------------------------------------------------
  // Поиск по всем папкам
  // ----------------------------------------------------------------------
  async function runSearch() {
    message.textContent = "";
    const query = searchInput.value.trim();
    if (!query) return;
    searchButton.disabled = true;
    try {
      const data = await api.pdfSearch(query);
      renderResults(data.results || []);
    } catch (error) {
      message.textContent = error.message;
    } finally {
      searchButton.disabled = false;
    }
  }

  function renderResults(results) {
    filesShown = false;
    listWrap.replaceChildren();
    listWrap.appendChild(el("button", {
      class: "btn btn--ghost", type: "button", text: "← К списку файлов",
      onClick: showFolder,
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
        onClick: () => {
          folderSelect.value = result.FolderId;
          syncFolderControls();
          showFolder();
          openFile(result.FolderId, result.Name, result.Page);
        },
      }, [
        el("div", { class: "pdf-file__name", text: `${result.Alias} — ${result.Name}` }),
        el("div", { class: "pdf-file__meta" }, [
          el("span", { text: `стр. ${result.Page} из ${result.Pages}` }),
        ]),
        el("div", { class: "pdf-file__snippet", text: result.Snippet }),
      ]));
    }
  }

  // ----------------------------------------------------------------------
  // Просмотр файла
  // ----------------------------------------------------------------------
  async function openFile(folderId, name, pageNumber = 1) {
    message.textContent = "";
    try {
      const info = await api.pdfFileInfo(folderId, name);
      currentFolder = folderId;
      currentName = name;
      pageCount = info.Pages;
      page = Math.min(Math.max(1, pageNumber), Math.max(1, pageCount));
      viewerTitle.textContent = `${info.Alias} — ${name}`;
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
      highlightRow(name);
      await showPage();
    } catch (error) {
      message.textContent = error.message;
    }
  }

  /** Подсветить открытый файл в списке (если список файлов показан). */
  function highlightRow(name) {
    if (!filesShown) return;
    for (const row of listWrap.querySelectorAll(".pdf-file")) {
      const title = row.querySelector(".pdf-file__name");
      row.classList.toggle("selected", Boolean(title && title.textContent === name));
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
      src: api.pdfPageImageUrl(currentFolder, currentName, page, scaleSelect.value),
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
      const data = await api.pdfPageText(currentFolder, currentName, page);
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
