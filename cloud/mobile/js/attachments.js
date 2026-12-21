// Pictures and documents for the next message. Pictures: taken with the camera, picked from the library, pasted, or dropped anywhere on the page
// (a tablet in split screen, a desktop browser, another app). They show as thumbnails inside the field, with a cross, never as text.
// Ported from the web workspace (cloud/workspace/js/views/attachments.js): the same limits and the same envelope.

import { fill, h, icon } from "./dom.js";
import { t } from "./i18n.js";
import { toast } from "./sheet.js";
import { FILE_ACCEPT, MAX_FILES, MAX_FILE_BYTES, isDocument, refusedFile, uploadFile, uploadProblem } from "./uploads.js";

export { imageGoal, parseImageGoal } from "./envelope.js";

export const MAX_IMAGES = 8;
const MAX_IMAGE_BYTES = 5 * 1024 * 1024;
const MAX_TOTAL_BYTES = 20 * 1024 * 1024;
const KINDS = /^image\/(png|jpe?g|webp|gif|heic|heif|bmp)$/;

const SIDE = 2048;
const QUALITY = 0.85;
const THUMB_SIDE = 480;
let counter = 0;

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

const hasFiles = (event) => [...(event.dataTransfer?.types ?? [])].includes("Files");

/**
 * A photo dragged from another app (split screen on a tablet, a desktop browser) may be let go anywhere on the page, as
 * in the chat apps people know: while it is over the page, the whole page says it will take it. The Android app gets a
 * drop itself (a WebView does not pass another app's files to the page) and hands it over through `window.kvistDrop`.
 */
function catchDrops(box, add, addFiles) {
  const take = (files) => {
    const list = [...files];
    add(list.filter((f) => !isDocument(f)));
    addFiles(list.filter(isDocument));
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
  // Documents: {name, size, file, state: "uploading" | "done", project, path}. They are sent while the person still types.
  let files = [];
  const tray = h("div", { class: "tray", hidden: true });
  // Two inputs: the library (any number) and the camera (capture opens the camera app directly on a phone).
  const library = h("input", { type: "file", accept: "image/*", multiple: true, hidden: true });
  const camera = h("input", { type: "file", accept: "image/*", capture: "environment", hidden: true });
  const documents = h("input", { type: "file", accept: FILE_ACCEPT, multiple: true, hidden: true });
  box.prepend(tray);
  box.append(library, camera, documents);

  const size = (bytes) => (bytes < 1024 * 1024 ? `${Math.max(1, Math.round(bytes / 1024))} ${t("kb")}` : `${(bytes / 1024 / 1024).toFixed(1).replace(/\.0$/, "")} ${t("mb")}`);

  function paint() {
    tray.hidden = images.length === 0 && files.length === 0;
    fill(tray, files.map((item) => h("div", { class: `filechip${item.state === "uploading" ? " busy" : ""}`, title: item.name },
      h("span", { class: "filechip-name" }, item.name),
      h("small", {}, item.state === "uploading" ? t("uploading") : size(item.size)),
      h("button", { class: "filechip-x", type: "button", aria: { label: `${t("cancel")} ${item.name}` }, onclick: () => {
        files = files.filter((f) => f !== item);
        paint();
      } }, icon("close", 12)))), images.map((item) => h("div", { class: "thumb", title: item.name },
      h("img", { src: item.data_url, alt: "" }),
      h("button", { class: "thumb-x", type: "button", aria: { label: t("cancel") }, onclick: () => {
        images = images.filter((i) => i !== item);
        paint();
      } }, icon("close", 12)))));
    onChange();
  }

  async function add(list) {
    const chosen = [...list].filter((f) => f.type.startsWith("image/") || KINDS.test(f.type));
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

  /** Sends one document into the project the message will be worked in; the chip says so until it is there. */
  function send(item) {
    item.project = projectId();
    item.state = "uploading";
    paint();
    item.sent = (async () => {
      try {
        const { path } = await uploadFile(item.project, item.file);
        item.path = path;
        item.state = "done";
      } catch (error) {
        files = files.filter((f) => f !== item);
        toast(refusedFile(item.name, t(uploadProblem(error))), "error");
      }
      paint();
    })();
    return item.sent;
  }

  function addFiles(list) {
    const chosen = list.filter(isDocument);
    if (!chosen.length) return;
    if (files.length + chosen.length > MAX_FILES) return toast(t("files max", { n: MAX_FILES }), "error");
    const big = chosen.find((f) => f.size > MAX_FILE_BYTES);
    if (big) return toast(refusedFile(big.name, t("file big")), "error");
    const added = chosen.map((file) => ({ name: file.name, size: file.size, file, state: "uploading", project: "", path: "" }));
    files = [...files, ...added];
    paint();
    added.forEach(send);
    return undefined;
  }

  for (const input of [library, camera]) {
    input.addEventListener("change", () => {
      add(input.files);
      input.value = "";
    });
  }
  documents.addEventListener("change", () => {
    addFiles([...documents.files]);
    documents.value = "";
  });
  field.addEventListener("paste", (event) => {
    const pasted = [...(event.clipboardData?.items ?? [])].filter((i) => i.kind === "file" && i.type.startsWith("image/")).map((i) => i.getAsFile());
    if (!pasted.length) return;
    event.preventDefault();
    add(pasted);
  });
  catchDrops(box, add, addFiles);

  return {
    get images() {
      return images;
    },
    get files() {
      return files;
    },
    get uploading() {
      return files.some((item) => item.state === "uploading");
    },
    pickPhoto: () => library.click(),
    takePhoto: () => camera.click(),
    pickFile: () => documents.click(),
    /** What is held for the next message, to put back later (the box belongs to a session at a time). */
    hold: () => ({ images, files }),
    set(next) {
      images = next.images;
      files = next.files;
      paint();
    },
    clear() {
      images = [];
      files = [];
      paint();
    },
    /**
     * The paths the server knows these documents by, in `project`: a document sent to another project (the person moved
     * while it was on its way) is sent again from the phone's own copy.
     */
    async pathsIn(project) {
      const wanted = [...files];
      for (const item of wanted) {
        await item.sent;
        if (files.includes(item) && item.project !== project) await send(item);
      }
      if (wanted.some((item) => !files.includes(item))) throw new Error("a document was not sent");
      return wanted.map((item) => item.path);
    },
  };
}
