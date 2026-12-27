// The words of errands (what Kvist does on a schedule), and what a finished task may lead to. Pure: every page draws them its own way.
// The same file is cloud/mobile/js/errand-words.js and cloud/workspace/js/errand-words.js (a test keeps them equal); the
// settings page imports the phone's.

const DAYS = {
  ru: { mon: "понедельникам", tue: "вторникам", wed: "средам", thu: "четвергам", fri: "пятницам", sat: "субботам", sun: "воскресеньям" },
  en: { mon: "Mondays", tue: "Tuesdays", wed: "Wednesdays", thu: "Thursdays", fri: "Fridays", sat: "Saturdays", sun: "Sundays" },
};
const WORKDAYS = "mon,tue,wed,thu,fri";

const listed = (words, last) => (words.length < 2 ? words.join("") : `${words.slice(0, -1).join(", ")} ${last} ${words.at(-1)}`);

/** 1 день, 2 дня, 5 дней. */
export function counted(n, [one, few, many]) {
  const tens = n % 100;
  if (tens > 10 && tens < 20) return `${n} ${many}`;
  return `${n} ${n % 10 === 1 ? one : n % 10 > 1 && n % 10 < 5 ? few : many}`;
}

const shortTime = (time) => time.replace(/^0/, "");

/** When it repeats, in words that begin a line. */
export function repeatWords(repeat, language) {
  const ru = language === "ru";
  if (repeat.every_minutes) {
    const hours = repeat.every_minutes / 60;
    if (Number.isInteger(hours)) return ru ? (hours === 1 ? "Каждый час" : `Раз в ${counted(hours, ["час", "часа", "часов"])}`) : hours === 1 ? "Every hour" : `Every ${hours} hours`;
    return ru ? `Раз в ${counted(repeat.every_minutes, ["минуту", "минуты", "минут"])}` : `Every ${repeat.every_minutes} minutes`;
  }
  if (!repeat.time) return ru ? "Один раз" : "Once";
  const at = `${ru ? "в" : "at"} ${shortTime(repeat.time)}`;
  if (repeat.weekdays) {
    if (repeat.weekdays.join() === WORKDAYS) return ru ? `По будням ${at}` : `On workdays ${at}`;
    const days = listed(repeat.weekdays.map((day) => DAYS[ru ? "ru" : "en"][day]), ru ? "и" : "and");
    return ru ? `По ${days} ${at}` : `On ${days} ${at}`;
  }
  if (repeat.every_days > 1) return ru ? `Раз в ${counted(repeat.every_days, ["день", "дня", "дней"])} ${at}` : `Every ${repeat.every_days} days ${at}`;
  return ru ? `Каждый день ${at}` : `Every day ${at}`;
}

/** "28 декабря, 09:00" by the clock of the device. */
export function momentWords(iso, language) {
  return new Date(iso).toLocaleString(language === "ru" ? "ru-RU" : "en-GB", { day: "numeric", month: "long", hour: "2-digit", minute: "2-digit" });
}

const SKIPPED = {
  no_hours: ["The last time it did not run: the work time is used up.", "В последний раз не выполнено: закончилось время работы."],
  hours_exhausted: ["The last time it was cut short: the work time is used up.", "В последний раз не доделано: закончилось время работы."],
  no_subscription: ["The last time it did not run: there is no plan.", "В последний раз не выполнено: нет тарифа."],
  "": ["The last time it did not work out. The reason is in the chat.", "В последний раз не получилось. Причина в чате."],
};

/** What is going on with an errand now, in one line; the trouble comes before the schedule. */
export function stateWords(errand, language) {
  const say = (en, ru) => (language === "ru" ? ru : en);
  if (errand.waiting) return say("Kvist has a question, it is in the chat.", "У Kvist вопрос, он в чате.");
  if (errand.active) return say("Being done now.", "Выполняется сейчас.");
  if (errand.paused) {
    return errand.last_status === "failed" ? say("Paused: it did not work out several times.", "На паузе: не получилось несколько раз.")
      : say("Paused.", "На паузе.");
  }
  const next = errand.next_run ? say(`Next: ${momentWords(errand.next_run, language)}.`, `Следующий раз ${momentWords(errand.next_run, language)}.`) : "";
  const trouble = ["failed", "skipped"].includes(errand.last_status) ? say(...(SKIPPED[errand.last_reason] ?? SKIPPED[""])) : "";
  return [trouble, next].filter(Boolean).join(" ");
}

/** What a month of it costs in work time (`workTime` says it whole: "about 2 h of work"), once a run has shown how long one takes. "" before that and for one time. */
export function monthWords(errand, workTime, language) {
  if (errand.month_work_seconds < 60) return "";
  const time = workTime(errand.month_work_seconds);
  return language === "ru" ? `В месяц: ${time}.` : `A month: ${time}.`;
}

/** The line that opens a run in its chat. */
export function runWords(event, language) {
  return `${language === "ru" ? "Поручение" : "Errand"} · ${momentWords(event.due_at, language)}`;
}

/** What is put in the field for the person to finish: the brackets are theirs to replace. */
export const AGAIN = { ru: "Делай это каждый [понедельник] в 9:00", en: "Do this every [Monday] at 9:00" };

const OFFERS = 5;

/**
 * What to ask under a finished answer: "memory" (once, after the first finished task), "again" (make it an errand) or "".
 * Only one thing at a time, and "again" only for work that made a file, for the first tasks it could be said of (`offered`
 * holds their ids).
 */
export function afterTask({ me, task, offered = [] }) {
  if (task?.status !== "done") return "";
  if (me?.memory === "") return "memory";
  const known = offered.includes(String(task.id));
  if (task.errand || !(task.files_made > 0) || (!known && offered.length >= OFFERS)) return "";
  return "again";
}

const OFFERED_KEY = "kvist.errand.offered";

/** The tasks that were offered to become an errand, on this device; `add` remembers one more. */
export function offeredTasks(add = null) {
  try {
    const kept = JSON.parse(localStorage.getItem(OFFERED_KEY) ?? "[]");
    const list = Array.isArray(kept) ? kept : [];
    if (add === null || list.includes(String(add))) return list;
    localStorage.setItem(OFFERED_KEY, JSON.stringify([...list, String(add)]));
    return [...list, String(add)];
  } catch (error) {
    // Storage blocked or not JSON: it is offered again, which harms nobody.
    if (error instanceof SyntaxError || error instanceof DOMException) return [];
    throw error;
  }
}
