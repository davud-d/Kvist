// Pictures, files and whole folders attached to the next message: picked with "+", pasted (pictures) or dropped on the page.
// Pictures travel inside the message; files and folders go to the project first, one by one (upload.js), and the message names them. They show as thumbnails inside
// the field, with a cross, never as "[Image #N]" text, and travel in the `kvist-image-goal` envelope (docs/vision.md) the
// other interfaces use. The phone page does the same (cloud/mobile/js/attachments.js).

import { account, defaultProject, loginUrl, onAccount, refreshHours } from "../cloud.js";
import { fill, h, icon } from "../dom.js";
import { counted, t } from "../i18n.js";
import { CANCELLED, DOCUMENT_ACCEPT, entriesFromDrop, entriesFromInput, LIMITS, mayGo, MiB, newEntries, NO_TIME, planUpload, refusedLine, SIGNED_OUT, uploadAll, uploadOne } from "../upload.js";
import { toast } from "./toast.js";

export const MAX_IMAGES = 8;
const MAX_IMAGE_BYTES = 5 * 1024 * 1024;
const MAX_TOTAL_BYTES = 20 * 1024 * 1024;
const SIDE = 2048;
const QUALITY = 0.85;
// What the feed shows of a sent photo after a reload: the server keeps only names, so a small copy stays in this browser.
const THUMB_SIDE = 480;
const MEMORY_KEY = "kvist.sent-photos";
const MEMORY_SIZE = 60;
let counter = 0;

const sent = new Map(readMemory());

function readMemory() {
  try {
    const list = JSON.parse(globalThis.localStorage?.getItem(MEMORY_KEY) ?? "[]");
    return Array.isArray(list) ? list.filter((pair) => Array.isArray(pair) && pair.length === 2) : [];
  } catch (error) {
    if (error instanceof SyntaxError || error instanceof DOMException) return [];
    throw error;
  }
}

function remember(name, thumb) {
  sent.set(name, thumb);
  const recent = [...sent].slice(-MEMORY_SIZE);
  try {
    globalThis.localStorage?.setItem(MEMORY_KEY, JSON.stringify(recent));
  } catch (error) {
    // A full or forbidden storage only costs the thumbnails after a reload.
    if (!(error instanceof DOMException)) throw error;
  }
}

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
 * Every picture is drawn again as a JPEG of at most 2048 px on its long side: the camera's turn is applied to the pixels,
 * any format the browser can show becomes JPEG, transparency becomes white, and no metadata survives. The server does not
 * trust this (cloud/backend/kvist_cloud/images.py rewrites whatever arrives); it keeps the upload small and the picture upright.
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
  // A name of our own: no two photos share one, so what was sent can be matched to what the history gives back.
  return { name: `photo-${Date.now().toString(36)}-${++counter}.jpg`, data_url, thumb, size: blob.size };
}

export function imageGoal(text, images) {
  if (!images.length) return text;
  for (const image of images) remember(image.name, image.thumb);
  return JSON.stringify({ type: "kvist-image-goal", text, images: images.map(({ name, data_url }) => ({ name, data_url })) });
}

/** The envelope's words and pictures back out of a stored `user` text; photos sent from this browser get their picture back. */
export function parseImageGoal(text) {
  if (typeof text !== "string" || !text.startsWith('{"type":"kvist-image-goal"')) return { text, images: [] };
  try {
    const goal = JSON.parse(text);
    return { text: goal.text ?? "", images: (goal.images ?? []).map((i) => ({ name: String(i.name ?? ""), data_url: i.data_url || sent.get(i.name) || "" })) };
  } catch {
    return { text, images: [] };
  }
}

const hasFiles = (event) => [...(event.dataTransfer?.types ?? [])].includes("Files");
// The home page and a task each have a field; a photo let go anywhere goes to the one on screen.
const fields = new Set();
let depth = 0;

function showDrop(on) {
  document.body.dataset.drop = t("drop files");
  document.body.classList.toggle("dropping", on);
}

/** A photo dragged from another window may be let go anywhere on the page, as in the chat apps people know. */
function catchDrops(composer, drop) {
  fields.add({ composer, drop });
  if (fields.size > 1) return;
  document.addEventListener("dragenter", (event) => {
    if (!hasFiles(event)) return;
    depth += 1;
    showDrop(true);
  });
  document.addEventListener("dragleave", (event) => {
    if (!hasFiles(event)) return;
    depth = Math.max(0, depth - 1);
    if (!depth) showDrop(false);
  });
  document.addEventListener("dragover", (event) => {
    if (hasFiles(event)) event.preventDefault();
  });
  document.addEventListener("drop", (event) => {
    if (!hasFiles(event)) return;
    event.preventDefault();
    depth = 0;
    showDrop(false);
    const shown = [...fields].find((target) => target.composer.isConnected && target.composer.offsetParent !== null);
    shown?.drop(event.dataTransfer);
  });
}

const isFolderDrop = (dataTransfer) => [...(dataTransfer.items ?? [])].some((item) => item.webkitGetAsEntry?.()?.isDirectory);

/** Resolves once the machine is past its first boot, or the person gave up: a file sent earlier would only be refused. */
const machineMade = (signal) => new Promise((resolve) => {
  let stop = () => {};
  const look = () => {
    if (account.machine?.display_status === "creating" && !signal.aborted) return;
    stop();
    resolve();
  };
  stop = onAccount(look);
  signal.addEventListener("abort", look);
  look();
});

// "default" and the default project's own id are one place: a file sent to the one is not sent again to the other.
const placeOf = (project) => (project === "default" ? String(defaultProject()?.id ?? project) : project);

/**
 * What is attached to one message: `images`, `docs` ([{name, entries, folder}], one chip each, sent to the project
 * before the message), `sending` ({cancel}) while they go, `problem` said beside them, `lost` the names of what was
 * here before a reload took it. A field shows one of these; a session the person leaves keeps its own.
 */
const nothing = () => ({ images: [], docs: [], sending: null, problem: "", lost: "" });

/** The tray goes inside `composer` above the field, "+" at the start of `foot`; `field` takes pastes, the whole page drops. */
export function mountAttachments({ composer, field, foot, menus, onChange }) {
  let held = nothing();
  const tray = h("div", { class: "attach-tray", hidden: true });
  const progress = h("span", { role: "progressbar", "aria-valuemin": "0", "aria-valuemax": "100" });
  const cancel = h("button", { class: "btn flat", type: "button", onclick: () => held.sending?.cancel() }, t("cancel"));
  const going = h("p", { class: "dim attach-status", hidden: true }, progress, cancel);
  const note = h("p", { class: "dim attach-status", role: "status", hidden: true });
  const picker = h("input", { type: "file", accept: `image/*,${DOCUMENT_ACCEPT}`, multiple: true, hidden: true });
  const folderPicker = h("input", { type: "file", webkitdirectory: true, hidden: true });
  const plus = h("button", { class: "btn flat attach-btn", type: "button", title: t("attach files"), "aria-label": t("attach files"), "aria-haspopup": "menu" }, icon("plus", 18));
  composer.prepend(tray);
  composer.append(picker, folderPicker);
  foot.prepend(plus);

  const entriesOf = (one) => one.docs.flatMap((doc) => doc.entries);

  /** The line beside the chips: why the files did not go, what a reload took, or that a file alone says nothing yet about what to do. */
  function say() {
    const line = held.problem || (held.lost ? t("files lost").replace("{files}", () => held.lost) : "") || (held.docs.length && !held.sending && !field.value.trim() ? t("files need words") : "");
    if (note.textContent !== line) note.textContent = line;
    note.hidden = !line;
  }

  function change(next) {
    Object.assign(held, { problem: "", lost: "" }, next);
    paint();
  }

  function paint() {
    const { images, docs, sending } = held;
    tray.hidden = images.length === 0 && docs.length === 0 && !held.lost;
    cancel.textContent = t("cancel");
    going.hidden = !sending;
    // What is on its way is fixed: it can be stopped as a whole, not changed.
    plus.disabled = Boolean(sending);
    fill(tray, ...images.map((item) => h("div", { class: "thumb" },
      h("img", { src: item.data_url, alt: "" }),
      sending ? null : h("button", { class: "thumb-remove", type: "button", title: t("remove photo"), "aria-label": t("remove photo"), onclick: () => change({ images: held.images.filter((i) => i !== item) }) }, icon("close", 12)))),
    ...docs.map((doc) => h("div", { class: "thumb doc" },
      icon(doc.folder ? "folder" : "file", 18),
      h("span", { class: "doc-name", title: doc.name }, doc.name),
      doc.folder ? h("span", { class: "dim" }, counted(doc.entries.length, ["файл", "файла", "файлов"], ["file", "files"])) : null,
      sending ? null : h("button", { class: "thumb-remove", type: "button", title: `${t("remove file")}: ${doc.name}`, "aria-label": `${t("remove file")}: ${doc.name}`, onclick: () => change({ docs: held.docs.filter((d) => d !== doc) }) }, icon("close", 12)))),
    going, note);
    say();
    onChange();
  }

  async function addPhotos(files) {
    // Reading a photo takes a moment: it belongs to the message it was added to, wherever the person is by then.
    const mine = held;
    if (!files.length || mine.sending) return;
    if (mine.images.length + files.length > MAX_IMAGES) return toast(t("images max").replace("{n}", MAX_IMAGES), "error");
    let shrunk;
    try {
      shrunk = await Promise.all(files.map(shrink));
    } catch {
      return toast(t("image unreadable"), "error");
    }
    if (shrunk.some((f) => f.size > MAX_IMAGE_BYTES)) return toast(t("image big"), "error");
    if ([...mine.images, ...shrunk].reduce((sum, f) => sum + f.size, 0) > MAX_TOTAL_BYTES) return toast(t("images big"), "error");
    mine.images = [...mine.images, ...shrunk];
    mine.lost = "";
    if (mine !== held) return undefined;
    paint();
    field.focus();
    return undefined;
  }

  // A folder is one chip, whatever it holds; a file picked alone is a chip of its own.
  function addDocuments(picked) {
    if (held.sending) return;
    const entries = newEntries(picked, entriesOf(held));
    if (!entries.length) return;
    const plan = planUpload(entries, entriesOf(held).length);
    if (plan.wrongType) toast(t("upload skipped type").replace("{n}", plan.wrongType), "error");
    if (plan.tooBig) toast(t("upload skipped big").replace("{n}", plan.tooBig).replace("{mb}", LIMITS.fileBytes / MiB), "error");
    if (plan.tooMany) toast(t("upload too many").replace("{n}", LIMITS.perMessage), "error");
    const groups = new Map();
    for (const entry of plan.ok) {
      const folder = entry.path.includes("/");
      const key = folder ? entry.path.split("/")[0] : entry.path;
      groups.set(key, { name: key, folder, entries: [...(groups.get(key)?.entries ?? []), entry] });
    }
    change({ docs: [...held.docs, ...groups.values()] });
    field.focus();
  }

  /** Everything picked or dropped: loose pictures are photos for the model to see, the rest goes to the project. */
  async function addEntries(entries) {
    const loose = entries.filter((entry) => !entry.path.includes("/") && entry.file.type.startsWith("image/"));
    addDocuments(entries.filter((entry) => !loose.includes(entry)));
    await addPhotos(loose.map((entry) => entry.file));
  }

  plus.addEventListener("click", () => menus.toggle(plus, () => {
    const pick = (input) => () => {
      menus.close();
      input.click();
    };
    const built = h("div", { class: "menu", role: "menu" },
      h("button", { class: "menu-item", type: "button", role: "menuitem", onclick: pick(picker) }, icon("file", 16), h("span", {}, t("attach files item"))),
      h("button", { class: "menu-item", type: "button", role: "menuitem", onclick: pick(folderPicker) }, icon("folder", 16), h("span", {}, t("attach folder item"))));
    composer.append(built);
    return built;
  }));
  for (const input of [picker, folderPicker]) {
    input.addEventListener("change", () => {
      addEntries(entriesFromInput(input.files));
      input.value = "";
    });
  }
  field.addEventListener("paste", (event) => {
    const files = [...(event.clipboardData?.items ?? [])].filter((i) => i.kind === "file" && i.type.startsWith("image/")).map((i) => i.getAsFile());
    if (!files.length) return;
    event.preventDefault();
    addPhotos(files);
  });
  catchDrops(composer, async (dataTransfer) => {
    // A folder can only be read while the drop is being handled; files are read from the same list.
    if (!isFolderDrop(dataTransfer)) return addEntries(entriesFromInput(dataTransfer.files));
    const { entries, closed } = await entriesFromDrop(dataTransfer);
    if (closed) toast(t("upload skipped closed").replace("{n}", closed), "error");
    return addEntries(entries);
  });

  /**
   * The files to the project, with progress; the paths they have there, or null when they did not go (a limit, the
   * link, the person's "cancel"): everything then stays beside the words with the reason, and a file that has arrived
   * is not sent again. The chips stay on success too: the caller takes them once the message itself goes.
   */
  async function upload(project) {
    const mine = held;
    const entries = entriesOf(mine);
    if (!entries.length) return [];
    const stop = new AbortController();
    const total = entries.reduce((sum, entry) => sum + entry.file.size, 0) || 1;
    let done = 0;
    let before = 0;
    let waits = true;
    const show = (bytes) => {
      if (mine !== held) return;
      if (waits) {
        progress.textContent = t("upload waits");
        return;
      }
      // Never "100%" while the last file is still being put in its place.
      const percent = Math.min(99, Math.floor((100 * (before + bytes)) / total));
      progress.textContent = t("upload progress").replace("{done}", done).replace("{n}", entries.length).replace("{percent}", percent);
      progress.setAttribute("aria-valuenow", String(percent));
    };
    mine.sending = { cancel: () => stop.abort(), show: () => show(0) };
    mine.problem = "";
    // Closing the page now would leave the message unsent and the files behind: the browser asks first.
    const ask = (event) => event.preventDefault();
    window.addEventListener("beforeunload", ask);
    show(0);
    paint();
    await machineMade(stop.signal);
    waits = false;
    show(0);
    const place = placeOf(project);
    const send = async (where, entry) => {
      if (!entry.sent || placeOf(entry.sent.project) !== place) {
        entry.sent = { project: where, path: await uploadOne(where, entry, { onBytes: show, signal: stop.signal }) };
      }
      return entry.sent.path;
    };
    const onStep = (count) => {
      before += entries[done].file.size;
      done = count;
      show(0);
    };
    const result = await uploadAll(project, entries, { onStep, send });
    window.removeEventListener("beforeunload", ask);
    mine.sending = null;
    if (!mayGo(result)) mine.problem = result.stopped === CANCELLED ? "" : result.stopped ? t(result.stopped) : refusedLine(result.refused);
    else if (result.refused.length) toast(refusedLine(result.refused), "error");
    if (mine === held) paint();
    else if (mine.problem) toast(mine.problem, "error");
    if (result.stopped === SIGNED_OUT) location.assign(loginUrl());
    // The time ran out since this page last looked: once it knows, the caller can show the way to more.
    if (result.stopped === NO_TIME) await refreshHours();
    return mayGo(result) ? result.paths : null;
  }

  /** What is attached now, as one thing: kept by a session while another one is on screen. */
  const hold = () => held;

  return {
    get images() {
      return held.images;
    },
    get hasFiles() {
      return held.docs.length > 0;
    },
    /** The files are on their way to the project: the message is on its way too, and waits for nothing else. */
    get sending() {
      return Boolean(held.sending);
    },
    /** What is attached, by name: a page keeps it with the draft, because the files themselves do not survive a reload. */
    get names() {
      const photos = held.images.length ? [counted(held.images.length, ["фото", "фото", "фото"], ["photo", "photos"])] : [];
      return [...held.docs.map((doc) => doc.name), ...photos].join(", ") || held.lost;
    },
    /** After a reload the words are back and the files are not: sent as they stand, they would ask to read what is not there. */
    missing(names) {
      held.lost = names;
      paint();
    },
    hold,
    put(next = nothing()) {
      held = next;
      paint();
      held.sending?.show();
    },
    /** What was attached leaves with the message; it is what `giveBack` puts beside newer things if the message is refused. */
    take(from = held) {
      const taken = { images: from.images, docs: from.docs };
      Object.assign(from, nothing());
      if (from === held) paint();
      return taken;
    },
    giveBack(taken, to = held) {
      to.images = [...taken.images, ...to.images];
      to.docs = [...taken.docs, ...to.docs];
      if (to === held) paint();
    },
    say,
    choose: () => picker.click(),
    upload,
  };
}
