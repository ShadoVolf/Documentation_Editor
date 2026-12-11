// publish.js — диалог «Опубликовать в GitHub…» (шаг 9.3).
//
// Статья и её изображения записываются в репозиторий источника
// программы через API содержимого GitHub (POST /api/docs/{id}/publish).
// Если файл в репозитории изменён с версии, известной редактору,
// сервер отвечает 409 — диалог показывает обе версии и предлагает
// повторить с флажком «Перезаписать изменённый файл».

import { api } from "./api.js";
import { confirmBox, dialog, el } from "./dom.js";

export async function openPublish(state) {
  const docId = state.card.ID;
  const message = el("p", { class: "field-error", role: "alert" });
  const info = await api.publishInfo(docId);

  const { backdrop, body, footer } = dialog("Публикация в GitHub", {
    id: "publish-dialog",
    onClose: () => backdrop.remove(),
  });

  if (!info.sources.length && !info.doc.SourceRepo) {
    body.append(el("p", {
      class: "tree-empty",
      text: "У программы нет источника GitHub, и статья не связана с репозиторием. "
        + "Добавьте источник в диалоге «GitHub…».",
    }));
    footer.append(el("button", {
      class: "btn", type: "button", text: "Закрыть", onClick: () => backdrop.remove(),
    }));
    document.body.appendChild(backdrop);
    return;
  }

  const sourceSelect = el("select", { id: "publish-source", class: "editor-input" },
    info.sources.map((source) => el("option", {
      value: String(source.ID),
      text: `${source.RepoFull} (${source.Branch}) — папка ${source.Path || "корень"}`,
      selected: info.doc.SourceRepo === source.RepoFull || undefined,
    })));
  const pathInput = el("input", {
    type: "text", id: "publish-path", class: "editor-input", value: info.default.path,
  });
  const branchInput = el("input", {
    type: "text", id: "publish-branch", class: "editor-input", value: info.default.branch,
  });
  const messageInput = el("textarea", {
    id: "publish-message", class: "editor-input", rows: "2", value: info.default.message,
  });
  const overwrite = el("input", { type: "checkbox", id: "publish-overwrite" });
  const diffBox = el("div", { id: "publish-diff" });

  const form = el("form", {
    class: "source-form",
    id: "publish-form",
    onSubmit: (event) => {
      event.preventDefault();
      submit();
    },
  }, [
    field("Источник программы", sourceSelect),
    field("Путь файла в репозитории", pathInput),
    field("Ветка", branchInput),
    field("Сообщение коммита", messageInput),
    el("label", {}, [overwrite,
      el("span", { text: "Перезаписать изменённый в репозитории файл" })]),
  ]);

  body.append(
    el("p", {
      class: "tree-empty",
      text: "Статья и её изображения записываются в репозиторий источника; "
        + "маркеры скриншотов становятся ссылками на файлы в папке images. "
        + "После публикации повторный импорт видит статью «без изменений».",
    }),
    form,
  );
  if (!info.token) {
    body.append(el("p", {
      class: "field-error",
      text: "Токен GitHub не введён: публикация в приватный репозиторий не сработает. "
        + "Введите токен с правом «contents: write» в диалоге «Настройки…».",
    }));
  }
  if (info.remote) {
    body.append(el("p", {
      class: "tree-empty",
      text: info.remote.same
        ? "Файл уже есть в репозитории, версия совпадает с известной редактору."
        : "Файл уже есть в репозитории и отличается от известной редактору версии.",
    }));
  }
  body.append(message, diffBox);
  footer.append(
    el("button", { class: "btn", type: "button", text: "Закрыть", onClick: () => backdrop.remove() }),
    el("button", {
      class: "btn btn--primary", type: "submit", form: "publish-form", id: "publish-submit",
      text: "Опубликовать",
    }),
  );
  document.body.appendChild(backdrop);

  function field(text, control) {
    return el("label", {}, [el("span", { text }), control]);
  }

  async function submit() {
    message.textContent = "";
    diffBox.replaceChildren();
    const payload = {
      Path: pathInput.value.trim(),
      Branch: branchInput.value.trim(),
      Message: messageInput.value.trim(),
      Overwrite: overwrite.checked,
    };
    if (info.sources.length) payload.SourceID = Number(sourceSelect.value);
    try {
      const result = await api.publishDoc(docId, payload);
      backdrop.remove();
      confirmBox(
        `Статья опубликована: ${result.repo}, файл ${result.path}.`
        + (result.missing_images.length
          ? ` Без скриншотов: ${result.missing_images.join(", ")}.` : ""),
        { title: "Публикация выполнена", yes: "Закрыть", no: null },
      );
    } catch (error) {
      if (error.status === 409 && error.remote !== undefined) {
        message.textContent = "";
        diffBox.append(
          el("h4", { text: "Файл в репозитории отличается. Проверьте различия:" }),
          el("p", { class: "tree-empty", text: "Из репозитория:" }),
          el("pre", { class: "publish-diff__text", text: error.remote || "(пусто)" }),
          el("p", { class: "tree-empty", text: "Статья:" }),
          el("pre", { class: "publish-diff__text", text: error.article || "(пусто)" }),
        );
        return;
      }
      message.textContent = error.message;
    }
  }
}
