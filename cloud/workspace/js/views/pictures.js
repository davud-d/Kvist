// A picture from the task's machine, shown in the card of the call that touched it.

import { fill, h } from "../dom.js";
import { readyExport } from "../downloads.js";
import { t } from "../i18n.js";
import { active } from "../store.js";

const currentTask = () => active().cloud?.id;

async function readyUrl(taskId, path) {
  if (!taskId) throw new Error("no task");
  return readyExport(taskId, { paths: [path] });
}

/**
 * A place for the picture at `path` on the task's machine. Nothing is fetched until `load()` is called, so a
 * history full of pictures neither downloads them all nor wakes a sleeping machine.
 */
export function pictureBox(path) {
  const taskId = currentTask();
  const note = h("span", { class: "picture-note" }, t("picture loading"));
  const box = h("div", { class: "picture" }, note);
  box.load = async () => {
    if (box.dataset.state) return;
    box.dataset.state = "loading";
    note.textContent = t("picture loading");
    try {
      const url = await readyUrl(taskId, path);
      const image = h("img", { src: url, alt: path.split("/").pop() });
      image.addEventListener("load", () => fill(box, image));
      image.addEventListener("error", () => failed());
    } catch (error) {
      console.warn("Picture failed", error);
      failed();
    }
  };
  // A second opening of the card tries again.
  const failed = () => {
    delete box.dataset.state;
    note.textContent = t("picture failed");
  };
  return box;
}
