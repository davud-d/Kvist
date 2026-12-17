// What Kvist asks, on the phone: its own question as rows over the field, the two lines that stay of it, and what it
// asked in another session as a notice that opens into a sheet. Which questions are still open and which were left
// behind is the web's logic (cloud/workspace/js/questions.js).

import { fill, h } from "./dom.js";
import { localized } from "./format.js";
import { t } from "./i18n.js";
import { openSheet, toast } from "./sheet.js";
import { OWN, SKIP } from "/workspace/js/questions.js";

const READY_MS = 6000;
const FLICK_PX = 24;

/** The question and its answers as rows; the person's own words go into the field under them. */
export function askRows(request, answer) {
  const options = (request.options ?? []).filter((option) => option.value !== OWN && option.value !== SKIP);
  return h("div", { class: "ask", role: "group", aria: { label: request.title } },
    h("h2", { class: "ask-title" }, request.title),
    options.map((option) => h("button", { class: "ask-row", type: "button", onclick: () => answer(option.value) },
      option.label ?? option.value, option.description ? h("small", {}, option.description) : null)),
    h("button", { class: "ask-row skip", type: "button", onclick: () => answer(SKIP) }, t("skip question")));
}

export function paintQuestion(el, item) {
  const answered = item.phase === "ok" && item.output;
  fill(el, h("div", { class: "asked" }, String(item.args?.question ?? item.label ?? "")),
    answered ? h("div", { class: "user-text" }, item.output)
      : h("div", { class: "unanswered" }, t(/skipped/.test(item.summary) ? "question skipped" : "question unanswered")));
}

/** What an approval is about, in the same words wherever it is asked: {title, reason, detail, yes, no}. */
export function approvalWords(request) {
  const subject = request.subject ?? {};
  if (subject.kind === "command") return { title: t("run command"), reason: localized(subject.reason), detail: subject.command, yes: t("run it"), no: t("do not run") };
  return { title: localized(request.title), reason: "", detail: localized(request.body), yes: t("allow"), no: t("do not allow") };
}

/** The sheet for an approval left in another session. */
function approvalSheet(notice) {
  const words = approvalWords(notice.request);
  openSheet({
    title: words.title,
    build: (close) => {
      const decide = async (approved) => {
        buttons.forEach((button) => { button.disabled = true; });
        try {
          await notice.decide(approved);
          close();
        } catch (error) {
          buttons.forEach((button) => { button.disabled = false; });
          toast(error.localized || t("send failed"), "error");
        }
      };
      const buttons = [
        h("button", { class: "btn primary wide", type: "button", onclick: () => decide(true) }, words.yes),
        h("button", { class: "btn wide", type: "button", onclick: () => decide(false) }, words.no),
      ];
      return h("div", { class: "approve" },
        h("div", { class: "dim" }, notice.title), words.reason ? h("div", {}, words.reason) : null,
        words.detail ? h("pre", {}, words.detail) : null, buttons);
    },
  });
}

/** Draws one notice at a time into `host`; null takes it away. A finished session's leaves by itself. */
export function noticeDrawer(host) {
  let timer = 0;
  return (notice) => {
    clearTimeout(timer);
    if (!notice) return host.replaceChildren();
    const away = () => {
      node.classList.add("gone");
      setTimeout(notice.away, 200);
    };
    const line = notice.kind === "ready" ? t("notice ready") : notice.kind === "failed" ? t("notice failed")
      : notice.yesNo ? approvalWords(notice.request).title : t("notice asks");
    const node = h("button", { class: "notice", type: "button" }, h("b", {}, notice.title), h("span", {}, line));
    let startY = null;
    node.addEventListener("touchstart", (event) => { startY = event.touches[0].clientY; }, { passive: true });
    node.addEventListener("touchend", (event) => {
      if (startY === null || startY - event.changedTouches[0].clientY < FLICK_PX) return;
      event.preventDefault();
      away();
    });
    node.addEventListener("click", () => (notice.yesNo ? approvalSheet(notice) : notice.visit()));
    host.replaceChildren(node);
    if (notice.kind !== "question") timer = setTimeout(away, READY_MS);
    return undefined;
  };
}
