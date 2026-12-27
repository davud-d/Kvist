// Files and folders for the next message. Each file goes alone to the project (POST /api/projects/{id}/files, with its
// path inside what was picked), and the message then names what arrived. The server checks everything again (type by
// the first bytes, names, size); the checks here only say no early, in words.

import { t } from "./i18n.js";

export const MiB = 1024 * 1024;
export const LIMITS = { fileBytes: 20 * MiB, perMessage: 50, perHour: 500, perHourBytes: 200 * MiB };
// What Kvist reads (the server decides by the first bytes; the name only keeps the folder's other files out of the way).
export const DOCUMENT_EXTENSIONS = ["pdf", "docx", "xlsx", "pptx", "doc", "xls", "ppt", "odt", "ods", "odp", "csv", "txt", "png", "jpg", "jpeg"];
export const DOCUMENT_ACCEPT = DOCUMENT_EXTENSIONS.map((ext) => `.${ext}`).join(",");

/** Why a run stopped, where the page does something about it: the person pressed "cancel", is signed out, or has no time left. */
export const CANCELLED = "upload cancelled";
export const SIGNED_OUT = "upload signed out";
export const NO_TIME = "upload no time";
const SUSPENDED = "upload machine suspended";
const MACHINE_CODES = new Set(["no_machine", "machine_waking"]);

const extensionOf = (name) => String(name).toLowerCase().split(".").at(-1);
export const readable = (name) => name.includes(".") && DOCUMENT_EXTENSIONS.includes(extensionOf(name));

/**
 * What of the picked `entries` ({file, path}) can go: `ok`, and how many were left out for their type or size
 * (`wrongType`, `tooBig`), and `tooMany` when more than a message can name.
 */
export function planUpload(entries, already = 0) {
  const ok = [];
  let wrongType = 0;
  let tooBig = 0;
  for (const entry of entries) {
    if (!readable(entry.file.name)) wrongType += 1;
    else if (entry.file.size > LIMITS.fileBytes) tooBig += 1;
    else ok.push(entry);
  }
  const room = Math.max(0, LIMITS.perMessage - already);
  return { ok: ok.slice(0, room), wrongType, tooBig, tooMany: ok.length > room };
}

/** The i18n key for why the server said no to a file: its limits and its type check are the ones people meet. */
export function refusal(status, code) {
  if (code === "runner_update_needed") return "upload runner update";
  if (code === "bad_path") return "upload bad name";
  if (code === "disk_full") return "upload disk full";
  if (code === "upload_failed" || code === "upload_timeout") return "upload not taken";
  if (code === "machine_suspended") return SUSPENDED;
  // The first minutes of a new account: nothing is wrong with the file or the person's link.
  if (MACHINE_CODES.has(code)) return "upload machine waking";
  if (status === 401) return SIGNED_OUT;
  if (status === 402) return NO_TIME;
  if (status === 413) return "upload too big";
  if (status === 429) return "upload hour limit";
  if (status === 415) return "upload wrong type";
  return "upload failed";
}

/** One file to the project; resolves with the server's path for it, rejects with {status, code, key}. `signal` stops it. */
export function uploadOne(project, { file, path }, { onBytes = () => {}, signal, request = () => new XMLHttpRequest() } = {}) {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) return reject({ status: 0, code: "cancelled", key: CANCELLED });
    const xhr = request();
    const form = new FormData();
    form.append("path", path);
    form.append("file", file, file.name);
    xhr.open("POST", `/api/projects/${encodeURIComponent(project)}/files`);
    xhr.withCredentials = true;
    xhr.setRequestHeader("X-Kvist-Client", "1");
    xhr.upload.onprogress = (event) => onBytes(event.loaded);
    // The browser says the same of a dead link and of a file it may not read (closed, moved, changed since it was picked).
    xhr.onerror = () => file.slice(0, 1).arrayBuffer().then(
      () => reject({ status: 0, code: "network", key: "upload failed" }),
      () => reject({ code: "unreadable", key: "upload unreadable" }));
    xhr.onabort = () => reject({ status: 0, code: "cancelled", key: CANCELLED });
    signal?.addEventListener("abort", () => xhr.abort());
    xhr.onload = () => {
      let body = null;
      try {
        body = JSON.parse(xhr.responseText);
      } catch {
        // Not JSON (a proxy's page): the status says enough.
      }
      if (xhr.status >= 200 && xhr.status < 300 && body?.path) return resolve(body.path);
      const code = body?.error?.code ?? "";
      return reject({ status: xhr.status, code, key: refusal(xhr.status, code) });
    };
    xhr.send(form);
    return undefined;
  });
}

/** The picked `entries` that are not among the `held` ones: a file chosen twice goes once. */
export function newEntries(entries, held) {
  const mark = ({ path, file }) => JSON.stringify([path, file.size, file.lastModified]);
  const known = new Set(held.map(mark));
  return entries.filter((entry) => !known.has(mark(entry)));
}

/**
 * Whether the message may go after a run: not when it was stopped, and not without a file the person picked by itself
 * ("read this contract" with no contract). What Kvist cannot read inside a folder is left out, as long as some of it went.
 */
export const mayGo = ({ paths, refused, stopped }) => !stopped && paths.length > 0 && refused.every((one) => one.path.includes("/"));

// A refusal that would come back for every other file too: the hour limit, an old runner, no connection, the machine
// not up yet or stopped, the person signed out or out of time, the server failing. Anything else (a type, a size, a bad path, a name clash)
// belongs to that file alone.
const REPEATS = new Set(["upload hour limit", "upload runner update", SIGNED_OUT, NO_TIME, SUSPENDED]);
export const repeats = (error) => REPEATS.has(error.key) || error.status === 0 || error.status >= 500 || MACHINE_CODES.has(error.code);

/**
 * Everything in `entries`, one after another. `onStep(done, total)` after each file. A file the server refuses for
 * itself is left out and listed in `refused` ({path, key}), and the rest go on; a refusal that would repeat for
 * every file stops the run and returns what had arrived.
 */
export async function uploadAll(project, entries, { onStep = () => {}, send = uploadOne } = {}) {
  const paths = [];
  const refused = [];
  for (const entry of entries) {
    try {
      paths.push(await send(project, entry));
    } catch (error) {
      if (repeats(error)) return { paths, skipped: refused.map((one) => one.path), refused, stopped: error.key };
      refused.push({ path: entry.path, key: error.key });
    }
    onStep(paths.length + refused.length, entries.length);
  }
  return { paths, skipped: refused.map((one) => one.path), refused, stopped: "" };
}

/** What is said at the end of a run about the files the server refused: their names, and why when it was one reason for all. */
export function refusedLine(refused, say = t) {
  const names = refused.map((one) => one.path.split("/").at(-1));
  const shown = names.length > 3 ? `${names.slice(0, 3).join(", ")} ${say("upload and more").replace("{n}", names.length - 3)}` : names.join(", ");
  const reasons = new Set(refused.map((one) => one.key));
  const why = reasons.size === 1 ? ` ${say([...reasons][0])}` : "";
  return `${say("upload refused").replace("{files}", () => shown)}${why}`;
}

/**
 * Files let go from a folder: `entries` ([{file, path}] with each file's path inside the folder dropped, by webkitGetAsEntry)
 * and `closed`, how many files and subfolders the computer would not open: those are left out, the rest is taken.
 */
export async function entriesFromDrop(dataTransfer) {
  // The entries must be taken while the event is still being handled; reading them takes longer.
  const roots = [...(dataTransfer.items ?? [])].filter((item) => item.kind === "file").map((item) => item.webkitGetAsEntry?.());
  const out = [];
  let closed = 0;
  const walk = async (entry, prefix) => {
    try {
      await open(entry, prefix);
    } catch (error) {
      if (!(error instanceof DOMException)) throw error;
      closed += 1;
    }
  };
  const open = async (entry, prefix) => {
    if (entry.isFile) {
      const file = await new Promise((resolve, reject) => entry.file(resolve, reject));
      out.push({ file, path: `${prefix}${entry.name}` });
      return;
    }
    const reader = entry.createReader();
    for (let batch = await readBatch(reader); batch.length; batch = await readBatch(reader)) {
      for (const child of batch) await walk(child, `${prefix}${entry.name}/`);
    }
  };
  for (const root of roots) if (root) await walk(root, "");
  return { entries: out, closed };
}

const readBatch = (reader) => new Promise((resolve, reject) => reader.readEntries(resolve, reject));

/** Files from an <input webkitdirectory> or a plain picker, with the path each has inside what was picked. */
export const entriesFromInput = (files) => [...files].map((file) => ({ file, path: file.webkitRelativePath || file.name }));
