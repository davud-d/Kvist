// What Kvist asks the person: which questions are still open and which were left behind in other sessions (the phone
// page loads this file for that), and how the web draws them (css/questions.css; the phone draws its own,
// cloud/mobile/js/questions.js).

const WORDS = {
  en: { own: "Something else…", skip: "Skip", send: "Send", waits: "Kvist is waiting for you", missed: "You did not answer in time",
    allow: "Allow", deny: "Deny", open: "Open", close: "Close", ready: "The answer is ready", stopped: "The task stopped with an error", of: "of", skipped: "Skipped", none: "No answer", failed: "That did not go through. Try again." },
  ru: { own: "Свой вариант…", skip: "Пропустить", send: "Отправить", waits: "Kvist ждёт вашего ответа", missed: "Вы не успели ответить",
    allow: "Разрешить", deny: "Отказать", open: "Открыть", close: "Закрыть", ready: "Ответ готов", stopped: "Задача остановилась с ошибкой", of: "из", skipped: "Пропущено", none: "Без ответа", failed: "Не получилось отправить. Попробуйте ещё раз." },
};
const words = () => WORDS[document.documentElement.lang === "ru" ? "ru" : "en"];

export const OWN = "__kvist_other__";
export const SKIP = "__kvist_skip__";
// The clocks of the server and the browser may differ, and the server has the last word: it closes the question itself.
const GRACE_MS = 5000;

function el(tag, className, ...children) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (tag === "button") node.type = "button";
  node.append(...children.filter((child) => child !== null && child !== undefined));
  return node;
}

function button(label, className, onclick) {
  const node = el("button", className, label);
  node.addEventListener("click", onclick);
  return node;
}

/** A bilingual "English. / Русский." text in the page's language. */
const localized = (text) => {
  const parts = String(text ?? "").split(" / ");
  return parts.length === 2 ? parts[document.documentElement.lang === "ru" ? 1 : 0] : String(text ?? "");
};

// -- which questions are still questions --------------------------------------------------------------------------

/** Kvist's own question, which takes the person's own words too; anything else is an approval or a setting. */
export const takesWords = (request) => request?.purpose === "question";

const ASKING = new Set([undefined, "waiting_for_user", "running", "starting"]);

/**
 * The requests that still wait for an answer. One with a deadline ends at it, and a session that stopped asks nothing:
 * its process is gone, and the history may never have said so. `request.since` is when it was asked, in ms.
 */
export function stillOpen(requests, status, now = Date.now()) {
  if (!ASKING.has(status)) return [];
  return requests.filter((request) => !request.timeout_seconds || now < request.since + request.timeout_seconds * 1000 + GRACE_MS);
}

/** How long until the first of them ends by itself; null when none does. */
export function nextEnd(requests, now = Date.now()) {
  const ends = requests.filter((request) => request.timeout_seconds).map((request) => request.since + request.timeout_seconds * 1000 + GRACE_MS - now);
  return ends.length ? Math.max(0, Math.min(...ends)) : null;
}

// -- the card ------------------------------------------------------------------------------------------------------

/** Kvist's question with its lettered answers and, last, a line for the person's own. `answer(value)` is called once. */
export function questionCard(request, answer) {
  const w = words();
  const options = (request.options ?? []).filter((option) => option.value !== OWN && option.value !== SKIP);
  const letter = (index) => el("span", "q-letter", String.fromCharCode(65 + index));
  const rows = options.map((option, index) => button("", "q-option", () => answer(option.value)));
  options.forEach((option, index) => rows[index].append(letter(index),
    el("span", "q-text", el("b", "", option.label ?? option.value), option.description ? el("small", "", option.description) : null)));

  const own = el("input", "q-own");
  Object.assign(own, { type: "text", placeholder: w.own, autocomplete: "off", enterKeyHint: "send" });
  own.setAttribute("aria-label", w.own);
  const send = button(w.send, "q-send", () => own.value.trim() && answer(own.value.trim()));
  send.hidden = true;
  own.addEventListener("input", () => { send.hidden = !own.value.trim(); });
  own.addEventListener("keydown", (event) => {
    if (event.key !== "Enter" || event.isComposing) return;
    event.preventDefault();
    send.click();
  });
  const ownRow = (request.options ?? []).some((option) => option.value === OWN)
    ? el("label", "q-option q-own-row", letter(options.length), own, send) : null;

  const card = el("div", "q-card", el("div", "q-title", request.title), el("div", "q-options", ...rows, ownRow),
    button(w.skip, "q-skip", () => answer(SKIP)));
  card.tabIndex = -1;
  card.setAttribute("role", "group");
  card.setAttribute("aria-label", request.title);
  card.addEventListener("keydown", (event) => {
    if (event.target === own || event.ctrlKey || event.metaKey || event.altKey) return;
    const at = rows.indexOf(document.activeElement);
    if (event.key === "ArrowDown") rows[(at + 1) % rows.length]?.focus();
    else if (event.key === "ArrowUp") rows[(at <= 0 ? rows.length : at) - 1]?.focus();
    else if (/^[a-z]$/i.test(event.key) && rows[event.key.toUpperCase().charCodeAt(0) - 65]) rows[event.key.toUpperCase().charCodeAt(0) - 65].click();
    else return;
    event.preventDefault();
    event.stopPropagation();
  });
  return card;
}

/** What stays in the conversation: what was asked, and what the person said. */
export function paintAnswered(node, item) {
  const w = words();
  const answered = item.phase === "ok" && item.output;
  node.replaceChildren(el("div", "q-asked", String(item.args?.question ?? item.label ?? "")),
    el("div", answered ? "q-answer" : "q-answer none", answered ? item.output : /skipped/.test(item.summary) ? w.skipped : w.none));
}

// -- questions left behind -------------------------------------------------------------------------------------------

/**
 * Watches for what Kvist asked while the person was elsewhere, and for sessions that finished there. `draw(notice)`
 * shows one at a time, null when there is none: {kind: "question" | "ready" | "failed", title, count, late, request,
 * yesNo, decide(approved), visit(), away()}. `api(path, options)` talks to the server, `open(publicId)` shows a session,
 * `onScreen()` is the public id of the one in view, whose open question already stands there.
 */
export function watchLeftQuestions({ api, open, onScreen, draw }) {
  const put = new Set();
  let list = [];
  // Sessions that finished elsewhere while this page was open: {public_id, title, failed}.
  let finished = [];
  let before = null;
  let shown = "";
  let reading = null;
  const keyOf = (item) => `${item.task_id}:${item.request.request_id}`;

  const post = (item, approved) => (item.open
    ? api(`/api/tasks/${item.task_id}/input`, { method: "POST", body: { request_id: item.request.request_id, approved } })
    : api(`/api/questions/${item.task_id}/${encodeURIComponent(item.request.request_id)}`, { method: "POST", body: { approved } }));

  function leaving(publicId, away) {
    return { away, visit: () => {
      away();
      open(publicId);
    } };
  }

  function questionNotice(item, count) {
    const { request } = item;
    const away = () => {
      put.add(keyOf(item));
      paint();
    };
    return { kind: "question", title: item.title, count, late: !item.open, request, ...leaving(item.public_id, away),
      // A change to a file is judged by its diff, which is in the session; a question, by its answers.
      yesNo: request.kind === "confirm" && request.subject?.kind !== "overwrite",
      decide: async (approved) => {
        try {
          await post(item, approved);
        } catch (error) {
          // Answered in another window meanwhile: there is nothing left to say.
          if (error.code !== "not_waiting") throw error;
        }
        away();
      } };
  }

  function finishedNotice(task) {
    const away = () => {
      finished = finished.filter((other) => other !== task);
      paint();
    };
    return { kind: task.failed ? "failed" : "ready", title: task.title, count: 1, ...leaving(task.public_id, away) };
  }

  function paint() {
    const left = list.filter((item) => !put.has(keyOf(item)) && !(item.open && item.public_id === onScreen()));
    finished = finished.filter((task) => task.public_id !== onScreen());
    // A question first: an answer that is ready waits without harm.
    const key = left.length ? `${keyOf(left[0])}|${left.length}|${left[0].open}|${document.documentElement.lang}` : finished[0] ? `ready:${finished[0].public_id}` : "";
    if (key === shown) return;
    shown = key;
    draw(left.length ? questionNotice(left[0], left.length) : finished[0] ? finishedNotice(finished[0]) : null);
  }

  async function read() {
    try {
      list = await api("/api/questions");
      paint();
    } catch (error) {
      // It is asked again with the next change of the task list; the sessions themselves still show their questions.
      console.warn("questions", error.code ?? error.message);
    }
  }

  return {
    /** The task list was read again: ask the server only when what waits may have changed. */
    tasksChanged(tasks) {
      const ended = tasks.filter((task) => ["done", "failed"].includes(task.status) && ["queued", "starting", "running"].includes(before?.get(task.id)));
      before = new Map(tasks.map((task) => [task.id, task.status]));
      const renewed = new Set(ended.map((task) => task.public_id));
      finished = [...ended.map((task) => ({ public_id: task.public_id, title: task.title || String(task.goal).split("\n")[0], failed: task.status === "failed" })),
        ...finished.filter((task) => !renewed.has(task.public_id))];
      const now = tasks.map((task) => `${task.id}:${task.status}`).join();
      if (now !== reading) {
        reading = now;
        read();
      } else paint();
    },
  };
}

/** The web's notice: a card in the corner with the session's name, what about it, and a cross. */
export function noticeDrawer(host) {
  return (notice) => host.replaceChildren(...(notice ? [noticeCard(notice)] : []));
}

function noticeCard({ kind, title, count, late, request, yesNo, decide, visit, away }) {
  const w = words();
  const line = kind === "ready" ? w.ready : kind === "failed" ? w.stopped : late ? w.missed : w.waits;
  const cross = button("×", "left-cross", away);
  cross.setAttribute("aria-label", w.close);
  const head = el("div", "left-head", el("div", "left-names", button(title, "left-title", visit),
    el("div", "left-why", count > 1 ? `${line} (1 ${w.of} ${count})` : line)), cross);
  const node = el("section", "left-card", head);
  node.setAttribute("role", "status");
  if (kind !== "question") return node;

  const subject = request.subject ?? {};
  const problem = el("div", "left-problem");
  const answerWith = async (approved) => {
    buttons.forEach((each) => { each.disabled = true; });
    try {
      await decide(approved);
    } catch (error) {
      buttons.forEach((each) => { each.disabled = false; });
      problem.textContent = error.localized || w.failed;
    }
  };
  const buttons = yesNo ? [button(w.allow, "left-yes", () => answerWith(true)), button(w.deny, "left-no", () => answerWith(false))]
    : [button(w.open, "left-yes", visit)];
  const text = subject.kind === "command" ? localized(subject.reason) : subject.kind ? "" : localized(request.title);
  const detail = subject.command ?? subject.path ?? localized(request.body);
  node.append(...[text && el("div", "left-text", text), detail && el("pre", "left-detail", detail), problem, el("div", "left-buttons", ...buttons)].filter(Boolean));
  return node;
}
