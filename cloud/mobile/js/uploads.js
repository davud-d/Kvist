// A person's own file (a spreadsheet, a contract, a PDF) goes to Kvist's machine through the project it will be worked in.
// One file per request; the server checks what the file really is and refuses the rest. The words of the message name the
// files by the paths the server answered with (POST /api/projects/{id}/files), never by their content.

import { api } from "./api.js";

export const MAX_FILES = 10;
export const MAX_FILE_BYTES = 20 * 1024 * 1024;
// What the server accepts by its first bytes: PDF, Office Open XML, OpenDocument, plain text and CSV. The old .doc, .xls and .ppt too.
const EXTENSIONS = ["xlsx", "docx", "pptx", "xls", "doc", "ppt", "pdf", "csv", "txt", "odt", "ods", "odp"];
export const FILE_ACCEPT = EXTENSIONS.map((ext) => `.${ext}`).join(",");

const extensionOf = (name) => String(name).split(".").pop().toLowerCase();
export const isDocument = (file) => EXTENSIONS.includes(extensionOf(file.name));

/** Uploads one file into a project (an id, or "default" for the one every task goes to); resolves {path, size}. */
export function uploadFile(projectId, file, signal) {
  const form = new FormData();
  form.append("file", file, file.name);
  form.append("path", file.name);
  return api(`/api/projects/${encodeURIComponent(projectId || "default")}/files`, { method: "POST", body: form, signal });
}

/** The refusal is about the file itself: sending it again would end the same way. Anything else may pass on a second try. */
export const refusedForGood = (error) => [400, 413, 415].includes(error?.status);

/** The key of the sentence that tells the person why a file did not go. */
export function uploadProblem(error) {
  switch (error?.status) {
    case 0: return "file offline";
    case 400: return error.code === "bad_path" ? "file name" : "file failed";
    case 402: return "file no time";
    case 413: return "file big";
    case 415: return "file type";
    case 429: return "file many";
    default: break;
  }
  switch (error?.code) {
    case "runner_update_needed": return "file update";
    // The computer is still being made or woken (the first minutes of a new account): say so, do not call it a failure of the file.
    case "no_machine": case "machine_waking": return "file machine waking";
    case "machine_suspended": return "machine suspended long";
    case "disk_full": return "file disk full";
    default: return "file failed";
  }
}

/** The refusal said about one file: a name that is long keeps its beginning and its extension. */
export function refusedFile(name, message, room = 32) {
  const text = String(name);
  const dot = text.lastIndexOf(".");
  const shown = text.length <= room || dot < 1 ? text : `${text.slice(0, room - (text.length - dot) - 1)}…${text.slice(dot)}`;
  return `${shown}: ${message}`;
}
