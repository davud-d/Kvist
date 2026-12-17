// The files the agent made in a turn, under its answer: what each one is, and a button that saves it. With several, one
// more button saves them all as a .zip.

import { downloadFiles } from "/workspace/js/downloads.js";
import { fill, h, icon } from "./dom.js";
import { t } from "./i18n.js";
import { platform } from "./native.js";
import { toast } from "./sheet.js";
import { fileKind } from "./web/file-kinds.js";

const baseName = (path) => path.split("/").pop();

async function save(button, taskId, paths) {
  button.disabled = true;
  button.classList.add("busy");
  try {
    await downloadFiles(taskId, paths);
  } catch (error) {
    toast(t(error.reason === "nothing_to_export" ? "files gone" : "download failed"), "error");
  } finally {
    button.disabled = false;
    button.classList.remove("busy");
  }
}

export function paintFiles(el, { files, taskId }) {
  // The phone apps' web views do not take downloads yet, so there a button would do nothing.
  const saves = platform() === "web";
  const card = (path) => h("div", { class: "file-card" },
    h("span", { class: "file-mark" }, fileKind(path)?.label ?? icon("file", 18)),
    h("span", { class: "file-name" }, path),
    saves ? h("button", { class: "icon-btn file-save", type: "button", aria: { label: `${t("download")} ${baseName(path)}` },
      onclick: (event) => save(event.currentTarget, taskId, [path]) }, icon("download", 20)) : null);
  fill(el, files.map(card), saves && files.length > 1
    ? h("button", { class: "btn files-all", type: "button", onclick: (event) => save(event.currentTarget, taskId, files) }, icon("download", 18), t("download all"))
    : null);
}
