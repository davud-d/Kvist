// Words typed and not sent yet, each kept under the place they were typed in (a session, or the start screen), so they
// neither follow the person into another session nor vanish with a reload. The phone page loads this same file.
//
// sessionStorage, not localStorage: a draft is this tab's, and it must not outlive the visit on a shared computer.

const KEY = "kvist.drafts";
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

/** Words that could not be sent come back in front of whatever was typed since. */
export const joinDrafts = (returned, typed) => [returned, typed].filter((text) => text.trim()).join("\n\n");
