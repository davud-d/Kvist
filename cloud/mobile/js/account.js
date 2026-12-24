// What Kvist Cloud knows about the signed-in person: the plan and hours, the model key, the machine, the projects
// and the sessions. The rest of the page reads `account` and listens for changes; only this module fetches them.

import { api } from "./api.js";
import * as native from "./native.js";
import { keyIsStale } from "./rules.js";

export const account = {
  me: null,
  sub: null,
  key: null,
  // The built-in models and what the time left buys on each (GET /api/models); [] until read or when the server has none.
  models: [],
  machines: [],
  projects: [],
  tasks: [],
  // The shared web search: free searches left, bought ones, the pack (search.py); enabled false = none here.
  searches: null,
  billing: null,
  wallet: { enabled: false },
  // What this phone's own wallet can pay with right now (the app answers; a browser has none).
  wallets: [],
  providers: [],
  // A payment made elsewhere is being looked for right now (paying.js).
  paying: false,
  ready: false,
};

const listeners = new Set();
export const onAccount = (fn) => {
  listeners.add(fn);
  return () => listeners.delete(fn);
};
export const changed = () => listeners.forEach((fn) => fn(account));

const loaders = {
  sub: () => api("/api/billing/subscription"),
  key: () => api("/api/model-key"),
  models: () => api("/api/models").then((reply) => (Array.isArray(reply) ? reply : reply?.models ?? [])),
  machines: () => api("/api/machines"),
  projects: () => api("/api/projects"),
  tasks: () => api("/api/tasks"),
  searches: () => api("/api/search/usage"),
};

/** Re-reads one part (or several) of the account; a part that fails keeps what it had. Resolves {part: error} of those. */
export async function refresh(...parts) {
  const failed = {};
  const read = (list) => Promise.all(list.map(async (part) => {
    try {
      account[part] = await loaders[part]();
    } catch (error) {
      if (error.status === 401) throw error;
      failed[part] = error;
    }
  }));
  await read(parts);
  // The key was read before the payment became the plan: a person who has just paid must not be asked for one.
  if (parts.includes("sub") && account.key && keyIsStale(account.sub, account.key)) await read(["key", "models"]);
  changed();
  return failed;
}

/** Keeps `node` drawn from the account while a sheet is open: again only when what `of()` reads has changed. Returns the way to stop. */
export function follow(node, of, draw) {
  let last;
  const paint = () => {
    const now = JSON.stringify(of());
    // Under a finger the rows stay: a row replaced between the press and its release swallows the tap. The next change draws it.
    if (now === last || node.matches(":active")) return;
    last = now;
    node.replaceChildren(...[draw()].flat(Infinity).filter(Boolean));
  };
  paint();
  return onAccount(paint);
}

export const refreshHours = () => refresh("sub");

// Without these the page would say what is not so: "pick a plan" to a person who has one, first tasks to one who has many.
const NEEDED = ["sub", "key", "projects", "tasks"];

/** First load after sign-in. Static things (plans, providers, wallet) are read once. Rejects when the account could not be read. */
export async function load() {
  const [billing, wallet, providers, wallets] = await Promise.all([
    api("/api/billing/config"),
    api("/api/wallet/config").catch(() => ({ enabled: false })),
    api("/api/model-providers").catch(() => []),
    native.wallets(),
  ]);
  Object.assign(account, { billing, wallet, providers, wallets });
  const failed = await refresh("sub", "key", "models", "machines", "projects", "tasks", "searches");
  const missing = NEEDED.find((part) => failed[part]);
  if (missing) throw failed[missing];
  account.ready = true;
  changed();
}

/** The wallet this phone will offer for paying, or "" when there is none (or the server has it switched off). */
export function walletToUse() {
  if (!account.wallet?.enabled) return "";
  return account.wallets.find((name) => account.wallet[name]) ?? "";
}

export const projectName = (id) => account.projects.find((p) => String(p.id) === String(id))?.name ?? "";

/** The project every task goes to until the person makes a second one (the server's "My files"), or null. */
export const defaultProject = () => account.projects.find((project) => project.default) ?? null;

/** A project by one name: until the page knows the id of the default project, the server's word for it is "default". */
export const projectKey = (id) => (id === "default" ? String(defaultProject()?.id ?? id) : String(id));

/** The model on offer that the account works on now, if the server named it. */
export const currentModel = () => account.models.find((model) => model.id === account.key?.model_id) ?? account.models.find((model) => model.default) ?? null;
