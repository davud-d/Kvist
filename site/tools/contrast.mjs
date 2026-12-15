#!/usr/bin/env node
/**
 * contrast.mjs — WCAG contrast over every token pair in src/tokens.css.
 *
 *   node tools/contrast.mjs            # table on stdout
 *   node tools/contrast.mjs --json     # machine-readable
 *
 * Exits non-zero if any pair that CARRIES TEXT falls below 4.5:1, so it can
 * gate a build. Run it after every edit to tokens.css. The site has one light
 * theme; the pairs are every text token on every surface it sits on, the
 * inverted pill, and each accent on its own tint.
 */
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { dirname, resolve } from "node:path";

const here = dirname(fileURLToPath(import.meta.url));
const tokensPath = resolve(here, "../src/tokens.css");

/* -- token extraction ------------------------------------------------------ */

function block(css, opener) {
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

const SURFACES = ["ink", "panel", "panel-2"];
const TEXT = ["tx", "dim", "faint", "acc", "ok", "warn", "err"];
const TINTED = [
  ["acc", "acc-tint"], ["ok", "ok-tint"], ["warn", "warn-tint"], ["err", "err-tint"], ["tx", "acc-tint"],
  ["tk-cmd", "paper"], ["tk-flag", "paper"], ["tk-url", "paper"], ["tk-pipe", "paper"], ["on-dark-ok", "paper"],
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
  pair("on-paper", "paper");
  for (const [fg, bg] of TINTED) pair(fg, bg);
  return rows;
}

/* -- report ---------------------------------------------------------------- */

const css = readFileSync(tokensPath, "utf8");
const rows = audit(block(css, /:root\s*\{/));
const failed = rows.filter((r) => r.ratio < TEXT_MIN);

if (process.argv.includes("--json")) {
  console.log(JSON.stringify({ rows, failed }, null, 2));
} else {
  const w = (s, n) => String(s).padEnd(n);
  console.log(`${w("FOREGROUND", 14)}${w("BACKGROUND", 14)}${w("RATIO", 9)}STATUS`);
  console.log("-".repeat(46));
  for (const r of rows) {
    console.log(w(r.fg, 14) + w(r.bg, 14) + w(r.ratio.toFixed(2) + ":1", 9) + (r.ratio >= TEXT_MIN ? "pass" : "FAIL"));
  }
  console.log("-".repeat(46));
  console.log(`${rows.length} text pairs, ${failed.length} below ${TEXT_MIN}:1`);
}

if (failed.length > 0) process.exit(1);
