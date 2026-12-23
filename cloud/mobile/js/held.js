// Photos and files chosen and not sent yet, kept for this tab beside the typed words (/workspace/js/drafts.js). A phone drops
// a page that was put away, so coming back is often a new load, and choosing everything again is work lost. Words fit into
// sessionStorage, files do not: they are in IndexedDB under a mark of this tab, and what an old visit left goes after a day.
// Each row names its account: a session can end without "Sign out", and the next person in this tab must not get the files.

import { account } from "./account.js";

const TAB_KEY = "kvist.tab";
const DATABASE = "kvist-held";
const STORE = "places";
const KEPT_MS = 24 * 60 * 60 * 1000;
const WRITE_AFTER_MS = 250;

const places = new Map();
const waiting = new Map();
let opened = null;
// Signed out: whatever still finishes on this page writes nothing more.
let left = false;

const done = (request) => new Promise((resolve, reject) => {
  request.onsuccess = () => resolve(request.result);
  request.onerror = () => reject(request.error);
});

/** Storage that is full or forbidden (a private window) only costs the files after a reload. */
const tolerate = (error) => {
  if (!(error instanceof DOMException)) throw error;
  console.warn("held files:", error.name);
};

function tabMark() {
  const mark = sessionStorage.getItem(TAB_KEY) ?? Math.random().toString(36).slice(2);
  sessionStorage.setItem(TAB_KEY, mark);
  return mark;
}

function database() {
  opened ??= (() => {
    const request = indexedDB.open(DATABASE, 1);
    request.onupgradeneeded = () => request.result.createObjectStore(STORE, { keyPath: "key" });
    return done(request).then((connection) => {
      connection.onclose = () => (opened = null);
      return connection;
    });
  })();
  return opened;
}

/** Runs `work` on the store. A phone may close the connection behind a page it put away: then once more on a new one. */
async function inStore(work, again = true) {
  try {
    return await work((await database()).transaction(STORE, "readwrite").objectStore(STORE));
  } catch (error) {
    opened = null;
    if (!again || !(error instanceof DOMException)) throw error;
    return inStore(work, false);
  }
}

const owner = () => account.me?.id ?? null;
const isEmpty = (held) => !held || (held.images.length === 0 && held.files.length === 0);
const keyOf = (place) => `${tabMark()}:${place}`;

/** Only what a later visit can use: a file that was on its way was cut off, and starts again. */
const written = ({ images, files }) => ({ images, files: files.map(({ name, size, file, project, path, state, why, balance }) =>
  ({ name, size, file, project, path, balance, state: state === "done" ? "done" : "failed", why: state === "failed" ? why : "cut" })) });

async function write(place) {
  waiting.delete(place);
  const held = places.get(place);
  const row = isEmpty(held) ? null : { key: keyOf(place), place, tab: tabMark(), owner: owner(), at: Date.now(), ...written(held) };
  try {
    await inStore((at) => done(row ? at.put(row) : at.delete(keyOf(place))));
  } catch (error) {
    tolerate(error);
  }
}

function keep(place) {
  if (left) return;
  clearTimeout(waiting.get(place));
  waiting.set(place, setTimeout(() => write(place), WRITE_AFTER_MS));
}

export const heldAt = (place) => places.get(place);

export function hold(place, held) {
  if (isEmpty(held) && isEmpty(places.get(place))) return;
  if (isEmpty(held)) places.delete(place);
  else places.set(place, held);
  keep(place);
}

/** What this tab held for this account before the page was loaded: Map of place -> {images, files}. */
export async function restoreHeld() {
  const found = new Map();
  try {
    await inStore(async (at) => {
      for (const row of await done(at.getAll())) {
        if (Date.now() - row.at > KEPT_MS || row.owner !== owner()) at.delete(row.key);
        else if (row.tab === tabMark()) found.set(row.place, { images: row.images, files: row.files });
      }
    });
  } catch (error) {
    tolerate(error);
  }
  return found;
}

/** Signing out: nothing chosen or typed and not sent stays in the browser for whoever signs in next. */
export async function forgetVisit() {
  left = true;
  for (const timer of waiting.values()) clearTimeout(timer);
  sessionStorage.removeItem("kvist.drafts");
  try {
    await inStore((at) => done(at.clear()));
  } catch (error) {
    tolerate(error);
  }
}
