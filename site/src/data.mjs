/**
 * data.mjs — the facts the pages state, read from the repository at build time.
 *
 * A page that says "43 providers" goes stale the day a provider is added; a page
 * that counts them from kernel/llm/catalog.json cannot. Everything here is read
 * from the source the core itself runs on, and a build whose source moved fails
 * loudly instead of printing an old number.
 */
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
const repo = resolve(here, "../..");
const read = (path) => readFileSync(resolve(repo, path), "utf8");

/** The released version, as the package declares it. */
function version() {
  const found = /^version\s*=\s*"([^"]+)"/m.exec(read("pyproject.toml"));
  if (!found) throw new Error("data.mjs: no version in pyproject.toml");
  return found[1];
}

/** An integer constant from a Python module, e.g. MAX_BATCH_ACTIONS = 30. */
function constant(path, name) {
  const found = new RegExp(`^${name}\\s*=\\s*(\\d+)\\s*$`, "m").exec(read(path));
  if (!found) throw new Error(`data.mjs: no ${name} in ${path}`);
  return Number(found[1]);
}

/** How much one model response may ask for, and how much of it runs at once. */
function limits() {
  return {
    reads: constant("kernel/protocol/parser.py", "MAX_READ_ACTIONS"),
    others: constant("kernel/protocol/parser.py", "MAX_BATCH_ACTIONS"),
    parallel: constant("kernel/agent/agent_runtime.py", "MAX_PARALLEL_CALLS"),
  };
}

/** Providers in the order a person meets them in /provider: core first, then the long list. */
function providers(catalog) {
  const label = ([id, entry]) => ({ id, name: entry.label ?? entry.name ?? id });
  const core = Object.entries(catalog.core_providers).map(label);
  const manual = Object.entries(catalog.manual_providers).map(label);
  if (core.length < 3 || manual.length < 10) throw new Error("data.mjs: the provider tables look empty");
  return { core, manual, total: core.length + manual.length };
}

/**
 * One table of a README, by the heading above it: the rows as arrays of cells, the
 * cells still in Markdown. The table must be the first one under the heading.
 */
function tableUnder(markdown, heading) {
  const start = markdown.indexOf(`\n## ${heading}\n`);
  if (start < 0) throw new Error(`data.mjs: README has no "## ${heading}" section`);
  const section = markdown.slice(start + 1).split(/\n## /)[0];
  const lines = section.split("\n").filter((line) => line.startsWith("|"));
  if (lines.length < 3) throw new Error(`data.mjs: no table under "${heading}"`);
  const cells = (line) => line.slice(1, -1).split(" | ").map((cell) => cell.trim());
  const [head, , ...body] = lines;
  return { head: cells(head), rows: body.map(cells) };
}

/** Every address Kvist can contact, from the README's own table, in both languages. */
function outbound() {
  return {
    en: tableUnder(read("README.md"), "What leaves your machine"),
    ru: tableUnder(read("README.ru.md"), "Что уходит с вашей машины"),
  };
}

export function loadFacts() {
  const catalog = JSON.parse(read("kernel/llm/catalog.json"));
  return {
    version: version(),
    providers: providers(catalog),
    effort: catalog.effort.levels,
    roles: catalog.agent_roles,
    limits: limits(),
    outbound: outbound(),
  };
}
