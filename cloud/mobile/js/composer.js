import { mountMentions } from "./mentions.js";
// The box at the bottom: it grows with the text up to a few lines, then scrolls inside. One round button on its right
// is send when there is text and stop while the agent works and the box is empty: the same place, the same size.
//
// It is docked in the layout (not floating over the conversation), so the last message is never hidden behind it.

import { h, icon } from "./dom.js";
import { t } from "./i18n.js";
import * as native from "./native.js";
import { mountAttachments } from "./attachments.js";
import { heldAt, hold, restoreHeld } from "./held.js";
import { joinDrafts, keepDraft, readDraft } from "/workspace/js/drafts.js";
import { arrive } from "/workspace/js/states.js";
import { ownWords } from "./home.js";
import { bracketSpan } from "./starters.js";

const MAX_ROWS_PX = 160;

export function createComposer({ mentions, onSend, onStop, chips, onPlus, hints, projectId, onAttach }) {
  const field = h("textarea", {
    class: "composer-input", rows: "1", enterkeyhint: "enter", autocapitalize: "sentences",
    "aria-label": t("message"), placeholder: t("composer placeholder"),
  });
  const speaking = hints(field);
  mountMentions(field, mentions);
  const action = h("button", { class: "round", type: "button" });
  const plus = h("button", { class: "plus", type: "button", aria: { label: t("attach") }, onclick: () => onPlus(plus) }, icon("plus", 22));
  const box = h("div", { class: "composer" }, field, h("div", { class: "composer-foot" }, plus, chips, action));
  const attachments = mountAttachments({ box, field, projectId, onChange: () => {
    hold(place, attachments.hold());
    paint();
    onAttach();
  } });
  const nothing = () => ({ images: [], files: [] });
  let mode = "send";
  let busy = false;
  // Where the words in the box belong: a session's id, or the start screen.
  let place = "";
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

  const paint = () => {
    const hasText = field.value.trim().length > 0 || attachments.images.length > 0;
    const next = busy && !hasText ? "stop" : "send";
    if (next !== mode || !action.firstElementChild) {
      action.replaceChildren(icon(next === "stop" ? "stop" : "arrow-up", next === "stop" ? 18 : 20));
      if (next !== mode) arrive(action.firstElementChild, "scale(.6)", 140);
      mode = next;
    }
    action.setAttribute("aria-label", mode === "stop" ? t("pause") : t("send"));
    action.classList.toggle("stop", mode === "stop");
    action.disabled = mode === "send" && (!hasText || attachments.uploading);
  };

  const write = (text) => {
    field.value = text;
    keepDraft(place, text);
    grow();
    paint();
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
    if ((!text && !attachments.images.length) || attachments.uploading) return;
    native.haptic("tick");
    onSend(text, attachments.hold());
  });
  paint();
  // What was chosen before the page was loaded again comes back, under whatever was chosen since.
  restoreHeld().then((found) => {
    for (const [at, held] of found) {
      if (at === place) attachments.set({ images: [...held.images, ...attachments.images], files: [...held.files, ...attachments.files] });
      else if (!heldAt(at)) hold(at, held);
    }
    attachments.retry();
  });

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
      hold(place, attachments.hold());
      place = next;
      attachments.set(heldAt(next) ?? nothing());
      write(readDraft(next));
    },
    /** What was being written at `from` belongs to `to` from now on: the session has got its address. */
    move(from, to) {
      const words = place === from ? field.value : readDraft(from);
      keepDraft(from, "");
      keepDraft(to, words);
      hold(to, place === from ? attachments.hold() : heldAt(from) ?? nothing());
      hold(from, nothing());
      if (place === from) place = to;
    },
    /** The words and `held` were sent; what was added to the box while they were on their way stays for the next message. */
    sent(held) {
      attachments.remove(held);
      write("");
    },
    /** A message that could not be sent goes back to where it was written. */
    giveBack(from, text, back) {
      if (place === from) {
        attachments.set({ images: [...back.images, ...attachments.images], files: [...back.files, ...attachments.files] });
        write(joinDrafts(text, field.value));
        return;
      }
      const there = heldAt(from) ?? nothing();
      keepDraft(from, joinDrafts(text, readDraft(from)));
      hold(from, { images: [...back.images, ...there.images], files: [...back.files, ...there.files] });
    },
    /**
     * Puts words in the box (a starter line) and selects the first [bracketed] part for the person to replace. A line
     * takes the place of the line before it, never of words the person typed: those stay above it.
     */
    insert(text) {
      const whole = joinDrafts(ownWords(field.value), text);
      write(whole);
      field.focus();
      field.setSelectionRange(...bracketSpan(text).map((at) => at + whole.length - text.length));
    },
    /** Where the typed words stand: the first message leaves from here (js/flight.js). */
    fieldBox: () => field.getBoundingClientRect(),
    focus: () => field.focus(),
    get value() {
      return field.value;
    },
  };
}
