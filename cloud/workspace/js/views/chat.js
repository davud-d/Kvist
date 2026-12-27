import { mountMentions } from "../mentions.js";
// One task in focus, across the whole stage. Its header says what it is (name, project, state, time); under it the
// course of the work (the conversation, with what the agent did folded into blocks). Below it the field for the next message; when the
// agent asks something, the question takes the field's place, because answering it is the next thing to do.
// Details (screen, helpers, background commands, a file's changes) open in the side sheet on request.

import { activate, answer, mayRun, pause, runCommand, sendGoal, stopAll, wake } from "../actions.js";
import { nextEnd, questionCard, stillOpen, takesWords } from "../questions.js";
import { sessionOp } from "../bridge.js";
import { account, api, canResume, onAccount, projectName, workedFor, workSeconds } from "../cloud.js";
import { fill, frameThrottle, h, icon, keyedList } from "../dom.js";
import { joinDrafts, keepDraft, readDraft } from "../drafts.js";
import { feedBlocks } from "../feed.js";
import { arrive, sink } from "../states.js";
import { lang, t } from "../i18n.js";
import { enter, popIn } from "../motion.js";
import { summary } from "../reducer.js";
import { active, ownScreens, setSheet, store, subscribe } from "../store.js";
import { makeDialog } from "./dialogs.js";
import { Folds } from "../folds.js";
import { closingTurn, fadeRows, makeItem, makeTurn, makeWork, paintItem, paintTurn, paintWork, showTurn, wakeWork } from "./items.js";
import { imageGoal, mountAttachments } from "./attachments.js";
import { attachCommandHint, offeredCommands } from "./commands.js";
import { makeOrb, orbState, setOrb, syncOrb } from "./orb.js";
import { mountNotices } from "./notices.js";
import { mountResult } from "./result-line.js";
import { bracketSpan } from "../starters.js";
import { toast } from "./toast.js";
import { fieldMenus, runPicks } from "./run-picks.js";
import { openRename } from "./settings-dialogs.js";

const NEAR_BOTTOM = 80;
// Below this share of the context left, the header says so; above it the number is noise.
const CONTEXT_WARN = 0.2;
const LIVE_HELPERS = new Set(["starting", "running", "paused"]);

export function mountChat(root) {
  // The name is changed where it stands: pressing it opens the field.
  const name = h("button", { class: "title-edit", type: "button", title: t("rename"), onclick: () => openRename(active()) });
  const title = h("h1", { class: "session-title" }, name);
  const meta = h("p", { class: "session-meta" });
  const tools = h("div", { class: "session-tools" });
  const controls = h("div", { class: "session-controls" });
  const header = h("header", { class: "session-head" }, h("div", { class: "session-name" }, title, meta), tools, controls);
  const notices = h("div", { class: "notices" });
  const feed = h("div", { class: "feed", tabindex: "-1" });
  const empty = h("div", { class: "empty" });
  const input = h("textarea", { class: "composer-input", rows: "1", spellcheck: "true" });
  mountMentions(input, () => active()?.manifest?.mentions ?? account.commands.manifest?.mentions);
  const send = h("button", { class: "btn primary send", type: "button", title: t("send"), "aria-label": t("send"), disabled: true }, icon("send", 18));
  const foot = h("div", { class: "composer-foot" });
  const composer = h("div", { class: "composer task-composer" }, input, foot);
  // The model and the effort the task's next message runs on; their menus open upwards, the field is at the bottom.
  const menus = fieldMenus(input, "0 100%");
  const picks = runPicks(composer, menus);
  foot.append(h("span", { class: "spacer" }), picks.button, send);
  const photos = mountAttachments({ composer, field: input, foot, menus, onChange: () => {
    send.disabled = !ready();
    input.readOnly = photos.sending;
    if (shownAgent) keepDraft(filesOf(shownAgent), photos.names);
  } });
  const ready = () => Boolean(input.value.trim() || photos.images.length) && !photos.sending;
  onAccount(picks.redraw);
  document.addEventListener("kvist:model-picker", () => {
    if (store.mode === "chat") queueMicrotask(picks.openModel);
  });
  attachCommandHint(input, composer, () => submit(), () => offeredCommands(active()?.manifest ?? account.commands.manifest, account.commands.hidden));
  const hint = h("div", { class: "composer-hint" });
  const banner = h("button", { class: "closed-bar", type: "button", hidden: true });
  const question = h("div", { class: "question" });
  const disclaimer = h("p", { class: "disclaimer" }, t("disclaimer"));
  const result = mountResult({ insert: (text) => {
    write(joinDrafts(input.value, text));
    const [from, to] = bracketSpan(text);
    const start = input.value.length - text.length;
    input.focus();
    input.setSelectionRange(start + from, start + to);
  } });
  document.addEventListener("kvist:forget", (event) => {
    if (!shownAgent) return;
    api(`/api/tasks/${shownAgent.session}/forget`, { method: "POST", body: { line_id: event.detail.line } }).catch((error) => {
      event.detail.failed();
      toast(error.localized ?? String(error), "error");
    });
  });
  const dock = h("div", { class: "chat-bottom" }, question, result.el, composer, hint, banner, disclaimer);
  root.append(header, notices, h("div", { class: "session-body" }, feed, empty), dock);
  mountNotices(notices);

  let shownAgent = null;
  let drawFeed = null;
  // When the task's groups of calls fold (as in Kvist Glass); a fresh one per task shown.
  let folds = null;
  let settledOnce = false;
  // The turn whose rows are fading before they fold, and the one whose rows already have.
  let fading = "";
  let faded = "";
  let dialogFor = null;
  let endTimer = 0;
  let history = [];
  let historyAt = -1;

  // What is being written belongs to the task it was written in.
  const placeOf = (agent) => agent.publicId || agent.id;
  const filesOf = (agent) => `${placeOf(agent)} files`;
  const attachedTo = new Map();
  const fit = () => {
    input.style.height = "auto";
    input.style.height = input.value && input.scrollHeight ? `${Math.min(input.scrollHeight, 240)}px` : "";
    send.disabled = !ready();
    photos.say();
  };
  const write = (text) => {
    input.value = text;
    if (shownAgent) keepDraft(placeOf(shownAgent), text);
    fit();
  };

  const atBottom = () => feed.scrollHeight - feed.scrollTop - feed.clientHeight < NEAR_BOTTOM;
  const toBottom = () => { feed.scrollTop = feed.scrollHeight; };

  function bindFeed(agent) {
    fill(feed);
    const isWork = (block) => block.kind === "work";
    folds = new Folds();
    settledOnce = false;
    drawFeed = keyedList(feed, {
      key: (block) => block.id,
      make: (block) => {
        if (block.kind === "turn") return makeTurn(block, folds);
        return isWork(block) ? makeWork(block, folds) : makeItem(block);
      },
      update: (el, block) => {
        if (block.kind === "turn") return paintTurn(el, block);
        return isWork(block) ? paintWork(el, block) : paintItem(el, block);
      },
      // A turn's line arrives by its own movement (showTurn).
      onEnter: (el, block) => block.kind !== "turn" && shownAgent?.items.length < 400 && enter(el),
    });
    if (shownAgent) {
      // A new task has got its id since its words were typed.
      keepDraft(placeOf(shownAgent), input.value);
      attachedTo.set(shownAgent.id, photos.hold());
    }
    const lost = attachedTo.has(agent.id) ? "" : readDraft(filesOf(agent));
    shownAgent = agent;
    photos.put(attachedTo.get(agent.id));
    if (lost) photos.missing(lost);
    write(readDraft(placeOf(agent)));
    dialogFor = null;
    sessionOp(agent.workspace, "input-history").then((reply) => { history = reply.entries ?? []; historyAt = history.length; }).catch(() => {});
  }

  // The state in words a person uses, and the hours this task has cost, in one line under the name.
  function paintHeader(agent) {
    const state = summary(agent);
    name.textContent = agent.title || t("new task");
    name.disabled = !agent.session;
    const { tokens, limit } = agent.context;
    const left = limit ? 1 - Math.min(1, tokens / limit) : 1;
    const parts = [
      projectName(agent.workspace, account.projects, t("no project")),
      t(state),
      workSeconds(agent.cloud?.used_seconds, account.sub) >= 60 ? `${t("worked")} ${workedFor(agent.cloud.used_seconds, account.sub)}` : "",
    ].filter(Boolean);
    fill(meta, parts.join(" · "), left < CONTEXT_WARN ? h("span", { class: "meta-warn", title: `${tokens.toLocaleString()} / ${limit.toLocaleString()} ${t("tokens")}` }, ` · ${t("context left")} ${Math.round(left * 100)}%`) : null);

    // The buttons are made again only when what they show changed: a button replaced under the pointer loses its
    // hover, and a running task sends many events a second.
    const helpers = [...agent.helpers.values()].filter((x) => LIVE_HELPERS.has(x.state)).length;
    const jobs = [...agent.jobs.values()].filter((job) => job.state === "running").length;
    const running = agent.state === "running";
    const shape = [agent.id, Boolean(agent.session), store.sheet?.kind, ownScreens(agent).length, Boolean(agent.order), agent.helpers.size, helpers, agent.jobs.size, jobs, canResume(agent.cloud), running, lang.current].join("|");
    if (paintHeader.shape === shape) return;
    paintHeader.shape = shape;
    // Only what this task has: the agent's screen, its helpers, its background commands.
    const tool = (kind, iconName, label, count) => h("button", { class: `btn flat${store.sheet?.kind === kind ? " on" : ""}`, type: "button", onclick: () => setSheet({ kind }) }, icon(iconName, 16), h("span", {}, label), count ? h("span", { class: "count" }, String(count)) : null);
    fill(tools,
      ownScreens(agent).length ? tool("screen", "eye", t("screen"), 0) : null,
      agent.order ? tool("order", "bag", t("order"), 0) : null,
      agent.helpers.size ? tool("helpers", "bot", t("helpers"), helpers) : null,
      agent.jobs.size ? tool("jobs", "term", t("jobs"), jobs) : null);

    fill(controls,
      canResume(agent.cloud) ? h("button", { class: "btn primary", type: "button", onclick: () => runCommand(agent, "resume") }, icon("play", 16), h("span", {}, t("resume"))) : null,
      running ? h("button", { class: "btn", type: "button", title: `${t("pause")} (Esc)`, onclick: () => pause(agent) }, icon("pause", 16), h("span", {}, t("pause"))) : null,
      running ? h("button", { class: "btn danger", type: "button", onclick: () => stopAll(agent) }, icon("stop", 16), h("span", {}, t("stop all"))) : null);
  }

  function paintBottom(agent) {
    const words = bannerWords(agent);
    // Kvist's own question may be answered from the field too; an approval takes its place.
    const question = takesWords(agent.dialogs[0]);
    const asking = agent.dialogs.length > 0 && !question;
    composer.hidden = words !== null || asking;
    hint.hidden = words !== null || asking;
    banner.hidden = words === null || asking;
    if (words !== null) banner.textContent = words;
    const running = agent.state === "running";
    // A session takes as many messages as you like; while the agent works they queue behind its turn.
    input.placeholder = question ? t("or answer here") : running ? t("message running") : agent.session ? t("write a message") : t("write your task");
    input.disabled = agent.state === "gone";
    // Enter and Shift+Enter need no words; pausing with Esc is not obvious, so it is said while it applies.
    const target = agent.cloud?.delivery;
    hint.hidden = hint.hidden || (!running && !target && !agent.remote);
    // The link is down for a moment: the field stays, what is typed into it is not lost.
    fill(hint, agent.remote ? h("span", { role: "status" }, agent.remote.text) : null, target ? h("a", { href: "/connections?chat=" + encodeURIComponent(agent.publicId) },
      (lang.current === "ru" ? "Автоотправка → " : "Auto-send → ") + (target.includes("@") ? target : "Telegram " + target)) : null,
      running ? h("span", {}, t("composer hint running")) : null);
    send.disabled = !ready();
  }

  // What stands where the composer was once a session is closed.
  function bannerWords(agent) {
    return agent.closed !== null ? agent.closed || t("closed hint") : null;
  }

  // What Enter on the banner does: a closed session starts a new task.
  const bannerAction = (agent) => () => runCommand(agent, "new");

  function paintQuestion(agent) {
    // The driver's to answer; whoever takes over is sent the ones still open.
    const request = agent.dialogs[0];
    if (!request) {
      if (dialogFor) {
        sink(question.firstElementChild, dock);
        fill(question);
      }
      dialogFor = null;
      return;
    }
    if (dialogFor === request.request_id) return;
    dialogFor = request.request_id;
    if (takesWords(request)) {
      const card = questionCard(request, (value) => answer(agent, request, { value }));
      fill(question, card);
      popIn(card, "50% 100%");
      // Its letters and arrows work at once, unless the person is in the middle of a message.
      if (!input.value) queueMicrotask(() => card.focus());
      return;
    }
    const dialog = makeDialog(agent);
    fill(question, dialog);
    popIn(dialog.firstChild, "50% 100%");
    queueMicrotask(() => (question.querySelector("input, textarea, .btn.primary") ?? question.querySelector(".dialog"))?.focus());
  }


  // The orb: at the end of the words while the model speaks, on its own line at the end otherwise.
  const orb = makeOrb();
  const orbRow = h("div", { class: "orb-row" }, orb);
  function placeOrb(agent) {
    const state = orbState(agent);
    if (!state) {
      orbRow.remove();
      orb.remove();
      return;
    }
    setOrb(orb, state);
    const last = agent.items.at(-1);
    const words = state === "speak" ? feed.querySelector(`:scope > [data-key="${last.id}"] .md`) : null;
    // Inside the last paragraph (or list item) so it sits on the line, not under it.
    const host = words ? (words.lastElementChild && /^(P|LI|UL|OL)$/.test(words.lastElementChild.tagName) ? deepestLast(words.lastElementChild) : words) : orbRow;
    if (orb.parentNode !== host || host.lastChild !== orb) {
      host.append(orb);
      syncOrb(orb);
    }
    if (words) orbRow.remove();
    else if (orbRow.parentNode !== feed || feed.lastChild !== orbRow) feed.append(orbRow);
  }
  const deepestLast = (el) => (el.lastElementChild && /^(UL|OL|LI|P)$/.test(el.lastElementChild.tagName) ? deepestLast(el.lastElementChild) : el);

  const redraw = frameThrottle(() => {
    const comes = root.hidden && store.mode === "chat";
    root.hidden = store.mode !== "chat";
    const agent = active();
    if (root.hidden || !agent) return;
    if (comes) arrive(root);
    if (agent !== shownAgent) {
      if (!comes) arrive(feed);
      bindFeed(agent);
    }
    agent.dialogs = stillOpen(agent.dialogs, agent.cloud?.status);
    clearTimeout(endTimer);
    const end = nextEnd(agent.dialogs);
    if (end !== null) endTimer = setTimeout(redraw, end + 50);
    const stick = atBottom();
    const blocks = feedBlocks(agent.items);
    const now = performance.now();
    // What was already done when the task opened is folded at once, not opened and folded again.
    folds.settle(blocks, agent.state === "running", now, { quiet: !settledOnce });
    settledOnce ||= blocks.length > 0;
    const closing = closingTurn(feed, blocks);
    if (closing && faded !== closing.id) {
      if (fading !== closing.id) {
        fading = closing.id;
        fadeRows(closing.rows).then(() => {
          faded = closing.id;
          redraw();
        });
      }
      return;
    }
    drawFeed(blocks);
    if (closing) showTurn(feed, closing);
    wakeWork(feed, now);
    placeOrb(agent);
    empty.hidden = agent.items.length > 0;
    fill(empty, agent.session ? h("p", { class: "dim" }, t("loading")) : null);
    paintHeader(agent);
    paintBottom(agent);
    result.paint(agent);
    paintQuestion(agent);
    if (stick) toBottom();
  });

  async function submit() {
    const agent = active();
    if (!agent || !ready()) return;
    const asked = agent.dialogs[0];
    if (takesWords(asked) && input.value.trim() && !photos.images.length && !photos.hasFiles) {
      const value = input.value.trim();
      write("");
      answer(agent, asked, { value });
      return;
    }
    const text = input.value;
    const attached = photos.hold();
    let files = [];
    if (photos.hasFiles) {
      // Asked before anything is sent: files must not travel for a message that cannot go.
      if (!mayRun()) return;
      // Files go to the task's project first; one that does not arrive stays in the field with the words.
      files = await photos.upload(agent.workspace || "default");
      if (files === null) {
        mayRun();
        return;
      }
    }
    const taken = photos.take(attached);
    // The person may be in another task by the time the files have arrived: that one's field is not this message's.
    if (agent === shownAgent) write("");
    else [placeOf(agent), filesOf(agent)].forEach((place) => keepDraft(place, ""));
    if (text.trim()) history.push(text);
    historyAt = history.length;
    // The words, the photos and the files come back if the cloud refuses them (no key, no hours, a bad repository link).
    sendGoal(agent, imageGoal(text, taken.images), files).then((sent) => {
      if (sent) return;
      if (agent === shownAgent) {
        photos.giveBack(taken);
        write(joinDrafts(text, input.value));
        return;
      }
      photos.giveBack(taken, attached);
      keepDraft(placeOf(agent), joinDrafts(text, readDraft(placeOf(agent))));
    });
    if (agent === shownAgent) toBottom();
  }

  input.addEventListener("input", () => write(input.value));
  input.addEventListener("keydown", (event) => {
    // The words are fixed while their files are on the way; the arrows would put an older message in their place.
    if (input.readOnly) return;
    if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
      event.preventDefault();
      submit();
    } else if (event.key === "ArrowUp" && !input.value.includes("\n") && input.selectionStart === 0 && historyAt > 0) {
      event.preventDefault();
      write(history[--historyAt]);
    } else if (event.key === "ArrowDown" && historyAt < history.length && input.selectionEnd === input.value.length) {
      event.preventDefault();
      write(history[++historyAt] ?? "");
    }
  });
  send.addEventListener("click", submit);

  banner.addEventListener("click", () => {
    const agent = active();
    if (agent) bannerAction(agent)();
  });
  banner.addEventListener("keydown", (event) => {
    // Nothing is typed into a closed conversation; only Enter does something.
    if (event.key !== "Enter") event.preventDefault();
  });

  document.addEventListener("keydown", (event) => {
    const agent = active();
    if (!agent || store.mode !== "chat" || document.querySelector("#modals > *")) return;
    if (event.key === "Escape" && !event.shiftKey && agent.state === "running" && !agent.dialogs.length) pause(agent);
    else if (event.key === "c" && event.ctrlKey && agent.state === "running" && !getSelection()?.toString()) stopAll(agent);
    else if (event.key === "Enter" && bannerWords(agent) !== null && !agent.dialogs.length && document.activeElement !== input) bannerAction(agent)();
  });

  subscribe((change) => {
    if (change.kind === "agent" && change.id !== store.activeId) return;
    if (change.kind === "active" || (change.kind === "mode" && store.mode === "chat")) {
      const agent = active();
      if (agent?.state === "asleep") wake(agent);
      queueMicrotask(() => {
        if (!active() || store.mode !== "chat") return;
        if (bannerWords(active()) === null) input.focus();
        else banner.focus();
      });
    }
    redraw();
  });
  redraw();
  return { focusInput: () => input.focus(), activate };
}
