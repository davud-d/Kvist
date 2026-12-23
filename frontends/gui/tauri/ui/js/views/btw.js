// The `/btw` panel above the composer: a rule, the question, the answer as it arrives, Copy and Close.

import { fill, h } from "../dom.js";
import { localized, t } from "../i18n.js";
import { renderMarkdown } from "../markdown.js";
import { unfinished } from "../btw.js";
import { toast } from "./toast.js";

const FOLLOW_PX = 40;

/** Returns the panel's element and `paint(agent)`; `onClose(agent)` closes it. */
export function makeSidePanel(onClose) {
  const question = h("span", { class: "btw-question" });
  const copy = h("button", { class: "btn flat btw-copy", type: "button" });
  const close = h("button", { class: "btn flat btw-close", type: "button" });
  const body = h("div", { class: "btw-body" });
  const root = h(
    "section",
    { class: "btw", "aria-label": "/btw", hidden: true },
    h("div", { class: "btw-head" }, h("span", { class: "btw-line" }, h("b", {}, "/btw "), question), copy, close),
    body,
  );
  let shown = null;
  let drawn = "";

  copy.addEventListener("click", () => {
    navigator.clipboard.writeText(shown.side.panel.text).then(() => toast(t("copied")), () => toast(t("could not copy"), "error"));
  });
  close.addEventListener("click", () => onClose(shown));

  function paint(agent) {
    const panel = agent.side.panel;
    // An answer is shown only in the session that asked for it.
    root.hidden = !panel || panel.session !== agent.session;
    if (root.hidden) {
      drawn = "";
      return;
    }
    const fresh = shown !== agent || question.textContent !== panel.question;
    shown = agent;
    fill(copy, t("copy"));
    fill(close, t("close"));
    copy.disabled = !panel.text;
    question.textContent = panel.question;
    question.title = panel.question;
    // The views redraw on every core event; the answer is only rebuilt when it changed.
    const now = `${panel.status} ${panel.text.length} ${panel.reason}`;
    if (!fresh && now === drawn) return;
    const follow = body.scrollHeight - body.scrollTop - body.clientHeight < FOLLOW_PX;
    drawn = now;
    fill(
      body,
      panel.text ? h("div", { class: "md", html: renderMarkdown(panel.text) }) : null,
      !panel.text && unfinished(panel) ? h("div", { class: "btw-note" }, t("thinking"), h("span", { class: "dots" })) : null,
      panel.status === "failed" ? h("div", { class: "btw-note" }, localized(panel.reason)) : null,
      panel.status === "stopped" ? h("div", { class: "btw-note" }, t("stopped")) : null,
    );
    if (fresh) body.scrollTop = 0;
    else if (follow) body.scrollTop = body.scrollHeight;
  }

  return { root, paint };
}
