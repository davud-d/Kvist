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

const isOpen = (model) => !model.locked && model.available !== false;

/** {main, older, closed}: only the models Kvist recommends (`featured`); the whole list is `everyModel`. `chosen` (a model id) is always among `main`; `closed` holds {vendor, name, lock, models}. */
export function modelGroups(all, chosen = "") {
  const models = all.filter((model) => model.featured !== false || model.id === chosen);
  const open = models.filter(isOpen);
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

const plain = (text) => String(text ?? "").toLowerCase().replace(/[^\p{L}\p{N}.]+/gu, " ");

/** Everything the person may use, by maker, those with the most models first: [{vendor, name, models}]. Each word of `query` stands in the name or the maker's. */
export function everyModel(all, query = "") {
  const words = plain(query).split(" ").filter(Boolean);
  const found = all.filter((model) => isOpen(model) && words.every((word) => plain(`${model.label} ${model.id} ${model.vendor_label}`).includes(word)));
  return [...groupBy(found, (model) => model.vendor)].map(([vendor, models]) => ({ vendor, name: models[0].vendor_label || vendor, models }))
    .sort((a, b) => b.models.length - a.models.length || a.name.localeCompare(b.name));
}

function groupBy(list, key) {
  const groups = new Map();
  for (const item of list) groups.set(key(item), [...(groups.get(key(item)) ?? []), item]);
  return groups;
}

/** The mark a model is known by: people know the model's name, not its maker's. */
export const markOf = (vendor) => ({ anthropic: "claude", chatgpt: "openai", google: "gemini", bytedance: "doubao" })[vendor] ?? vendor;

/** Time in a narrow column: "10 h", "2.5 h", "20 min"; rounded down, so nobody is promised more than there is. */
export function shortTime(seconds, language) {
  const minutes = Math.floor(Math.max(0, Number(seconds) || 0) / 60);
  const ru = language === "ru";
  if (minutes < 60) return `${minutes} ${ru ? "мин" : "min"}`;
  const hours = minutes < 600 ? Math.floor(minutes / 30) / 2 : Math.floor(minutes / 60);
  return ru ? `${String(hours).replace(".", ",")} ч` : `${hours} h`;
}
