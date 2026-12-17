import { mountMentions } from "../mentions.js";
// The home screen: where work starts and where the person comes back to. One question and one field to hand a
// task over (the project it goes to sits inside the field). Sessions and projects live in the drawer beside the
// home button on the rail, so the screen itself stays quiet: just the field and any notices.

import { pageCommand, pageCommandWithoutTask, startTask } from "../actions.js";
import { account, accountLoaded, onAccount, projectName } from "../cloud.js";
import { fill, frameThrottle, h, icon } from "../dom.js";
import { lang, t } from "../i18n.js";
import { mountHints } from "../hints.js";
import { arrive } from "../states.js";
import { joinDrafts, keepDraft, readDraft } from "../drafts.js";
import { setPref, store, subscribe } from "../store.js";
import { imageGoal, mountAttachments } from "./attachments.js";
import { attachCommandHint, offeredCommands } from "./commands.js";
import { modelFamily } from "../models.js";
import { mountNotices } from "./notices.js";
import { openProjectDialog } from "./project-dialog.js";
import { fieldMenus, runPicks } from "./run-picks.js";

// Providers whose models Kvist picks itself, a fast one and a strong one, so there is no single model to name.
const KVIST_PICKS = new Set(["anthropic", "deepseek"]);
const KVIST_PICKS_LINES = ["model line kvist picks 1", "model line kvist picks 2"];
// One pick per page load: the line changes between visits, never while the screen redraws.
const VISIT = Math.floor(Math.random() * 1000);

/** The home question names the model the task will run on, and a line under it says what that model is for. */
function paintQuestion(title, line) {
  const key = account.key;
  const family = key?.set ? modelFamily(key.model) : null;
  title.textContent = family ? t("home title for").replace("{name}", family.short) : t("home title");
  const lines = family ? family.lines : key?.set && !key.model && KVIST_PICKS.has(key.provider) ? KVIST_PICKS_LINES : [];
  const words = lines.length ? t(lines[VISIT % lines.length]) : "";
  line.textContent = words;
  line.hidden = !words;
}

// This screen's place among the drafts; a task's is its own id.
const HOME = "home";

// The project a new task goes to: the person's last choice while it exists, else the newest project.
function chosenProject() {
  const ids = account.projects.map((project) => String(project.id));
  return ids.includes(store.prefs.project) ? store.prefs.project : ids[0] ?? "";
}

function projectMenu(close) {
  const pick = (id) => {
    setPref("project", id);
    close();
  };
  return h("div", { class: "menu", role: "menu" },
    account.projects.map((project) => h("button", { class: `menu-item${String(project.id) === chosenProject() ? " on" : ""}`, type: "button", role: "menuitemradio", "aria-checked": String(String(project.id) === chosenProject()), onclick: () => pick(String(project.id)) }, icon("folder", 16), h("span", {}, project.name))),
    h("div", { class: "menu-sep" }),
    h("button", { class: "menu-item", type: "button", role: "menuitem", onclick: () => { close(); openProjectDialog(); } }, icon("plus", 16), h("span", {}, t("new project"))));
}

export function mountHome(root) {
  const input = h("textarea", { class: "composer-input", rows: "1", spellcheck: "true", placeholder: t("write your task"), "aria-label": t("write your task") });
  mountMentions(input, () => account.commands.manifest?.mentions);
  const hints = mountHints(input, {
    account: () => ({ tasks: account.tasks, sub: account.sub, createdAt: account.me?.created_at }),
    language: () => lang.current,
  });
  const send = h("button", { class: "btn primary send", type: "button", title: t("send"), "aria-label": t("send"), disabled: true }, icon("send", 18));
  const project = h("button", { class: "project-pick", type: "button", "aria-haspopup": "menu", title: t("project") });
  const foot = h("div", { class: "composer-foot" });
  const composer = h("div", { class: "composer home-composer" }, input, foot);
  // One menu at a time under the field: the project's, the model's or the effort's.
  const menus = fieldMenus(input);
  const picks = runPicks(composer, menus);
  foot.append(project, picks.model, h("span", { class: "spacer" }), picks.effort, send);
  const photos = mountAttachments({ composer, field: input, foot, onChange: () => { send.disabled = !ready(); } });
  const ready = () => Boolean(input.value.trim() || photos.images.length);
  // Before the field's own keys, so the hint answers Enter and the arrows while it is open.
  // Only what needs no task: the rest of Kvist's commands act on a task's conversation.
  attachCommandHint(input, composer, () => submit(), () =>
    offeredCommands(account.commands.manifest, account.commands.hidden).filter((command) => pageCommandWithoutTask(command.name)));
  const notices = h("div", { class: "notices" });
  const title = h("h1", { class: "home-title", id: "home-title" }, t("home title"));
  const line = h("p", { class: "home-line" });
  const inner = h("div", { class: "home-inner quiet" }, title, line, composer, notices);
  root.append(inner);
  mountNotices(notices);

  project.addEventListener("click", () => menus.toggle(project, () => {
    const built = projectMenu(menus.close);
    composer.append(built);
    return built;
  }));
  // `/provider` and `/models` typed here open this picker (actions.js); in a task, the task's own field does.
  document.addEventListener("kvist:model-picker", () => {
    if (store.mode === "home") queueMicrotask(picks.openModel);
  });

  let waiting = false;
  const submit = async () => {
    // Pressed again while the account is loading: the first press sends, once it has.
    if (waiting) return;
    waiting = true;
    await accountLoaded;
    waiting = false;
    const text = input.value.trim();
    const images = photos.images;
    if (!text && !images.length) return;
    // A command about the account does not start a task.
    if (!images.length && await pageCommand(text)) {
      write("");
      return;
    }
    write("");
    photos.set([]);
    // The words and the photos come back if the task could not start (no key, no hours, no project).
    const sent = await startTask(chosenProject(), imageGoal(text, images));
    if (sent) return;
    photos.set([...images, ...photos.images]);
    write(joinDrafts(text, input.value));
  };
  const fit = () => {
    // Empty, or not on screen to be measured, it is one line.
    input.style.height = "auto";
    input.style.height = input.value && input.scrollHeight ? `${Math.min(input.scrollHeight, 280)}px` : "";
    send.disabled = !ready();
  };
  function write(text) {
    input.value = text;
    keepDraft(HOME, text);
    fit();
  }
  write(readDraft(HOME));
  input.addEventListener("input", () => {
    keepDraft(HOME, input.value);
    fit();
  });
  input.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
      event.preventDefault();
      submit();
    } else if (event.key === "Escape") menus.close();
  });
  send.addEventListener("click", submit);

  const redraw = frameThrottle(() => {
    if (root.hidden && store.mode === "home") arrive(root);
    root.hidden = store.mode !== "home";
    if (root.hidden) {
      hints.stop();
      input.placeholder = t("write your task");
      return;
    }
    hints.start();
    const workspace = chosenProject();
    fill(project, icon("folder", 16), h("span", {}, workspace ? projectName(workspace, account.projects, t("no project")) : t("pick project")), icon("chev", 14));
    paintQuestion(title, line);
    picks.redraw();
  });
  subscribe((change) => {
    redraw();
    if (change.kind === "mode" && store.mode === "home") queueMicrotask(() => {
      input.focus();
      fit();
    });
  });
  onAccount(redraw);
  redraw();
  return { focus: () => input.focus() };
}
