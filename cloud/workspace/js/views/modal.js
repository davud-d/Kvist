// A window-level dialog for the interface's own questions (not the core's).

import { h } from "../dom.js";
import { animate, finished, popIn, popOut } from "../motion.js";

const FOCUSABLE = "button:not([disabled]), a[href], input:not([disabled]), select, textarea";
let named = 0;

/** `holds()` true: the window shows what cannot be shown again, so only its own button closes it, not Esc or a press beside it. */
export function openModal({ title, content, onClose, holds = () => false }) {
  const opener = document.activeElement;
  const name = `modal-title-${++named}`;
  const card = h("div", { class: "dialog", role: "dialog", "aria-modal": "true", "aria-labelledby": name, tabindex: "-1" }, h("div", { class: "dialog-title", id: name }, title), ...[content].flat());
  const scrim = h("div", { class: "scrim" }, card);
  let closing = false;
  const close = async () => {
    if (closing) return;
    closing = true;
    document.removeEventListener("keydown", onKey, true);
    animate(scrim, [{ opacity: 1 }, { opacity: 0 }], { ms: 160, fill: "forwards" });
    await finished(popOut(card));
    // Back to where the person was, unless another window has taken the focus meanwhile.
    const ours = card.contains(document.activeElement) || document.activeElement === document.body;
    scrim.remove();
    if (ours && opener?.isConnected) opener.focus();
    onClose?.();
  };
  // Tab goes round inside the window: what is behind it cannot be used, so the focus must not get lost there.
  const keepInside = (event) => {
    const stops = [...card.querySelectorAll(FOCUSABLE)].filter((el) => el.offsetParent !== null);
    if (!stops.length) return;
    const at = stops.indexOf(document.activeElement);
    const edge = event.shiftKey ? at <= 0 : at === stops.length - 1 || at < 0;
    if (!edge) return;
    event.preventDefault();
    stops.at(event.shiftKey ? -1 : 0).focus();
  };
  const onKey = (event) => {
    if (scrim !== document.getElementById("modals").lastElementChild) return;
    if (event.key === "Tab") keepInside(event);
    if (event.key !== "Escape") return;
    event.stopPropagation();
    if (!holds()) close();
  };
  document.addEventListener("keydown", onKey, true);
  scrim.addEventListener("pointerdown", (event) => event.target === scrim && !holds() && close());
  document.getElementById("modals").append(scrim);
  animate(scrim, [{ opacity: 0 }, { opacity: 1 }], { ms: 200 });
  popIn(card);
  queueMicrotask(() => (card.querySelector("input, .btn.primary") ?? card).focus());
  return { close, card };
}
