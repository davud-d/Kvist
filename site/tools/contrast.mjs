#!/usr/bin/env node
/**
 * contrast.mjs — WCAG contrast over every token pair in src/tokens.css.
 *
 *   node tools/contrast.mjs            # table on stdout
 *   node tools/contrast.mjs --json     # machine-readable
 *
 * Exits non-zero if any pair that CARRIES TEXT falls below 4.5:1, so it can
 * gate a build. Run it after every edit to tokens.css. Both themes are
 * checked: each is the shared :root block with the theme's own block over it.
 * The pairs are every text token on every surface it sits on, the button,
 * and the fixed parts that do not follow the theme (the film's caption, the
 * paper result windows, the terminal command rows).
 */
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { dirname, resolve } from "node:path";

const here = dirname(fileURLToPath(import.meta.url));
const tokensPath = resolve(here, "../src/tokens.css");

/* -- token extraction ------------------------------------------------------ */

function block(css, opener, from = 0) {
  opener.lastIndex = from;
  const match = opener.exec(css);
  if (!match) return {};
  let depth = 1;
  let index = match.index + match[0].length;
  const start = index;
  while (index < css.length && depth > 0) {
    if (css[index] === "{") depth += 1;
    else if (css[index] === "}") depth -= 1;
    index += 1;
  }
  const body = css.slice(start, index - 1);
  const out = {};
  for (const line of body.split(";")) {
    const decl = /--([a-z0-9-]+)\s*:\s*([^;]+)/i.exec(line);
    if (decl) out[decl[1].trim()] = decl[2].trim();
  }
  return out;
}

/** Resolve var() chains down to a literal colour, or null for non-colours. */
function resolve_(name, table, seen = new Set()) {
  if (seen.has(name)) return null;
  seen.add(name);
  const raw = table[name];
  if (!raw) return null;
  const chain = /^var\(\s*--([a-z0-9-]+)\s*\)$/i.exec(raw);
  if (chain) return resolve_(chain[1], table, seen);
  return parse(raw);
}

function parse(value) {
  const hex = /^#([0-9a-f]{3}|[0-9a-f]{6})$/i.exec(value.trim());
  if (hex) {
    const h = hex[1].length === 3 ? hex[1].replace(/./g, (c) => c + c) : hex[1];
    return [0, 2, 4].map((i) => parseInt(h.slice(i, i + 2), 16));
  }
  const rgb = /^rgba?\(\s*([\d.]+)[\s,]+([\d.]+)[\s,]+([\d.]+)/i.exec(value.trim());
  if (rgb) return [1, 2, 3].map((i) => Math.round(Number(rgb[i])));
  return null;
}

/* -- WCAG ------------------------------------------------------------------ */

const channel = (v) => {
  const s = v / 255;
  return s <= 0.03928 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4;
};
const luminance = ([r, g, b]) =>
  0.2126 * channel(r) + 0.7152 * channel(g) + 0.0722 * channel(b);

export function ratio(a, b) {
  const [x, y] = [luminance(a), luminance(b)].sort((p, q) => q - p);
  return (x + 0.05) / (y + 0.05);
}

/* -- the pairs that actually carry text ------------------------------------ */

const SURFACES = ["bg", "bg-2", "bg-3"];
const TEXT = ["tx", "tx-2", "tx-3", "acc", "fur", "ok", "warn"];
const FIXED = [
  ["on-acc", "acc-fill"],
  ["cap-tx", "cap"], ["cap-tx-2", "cap"], ["cap-acc", "cap"], ["cap-ok", "cap"], ["cap-warn", "cap"],
  ["win-tx", "win"], ["win-tx-2", "win"], ["win-tx-2", "win-2"], ["win-ok", "win"], ["win-err", "win-err-tint"], ["win-acc", "win"],
  ["tk-tx", "term"], ["tk-cmd", "term"], ["tk-flag", "term"], ["tk-url", "term"], ["tk-pipe", "term"], ["tk-tx", "tk-chip"],
  ["term-title", "term-bar"],
];
const TEXT_MIN = 4.5;

function audit(table) {
  const rows = [];
  const pair = (fg, bg) => {
    const a = resolve_(fg, table);
    const b = resolve_(bg, table);
    if (!a || !b) throw new Error(`--${fg} on --${bg}: a token is missing or not a colour`);
    rows.push({ fg: `--${fg}`, bg: `--${bg}`, ratio: ratio(a, b) });
  };
  for (const surface of SURFACES) for (const token of TEXT) pair(token, surface);
  for (const [fg, bg] of FIXED) pair(fg, bg);
  return rows;
}

/* -- report ---------------------------------------------------------------- */

const css = readFileSync(tokensPath, "utf8");
const shared = block(css, /^:root\s*\{/gm);
const dark = block(css, /:root\[data-theme="dark"\]\s*\{/g);
const light = block(css, /:root\[data-theme="light"\]\s*\{/g);
const rows = [
  ...audit({ ...shared, ...dark }).map((r) => ({ ...r, theme: "dark" })),
  ...audit({ ...shared, ...dark, ...light }).map((r) => ({ ...r, theme: "light" })),
];
const failed = rows.filter((r) => r.ratio < TEXT_MIN);

if (process.argv.includes("--json")) {
  console.log(JSON.stringify({ rows, failed }, null, 2));
} else {
  const w = (s, n) => String(s).padEnd(n);
  console.log(`${w("THEME", 7)}${w("FOREGROUND", 14)}${w("BACKGROUND", 16)}${w("RATIO", 9)}STATUS`);
  console.log("-".repeat(54));
  for (const r of rows) {
    console.log(w(r.theme, 7) + w(r.fg, 14) + w(r.bg, 16) + w(r.ratio.toFixed(2) + ":1", 9) + (r.ratio >= TEXT_MIN ? "pass" : "FAIL"));
  }
  console.log("-".repeat(54));
  console.log(`${rows.length} text pairs, ${failed.length} below ${TEXT_MIN}:1`);
}

if (failed.length > 0) process.exit(1);
