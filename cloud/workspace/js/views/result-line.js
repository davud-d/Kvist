// Under a finished task's answer: one line of what is known (the files it made, how long Kvist worked, how much work
// is left), and, after the third finished task, one question the person answers with one press: how long this would
// have taken them. The line goes with the next message.

import { account, api, duration, workLeft, workTime } from "../cloud.js";
import { basename, fill, h } from "../dom.js";
import { counted, lang, t } from "../i18n.js";
import { toast } from "./toast.js";

const ASK_AFTER = 3;
const BUCKETS = [["10m", "estimate 10m"], ["1h", "estimate 1h"], ["4h", "estimate 4h"], ["unknown", "estimate unknown"]];

/** "a.xlsx", "a.xlsx and b.docx", "a.xlsx, b.docx and 3 more": two names at most. */
export function fileList(names, more, language) {
  const shown = names.slice(0, 2).join(language === "ru" ? " и " : " and ");
  const rest = names.length - 2 + more;
  if (rest <= 0) return shown;
  return `${names.slice(0, 2).join(", ")} ${language === "ru" ? "и ещё" : "and"} ${rest}${language === "ru" ? "" : " more"}`;
}

/** The task as the account lists it, for the agent in view. */
const taskOf = (agent) => account.tasks.find((item) => String(item.id) === agent?.session);

export function mountResult() {
  const el = h("div", { class: "result-line", hidden: true });
  let shown = null;

  async function estimate(task, bucket) {
    try {
      await api(`/api/tasks/${task.id}/estimate`, { method: "POST", body: { bucket } });
    } catch (error) {
      toast(error.localized ?? String(error), "error");
      return;
    }
    task.human_estimate = bucket;
    paint(shown);
  }

  function paint(agent) {
    shown = agent;
    const task = taskOf(agent);
    const finished = task?.status === "done" && agent.state !== "running";
    el.hidden = !finished;
    if (!finished) return;
    const language = lang.current;
    const names = [...agent.made.keys()].map(basename);
    const made = names.length ? names : [];
    const count = Math.max(task.files_made ?? 0, made.length);
    const files = made.length ? fileList(made, count - made.length, language) : count ? counted(count, ["файл", "файла", "файлов"], ["file", "files"]) : "";
    const line = t(files ? "result files" : "result plain").replace("{files}", files).replace("{time}", duration(task.used_seconds)).replace("{left}", workTime(workLeft(account.sub)));
    const asked = account.tasks.filter((item) => item.status === "done").length >= ASK_AFTER && !task.human_estimate;
    fill(el,
      h("p", {}, line),
      asked ? h("div", { class: "estimate" },
        h("span", { class: "dim" }, t("estimate ask")),
        BUCKETS.map(([bucket, label]) => h("button", { class: "btn flat", type: "button", onclick: () => estimate(task, bucket) }, t(label)))) : null);
  }

  return { el, paint };
}
