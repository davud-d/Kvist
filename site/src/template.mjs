/**
 * template.mjs — the front page and the install page, rendered once per locale.
 *
 * Everything a reader needs is in the first HTML response: the headline, the
 * install command, every result of the showcase runs and the savings at their
 * default values. JavaScript adds the film (the recorded runs played inside a
 * desktop with a pointer and a camera), the run viewer, the calculator and the
 * theme switch.
 *
 * The showcase — prompts, recordings, timings, results — comes from
 * src/showcase.json, written by assets/showcase/build.py from real runs.
 * Nothing here invents a number about a run.
 */

import { CLOUD_URL } from "./config.mjs";

const SITE = "https://kvist.site";
const REPO = "https://github.com/davud-d/Kvist";

const esc = (value) =>
  String(value)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");

/** JSON going inside a <script> element, where esc() would corrupt it.
    JSON.stringify escapes neither "<" nor "/", so a string holding
    "</script>" would close the element it is sitting in. < is the same
    string to a JSON parser and inert to the HTML one. */
const escJson = (value) => JSON.stringify(value).replace(/</g, "\\u003c");

/** Runs before first paint: the page styles its enhanced state from .js, and a
    theme the reader picked earlier must be there before anything is drawn. */
const BOOT = `var d=document.documentElement;d.classList.remove('no-js');d.classList.add('js');try{var m=localStorage.getItem('kvist.theme');if(m==='light'||m==='dark')d.setAttribute('data-theme',m)}catch(e){}`;

/** "5 min 12 s" / "5 мин 12 с" from seconds. */
function duration(t, seconds) {
  const s = Math.round(seconds);
  const m = Math.floor(s / 60);
  const rest = s % 60;
  const [min, sec] = t.lang === "ru" ? ["мин", "с"] : ["min", "s"];
  if (!m) return `${rest} ${sec}`;
  return rest ? `${m} ${min} ${rest} ${sec}` : `${m} ${min}`;
}

/** The Kvist mark, branding/icon.svg: a prompt and its cursor on deep teal. */
const MARK = `<svg class="mark-icon" viewBox="0 0 512 512" width="28" height="28" aria-hidden="true" focusable="false"><rect x="16" y="16" width="480" height="480" rx="112" fill="var(--mark-bg)"/><path d="M150 150 L266 256 L150 362" fill="none" stroke="var(--mark-fg)" stroke-width="46" stroke-linecap="round" stroke-linejoin="round"/><rect x="286" y="332" width="118" height="42" rx="21" fill="var(--mark-fg)"/></svg>`;

/** The pixel wordmark the first desktop app shipped (KVI in teal, ST in cyan). */
const PIXEL_KVIST = (() => {
  const cells = (list) => list.map(([x, y]) => `M${x} ${y}h10v10h-10z`).join("");
  const kvi = [[0,0],[52,0],[0,13],[39,13],[0,26],[26,26],[0,39],[13,39],[0,52],[26,52],[0,65],[39,65],[0,78],[52,78],[78,0],[130,0],[78,13],[130,13],[78,26],[130,26],[78,39],[130,39],[78,52],[130,52],[91,65],[117,65],[104,78],[156,0],[169,0],[182,0],[195,0],[208,0],[182,13],[182,26],[182,39],[182,52],[182,65],[156,78],[169,78],[182,78],[195,78],[208,78]];
  const st = [[234,0],[247,0],[260,0],[273,0],[286,0],[234,13],[234,26],[234,39],[247,39],[260,39],[273,39],[286,39],[286,52],[286,65],[234,78],[247,78],[260,78],[273,78],[286,78],[312,0],[325,0],[338,0],[351,0],[364,0],[338,13],[338,26],[338,39],[338,52],[338,65],[338,78]];
  return `<svg class="pixel-kvist" viewBox="0 0 374 88" width="112" height="26" role="img" aria-label="Kvist" focusable="false"><path fill="var(--mark-dim)" d="${cells(kvi)}"/><path fill="var(--mark-fg)" d="${cells(st)}"/></svg>`;
})();

/** The Mac pointer, drawn once and reused: black arrow, white rim. */
const POINTER = `<svg class="pointer-svg" viewBox="0 0 28 40" width="28" height="40" aria-hidden="true" focusable="false"><path d="M2 2v31.5l7.6-7.3 5 11.6 5.4-2.3-5-11.4H25.5z" fill="var(--pointer)" stroke="var(--pointer-rim)" stroke-width="2.2" stroke-linejoin="round"/></svg>`;

const SUN = `<svg viewBox="0 0 24 24" width="20" height="20" aria-hidden="true" focusable="false" class="i-sun"><circle cx="12" cy="12" r="4.5" fill="none" stroke="currentColor" stroke-width="2"/><path d="M12 2v2.5M12 19.5V22M2 12h2.5M19.5 12H22M4.9 4.9l1.8 1.8M17.3 17.3l1.8 1.8M4.9 19.1l1.8-1.8M17.3 6.7l1.8-1.8" stroke="currentColor" stroke-width="2" stroke-linecap="round"/></svg>`;
const MOON = `<svg viewBox="0 0 24 24" width="20" height="20" aria-hidden="true" focusable="false" class="i-moon"><path d="M20 14.5A8 8 0 0 1 9.5 4a8 8 0 1 0 10.5 10.5z" fill="none" stroke="currentColor" stroke-width="2" stroke-linejoin="round"/></svg>`;
/** A speaker; struck through until the reader turns the film's sound on. */
const SPEAKER = `<svg viewBox="0 0 24 24" width="20" height="20" aria-hidden="true" focusable="false"><path d="M4 9.5h3.5L12 5.5v13l-4.5-4H4z" fill="none" stroke="currentColor" stroke-width="2" stroke-linejoin="round"/><path class="i-waves" d="M15.5 9a4.5 4.5 0 0 1 0 6M18 6.5a8 8 0 0 1 0 11" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"/><path class="i-mute" d="M16 9.5l5 5M21 9.5l-5 5" stroke="currentColor" stroke-width="2" stroke-linecap="round"/></svg>`;
const GITHUB = `<svg viewBox="0 0 16 16" width="20" height="20" aria-hidden="true" focusable="false"><path fill="currentColor" d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.012 8.012 0 0 0 16 8c0-4.42-3.58-8-8-8z"/></svg>`;

/** Traffic lights and a title: the chrome every window on the film's desktop shares. */
const winBar = (title) => `<div class="win-bar" aria-hidden="true">
            <i class="tl tl-r"></i><i class="tl tl-a"></i><i class="tl tl-g"></i>
            <span class="win-title">${esc(title)}</span>
          </div>`;

/** Colours a shell command at build time, so it needs no script and the copy
    button still carries the plain text. Only the shapes these commands have are
    recognised: the program at the start of each pipe segment, flags, URLs and
    the pipe itself. Everything else stays plain. */
function highlight(cmd) {
  let startOfSegment = true;
  return cmd
    .split(/(\s+)/)
    .map((part) => {
      if (!part.trim()) return esc(part);
      let kind = "";
      if (part === "|") {
        kind = "pipe";
        startOfSegment = true;
        return `<span class="tk-${kind}">${esc(part)}</span>`;
      }
      if (startOfSegment) kind = "cmd";
      else if (/^https?:\/\//.test(part)) kind = "url";
      else if (part.startsWith("-")) kind = "flag";
      startOfSegment = false;
      return kind ? `<span class="tk-${kind}">${esc(part)}</span>` : esc(part);
    })
    .join("");
}

/** A command the reader will paste. The text sits in a <code> that selects whole
    on a click, so copying works with no script and no clipboard permission; the
    button is the convenience on top, shown by main.js. */
function cmdBlock(t, { label, cmd }) {
  return `<div class="cmd">
          ${label ? `<span class="cmd-label">${esc(label)}</span>` : ""}
          <div class="cmd-row">
            <code class="cmd-text" tabindex="0">${highlight(cmd)}</code>
            <button class="cmd-copy" type="button" data-copy="${esc(cmd)}"
                    data-done="${esc(t.installPage.copied)}"
                    aria-label="${esc(t.installPage.copyLabel)}: ${esc(cmd)}" hidden>${esc(t.installPage.copy)}</button>
          </div>
        </div>`;
}

/** The request to hand an AI agent (Claude Code, Codex) so it installs Kvist from
    /install.md. It is prose, not a shell line, so no highlighting and no "$". */
function agentBlock(t) {
  const agent = t.install.agent;
  return `<div class="agent-ask">
        <h3 class="h3">${esc(agent.term)}</h3>
        <p>${esc(agent.text)}</p>
        <div class="cmd cmd-prompt">
          <div class="cmd-row">
            <code class="cmd-text" tabindex="0">${esc(agent.prompt)}</code>
            <button class="cmd-copy" type="button" data-copy="${esc(agent.prompt)}"
                    data-done="${esc(t.installPage.copied)}"
                    aria-label="${esc(agent.copyLabel)}" hidden>${esc(t.installPage.copy)}</button>
          </div>
        </div>
        <a class="textlink" href="/install.md">${esc(agent.link)}</a>
      </div>`;
}

/** Where to look in each screenshot: its size in pixels and the outlined boxes as
    [x, y, width, height, side?] in that size, in the order the legend lists them.
    `side` "r" puts the number on the right edge, for boxes at the image's left
    edge where the default (left of the box) would be cut off. Geometry is not
    copy, so it lives here and the two locales only translate the legend. */
const FULL = [1500, 900];
const SHOTS = {
  run: { size: [1596, 200], boxes: [[44, 50, 608, 26], [44, 76, 1508, 50]] },
  components: { size: FULL, boxes: [[430, 318, 640, 24], [430, 366, 640, 24], [430, 538, 640, 120], [430, 678, 92, 24]] },
  progress: { size: FULL, boxes: [[430, 415, 260, 72], [430, 508, 420, 52]] },
  welcome: { size: FULL, boxes: [[430, 271, 130, 24], [430, 583, 440, 24], [430, 630, 130, 26]] },
  provider: { size: FULL, boxes: [[430, 414, 640, 24], [430, 438, 640, 24], [430, 582, 640, 24]] },
  key: { size: FULL, boxes: [[430, 391, 570, 24], [430, 438, 640, 26], [430, 486, 280, 26], [430, 534, 100, 26]] },
  start: { size: FULL, boxes: [[450, 390, 600, 72], [450, 488, 600, 22], [1148, 846, 325, 26], [28, 846, 115, 26]] },
  task: { size: FULL, boxes: [[450, 390, 600, 72]] },
  commands: { size: FULL, boxes: [[450, 127, 600, 238]] },
};

/** Empty ${} slots leave indented blank lines behind. */
const tidy = (html) => html.replace(/[ \t]+$/gm, "");

const pct = (value, whole) => `${((value / whole) * 100).toFixed(3)}%`;

/** A screenshot with numbered outlines and the legend that explains them. The
    outlines are positioned in percentages of the image, so they stay on their
    targets at any width; the numbers carry the meaning, the colour only helps. */
function shot({ shot: item }) {
  const { size, boxes } = SHOTS[item.id];
  if (boxes.length !== item.marks.length) {
    throw new Error(`shot "${item.id}": ${boxes.length} boxes, ${item.marks.length} legend lines`);
  }
  const [w, h] = size;
  return `<figure class="shot">
          <div class="shot-frame" style="aspect-ratio:${w}/${h}">
            <img src="/assets/install/${esc(item.id)}.webp" width="${w}" height="${h}" loading="lazy" decoding="async" alt="${esc(item.alt)}">
            ${boxes
              .map(
                ([x, y, bw, bh, side], index) =>
                  `<span class="shot-mark${side === "r" ? " shot-mark-r" : ""}" aria-hidden="true" style="left:${pct(x, w)};top:${pct(y, h)};width:${pct(bw, w)};height:${pct(bh, h)}"><i>${index + 1}</i></span>`,
              )
              .join("\n            ")}
          </div>
          <ol class="legend">
            ${item.marks.map((text) => `<li>${esc(text)}</li>`).join("\n            ")}
          </ol>
        </figure>`;
}

/* -- results: one view per kind, shared by the film and the results list ---- */

const img = (image, alt, cls = "", lazy = true) =>
  `<img class="${cls}" src="${esc(image.src)}" width="${image.w}" height="${image.h}" alt="${esc(alt)}"${lazy ? ` loading="lazy"` : ""} decoding="async">`;

function slidesView(res, alt) {
  return `<div class="res res-slides">
            <ol class="res-thumbs">
              ${res.images.map((image, i) => `<li${i === 0 ? ` class="on"` : ""}>${img(image, "", "")}</li>`).join("\n              ")}
            </ol>
            <div class="res-stage">${res.images.map((image, i) => img(image, i === 0 ? alt : "", i === 0 ? "on" : "")).join("")}</div>
          </div>`;
}

function sheetView(res, alt) {
  return `<div class="res res-sheet">
            <div class="res-stage">${res.images.map((image, i) => img(image, i === 0 ? alt : "", i === 0 ? "on" : "")).join("")}</div>
            <ol class="res-tabs">
              ${res.tabs.map((tab, i) => `<li${i === 0 ? ` class="on"` : ""}>${esc(tab)}</li>`).join("\n              ")}
            </ol>
          </div>`;
}

function papersView(res) {
  const folders = res.folders
    .map(
      (folder) => `<li class="folder"><span class="folder-name">${esc(folder.name)}</span>
                <ul>${folder.files.map((file) => `<li>${esc(file)}</li>`).join("")}</ul></li>`,
    )
    .join("\n              ");
  const rows = res.table.rows
    .map(
      (row, i) =>
        `<tr${res.table.overdue.includes(i) ? ` class="late"` : ""}>${row.map((cell) => `<td>${esc(cell)}</td>`).join("")}</tr>`,
    )
    .join("\n                ");
  return `<div class="res res-papers">
            <ul class="res-tree">
              ${folders}
            </ul>
            <div class="res-table">
              <p class="res-table-title">${esc(res.table.title)}</p>
              <table>
                <thead><tr>${res.table.head.map((cell) => `<th scope="col">${esc(cell)}</th>`).join("")}</tr></thead>
                <tbody>
                ${rows}
                </tbody>
              </table>
            </div>
          </div>`;
}

function siteView(res, alt) {
  return `<div class="res res-site">
            <div class="res-browser">
              <div class="res-url"><span>${esc(res.url)}</span></div>
              <div class="res-page">${img(res.desktop, alt, "res-page-img")}</div>
            </div>
            <div class="res-phone">${img(res.mobile, "", "")}</div>
          </div>`;
}

function resultView(scene, alt) {
  const res = scene.result;
  if (res.kind === "slides") return slidesView(res, alt);
  if (res.kind === "sheet") return sheetView(res, alt);
  if (res.kind === "papers") return papersView(res);
  return siteView(res, alt);
}

/** Phones only: Kvist is installed on a computer, so the phone gets a way to
    send the page there (the share sheet, or the link copied without one). */
function shareBlock(t, text) {
  return `<div class="share only-phone">
          <p>${esc(text)}</p>
          <button class="btn btn-quiet" type="button" data-share="${esc(SITE + t.dir)}"
                  data-done="${esc(t.hero.phoneShared)}">${esc(t.hero.phoneShare)}</button>
        </div>`;
}

/* -- the hero: one line that changes with the film, and the film ------------ */

/** The visible headline is one line at a time, swapped by the film; the h1's
    text for search engines and screen readers is the whole sentence. */
function heroTitle(t, scenes) {
  return `<h1 class="hero-title">
        <span class="visually-hidden">${esc(t.hero.h1)}</span>
        <span class="rotor" aria-hidden="true" data-rotor>
          ${scenes
            .map(
              (scene, i) =>
                `<span class="rotor-line${i === 0 ? " on" : ""}" data-word="${i}">${esc(t.scenes[scene.id].word)}</span>`,
            )
            .join("\n          ")}
        </span>
      </h1>`;
}

/** The film's data for main.js: what each clip is, when it types, when the run
    ends, where the pointer goes. Timings are seconds into the clip; points are
    fractions of the recorded screen. */
function filmData(t, scenes) {
  return scenes.map((scene) => ({
    id: scene.id,
    folder: scene.folder,
    clip: scene.clip,
    seconds: scene.seconds,
    realTime: duration(t, scene.seconds),
    manual: t.scenes[scene.id].manual,
    manualHours: t.scenes[scene.id].manualHours,
    kind: scene.result.kind,
    prompt: scene.prompt,
    file: scene.result.file,
  }));
}

function stage(t, scenes) {
  const first = scenes[0];
  const f = t.film;
  return `<div class="stage" data-film
         data-say-typing="${esc(f.typing)}" data-say-working="${esc(f.working)}"
         data-say-done="${esc(f.done)}"
         data-say-sent="${esc(f.sent)}" data-say-ready="${esc(f.ready)}">
      <div class="stage-view" style="--poster:url('${esc(first.clip.poster)}')">
        <div class="desk" data-desk>
          <div class="wall" aria-hidden="true"></div>
          <div class="win win-term" data-term>
            ${winBar(`kvist — ${first.folder}`)}
            <div class="win-body">
              <video class="clip" data-clip muted playsinline preload="auto"
                     poster="${esc(first.clip.poster)}" width="${first.clip.w}" height="${first.clip.h}"
                     aria-hidden="true">${sources(first.clip)}</video>
            </div>
          </div>
          <div class="win win-res" data-res hidden>
            ${winBar(first.result.file)}
            <div class="win-body" data-res-body></div>
          </div>
          <span class="ripple" data-ripple aria-hidden="true"></span>
          <span class="keycap" data-keycap aria-hidden="true">⏎</span>
          <div class="pointer" data-pointer aria-hidden="true">${POINTER}</div>
        </div>
        <div class="cap" data-cap aria-hidden="true">
          <p class="cap-line"><span data-cap-say></span><span class="cap-clock" data-cap-clock></span></p>
          <p class="cap-note" data-cap-note></p>
          <i class="cap-bar"><b data-cap-bar></b></i>
        </div>
        <div class="payoff" data-payoff aria-hidden="true">
          <div class="payoff-row payoff-hand"><span>${esc(f.byHand)}</span><i><b></b></i><strong data-pay-hand></strong></div>
          <div class="payoff-row payoff-kvist"><span>Kvist</span><i><b></b></i><strong data-pay-kvist></strong></div>
        </div>
      </div>
      <div class="stage-foot">
        <button class="icon-btn sound" type="button" data-sound aria-pressed="false"
                aria-label="${esc(f.sound)}" title="${esc(f.sound)}" hidden>${SPEAKER}</button>
        <div class="tabs" role="tablist" aria-label="${esc(f.label)}">
          ${scenes
            .map(
              (scene, i) =>
                `<button class="tab" type="button" role="tab" data-tab="${i}" aria-selected="${i === 0}"><span>${esc(t.scenes[scene.id].tab)}</span><i><b></b></i></button>`,
            )
            .join("\n          ")}
        </div>
      </div>
      ${scenes.map((scene, i) => `<template data-res-tpl="${i}">${resultView(scene, t.scenes[scene.id].caption)}</template>`).join("\n      ")}
      <script type="application/json" data-film-data>${escJson(filmData(t, scenes))}</script>
    </div>`;
}

/** WebM first: the Firefox family always plays VP9, and Waterfox has no H.264 at all.
    The browser takes the first source it can play. */
const sources = (clip) =>
  `${clip.webm ? `<source src="${esc(clip.webm)}" type="video/webm">` : ""}<source src="${esc(clip.src)}" type="video/mp4">`;

/* -- the run viewer: the whole recording, the prompt to copy, the model ---- */

function runDialog(t) {
  return `<dialog class="run" data-run aria-label="${esc(t.film.open)}">
  <div class="run-frame">
    <button class="run-close" type="button" data-run-close aria-label="${esc(t.film.close)}">×</button>
    <video class="run-video" data-run-video controls playsinline preload="none"></video>
    <div class="run-info">
      <p class="run-label">${esc(t.film.promptLabel)}</p>
      <div class="run-prompt">
        <code data-run-prompt></code>
        <button class="btn btn-quiet btn-sm" type="button" data-run-copy data-label="${esc(t.film.copy)}" data-done="${esc(t.film.copied)}">${esc(t.film.copy)}</button>
      </div>
      <dl class="run-meta">
        <div><dt>${esc(t.film.modelLabel)}</dt><dd data-run-model></dd></div>
        <div><dt>${esc(t.film.interfaceLabel)}</dt><dd data-run-ui></dd></div>
        <div><dt>${esc(t.film.timeLabel)}</dt><dd data-run-time></dd></div>
        <div data-run-cost-row><dt>${esc(t.film.costLabel)}</dt><dd data-run-cost></dd></div>
      </dl>
    </div>
  </div>
</dialog>`;
}

/** Everything the viewer shows for one run, on the link that opens it, so the
    no-JS link (straight to the video file) and the dialog read the same facts. */
function runAttrs(t, scene) {
  return [
    `data-run-open`,
    `data-scene="${esc(scene.id)}"`,
    `data-video="${esc(scene.full.src)}"`,
    `data-video-webm="${esc(scene.full.webm ?? "")}"`,
    `data-poster="${esc(scene.clip.poster)}"`,
    `data-prompt="${esc(scene.prompt)}"`,
    `data-model="${esc(`${scene.model} · ${scene.effort}`)}"`,
    `data-ui="${esc(scene.ui)}"`,
    `data-time="${esc(duration(t, scene.seconds))}"`,
    `data-cost="${esc(scene.cost ?? "")}"`,
  ].join(" ");
}

function results(t, scenes) {
  return `<section class="section" id="results">
    <div class="wrap">
      <div class="section-head">
        <h2 class="h2">${esc(t.results.h2)}</h2>
        <p class="lede">${esc(t.results.lede)}</p>
      </div>
      <ul class="results">
        ${scenes
          .map((scene) => {
            const s = t.scenes[scene.id];
            return `<li class="result">
          <a class="result-view" href="${esc(scene.full.src)}" ${runAttrs(t, scene)}>
            ${resultView(scene, s.caption)}
          </a>
          <div class="result-text">
            <h3 class="h3">${esc(s.caption)}</h3>
            <p class="result-prompt">${esc(scene.prompt)}</p>
            <p class="result-meta">
              <span class="t-ok">Kvist: ${esc(duration(t, scene.seconds))}</span>
              <span class="t-warn">${esc(t.film.byHand)}: ${esc(s.manual)}</span>
              <span>${esc(scene.model)} · ${esc(scene.effort)}${scene.cost ? ` · ${esc(scene.cost)}` : ""}</span>
              <span>${esc(scene.ui)}${scene.borrowed ? ` · ${esc(t.film.borrowed)}` : ""}</span>
            </p>
            <a class="textlink" href="${esc(scene.full.src)}" ${runAttrs(t, scene)}>${esc(t.film.open)}</a>
          </div>
        </li>`;
          })
          .join("\n        ")}
      </ul>
      <p class="note">${esc(t.film.note)}</p>
    </div>
  </section>`;
}

/** One slider of the calculator: its label, the value it shows, the input. */
function range(name, label, shown, attrs) {
  return `<div class="range">
            <span><label for="savings-${name}">${esc(label)}</label> <output for="savings-${name}" data-out="${name}">${esc(shown)}</output></span>
            <input id="savings-${name}" type="range" ${attrs} data-in="${name}">
          </div>`;
}

function savings(t) {
  const s = t.savings;
  const hours = 6;
  const share = 50;
  const back = Math.round(hours * 4.33 * (share / 100));
  const money = back * s.rateDefault;
  const fmt = (n) => n.toLocaleString(t.lang === "ru" ? "ru-RU" : "en-US");
  const money$ = (n) => (t.lang === "ru" ? `${fmt(n)} ${s.currency}` : `${s.currency}${fmt(n)}`);
  return `<section class="section" id="savings">
    <div class="wrap">
      <div class="savings" data-savings data-currency="${esc(s.currency)}" data-locale="${t.lang === "ru" ? "ru-RU" : "en-US"}">
        <div class="savings-in">
          <h2 class="h2">${esc(s.h2)}</h2>
          <p class="lede">${esc(s.lede)}</p>
          ${range("hours", s.hours, hours, `min="1" max="40" step="1" value="${hours}"`)}
          ${range("rate", s.rate, money$(s.rateDefault), `min="${s.rateStep}" max="${s.rateMax}" step="${s.rateStep}" value="${s.rateDefault}"`)}
          ${range("share", s.share, `${share}%`, `min="10" max="90" step="5" value="${share}"`)}
        </div>
        <div class="savings-out" aria-live="polite">
          <p class="big"><strong data-out="back">${back}</strong><span>${esc(s.outHours)}</span></p>
          <p class="big"><strong class="t-ok" data-out="money">${esc(money$(money))}</strong><span>${esc(s.outMoney)}</span></p>
          <p class="year"><strong data-out="year">${esc(money$(money * 12))}</strong> ${esc(s.outYear)}</p>
          <p class="note">${esc(s.note)}</p>
        </div>
      </div>
    </div>
  </section>`;
}

function how(t) {
  return `<section class="section" id="how">
    <div class="wrap">
      <h2 class="h2">${esc(t.how.h2)}</h2>
      <ol class="how">
        ${t.how.items
          .map(
            (item) => `<li>
          <h3 class="h3"><span class="how-n">${esc(item.n)}</span>${esc(item.term)}</h3>
          <p>${esc(item.text)}</p>
        </li>`,
          )
          .join("\n        ")}
      </ol>
    </div>
  </section>`;
}

function trust(t) {
  return `<section class="section" id="trust">
    <div class="wrap split">
      <h2 class="h2">${esc(t.trust.h2)}</h2>
      <dl class="facts">
        ${t.trust.items
          .map(
            (item) => `<div>
          <dt>${esc(item.term)}</dt>
          <dd>${esc(item.text)}</dd>
        </div>`,
          )
          .join("\n        ")}
      </dl>
    </div>
    <div class="wrap split models">
      <h2 class="h2">${esc(t.models.h2)}</h2>
      <div>
        <p class="lede">${esc(t.models.lede)}</p>
        <p class="model-list">${t.models.list.map((name) => `<span>${esc(name)}</span>`).join("")}</p>
      </div>
    </div>
  </section>`;
}

function cloud(t) {
  return `<section class="section" id="cloud">
    <div class="wrap">
      <div class="cloud">
        <div class="cloud-copy">
          <p class="cloud-tag">${esc(t.cloud.kicker)}</p>
          <h2 class="h2">${esc(t.cloud.h2)}</h2>
          <p class="lede">${esc(t.cloud.lede)}</p>
          <ul class="ticks">
            ${t.cloud.points.map((point) => `<li>${esc(point)}</li>`).join("\n            ")}
          </ul>
          <a class="btn" href="${esc(CLOUD_URL)}" rel="noopener">${esc(t.cloud.link)}</a>
        </div>
        <img class="cloud-squirrel" src="/assets/brand/squirrel.webp" width="480" height="570" alt="" loading="lazy" decoding="async">
      </div>
    </div>
  </section>`;
}

function install(t) {
  return `<section class="section" id="install">
    <div class="wrap">
      <div class="section-head">
        <h2 class="h2">${esc(t.install.h2)}</h2>
        <p class="lede">${esc(t.install.lede)}</p>
      </div>
      <ol class="steps">
        ${t.install.steps
          .map(
            (step) => `<li class="step">
          <span class="step-n">${esc(step.n)}</span>
          <div><h3 class="h3">${esc(step.term)}</h3>${
            step.cmd ? cmdBlock(t, { cmd: step.cmd }) : `<p>${esc(step.text)}</p>`
          }</div>
        </li>`,
          )
          .join("\n        ")}
      </ol>
      ${shareBlock(t, t.install.phone)}
      ${agentBlock(t)}
      <div class="install-foot">
        <div>
          <h3 class="h3">${esc(t.install.reqTitle)}</h3>
          <ul class="req">
            ${t.install.req.map((item) => `<li>${esc(item)}</li>`).join("\n            ")}
          </ul>
        </div>
        <a class="textlink" href="${esc(t.dir)}install/">${esc(t.install.more)}</a>
      </div>
      <p class="note">${esc(t.install.alt)}</p>
    </div>
  </section>`;
}

function head({ t, css, meta, path, otherPath }) {
  const url = SITE + path;
  const jsonLd = {
    "@context": "https://schema.org",
    "@type": "SoftwareApplication",
    name: "Kvist",
    applicationCategory: "BusinessApplication",
    operatingSystem: "Linux, Windows",
    description: meta.description,
    url,
    license: "https://opensource.org/licenses/MIT",
    inLanguage: t.lang,
    offers: { "@type": "Offer", price: "0", priceCurrency: "USD" },
  };
  const enPath = t.lang === "en" ? path : otherPath;
  const ruPath = t.lang === "ru" ? path : otherPath;
  return `<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>${esc(meta.title)}</title>
<meta name="description" content="${esc(meta.description)}">
<link rel="canonical" href="${esc(url)}">
<link rel="alternate" hreflang="en" href="${SITE}${esc(enPath)}">
<link rel="alternate" hreflang="ru" href="${SITE}${esc(ruPath)}">
<link rel="alternate" hreflang="x-default" href="${SITE}${esc(enPath)}">
<meta property="og:type" content="website">
<meta property="og:url" content="${esc(url)}">
<meta property="og:title" content="${esc(meta.title)}">
<meta property="og:description" content="${esc(meta.description)}">
<meta property="og:image" content="${SITE}/assets/brand/og.jpg">
<meta property="og:image:width" content="1200">
<meta property="og:image:height" content="630">
<meta property="og:image:alt" content="${esc(t.meta.ogAlt)}">
<meta property="og:locale" content="${t.lang === "ru" ? "ru_RU" : "en_US"}">
<meta property="og:locale:alternate" content="${t.lang === "ru" ? "en_US" : "ru_RU"}">
<meta name="twitter:card" content="summary_large_image">
<meta name="color-scheme" content="dark light">
<meta name="theme-color" content="#0a1419">
<link rel="icon" type="image/png" sizes="64x64" href="/assets/brand/favicon.png">
<link rel="icon" type="image/svg+xml" href="/assets/brand/icon.svg">
<link rel="apple-touch-icon" href="/assets/brand/icon-256.png">
<link rel="preload" href="/assets/fonts/golos-text.woff2" as="font" type="font/woff2" crossorigin>
<script>${BOOT}</script>
<style>${css}</style>
<script type="application/ld+json">${escJson(jsonLd)}</script>`;
}

/** The header is shared; only the rail differs between the pages. */
function header({ t, home, rail, label = t.meta.title }) {
  return `<header class="top">
  <div class="wrap top-row">
    <a class="mark" href="${esc(home)}">${MARK}<span>Kvist</span></a>
    <nav class="rail" aria-label="${esc(label)}">
      ${rail}
    </nav>
    <div class="tools">
      <button class="icon-btn" type="button" data-theme-toggle
              data-dark="${esc(t.nav.toDark)}" data-light="${esc(t.nav.toLight)}"
              aria-label="${esc(t.nav.toLight)}" hidden>${SUN}${MOON}</button>
      <a class="lang" href="${esc(t.other.dir)}" lang="${esc(t.other.lang)}"
         hreflang="${esc(t.other.lang)}" aria-label="${esc(t.other.name)}">${esc(t.other.label)}</a>
      <a class="icon-btn" href="${REPO}" aria-label="${esc(t.nav.repo)}">${GITHUB}</a>
      <a class="btn btn-quiet btn-sm not-phone" href="${esc(t.dir)}#install">${esc(t.nav.cta)}</a>
    </div>
  </div>
</header>`;
}

function footer(t, extra = "") {
  return `<footer class="foot">
  <div class="wrap foot-row">
    <a class="foot-mark" href="${esc(t.dir)}">${PIXEL_KVIST}</a>
    <p>${esc(t.footer.release)}</p>
    ${extra}
    <a href="${REPO}">${esc(t.footer.repo)}</a>
    <span>${esc(t.footer.license)}</span>
    <p class="foot-quiet">${esc(t.footer.builtWith)}</p>
  </div>
</footer>`;
}

function langbar(t, otherPath) {
  return `<aside class="langbar" data-langbar="${esc(t.other.lang)}" hidden
       aria-label="${esc(t.other.name)}">
  <div class="wrap langbar-row">
    <p>${esc(t.langbar.text)}</p>
    <a class="btn btn-sm" href="${esc(otherPath)}">${esc(t.langbar.go)}</a>
    <button class="btn btn-quiet btn-sm" type="button" data-langbar-close>${esc(t.langbar.dismiss)}</button>
  </div>
</aside>`;
}

export function render({ t, css, buildId, scenes }) {
  const rail = ["results", "savings", "how", "cloud", "install"]
    .map((key) => `<a href="#${key}">${esc(t.nav[key])}</a>`)
    .join("\n      ");
  const linux = t.install.steps[0].cmd;

  return tidy(`<!DOCTYPE html>
<html lang="${esc(t.lang)}" class="no-js">
<head>
${head({ t, css, meta: t.meta, path: t.dir, otherPath: t.other.dir })}
</head>
<body>
<a class="skip" href="#film">${esc(t.nav.skip)}</a>

${header({ t, home: t.dir, rail })}

<main>
  <section class="hero" id="film">
    <div class="wrap hero-grid">
      <div class="hero-copy">
        ${heroTitle(t, scenes)}
        <div class="hero-say">
          <ol class="story" data-story aria-hidden="true"></ol>
          <p class="hero-sub">${esc(t.hero.sub)}</p>
        </div>
        <div class="hero-cta">
          <a class="btn not-phone" href="#install">${esc(t.hero.ctaInstall)}</a>
          <a class="btn only-phone" href="${esc(CLOUD_URL)}" rel="noopener">${esc(t.hero.phoneCloud)}</a>
          <a class="textlink" href="${esc(scenes[0].full.src)}" ${runAttrs(t, scenes[0])} data-run-current>${esc(t.hero.ctaWatch)}</a>
        </div>
        ${shareBlock(t, t.hero.phoneNote)}
        <div class="hero-cmd not-phone">
          ${cmdBlock(t, { label: t.hero.cmdLabel, cmd: linux })}
        </div>
        <p class="hero-facts">${esc(t.hero.facts)}</p>
      </div>
      ${stage(t, scenes)}
    </div>
  </section>

  ${results(t, scenes)}

  ${savings(t)}

  ${how(t)}

  ${trust(t)}

  ${cloud(t)}

  ${install(t)}
</main>

${footer(t)}

${runDialog(t)}
${langbar(t, t.other.dir)}

<script type="module" src="/assets/app.js?v=${buildId}"></script>
</body>
</html>
`);
}

export { SITE, BOOT };

/**
 * The install page: one section per step, each a short text, the commands to
 * paste and a screenshot of the real screen. Same header and footer as the front
 * page, and complete without JavaScript (the copy buttons are the only addition).
 */
export function renderInstall({ t, css, buildId }) {
  const page = t.installPage;
  const path = `${t.dir}install/`;
  const otherPath = `${t.other.dir}install/`;
  const rail = page.steps
    .map((step) => `<a href="#${esc(step.id)}">${esc(step.n)}</a>`)
    .join("\n      ");

  return tidy(`<!DOCTYPE html>
<html lang="${esc(t.lang)}" class="no-js install">
<head>
${head({ t, css, meta: page.meta, path, otherPath })}
</head>
<body>
<a class="skip" href="#${esc(page.steps[0].id)}">${esc(page.skip)}</a>

${header({ t, home: t.dir, rail, label: page.meta.title })}

<main>
  <section class="section section-lead">
    <div class="wrap">
      <h1 class="h1-page">${esc(page.h1)}</h1>
      <p class="lede">${esc(page.lede)}</p>
      ${agentBlock(t)}
      <h2 class="h3 need-title">${esc(page.needTitle)}</h2>
      <ul class="req">
        ${page.need.map((item) => `<li>${esc(item)}</li>`).join("\n        ")}
      </ul>
      <p class="note">
        <strong>${esc(page.caveat.term)}.</strong>
        ${esc(page.caveat.text)}
      </p>
    </div>
  </section>

  ${page.steps
    .map(
      (step) => `<section class="section istep" id="${esc(step.id)}" aria-labelledby="${esc(step.id)}-h">
    <div class="wrap">
      <div class="guide-head">
        <span class="step-n"><span class="visually-hidden">${esc(page.stepWord)} </span>${esc(step.n)}</span>
        <div>
          <h2 class="h2" id="${esc(step.id)}-h">${esc(step.term)}</h2>
          <p class="lede">${esc(step.text)}</p>
        </div>
      </div>
      ${(step.cmds ?? []).map((cmd) => cmdBlock(t, cmd)).join("\n      ")}${
        step.note ? `\n      <p class="note">${esc(step.note)}</p>` : ""
      }
      ${step.shots.map((item) => shot({ shot: item })).join("\n      ")}
    </div>
  </section>`,
    )
    .join("\n\n  ")}

  <section class="section">
    <div class="wrap">
      <div class="cloud-aside">
        <h2 class="h3">${esc(page.cloud.term)}</h2>
        <p>${esc(page.cloud.text)}</p>
        <a class="textlink" href="${esc(CLOUD_URL)}" rel="noopener">${esc(page.cloud.link)}</a>
      </div>
      <p class="note">${esc(page.alt)}</p>
    </div>
  </section>
</main>

${footer(t, `<a href="${esc(t.dir)}">${esc(page.back)}</a>`)}

${langbar(t, otherPath)}

<script type="module" src="/assets/app.js?v=${buildId}"></script>
</body>
</html>
`);
}
