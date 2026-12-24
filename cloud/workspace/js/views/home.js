import { mountMentions } from "../mentions.js";
// The home screen: where work starts and where the person comes back to. One question and one field to hand a
// task over (the project it goes to sits inside the field). Sessions and projects live in the drawer beside the
// home button on the rail, so the screen itself stays quiet: just the field and any notices.

import { mayRun, pageCommand, pageCommandWithoutTask, startTask } from "../actions.js";
import { account, accountLoaded, defaultProject, hintsAllowed, isFirstTask, onAccount, personKnown, projectName, usableLines } from "../cloud.js";
import { fill, frameThrottle, h, icon } from "../dom.js";
import { lang, t } from "../i18n.js";
import { isStarterText, reportStep, starterDetail } from "../funnel.js";
import { mountHints } from "../hints.js";
import { greeted, holidayLine } from "../season.js";
import { AFTER_UPLOAD, bracketSpan, STARTERS } from "../starters.js";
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
const ROLE_KEY = "kvist.role";
const VISITED_KEY = "kvist.workspace.visited";

// No task yet, and the account known: the first path, with its plain question and its starting lines.
const firstTask = () => isFirstTask(account);

function storedRole() {
  try {
    const role = localStorage.getItem(ROLE_KEY);
    return STARTERS.some((starter) => starter.id === role) ? role : "business";
  } catch (error) {
    // Storage blocked: the last occupation is only a convenience.
    if (error instanceof DOMException) return "business";
    throw error;
  }
}

// The running lines are for people who come back: the first visit gets the plain placeholder.
function returningVisit() {
  try {
    const was = localStorage.getItem(VISITED_KEY) === "1";
    localStorage.setItem(VISITED_KEY, "1");
    return was;
  } catch (error) {
    if (error instanceof DOMException) return false;
    throw error;
  }
}

/**
 * One plain question, never naming a model: the person who has not chosen one (the default is Kvist's own pick)
 * has nothing to read in a name. After the first task, a line under it says what the chosen model is for.
 */
function paintQuestion(title, line) {
  const key = account.key;
  const id = key?.builtin ? key.model_id : key?.model;
  const family = !firstTask() && key?.set && !key.builtin_default ? modelFamily(id) : null;
  title.textContent = greeted(firstTask() ? t("home title first") : t("home title"), lang.current);
  const lines = family ? family.lines : !firstTask() && key?.set && !key.model && KVIST_PICKS.has(key.provider) ? KVIST_PICKS_LINES : [];
  const words = lines.length ? t(lines[VISIT % lines.length]) : "";
  line.textContent = words;
  line.hidden = !words;
}

// This screen's place among the drafts; a task's is its own id.
const HOME = "home";
const HOME_FILES = "home files";

// The project a new task goes to: the person's last choice while it exists, else the default one, else the newest.
// "" when there is none yet: the cloud then puts the task in the default project itself.
function chosenProject() {
  const ids = account.projects.map((project) => String(project.id));
  if (ids.includes(store.prefs.project)) return store.prefs.project;
  const fallback = defaultProject();
  return fallback ? String(fallback.id) : ids[0] ?? "";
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
  const returning = returningVisit();
  const hints = mountHints(input, {
    account: () => ({ tasks: account.tasks, sub: account.sub, createdAt: account.me?.created_at }),
    language: () => lang.current,
  });
  const send = h("button", { class: "btn primary send", type: "button", title: t("send"), "aria-label": t("send"), disabled: true }, icon("send", 18));
  const project = h("button", { class: "project-pick", type: "button", "aria-haspopup": "menu", title: t("project") });
  const foot = h("div", { class: "composer-foot" });
  const composer = h("div", { class: "composer home-composer" }, input, foot);
  let known = false;
  // One menu at a time under the field: the project's, the model's or the effort's.
  const menus = fieldMenus(input);
  const picks = runPicks(composer, menus);
  foot.append(project, h("span", { class: "spacer" }), picks.button, send);
  const photos = mountAttachments({ composer, field: input, foot, menus, onChange: () => {
    send.disabled = !ready();
    input.readOnly = photos.sending;
    if (known) keepDraft(HOME_FILES, photos.names);
  } });
  const ready = () => Boolean(input.value.trim() || photos.images.length) && !photos.sending;
  // Before the field's own keys, so the hint answers Enter and the arrows while it is open.
  // Only what needs no task: the rest of Kvist's commands act on a task's conversation.
  attachCommandHint(input, composer, () => submit(), () =>
    offeredCommands(account.commands.manifest, account.commands.hidden).filter((command) => pageCommandWithoutTask(command.name)));
  const notices = h("div", { class: "notices" });
  const title = h("h1", { class: "home-title", id: "home-title" }, t("home title"));
  const line = h("p", { class: "home-line" });
  const starters = h("div", { class: "starters" });
  const inner = h("div", { class: "home-inner quiet" }, title, line, composer, starters, notices);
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

  let role = storedRole();
  // The starting line the field began from, until the person sends or clears it: told to the funnel with the first task.
  let started = null;
  const useLine = (text, { photo, files }, index) => {
    started = { detail: starterDetail(role, index), text };
    write(text);
    const [from, to] = bracketSpan(text);
    input.focus();
    input.setSelectionRange(from, to);
    if (photo || files) photos.choose();
  };
  // Occupations in one row of words, three lines of text under them, and the strongest fourth for those with a file.
  function paintStarters() {
    const show = firstTask() && !input.value.trim();
    starters.hidden = !show;
    if (!show) return;
    const language = lang.current;
    const chosen = STARTERS.find((starter) => starter.id === role);
    const holiday = holidayLine(role);
    // The holiday line is shown first and counted last: the funnel's numbers of the others stay what they were.
    const all = [...chosen.lines, { ...AFTER_UPLOAD[role], files: true }, ...(holiday ? [holiday] : [])];
    const usual = usableLines(all, account.key, account.models).filter((entry) => entry !== holiday);
    const lines = holiday ? [holiday, ...usual] : usual;
    // The account is refreshed every few seconds: lines made again would take the one under the finger away.
    const shape = [role, language, ...lines.map((entry) => all.indexOf(entry))].join("|");
    if (shape === paintStarters.shape) return;
    paintStarters.shape = shape;
    fill(starters,
      h("div", { class: "roles", role: "group", "aria-label": t("your work") }, STARTERS.map((starter) => h("button", { class: `role${starter.id === role ? " on" : ""}`, type: "button", data: { role: starter.id }, "aria-pressed": String(starter.id === role), onclick: () => {
        role = starter.id;
        try {
          localStorage.setItem(ROLE_KEY, role);
        } catch (error) {
          if (!(error instanceof DOMException)) throw error;
        }
        paintStarters();
        starters.querySelector(`[data-role="${role}"]`).focus();
      } }, starter.label[language]))),
      h("p", { class: "dim starters-title" }, t("try this")),
      lines.map((entry) => h("button", { class: "starter", type: "button", onclick: () => useLine(entry[language], entry, all.indexOf(entry)) }, h("span", {}, entry[language]), icon("chev", 14))));
  }

  let waiting = false;
  const submit = async () => {
    // Pressed again while the account is loading or the files are on their way: the first press sends, once they are there.
    if (waiting || photos.sending) return;
    waiting = true;
    await accountLoaded;
    waiting = false;
    const text = input.value.trim();
    const images = photos.images;
    if (!text && !images.length) return;
    // A command about the account does not start a task.
    if (!images.length && !photos.hasFiles && await pageCommand(text)) {
      write("");
      return;
    }
    // Asked before anything is sent: files must not travel for a task that cannot start.
    if (photos.hasFiles && !mayRun()) return;
    const project = chosenProject();
    const files = await photos.upload(project || "default");
    // A file that did not arrive stays where it was put, with the words, and the reason is said.
    if (files === null) {
      mayRun();
      return;
    }
    write("");
    const taken = photos.take();
    // The words, the photos and the files come back if the task could not start (no key, no hours).
    const first = firstTask();
    const sent = await startTask(project, imageGoal(text, taken.images), files);
    if (sent) {
      if (first && started && isStarterText(text, started.text)) reportStep("starter_used", started.detail);
      started = null;
      return;
    }
    photos.giveBack(taken);
    write(joinDrafts(text, input.value));
  };
  const fit = () => {
    // Empty, or not on screen to be measured, it is one line.
    input.style.height = "auto";
    input.style.height = input.value && input.scrollHeight ? `${Math.min(input.scrollHeight, 280)}px` : "";
    send.disabled = !ready();
    photos.say();
  };
  function write(text) {
    input.value = text;
    if (known) keepDraft(HOME, text);
    fit();
    paintStarters();
  }
  // What was being written here comes back once it is known whose it is, in front of what has been typed since.
  personKnown.then(() => {
    const [words, files] = [readDraft(HOME), readDraft(HOME_FILES)];
    known = true;
    write(words ? joinDrafts(words, input.value) : input.value);
    if (files) photos.missing(files);
    else keepDraft(HOME_FILES, photos.names);
  });
  fit();
  input.addEventListener("input", () => {
    if (known) keepDraft(HOME, input.value);
    fit();
    paintStarters();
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
    if (hintsAllowed(account, returning)) hints.start();
    else {
      hints.stop();
      input.placeholder = t("write your task");
    }
    paintStarters();
    // One project is no choice to make: the picker comes with the second.
    project.hidden = account.projects.length < 2;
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
