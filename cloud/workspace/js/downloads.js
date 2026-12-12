// The files an agent made, fetched from its machine: the server asks the runner for just these paths of the task's
// folder (one comes back as itself, several as one .zip) and hands back a link once they are uploaded.

import { api } from "./cloud.js";

const POLL_MS = 1000;

export class DownloadError extends Error {
  constructor(reason) {
    super(reason);
    this.reason = reason;
  }
}

export async function readyExport(taskId, body, signal) {
  let job = await api(`/api/tasks/${taskId}/export`, { method: "POST", body });
  while (job.status === "pending") {
    await new Promise((resolve) => setTimeout(resolve, POLL_MS));
    signal?.throwIfAborted();
    job = await api(`/api/exports/${job.id}`);
  }
  if (job.status !== "ready") throw new DownloadError(job.error || "failed");
  return job.download_url;
}

/** Saves the files to the browser's downloads; throws DownloadError when the machine could not give them. */
export async function downloadFiles(taskId, paths) {
  if (!taskId) throw new DownloadError("no_task");
  const url = await readyExport(taskId, { paths });
  const link = Object.assign(document.createElement("a"), { href: url, download: "" });
  document.body.append(link);
  link.click();
  link.remove();
}
