// Pictures and documents for the next message. Pictures: taken with the camera, picked from the library, pasted, or dropped anywhere on the page
// (a tablet in split screen, a desktop browser, another app). They show as thumbnails inside the field, with a cross, never as text.
// Ported from the web workspace (cloud/workspace/js/views/attachments.js): the same limits and the same envelope.

import { account, projectKey } from "./account.js";
import { fill, h, icon } from "./dom.js";
import { t } from "./i18n.js";
import * as native from "./native.js";
import { toast } from "./sheet.js";
import { FILE_ACCEPT, MAX_FILES, MAX_FILE_BYTES, isDocument, refusedFile, refusedForGood, uploadFile, uploadProblem } from "./uploads.js";

export { imageGoal, parseImageGoal } from "./envelope.js";

export const MAX_IMAGES = 8;
const MAX_IMAGE_BYTES = 5 * 1024 * 1024;
const MAX_TOTAL_BYTES = 20 * 1024 * 1024;
const KINDS = /^image\/(png|jpe?g|webp|gif|heic|heif|bmp)$/;

const SIDE = 2048;
const QUALITY = 0.85;
const THUMB_SIDE = 480;
// The server works on four files of one person at a time; three leave room for another tab.
const UPLOADS_AT_ONCE = 3;
let counter = 0;
// A phone just unlocked says "no connection" for what the lock cut off: one more try by itself, then the person's tap or a
// network that comes back.
const TRY_AGAIN_MS = 2000;
// Files on their way right now, whichever chat they were chosen in.
let sending = 0;

async function decode(file) {
  try {
    return await createImageBitmap(file, { imageOrientation: "from-image" });
  } catch {
    return new Promise((resolve, reject) => {
      const url = URL.createObjectURL(file);
      const img = new Image();
      img.onload = () => {
        URL.revokeObjectURL(url);
        resolve(img);
      };
      img.onerror = () => reject(new Error("decode"));
      img.src = url;
    });
  }
}

function draw(bitmap, side) {
  const width = bitmap.naturalWidth ?? bitmap.width;
  const height = bitmap.naturalHeight ?? bitmap.height;
  const scale = Math.min(1, side / Math.max(width, height));
  const canvas = document.createElement("canvas");
  canvas.width = Math.max(1, Math.round(width * scale));
  canvas.height = Math.max(1, Math.round(height * scale));
  const context = canvas.getContext("2d");
  context.fillStyle = "#fff";
  context.fillRect(0, 0, canvas.width, canvas.height);
  context.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
  return canvas;
}

/**
 * Every photo is drawn again in the browser as a JPEG of at most 2048 px on its long side: the camera's turn is applied to
 * the pixels (so no EXIF is needed), HEIC and the rest become JPEG, transparency becomes white, and no metadata survives.
 * The server does not trust this (it rewrites whatever arrives); this makes the upload small and the picture right-side up.
 * A small copy is made at the same time: the feed shows it again after a reload (envelope.js).
 */
async function shrink(file) {
  const bitmap = await decode(file);
  const full = draw(bitmap, SIDE);
  const thumb = draw(bitmap, THUMB_SIDE).toDataURL("image/jpeg", 0.7);
  bitmap.close?.();
  const blob = await new Promise((resolve, reject) => full.toBlob((b) => (b ? resolve(b) : reject(new Error("encode"))), "image/jpeg", QUALITY));
  const data_url = await new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onerror = () => reject(new Error("read"));
    reader.onload = () => resolve(String(reader.result));
    reader.readAsDataURL(blob);
  });
  // A name of our own: no two photos of a visit share one, so what was sent can be matched to what comes back.
  return { name: `photo-${Date.now().toString(36)}-${++counter}.jpg`, data_url, thumb, size: blob.size };
}

/** Why a file did not go, as far as sending it again by itself is concerned: every try sends all of its bytes. */
function failure(error) {
  if (error.status === 0) return "cut";
  if (error.status === 402) return "no time";
  return error.code === "machine_waking" || error.code === "no_machine" ? "waking" : "other";
}

const isImage = (file) => file.type.startsWith("image/") || KINDS.test(file.type);

const hasFiles = (event) => [...(event.dataTransfer?.types ?? [])].includes("Files");

/**
 * A photo dragged from another app (split screen on a tablet, a desktop browser) may be let go anywhere on the page, as
 * in the chat apps people know: while it is over the page, the whole page says it will take it. The Android app gets a
 * drop itself (a WebView does not pass another app's files to the page) and hands it over through `window.kvistDrop`.
 */
function catchDrops(box, add, addFiles) {
  const take = (files) => {
    const list = [...files];
    add(list.filter(isImage));
    addFiles(list.filter((f) => !isImage(f)));
  };
  let depth = 0;
  const show = (on) => {
    document.body.dataset.drop = t("drop files");
    document.body.classList.toggle("dropping", on);
  };
  document.addEventListener("dragenter", (event) => {
    if (!hasFiles(event)) return;
    depth += 1;
    show(true);
  });
  document.addEventListener("dragleave", (event) => {
    if (!hasFiles(event)) return;
    depth = Math.max(0, depth - 1);
    if (!depth) show(false);
  });
  document.addEventListener("dragover", (event) => {
    if (hasFiles(event)) event.preventDefault();
  });
  document.addEventListener("drop", (event) => {
    if (!hasFiles(event)) return;
    event.preventDefault();
    depth = 0;
    show(false);
    // The field is not there while a question or a closed session takes its place: a photo then has nowhere to go.
    if (box.isConnected && box.offsetParent !== null) take(event.dataTransfer.files);
  });
  window.kvistDragging = (on) => show(Boolean(on));
  window.kvistDrop = (items) => {
    show(false);
    take(items.map(({ name, type, data }) => new File([Uint8Array.from(atob(data), (c) => c.charCodeAt(0))], name, { type })));
  };
}

/** Mounts the tray and the hidden pickers into `box`; `field` takes pastes, the whole page takes drops. */
export function mountAttachments({ box, field, onChange, projectId }) {
  let images = [];
  // Documents: {name, size, file, state, project, path, ended, why, balance}. They are sent while the person still types. A state is
  // "waiting" (its turn has not come), "uploading", "done", "failed" (can be sent again) or "refused" (cannot).
  let files = [];
  const tray = h("div", { class: "tray", hidden: true });
  // Two inputs: the library (any number) and the camera (capture opens the camera app directly on a phone).
  const library = h("input", { type: "file", accept: "image/*", multiple: true, hidden: true });
  const camera = h("input", { type: "file", accept: "image/*", capture: "environment", hidden: true });
  // Android's WebView asks the system for the first name in `accept` as if it were a MIME type, and ".xlsx" is none: the
  // app's picker opens on every file, and a file of another kind is refused in words.
  const documents = h("input", { type: "file", accept: native.platform() === "android" ? null : FILE_ACCEPT, "data-kind": "document", multiple: true, hidden: true });
  box.prepend(tray);
  box.append(library, camera, documents);

  const size = (bytes) => (bytes < 1024 * 1024 ? `${Math.max(1, Math.round(bytes / 1024))} ${t("kb")}` : `${(bytes / 1024 / 1024).toFixed(1).replace(/\.0$/, "")} ${t("mb")}`);

  const isBusy = (item) => item.state === "waiting" || item.state === "uploading";

  function fileChip(item) {
    const failed = item.state === "failed";
    return h("div", { class: `filechip${isBusy(item) ? " busy" : ""}${failed ? " failed" : ""}`, title: item.name },
      h(failed ? "button" : "div", failed ? { class: "filechip-main", type: "button", onclick: () => retry((one) => one === item) } : { class: "filechip-main" },
        h("span", { class: "filechip-name" }, item.name),
        h("small", {}, isBusy(item) ? t("uploading") : failed ? t("file again") : size(item.size))),
      h("button", { class: "filechip-x", type: "button", aria: { label: `${t("cancel")} ${item.name}` }, onclick: () => {
        files = files.filter((f) => f !== item);
        item.stop?.abort();
        item.end?.();
        paint();
      } }, icon("close", 12)));
  }

  function paint() {
    tray.hidden = images.length === 0 && files.length === 0;
    fill(tray, files.map(fileChip), images.map((item) => h("div", { class: "thumb", title: item.name },
      h("img", { src: item.data_url, alt: "" }),
      h("button", { class: "thumb-x", type: "button", aria: { label: t("cancel") }, onclick: () => {
        images = images.filter((i) => i !== item);
        paint();
      } }, icon("close", 12)))));
    onChange();
  }

  async function add(list) {
    const chosen = [...list].filter(isImage);
    if (!chosen.length) return;
    if (images.length + chosen.length > MAX_IMAGES) return toast(t("images max", { n: MAX_IMAGES }), "error");
    let shrunk;
    try {
      shrunk = await Promise.all(chosen.map(shrink));
    } catch {
      return toast(t("image unreadable"), "error");
    }
    if (shrunk.some((f) => f.size > MAX_IMAGE_BYTES)) return toast(t("image big"), "error");
    if ([...images, ...shrunk].reduce((sum, f) => sum + f.size, 0) > MAX_TOTAL_BYTES) return toast(t("images big"), "error");
    images = [...images, ...shrunk];
    paint();
    return undefined;
  }

  function queue(item) {
    item.state = "waiting";
    item.ended = new Promise((resolve) => (item.end = resolve));
  }

  /** Sends the documents whose turn has come into the project the message will be worked in; each chip says how its own stands. */
  function pump() {
    for (const item of files) if (item.state === "waiting" && sending < UPLOADS_AT_ONCE) upload(item);
    paint();
  }

  async function upload(item) {
    sending += 1;
    item.project = projectId();
    item.state = "uploading";
    item.stop = new AbortController();
    try {
      item.path = (await uploadFile(item.project, item.file, item.stop.signal)).path;
      item.state = "done";
    } catch (error) {
      item.state = refusedForGood(error) || item.stop.signal.aborted ? "refused" : "failed";
      item.why = failure(error);
      item.balance = balance();
      if (!item.stop.signal.aborted) toast(refusedFile(item.name, t(uploadProblem(error))), "error");
      if (error.status === 0 && !item.again) {
        item.again = true;
        setTimeout(() => retry((one) => one === item), TRY_AGAIN_MS);
      }
    }
    sending -= 1;
    files = files.filter((f) => f.state !== "refused");
    item.end();
    pump();
  }

  const balance = () => account.sub?.balance_seconds ?? 0;
  const timeIsBack = (item) => item.why === "no time" && balance() > item.balance;
  const byItself = (item) => item.why === "cut" || item.why === "waking" || timeIsBack(item);

  /** Sends again those of the failed that `picked` chooses: the one the person tapped, or those a second try may help. */
  function retry(picked) {
    const again = files.filter((item) => item.state === "failed" && picked(item));
    if (!again.length) return;
    again.forEach(queue);
    pump();
  }

  function addFiles(list) {
    const chosen = list.filter(isDocument);
    const other = list.find((f) => !isDocument(f));
    if (other) toast(refusedFile(other.name, t("file type")), "error");
    if (!chosen.length) return;
    if (files.length + chosen.length > MAX_FILES) return toast(t("files max", { n: MAX_FILES }), "error");
    const big = chosen.find((f) => f.size > MAX_FILE_BYTES);
    if (big) return toast(refusedFile(big.name, t("file big")), "error");
    const added = chosen.map((file) => ({ name: file.name, size: file.size, file, project: "", path: "" }));
    added.forEach(queue);
    files = [...files, ...added];
    pump();
    return undefined;
  }

  for (const input of [library, camera]) {
    input.addEventListener("change", () => {
      add(input.files);
      input.value = "";
    });
  }
  documents.addEventListener("change", () => {
    const list = [...documents.files];
    documents.value = "";
    add(list.filter(isImage));
    addFiles(list.filter((f) => !isImage(f)));
  });
  field.addEventListener("paste", (event) => {
    const pasted = [...(event.clipboardData?.items ?? [])].filter((i) => i.kind === "file" && i.type.startsWith("image/")).map((i) => i.getAsFile());
    if (!pasted.length) return;
    event.preventDefault();
    add(pasted);
  });
  catchDrops(box, add, addFiles);
  // A phone that was locked or lost its network stops what was on its way: it goes on when the phone is back.
  window.addEventListener("online", () => retry(byItself));
  document.addEventListener("visibilitychange", () => document.hidden || retry(byItself));

  return {
    get images() {
      return images;
    },
    get files() {
      return files;
    },
    get uploading() {
      return files.some(isBusy);
    },
    pickPhoto: () => library.click(),
    takePhoto: () => camera.click(),
    pickFile: () => documents.click(),
    /** What is held for the next message, to put back later (the box belongs to a session at a time). */
    hold: () => ({ images, files }),
    set(next) {
      images = next.images;
      files = next.files.filter((item) => item.state !== "refused");
      pump();
    },
    retry: () => retry(byItself),
    /** The account changed: a file refused for want of time goes once there is more of it than when it was refused. */
    retryPaid: () => retry(timeIsBack),
    remove(sent) {
      images = images.filter((item) => !sent.images.includes(item));
      files = files.filter((item) => !sent.files.includes(item));
      paint();
    },
    /**
     * The paths the server knows these documents by, in `project`, or null when one of them could not be sent (its chip and
     * a message say why). One sent to another project (the person moved meanwhile) goes again from the phone's own copy.
     */
    async pathsIn(project) {
      const wanted = [...files];
      const missing = wanted.filter((item) => item.state === "failed" || (item.state === "done" && projectKey(item.project) !== projectKey(project)));
      if (missing.length) {
        missing.forEach(queue);
        pump();
      }
      await Promise.all(wanted.map((item) => item.ended));
      return wanted.every((item) => files.includes(item) && item.state === "done") ? wanted.map((item) => item.path) : null;
    },
  };
}
