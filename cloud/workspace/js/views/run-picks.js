// What the next run goes on, inside a message field: the provider and model, and how hard the model thinks. Both
// belong to the account (one key, one effort), so the home field and a task's field show the same button and
// change the same thing; a task takes them from its next message on. One menu at a time per field; a click
// elsewhere or Esc closes it.

import { effortNow } from "../actions.js";
import { account } from "../cloud.js";
import { fill, h, icon } from "../dom.js";
import { t } from "../i18n.js";
import { popIn } from "../motion.js";
import { markOf } from "../model-groups.js";
import { modelPanel } from "./builtin-models.js";
import { effortWord } from "./effort.js";
import { openModelMenu, pickedLabel, providerMark } from "./model-picker.js";

/** The one-menu-at-a-time rule of a field: `toggle(button, build)` opens what `build` returns under that button. */
export function fieldMenus(input, origin = "0 0") {
  let menu = null;
  let owner = null;
  const outside = (event) => {
    if (menu && !menu.contains(event.target) && !owner.contains(event.target)) close();
  };
  // Esc closes the menu and nothing else: in a task it would otherwise pause the agent.
  const escape = (event) => {
    if (event.key !== "Escape" || event.shiftKey) return;
    event.preventDefault();
    event.stopImmediatePropagation();
    close();
  };
  function close() {
    menu?.remove();
    owner?.setAttribute("aria-expanded", "false");
    menu = null;
    owner = null;
    document.removeEventListener("pointerdown", outside, true);
    document.removeEventListener("keydown", escape, true);
    input.focus();
  }
  function toggle(button, build) {
    const same = owner === button;
    if (menu) close();
    if (same) return;
    owner = button;
    menu = build();
    button.setAttribute("aria-expanded", "true");
    popIn(menu, origin);
    document.addEventListener("pointerdown", outside, true);
    document.addEventListener("keydown", escape, true);
  }
  return { toggle, close, isOpen: (button) => owner === button };
}

const EDGE = 12;

/** Opens where there is more room and never past the screen: a long list scrolls inside, the effort stays in sight. */
function fitToScreen(panel, button) {
  const field = button.closest(".composer").getBoundingClientRect();
  const [above, below] = [field.top, innerHeight - field.bottom];
  const up = above > below && panel.scrollHeight > below - EDGE;
  panel.classList.toggle("up", up);
  panel.style.maxHeight = `${Math.max(up ? above : below, 0) - EDGE}px`;
}

/** The one button for `composer`: the model and, after it, how hard it thinks. `redraw()` shows what the account has now. */
export function runPicks(composer, menus) {
  const pick = h("button", { class: "project-pick model-pick", type: "button", "aria-haspopup": "dialog", "aria-expanded": "false" });
  // The person's own models take the panel's place under the same button.
  const openOwn = () => {
    menus.close();
    menus.toggle(pick, () => openModelMenu(composer, menus.close));
  };
  const open = () => menus.toggle(pick, () => {
    const built = h("div", { class: "menu pick-menu", role: "dialog", "aria-label": t("model") }, modelPanel(menus.close, openOwn));
    composer.append(built);
    fitToScreen(built, pick);
    return built;
  });
  pick.addEventListener("click", open);
  let shown = "";
  const redraw = () => {
    const { key } = account;
    const level = key?.set ? effortWord(effortNow()) : "";
    const vendor = key?.builtin ? account.models.find((model) => model.id === key.model_id)?.vendor ?? key.model_id?.split("-")[0] : key?.provider;
    // The account is refreshed every few seconds: a button filled again under the pointer would lose its press.
    const shape = [pickedLabel(), level, vendor].join("|");
    if (shape === shown) return;
    shown = shape;
    pick.setAttribute("aria-label", [t("model"), pickedLabel(), level && `${t("effort")}: ${level}`].filter(Boolean).join(", "));
    fill(pick, key?.set ? providerMark(markOf(vendor), pickedLabel()) : icon("plus", 16), h("span", {}, pickedLabel()),
      level ? h("span", { class: `pick-level level-${effortNow()}` }, level) : null, icon("chev", 14));
  };
  redraw();
  return { button: pick, redraw, openModel: () => !menus.isOpen(pick) && open() };
}
