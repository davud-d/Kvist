#!/usr/bin/env node
/**
 * contrast.mjs — WCAG contrast over every token pair in src/tokens.css that
 * carries text.
 *
 *   node tools/contrast.mjs            # both themes, table on stdout
 *   node tools/contrast.mjs --json     # machine-readable
 *
 * Exits non-zero if a pair falls below 4.5:1, so it gates the build. Rules
 * (hairlines) are never text; in the carbon theme they are held instead to a
 * brightness floor: the owner's display runs at brightness 35, where anything
 * darker than #1a1a1a disappears.
 */
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { dirname, resolve } from "node:path";

const here = dirname(fileURLToPath(import.meta.url));
const tokensPath = resolve(here, "../src/tokens.css");

/* -- token extraction ------------------------------------------------------ */

/** The paper values are bare :root; carbon is :root[data-theme="dark"] over them. */
function readThemes(css) {
  const paper = block(css, /:root\s*\{/);
  const carbon = { ...paper, ...block(css, /:root\[data-theme="dark"\]\s*\{/) };
  return { paper, carbon };
}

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
  const out = {};
  for (const line of css.slice(start, index - 1).split(";")) {
    const decl = /--([a-z0-9-]+)\s*:\s*([^;]+)/i.exec(line);
    if (decl) out[decl[1].trim()] = decl[2].trim();
  }
  return out;
}

function colour(name, table, seen = new Set()) {
  if (seen.has(name)) return null;
  seen.add(name);
  const raw = table[name];
  if (!raw) return null;
  const chain = /^var\(\s*--([a-z0-9-]+)\s*\)$/i.exec(raw);
  if (chain) return colour(chain[1], table, seen);
  const hex = /^#([0-9a-f]{3}|[0-9a-f]{6})$/i.exec(raw);
  if (!hex) return null;
  const h = hex[1].length === 3 ? hex[1].replace(/./g, (c) => c + c) : hex[1];
  return [0, 2, 4].map((i) => parseInt(h.slice(i, i + 2), 16));
}

/* -- WCAG ------------------------------------------------------------------ */

const channel = (v) => {
  const s = v / 255;
  return s <= 0.03928 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4;
};
const luminance = ([r, g, b]) => 0.2126 * channel(r) + 0.7152 * channel(g) + 0.0722 * channel(b);

export function ratio(a, b) {
  const [x, y] = [luminance(a), luminance(b)].sort((p, q) => q - p);
  return (x + 0.05) / (y + 0.05);
}

/* -- the pairs that carry text --------------------------------------------- */

/* [foreground, background]: every place on the page where one is set on the other. */
const PAIRS = [
  ...["ink", "ink-2", "ink-3", "rubric"].flatMap((fg) => [[fg, "paper"], [fg, "paper-2"]]),
  ["on-rubric", "rubric"],   // a pressed answer, a legend number
  ["paper", "ink"],          // the skip link, a selection, a hovered copy button
  ...["plate-ink", "plate-dim", "plate-rubric"].flatMap((fg) => [[fg, "plate"], [fg, "plate-2"]]),
  ["plate", "plate-rubric"], // the number on a screenshot's outline
];
const TEXT_MIN = 4.5;
const RULES = ["rule", "rule-2", "plate-line"];
const FLOOR = luminance([0x1a, 0x1a, 0x1a]);

function audit(theme, table) {
  return PAIRS.flatMap(([fg, bg]) => {
    const a = colour(fg, table);
    const b = colour(bg, table);
    if (!a || !b) throw new Error(`contrast.mjs: --${fg} or --${bg} is missing in ${theme}`);
    return [{ theme, fg: `--${fg}`, bg: `--${bg}`, ratio: ratio(a, b) }];
  });
}

function auditRules(table) {
  return RULES.map((token) => {
    const lum = luminance(colour(token, table));
    return { token: `--${token}`, lum, ok: lum >= FLOOR };
  });
}

/* -- report ---------------------------------------------------------------- */

const { paper, carbon } = readThemes(readFileSync(tokensPath, "utf8"));
const rows = [...audit("paper", paper), ...audit("carbon", carbon)];
const rules = auditRules(carbon);
const failed = rows.filter((row) => row.ratio < TEXT_MIN);
const dim = rules.filter((rule) => !rule.ok);

if (process.argv.includes("--json")) {
  console.log(JSON.stringify({ rows, rules, failed, dim }, null, 2));
} else {
  const w = (s, n) => String(s).padEnd(n);
  console.log(`${w("THEME", 8)}${w("FOREGROUND", 16)}${w("BACKGROUND", 12)}${w("RATIO", 10)}STATUS`);
  for (const row of rows) {
    console.log(w(row.theme, 8) + w(row.fg, 16) + w(row.bg, 12) + w(`${row.ratio.toFixed(2)}:1`, 10) +
      (row.ratio >= TEXT_MIN ? "pass" : "FAIL"));
  }
  console.log(`${rows.length} text pairs, ${failed.length} below ${TEXT_MIN}:1\n`);
  console.log("CARBON RULES, brightness floor #1a1a1a");
  for (const rule of rules) console.log(w(rule.token, 16) + w(rule.lum.toFixed(4), 10) + (rule.ok ? "pass" : "TOO DIM"));
}

if (failed.length || dim.length) process.exit(1);
