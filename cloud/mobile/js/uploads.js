// A person's own file (a spreadsheet, a contract, a PDF) goes to Kvist's machine through the project it will be worked in.
// One file per request; the server checks what the file really is and refuses the rest. The words of the message name the
// files by the paths the server answered with (POST /api/projects/{id}/files), never by their content.

import { api } from "./api.js";

export const MAX_FILES = 10;
export const MAX_FILE_BYTES = 20 * 1024 * 1024;
// What the server accepts by its first bytes: PDF, Office Open XML, OpenDocument, plain text and CSV. Old .doc/.xls are not.
const EXTENSIONS = ["xlsx", "docx", "pptx", "pdf", "csv", "txt", "odt", "ods", "odp"];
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

/** The key of the sentence that tells the person why a file did not go. */
export function uploadProblem(error) {
  switch (error?.status) {
    case 413: return "file big";
    case 415: return "file type";
    case 429: return "file many";
    default: return error?.code === "runner_update_needed" ? "file update" : "file failed";
  }
}
