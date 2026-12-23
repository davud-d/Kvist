// Words typed and not sent yet, each kept under the place they were typed in (a session, or the start screen), so they
// neither follow the person into another session nor vanish with a reload. The phone page loads this same file.
//
// sessionStorage, not localStorage: a draft is this tab's, and it must not outlive the visit on a shared computer.

const KEY = "kvist.drafts";
const OWNER_KEY = "kvist.drafts.owner";
const drafts = new Map(stored());

function stored() {
  try {
    const list = JSON.parse(globalThis.sessionStorage?.getItem(KEY) ?? "[]");
    return Array.isArray(list) ? list.filter((pair) => Array.isArray(pair) && pair.length === 2) : [];
  } catch (error) {
    if (error instanceof SyntaxError || error instanceof DOMException) return [];
    throw error;
  }
}

/**
 * Says whose drafts these are from now on. Words another account typed in this tab go: a session can end without "Sign out"
 * (it expired, it was ended from another device), and the next person must not find them in the box.
 */
export function claimDrafts(owner) {
  try {
    if (globalThis.sessionStorage?.getItem(OWNER_KEY) === String(owner)) return;
    drafts.clear();
    globalThis.sessionStorage?.removeItem(KEY);
    globalThis.sessionStorage?.setItem(OWNER_KEY, String(owner));
  } catch (error) {
    if (!(error instanceof DOMException)) throw error;
  }
}

export const readDraft = (place) => drafts.get(place) ?? "";

export function keepDraft(place, text) {
  if (text) drafts.set(place, text);
  else drafts.delete(place);
  try {
    globalThis.sessionStorage?.setItem(KEY, JSON.stringify([...drafts]));
  } catch (error) {
    // A full or forbidden storage only costs the draft after a reload.
    if (!(error instanceof DOMException)) throw error;
  }
}

/** The person signs out: nothing typed in this tab stays in it. */
export function forgetDrafts() {
  drafts.clear();
  try {
    globalThis.sessionStorage?.clear();
  } catch (error) {
    // Forbidden storage has kept nothing.
    if (!(error instanceof DOMException)) throw error;
  }
}

/** Words that could not be sent come back in front of whatever was typed since. */
export const joinDrafts = (returned, typed) => [returned, typed].filter((text) => text.trim()).join("\n\n");
