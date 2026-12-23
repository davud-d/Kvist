// Files and folders for the next message. Each file goes alone to the project (POST /api/projects/{id}/files, with its
// path inside what was picked), and the message then names what arrived. The server checks everything again (type by
// the first bytes, names, size); the checks here only say no early, in words.

import { t } from "./i18n.js";

export const MiB = 1024 * 1024;
export const LIMITS = { fileBytes: 20 * MiB, perMessage: 50, perHour: 500, perHourBytes: 200 * MiB };
// What Kvist reads (the server decides by the first bytes; the name only keeps the folder's other files out of the way).
export const DOCUMENT_EXTENSIONS = ["pdf", "docx", "xlsx", "pptx", "odt", "ods", "odp", "csv", "txt", "png", "jpg", "jpeg"];
export const DOCUMENT_ACCEPT = DOCUMENT_EXTENSIONS.map((ext) => `.${ext}`).join(",");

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
  if (status === 413) return "upload too big";
  if (status === 429) return "upload hour limit";
  if (status === 415) return "upload wrong type";
  return "upload failed";
}

/** One file to the project; resolves with the server's path for it, rejects with {status, code, key}. */
export function uploadOne(project, { file, path }, { onBytes = () => {}, request = () => new XMLHttpRequest() } = {}) {
  return new Promise((resolve, reject) => {
    const xhr = request();
    const form = new FormData();
    form.append("path", path);
    form.append("file", file, file.name);
    xhr.open("POST", `/api/projects/${encodeURIComponent(project)}/files`);
    xhr.withCredentials = true;
    xhr.setRequestHeader("X-Kvist-Client", "1");
    xhr.upload.onprogress = (event) => onBytes(event.loaded);
    xhr.onerror = () => reject({ status: 0, code: "network", key: "upload failed" });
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
  });
}

// A refusal that would come back for every other file too: the hour limit, an old runner, no connection, the machine
// not up yet, the server failing. Anything else (a type, a size, a bad path, a name clash) belongs to that file alone.
const REPEATS = new Set(["upload hour limit", "upload runner update"]);
const MACHINE_CODES = new Set(["no_machine", "machine_waking"]);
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
  return `${say("upload refused").replace("{files}", shown)}${why}`;
}

/** Files let go from a folder: [{file, path}] with each file's path inside the folder dropped (webkitGetAsEntry). */
export async function entriesFromDrop(dataTransfer) {
  // The entries must be taken while the event is still being handled; reading them takes longer.
  const roots = [...(dataTransfer.items ?? [])].filter((item) => item.kind === "file").map((item) => item.webkitGetAsEntry?.());
  const out = [];
  const walk = async (entry, prefix) => {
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
  return out;
}

const readBatch = (reader) => new Promise((resolve, reject) => reader.readEntries(resolve, reject));

/** Files from an <input webkitdirectory> or a plain picker, with the path each has inside what was picked. */
export const entriesFromInput = (files) => [...files].map((file) => ({ file, path: file.webkitRelativePath || file.name }));
