// The short model list, as data: one row for each kind of model at its newest version, the older versions apart, and what the
// person's country closes gathered into one row for each vendor. No DOM here: the two pages draw it their own way.
//
// The same file is cloud/mobile/js/model-groups.js and cloud/workspace/js/model-groups.js (a test keeps them equal).

const VERSION = /\bv?(\d+(?:\.\d+)*)\b/i;

const kindOf = (model) => model.label.replace(VERSION, "").replace(/\s+/g, " ").trim();
const versionOf = (model) => (VERSION.exec(model.label)?.[1] ?? "0").split(".").map(Number);

function newerFirst(a, b) {
  const [x, y] = [versionOf(a), versionOf(b)];
  for (let i = 0; i < Math.max(x.length, y.length); i += 1) {
    if ((x[i] ?? 0) !== (y[i] ?? 0)) return (y[i] ?? 0) - (x[i] ?? 0);
  }
  return 0;
}

// The model that makes the hours last longest stands first.
const lastsLonger = (a, b) => a.coef - b.coef;

/** {main, older, closed}: `chosen` (a model id) is always among `main`; `closed` holds {vendor, name, lock, models}. */
export function modelGroups(models, chosen = "") {
  const open = models.filter((model) => !model.locked && model.available !== false);
  const kinds = groupBy(open, kindOf);
  const main = [];
  const older = [];
  for (const versions of kinds.values()) {
    const [newest, ...rest] = [...versions].sort(newerFirst);
    main.push(newest);
    for (const model of rest) (model.id === chosen ? main : older).push(model);
  }
  const shut = groupBy(models.filter((model) => !open.includes(model)), (model) => model.vendor);
  const closed = [...shut].map(([vendor, list]) => ({ vendor, name: list[0].label.split(" ")[0], lock: list[0].locked ? list[0].lock : null, models: list }));
  return { main: main.sort(lastsLonger), older: older.sort(lastsLonger), closed };
}

function groupBy(list, key) {
  const groups = new Map();
  for (const item of list) groups.set(key(item), [...(groups.get(key(item)) ?? []), item]);
  return groups;
}

/** The mark a model is known by: people know the model's name, not its maker's. */
export const markOf = (vendor) => ({ anthropic: "claude", chatgpt: "openai" })[vendor] ?? vendor;

/** Time in a narrow column: "10 h", "2.5 h", "20 min"; rounded down, so nobody is promised more than there is. */
export function shortTime(seconds, language) {
  const minutes = Math.floor(Math.max(0, Number(seconds) || 0) / 60);
  const ru = language === "ru";
  if (minutes < 60) return `${minutes} ${ru ? "мин" : "min"}`;
  const hours = minutes < 600 ? Math.floor(minutes / 30) / 2 : Math.floor(minutes / 60);
  return ru ? `${String(hours).replace(".", ",")} ч` : `${hours} h`;
}
