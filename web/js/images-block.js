// images-block.js — блок «Изображения» в редакторе (шаг 3.5).
//
// Поле «Плейсхолдер», кнопки «Загрузить файл...» и «Удалить по
// плейсхолдеру», таблица со столбцами «Плейсхолдер», «Тип»,
// «Размер, байт» и кнопкой «Удалить» в строке. При загрузке в ещё
// не сохранённую статью статья сначала сохраняется (нужны Slug и
// Заголовок). Ошибка загрузки не приводит к потере текста: текст
// остаётся в поле редактора, сообщение показывается под блоком.

import { api, ApiError } from "./api.js";
import { confirmBox, el } from "./dom.js";

/**
 * Построить блок изображений.
 *
 * state.card — карточка статьи (null для новой статьи до сохранения);
 * state.ensureSaved() — сохраняет статью, если она ещё не сохранена,
 * и возвращает карточку (бросает ошибку при неудаче);
 * state.insertMarker(placeholder) — вставляет [[img:...]] в текст;
 * state.changed() — сигнал «данные статьи изменились».
 */
export function buildImagesBlock(state) {
  const message = el("p", { class: "field-error", role: "alert" });

  const placeholderInput = el("input", {
    type: "text", placeholder: "Плейсхолдер", autocomplete: "off",
  });
  const fileInput = el("input", { type: "file", accept: ".png,.jpg,.jpeg,.bmp", class: "hidden-file" });
  fileInput.style.display = "none";

  const uploadButton = el("button", {
    class: "btn", type: "button", text: "Загрузить файл...",
    onClick: () => fileInput.click(),
  });
  const deleteByPlaceholder = el("button", {
    class: "btn", type: "button", text: "Удалить по плейсхолдеру", onClick: deleteByInput,
  });

  fileInput.addEventListener("change", async () => {
    const file = fileInput.files && fileInput.files[0];
    fileInput.value = "";
    if (!file) return;
    await upload(file);
  });

  const controls = el("div", { class: "images-block__controls" }, [
    placeholderInput, uploadButton, deleteByPlaceholder, fileInput,
    el("span", { class: "hint", text: "PNG, JPG, JPEG, BMP" }),
  ]);

  const tableWrap = el("div", { class: "images-table-wrap" });
  const block = el("div", { class: "images-block" }, [
    el("h3", { text: "Изображения" }),
    controls, tableWrap, message,
  ]);

  async function refresh() {
    tableWrap.replaceChildren();
    message.textContent = "";
    const card = state.card;
    if (!card) {
      tableWrap.appendChild(el("p", { class: "tree-empty", text: "Изображения станут доступны после первого сохранения статьи." }));
      return;
    }
    const { images } = await api.images(card.ID);
    if (!images.length) {
      tableWrap.appendChild(el("p", { class: "tree-empty", text: "Изображений пока нет." }));
      return;
    }
    tableWrap.appendChild(buildTable(images));
  }

  function buildTable(images) {
    const rows = images.map((image) => el("tr", {}, [
      el("td", { text: image.Placeholder }),
      el("td", { text: image.MimeType }),
      el("td", { class: "num", text: String(image.Size) }),
      el("td", {}, [
        el("button", {
          class: "btn btn--danger", type: "button", text: "Удалить",
          onClick: () => deleteImage(image.Placeholder),
        }),
      ]),
    ]));
    return el("table", { class: "images-table" }, [
      el("thead", {}, [el("tr", {}, [
        el("th", { text: "Плейсхолдер" }), el("th", { text: "Тип" }),
        el("th", { text: "Размер, байт" }), el("th", { text: "" }),
      ])]),
      el("tbody", {}, rows),
    ]);
  }

  async function upload(file) {
    message.textContent = "";
    let card = state.card;
    if (!card) {
      try {
        card = await state.ensureSaved();
      } catch (error) {
        // Сообщение самого ensureSaved уже содержит причину
        // (пустой Slug или заголовок); текст статьи не теряется.
        message.textContent = `Сначала сохраните статью: ${error.message}`;
        return;
      }
    }
    const placeholder = placeholderInput.value.trim();
    try {
      const result = await api.uploadImage(card.ID, file, placeholder || null);
      placeholderInput.value = "";  // поле очищается после загрузки
      state.insertMarker(result.placeholder);
      await refresh();
      state.changed();
    } catch (error) {
      // Текст статьи остаётся в редакторе — теряется только файл.
      message.textContent = error instanceof ApiError
        ? error.message
        : `Не удалось загрузить файл: ${error.message}`;
    }
  }

  async function deleteByInput() {
    const placeholder = placeholderInput.value.trim();
    if (!placeholder) {
      message.textContent = "Введите имя плейсхолдера для удаления.";
      return;
    }
    await deleteImage(placeholder);
  }

  async function deleteImage(placeholder) {
    message.textContent = "";
    const card = state.card;
    if (!card) return;
    const yes = await confirmBox(
      `Удалить изображение «${placeholder}»?`,
      { title: "Удаление изображения", yes: "Удалить" },
    );
    if (!yes) return;
    try {
      await api.deleteImage(card.ID, placeholder);
      if (placeholderInput.value.trim() === placeholder) placeholderInput.value = "";
      await refresh();
      state.changed();
    } catch (error) {
      message.textContent = error.message;
    }
  }

  refresh().catch((error) => { message.textContent = error.message; });
  return { block, refresh };
}
