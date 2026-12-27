// Under a finished task's answer: one line of what is known (the files it made, how long Kvist worked, how much work
// is left), and, after the third finished task, one question the person answers with one press: how long this would
// have taken them. The line goes with the next message.

import { account, api, leftTime, shouldAskEstimate, timeIsOut, workedFor } from "../cloud.js";
import { basename, fill, h } from "../dom.js";
import { afterTask, AGAIN, offeredTasks } from "../errand-words.js";
import { counted, lang, t } from "../i18n.js";
import { toast } from "./toast.js";

const ASKED_KEY = "kvist.estimate.asked";
const ASKED_KEPT = 200;
const BUCKETS = [["10m", "estimate 10m"], ["1h", "estimate 1h"], ["4h", "estimate 4h"], ["unknown", "estimate unknown"]];

/** "a.xlsx", "a.xlsx and b.docx", "a.xlsx, b.docx and 3 more": two names at most. */
export function fileList(names, more, language) {
  const shown = names.slice(0, 2).join(language === "ru" ? " и " : " and ");
  const rest = names.length - 2 + more;
  if (rest <= 0) return shown;
  return `${names.slice(0, 2).join(", ")} ${language === "ru" ? "и ещё" : "and"} ${rest}${language === "ru" ? "" : " more"}`;
}

function readAsked() {
  try {
    return new Set(JSON.parse(localStorage.getItem(ASKED_KEY)) ?? []);
  } catch (error) {
    // Storage blocked or not JSON: the question may come once more than needed.
    if (error instanceof SyntaxError || error instanceof DOMException) return new Set();
    throw error;
  }
}

function rememberAsked(asked) {
  try {
    localStorage.setItem(ASKED_KEY, JSON.stringify([...asked].slice(-ASKED_KEPT)));
  } catch (error) {
    if (!(error instanceof DOMException)) throw error;
  }
}

/** The task as the account lists it, for the agent in view. */
const taskOf = (agent) => account.tasks.find((item) => String(item.id) === agent?.session);

/** `insert(text)` puts words in the task's field for the person to finish. */
export function mountResult({ insert }) {
  const el = h("div", { class: "result-line", hidden: true });
  let shown = null;
  // Asked on this screen and still showing: a redraw must not take the question away, a reload must not bring it back.
  const open = new Set();
  let drawn = "";

  async function estimate(task, bucket) {
    for (const button of el.querySelectorAll("button")) button.disabled = true;
    try {
      await api(`/api/tasks/${task.id}/estimate`, { method: "POST", body: { bucket } });
    } catch (error) {
      toast(error.localized ?? String(error), "error");
      drawn = "";
      paint(shown);
      return;
    }
    task.human_estimate = bucket;
    paint(shown);
  }

  async function remember(memory) {
    try {
      account.me = await api("/api/me", { method: "PATCH", body: { memory } });
    } catch (error) {
      toast(error.localized ?? String(error), "error");
    }
    paint(shown);
  }

  const OFFERS = {
    again: (language) => h("div", { class: "estimate" },
      h("button", { class: "btn flat", type: "button", onclick: () => insert(AGAIN[language] ?? AGAIN.en) }, t("make errand"))),
    memory: () => h("div", { class: "estimate" }, h("span", { class: "dim" }, t("memory ask")),
      h("button", { class: "btn flat", type: "button", onclick: () => remember("on") }, t("memory yes")),
      h("button", { class: "btn flat", type: "button", onclick: () => remember("off") }, t("memory no"))),
  };

  function paint(agent) {
    shown = agent;
    const task = taskOf(agent);
    const finished = task?.status === "done" && agent.state !== "running";
    el.hidden = !finished;
    if (!finished) return;
    const language = lang.current;
    const made = (agent.lastMade ?? []).map(basename);
    const count = Math.max(task.files_made ?? 0, made.length);
    const files = made.length ? fileList(made, count - made.length, language) : count ? counted(count, ["файл", "файла", "файлов"], ["file", "files"]) : "";
    const sub = account.sub;
    const left = sub?.unmetered ? "" : timeIsOut(sub) ? t("warn no hours") : t("result left").replace("{left}", leftTime(sub));
    // A file's name goes in as it is: "$&" in it must not mean anything to replace().
    const line = `${t(files ? "result files" : "result plain").replace("{files}", () => files).replace("{time}", workedFor(task.used_seconds, sub))} ${left}`.trim();
    const before = readAsked();
    const asked = open.has(task.id) ? !task.human_estimate : shouldAskEstimate(account.tasks, task, before);
    if (asked && !open.has(task.id)) {
      open.add(task.id);
      rememberAsked(before.add(String(task.id)));
    }
    const offer = asked ? "" : afterTask({ me: account.me, task, offered: offeredTasks() });
    if (offer === "again") offeredTasks(task.id);
    // The account is refreshed every few seconds; buttons made again would slip from under the finger.
    const shape = [task.id, language, line, asked, offer].join("|");
    if (shape === drawn) return;
    drawn = shape;
    fill(el,
      h("p", {}, line),
      asked ? h("div", { class: "estimate" },
        h("span", { class: "dim" }, t("estimate ask")),
        BUCKETS.map(([bucket, label]) => h("button", { class: "btn flat", type: "button", onclick: () => estimate(task, bucket) }, t(label)))) : OFFERS[offer]?.(language));
  }

  return { el, paint };
}
