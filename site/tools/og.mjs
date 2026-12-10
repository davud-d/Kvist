#!/usr/bin/env node
/**
 * og.mjs — the social card (1200x630) and the tab icon (64x64), set in a browser
 * with the page's own fonts and colours, then kept in assets/ for the build to
 * copy. Run it after a change to the cover's words, the fonts or the palette:
 *
 *   node tools/og.mjs
 *
 * Needs Playwright (a dev dependency) and a Chromium: the system Chrome when
 * there is one, else Playwright's own.
 */
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { chromium } from "playwright";

const here = dirname(fileURLToPath(import.meta.url));
const site = resolve(here, "..");
const t = JSON.parse(readFileSync(resolve(site, "src/i18n/en.json"), "utf8"));

/** The paper theme's values, read from tokens.css so a repaint reaches the card. */
function tokens() {
  const css = readFileSync(resolve(site, "src/tokens.css"), "utf8");
  const root = css.slice(css.indexOf(":root {"), css.indexOf("@media"));
  const value = (name) => new RegExp(`--${name}:\\s*([^;]+);`).exec(root)[1].trim();
  return { paper: value("paper"), ink: value("ink"), ink2: value("ink-2"), ink3: value("ink-3"), rubric: value("rubric"), rule: value("rule") };
}

/* Inlined: a page made with setContent may not read file:// URLs. */
const font = (name) =>
  `url("data:font/woff2;base64,${readFileSync(resolve(site, `assets/fonts/${name}.woff2`)).toString("base64")}")`;
const faces = `
@font-face { font-family: S; src: ${font("kvist-serif-latin-text-400")}; }
@font-face { font-family: S; font-style: italic; src: ${font("kvist-serif-latin-text-400i")}; }
@font-face { font-family: S; font-weight: 600; src: ${font("kvist-serif-latin-text-600")}; }
@font-face { font-family: D; font-weight: 500; src: ${font("kvist-serif-latin-display-500")}; }
@font-face { font-family: D; font-weight: 500; font-style: italic; src: ${font("kvist-serif-latin-display-500i")}; }
@font-face { font-family: M; src: ${font("kvist-mono-latin-400")}; }`;

const rubric = (text) => text.replace(/\[\[(.+?)\]\]/g, '<em class="r">$1</em>');

function card(c) {
  return `<!doctype html><meta charset="utf-8"><style>${faces}
  * { margin: 0; box-sizing: border-box; }
  body { width: 1200px; height: 630px; background: ${c.paper}; color: ${c.ink}; font: 400 30px/1.4 S; padding: 64px 80px; position: relative; }
  .word { font: 500 190px/.8 D; letter-spacing: -.04em; margin-left: -8px; }
  .pron { margin-top: 26px; font-size: 30px; color: ${c.ink2}; }
  .pron i { color: ${c.ink}; }
  ol { margin-top: 30px; padding-left: 40px; max-width: 900px; font-size: 33px; line-height: 1.36; }
  li::marker { font-weight: 600; }
  .r { color: ${c.rubric}; font-style: normal; }
  .foot { position: absolute; left: 80px; right: 80px; bottom: 50px; display: flex; justify-content: space-between;
          border-top: 1px solid ${c.ink}; padding-top: 14px; font: 400 19px/1 M; color: ${c.ink3}; }
  </style>
  <p class="word">Kvist</p>
  <p class="pron">${t.cover.pron} <i>${t.cover.pos}</i>, ${t.cover.origin}</p>
  <ol start="2"><li>${rubric(t.cover.sense2)}</li></ol>
  <p class="foot"><span>kvist.site</span><span>free software · MIT licence</span></p>`;
}

function icon(c) {
  return `<!doctype html><meta charset="utf-8"><style>${faces}
  * { margin: 0; }
  body { width: 64px; height: 64px; background: ${c.paper}; position: relative; overflow: hidden; }
  b { position: absolute; left: 9px; top: 2px; font: 500 62px/1 D; color: ${c.ink}; }
  i { position: absolute; left: 10px; right: 10px; bottom: 6px; height: 5px; background: ${c.rubric}; }
  </style><b>K</b><i></i>`;
}

async function shoot(browser, html, width, height, out) {
  const page = await browser.newPage({ viewport: { width, height }, deviceScaleFactor: 1 });
  await page.setContent(html, { waitUntil: "load" });
  await page.evaluate(() => document.fonts.ready);
  await page.screenshot({ path: out, type: "png" });
  await page.close();
  console.log(`${out}: ${width}x${height}`);
}

const SYSTEM_CHROME = ["/usr/bin/google-chrome-stable", "/usr/bin/google-chrome", "/usr/bin/chromium"];
const executablePath = SYSTEM_CHROME.find((path) => {
  try {
    readFileSync(path);
    return true;
  } catch {
    return false;
  }
});

const colours = tokens();
const browser = await chromium.launch(executablePath ? { executablePath } : {});
try {
  await shoot(browser, card(colours), 1200, 630, resolve(site, "assets/og.png"));
  await shoot(browser, icon(colours), 64, 64, resolve(site, "assets/favicon.png"));
} finally {
  await browser.close();
}
