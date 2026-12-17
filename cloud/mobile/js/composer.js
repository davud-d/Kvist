import { mountMentions } from "./mentions.js";
// The box at the bottom: it grows with the text up to a few lines, then scrolls inside. One round button on its right
// is send when there is text and stop while the agent works and the box is empty: the same place, the same size.
//
// It is docked in the layout (not floating over the conversation), so the last message is never hidden behind it.

import { h, icon } from "./dom.js";
import { t } from "./i18n.js";
import * as native from "./native.js";
import { mountAttachments } from "./attachments.js";
import { joinDrafts, keepDraft, readDraft } from "/workspace/js/drafts.js";

const MAX_ROWS_PX = 160;

export function createComposer({ mentions, onSend, onStop, chips, onPlus, hints }) {
  const field = h("textarea", {
    class: "composer-input", rows: "1", enterkeyhint: "enter", autocapitalize: "sentences",
    "aria-label": t("message"), placeholder: t("composer placeholder"),
  });
  const speaking = hints(field);
  mountMentions(field, mentions);
  const action = h("button", { class: "round", type: "button" });
  const plus = h("button", { class: "plus", type: "button", aria: { label: t("attach") }, onclick: () => onPlus(plus) }, icon("plus", 22));
  const box = h("div", { class: "composer" }, field, h("div", { class: "composer-foot" }, plus, chips, action));
  const attachments = mountAttachments({ box, field, onChange: () => paint() });
  let mode = "send";
  let busy = false;
  // Where the words in the box belong (a session's id, or the start screen) and the place whose words are on their way.
  let place = "";
  let sendingFrom = null;
  const photos = new Map();
  let starting = false;
  let asked = false;

  // The start screen's heading speaks while this box starts a new session; typing here quiets it.
  const placeholder = () => {
    field.placeholder = asked ? t("composer asked") : busy ? t("composer busy") : t("composer placeholder");
    if (starting && !busy) speaking.start();
    else speaking.stop();
  };

  const grow = () => {
    // Empty, it is one line whatever the placeholder says: a long hint must not make the box taller.
    if (!field.value) {
      field.style.height = "";
      return;
    }
    field.style.height = "auto";
    field.style.height = `${Math.min(field.scrollHeight, MAX_ROWS_PX)}px`;
  };

  const sending = () => sendingFrom !== null && sendingFrom === place;

  const paint = () => {
    const hasText = field.value.trim().length > 0 || attachments.images.length > 0;
    mode = busy && !hasText ? "stop" : "send";
    action.replaceChildren(icon(mode === "stop" ? "stop" : "arrow-up", mode === "stop" ? 18 : 20));
    action.setAttribute("aria-label", mode === "stop" ? t("pause") : t("send"));
    action.classList.toggle("stop", mode === "stop");
    action.disabled = sending() || (mode === "send" && !hasText);
  };

  const write = (text) => {
    field.value = text;
    keepDraft(place, text);
    grow();
    paint();
  };

  const clear = () => {
    attachments.clear();
    write("");
  };

  field.addEventListener("input", () => {
    keepDraft(place, field.value);
    grow();
    paint();
  });
  action.addEventListener("click", () => {
    if (mode === "stop") {
      native.haptic("tick");
      onStop();
      return;
    }
    const text = field.value.trim();
    if (!text && !attachments.images.length) return;
    native.haptic("tick");
    onSend(text, attachments.images);
  });
  paint();

  // Keep the keyboard in place for send and attachments.
  for (const button of [plus, action]) button.addEventListener("pointerdown", (event) => {
    if (document.activeElement === field) event.preventDefault();
  });

  return {
    node: box,
    /** The agent works (the round button becomes "pause" while the box is empty); `question`: it waits for an answer. */
    setBusy(value, question = false) {
      busy = value;
      asked = question;
      placeholder();
      paint();
    },
    /** The box starts a new session (the start screen) rather than writing into one. */
    setStarting(value) {
      starting = value;
      placeholder();
    },
    attachments,
    /** The box now belongs to `next`: what was being written there is in it again. */
    open(next) {
      if (next === place) return;
      photos.set(place, attachments.images);
      place = next;
      attachments.set(photos.get(next) ?? []);
      field.readOnly = sending();
      write(readDraft(next));
    },
    /** The words of `from` stay in the box, and cannot be sent twice, until the server has them; null lets go. */
    hold(from) {
      sendingFrom = from;
      field.readOnly = sending();
      paint();
    },
    clear,
    /** The words written at `from` were sent; the person may be somewhere else by now. */
    forget(from) {
      if (place === from) return clear();
      keepDraft(from, "");
      photos.delete(from);
      return undefined;
    },
    /** A message that could not be sent goes back to where it was written. */
    giveBack(from, text, images) {
      if (place === from) {
        attachments.set([...images, ...attachments.images]);
        write(joinDrafts(text, field.value));
        return;
      }
      keepDraft(from, joinDrafts(text, readDraft(from)));
      photos.set(from, [...images, ...(photos.get(from) ?? [])]);
    },
    /** Where the typed words stand: the first message leaves from here (js/flight.js). */
    fieldBox: () => field.getBoundingClientRect(),
    focus: () => field.focus(),
    get value() {
      return field.value;
    },
  };
}
