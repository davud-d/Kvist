// A picture from the task's machine, shown in the card of the call that touched it. The phone's side of
// cloud/workspace/js/views/pictures.js.

import { api, post } from "../api.js";
import { fill, h } from "./dom.js";
import { t } from "./i18n.js";

const POLL_MS = 1000;

let currentTask = () => undefined;

/** The shell says which task is on screen. */
export function setPictureTask(getId) {
  currentTask = getId;
}

async function readyUrl(taskId, path) {
  if (!taskId) throw new Error("no task");
  let job = await post(`/api/tasks/${taskId}/export`, { paths: [path] });
  while (job.status === "pending") {
    await new Promise((resolve) => setTimeout(resolve, POLL_MS));
    job = await api(`/api/exports/${job.id}`);
  }
  if (job.status !== "ready") throw new Error(job.error || "failed");
  return job.download_url;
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
