/**
 * template.mjs — the manual, rendered once per locale.
 *
 * The page is laid out like a printed manual: a text column, a margin for the
 * notes, and figures. Every claim that the code makes true carries the path of
 * that code in its margin note, and the build checks that each path exists.
 * Numbers (providers, limits, effort levels) come from the repository through
 * data.mjs, so the page cannot drift from the source it describes.
 *
 * Ink has two colours. Black is Kvist's; red (the rubric) is the reader's part:
 * the commands to type, the answers to give, the places where the agent stops
 * and asks. Nothing else is red.
 *
 * Everything is rendered here at build time, so the first HTML response is the
 * whole page and nothing below needs JavaScript to be read.
 */

import { CLOUD_URL } from "./config.mjs";

const SITE = "https://kvist.site";
const REPO = "https://github.com/davud-d/Kvist";
const BLOB = `${REPO}/blob/main/`;

const esc = (value) =>
  String(value)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");

/** JSON going inside a <script> element, where esc() would corrupt it.
    JSON.stringify escapes neither "<" nor "/", so a string holding
    "</script>" would close the element it is sitting in. */
const escJson = (value) => JSON.stringify(value).replace(/</g, "\\u003c");

/** The theme, and whether to offer the other language, decided inline before the
    first paint: nothing flashes, and the offer never pushes the page down after
    it has been drawn. <html data-offer> names the language to offer. */
const BOOT = `var d=document.documentElement;d.classList.remove('no-js');d.classList.add('js');try{var t=localStorage.getItem('kvist.theme');if(t){d.dataset.theme=t}var o=d.getAttribute('data-offer');if(o&&(navigator.language||'').toLowerCase().indexOf(o)===0&&localStorage.getItem('kvist.lang-bar')!=='off'){d.classList.add('offer')}}catch(e){}`;

/** {name} placeholders, filled from the facts. An unknown name is a bug in the copy. */
function fill(text, vars = {}) {
  return String(text).replace(/\{(\w+)\}/g, (_, name) => {
    if (!(name in vars)) throw new Error(`template: no value for {${name}} in "${text}"`);
    return vars[name];
  });
}

/** The copy's own small markup, applied after escaping: `code`, [[rubric]], *italic*. */
function inline(text, vars) {
  return esc(fill(text, vars))
    .replace(/`([^`]+)`/g, "<code>$1</code>")
    .replace(/\[\[(.+?)\]\]/g, '<em class="r">$1</em>')
    .replace(/\*([^*]+)\*/g, "<i>$1</i>");
}

/* Every source path the page cites, collected while rendering so the build can
   check that each one exists in the repository. */
const cited = new Set();
export const citedPaths = () => [...cited];

function sources(paths = []) {
  if (!paths.length) return "";
  for (const path of paths) cited.add(path);
  return `<span class="src">${paths
    .map((path) => `<a href="${BLOB}${esc(path)}">${esc(path)}</a>`)
    .join("<br>")}</span>`;
}

/** A paragraph and, in the margin beside it, its note and its source. */
function row(item, vars) {
  const side = item.note || item.src
    ? `<div class="note" role="note">${item.note ? `<span>${inline(item.note, vars)}</span>` : ""}${sources(item.src)}</div>`
    : "";
  const term = item.term ? `<b class="term">${inline(item.term, vars)}.</b> ` : "";
  return `<div class="row"><p>${term}${inline(item.text, vars)}</p>${side}</div>`;
}

/** A shell command the reader will type: red ink, a "$", and a copy button that
    main.js reveals. Without a script the text is still selectable as a whole. */
function command(t, cmd, label) {
  return `<div class="cmd">${label ? `<span class="cmd-label">${esc(label)}</span>` : ""}
        <div class="cmd-row">
          <code class="cmd-text" tabindex="0">${esc(cmd)}</code>
          <button class="cmd-copy" type="button" data-copy="${esc(cmd)}" data-done="${esc(t.installPage.copied)}"
                  aria-label="${esc(t.installPage.copyLabel)}: ${esc(cmd)}" hidden>${esc(t.installPage.copy)}</button>
        </div>
      </div>`;
}

/** Empty ${} slots leave indented blank lines behind. */
const tidy = (html) => html.replace(/[ \t]+$/gm, "");

function figcaption(label, text, vars) {
  return `<figcaption><b>${esc(label)}</b> ${inline(text, vars)}</figcaption>`;
}

/* -- shared frame -------------------------------------------------------- */

function head({ t, css, meta, path, otherPath }) {
  const url = SITE + path;
  const jsonLd = {
    "@context": "https://schema.org",
    "@type": "SoftwareApplication",
    name: "Kvist",
    applicationCategory: "DeveloperApplication",
    operatingSystem: "Linux, Windows, macOS",
    description: meta.description,
    url,
    programmingLanguage: "Python",
    license: "https://opensource.org/licenses/MIT",
    inLanguage: t.lang,
    offers: { "@type": "Offer", price: "0", priceCurrency: "USD" },
  };
  const enPath = t.lang === "en" ? path : otherPath;
  const ruPath = t.lang === "ru" ? path : otherPath;
  const fonts = ["kvist-serif-latin-text-400", "kvist-serif-latin-display-500"]
    .concat(t.lang === "ru" ? ["kvist-serif-cyrillic-text-400", "kvist-serif-cyrillic-display-500"] : []);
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
<meta property="og:image" content="${SITE}/assets/og.png">
<meta property="og:image:width" content="1200">
<meta property="og:image:height" content="630">
<meta property="og:image:alt" content="${esc(t.meta.ogAlt)}">
<meta property="og:locale" content="${t.lang === "ru" ? "ru_RU" : "en_US"}">
<meta property="og:locale:alternate" content="${t.lang === "ru" ? "en_US" : "ru_RU"}">
<meta name="twitter:card" content="summary_large_image">
<meta name="color-scheme" content="light dark">
<link rel="icon" type="image/png" sizes="64x64" href="/assets/favicon.png">
${fonts.map((name) => `<link rel="preload" href="/assets/fonts/${name}.woff2" as="font" type="font/woff2" crossorigin>`).join("\n")}
<script>${BOOT}</script>
<style>${css}</style>
<script type="application/ld+json">${escJson(jsonLd)}</script>`;
}

/** The masthead: the book's title, the running head (the chapter you are in,
    kept current by main.js), and the few ways out. */
function masthead({ t, home, links }) {
  return `<header class="mast">
  <div class="mast-row">
    <a class="mast-title" href="${esc(home)}">Kvist</a>
    <span class="mast-running" data-running aria-hidden="true">${esc(t.nav.running)}</span>
    <nav class="mast-nav" aria-label="${esc(t.nav.label)}">
      ${links}
      <a href="${REPO}">${esc(t.nav.source)}</a>
      <a class="mast-lang" href="${esc(t.other.dir)}" lang="${esc(t.other.lang)}" hreflang="${esc(t.other.lang)}"
         aria-label="${esc(t.other.name)}">${esc(t.other.label)}</a>
      <button class="mast-theme" type="button" data-theme-toggle
              data-light="${esc(t.nav.themePaper)}" data-dark="${esc(t.nav.themeCarbon)}"
              aria-label="${esc(t.nav.theme)}">${esc(t.nav.themeCarbon)}</button>
    </nav>
  </div>
</header>`;
}

function langbar(t, otherPath) {
  return `<aside class="langbar" data-langbar aria-label="${esc(t.other.name)}">
  <div class="langbar-row">
    <p>${esc(t.langbar.text)}</p>
    <a href="${esc(otherPath)}" lang="${esc(t.other.lang)}">${esc(t.langbar.go)}</a>
    <button type="button" data-langbar-close>${esc(t.langbar.dismiss)}</button>
  </div>
</aside>`;
}

function colophon(t) {
  const c = t.colophon;
  return `<footer class="colophon">
  <div class="colophon-in">
    <h2 class="colophon-title">${esc(c.title)}</h2>
    <p>${esc(c.type)}</p>
    <p>${esc(c.requests)}</p>
    <p class="colophon-live" data-colophon data-template="${esc(c.live)}">${esc(c.liveNone)}</p>
    <p>${esc(c.source).replace("site/", `<a href="${REPO}/tree/main/site">site/</a>`)}</p>
    <p class="colophon-licence">${esc(c.licence)}</p>
  </div>
</footer>`;
}

/* -- the cover ----------------------------------------------------------- */

/** One approval, as Kvist shows it in the terminal. All cases are in the markup;
    without a script the first one stands alone and its buttons stay hidden. */
function gateCase(t, item, index) {
  const g = t.gate;
  const refused = !item.answers.length;
  return `<div class="g-case${refused ? " g-refused" : ""}" data-case="${index}"${index ? " hidden" : ""}
         data-case-caption="${esc(item.caption)}" data-case-answers="${esc(item.answers.join(" "))}">
        ${item.title ? `<p class="g-title">${esc(item.title)}</p>` : ""}
        <p class="g-cmd"><span aria-hidden="true">$ </span>${esc(item.command)}</p>
        <p class="g-why">${esc(item.reason)}</p>
        <dl class="g-meta">
          <dt>${esc(g.folder)}</dt><dd>~/project</dd>
          <dt>${esc(g.role)}</dt><dd>${esc(item.role)}</dd>
          <dt>${esc(g.sandbox)}</dt><dd>${esc(g.sandboxValue)}</dd>
        </dl>
      </div>`;
}

function gate(t) {
  const g = t.gate;
  const first = g.cases[0];
  return `<figure class="gate" data-gate
        data-stamps="${esc(JSON.stringify(g.stamps))}" data-outcomes="${esc(JSON.stringify(g.outcomes))}"
        data-at="${esc(g.at)}">
    <div class="g-plate">
      ${g.cases.map((item, index) => gateCase(t, item, index)).join("\n      ")}
      <p class="stamp" data-stamp hidden><span data-stamp-word></span><small data-stamp-time></small></p>
    </div>
    <div class="g-answers" data-answers hidden>
      ${["yes", "always", "no"].map((key) => `<button type="button" data-answer="${key}">${esc(g.labels[key])}</button>`).join("\n      ")}
    </div>
    <figcaption><b>${esc(g.caption)}</b> <span data-caption>${esc(first.caption)}</span>
      <span class="g-outcome" data-outcome aria-live="polite"></span>
      <span class="g-demo">${esc(g.demo)}</span>
      <span class="g-step" data-step hidden>
        <button type="button" data-next data-again="${esc(g.again)}">${esc(g.next)} →</button>
        <span data-count>1 / ${g.cases.length}</span>
      </span></figcaption>
  </figure>`;
}

/* -- the start page: what it is, how to install it, why, a real run -------- */

/** The install command, one system at a time. All panels are in the markup so the
    page works without a script; main.js turns them into tabs and opens the one
    for the visitor's system. */
function installTabs(t) {
  const h = t.home;
  const agent = t.install.agent;
  const panels = [
    { id: "unix", label: h.tabUnix, body: command(t, t.install.steps[0].cmd) },
    { id: "win", label: h.tabWin, body: command(t, t.install.steps[1].cmd) },
    {
      id: "agent",
      label: "Claude Code / Codex",
      body: `<div class="cmd cmd-prose"><div class="cmd-row">
        <code class="cmd-text" tabindex="0">${esc(agent.prompt)}</code>
        <button class="cmd-copy" type="button" data-copy="${esc(agent.prompt)}" data-done="${esc(t.installPage.copied)}"
                aria-label="${esc(agent.copyLabel)}" hidden>${esc(t.installPage.copy)}</button>
      </div></div>`,
    },
  ];
  return `<div class="it" data-install-tabs>
      <div class="it-tabs" role="tablist" aria-label="${esc(h.tabsLabel)}">
        ${panels.map((panel, index) => `<button type="button" role="tab" id="it-${panel.id}" aria-controls="itp-${panel.id}" aria-selected="${index === 0}" data-os="${panel.id}">${esc(panel.label)}</button>`).join("\n        ")}
      </div>
      ${panels.map((panel) => `<div class="it-panel" role="tabpanel" id="itp-${panel.id}" aria-labelledby="it-${panel.id}" data-os-panel="${panel.id}">
        <p class="it-label">${esc(panel.label)}</p>
        ${panel.body}
      </div>`).join("\n      ")}
    </div>`;
}

/** The hero's screen: both recordings stacked, one shown; main.js starts the shown
    one muted after the page has loaded and crossfades on the switch. */
function heroScreen(t) {
  const r = t.run;
  const clips = [
    { id: "claude", label: r.tabClaude },
    { id: "classic", label: r.tabClassic },
  ];
  return `<figure class="screen" data-screen>
      <div class="screen-tilt" data-tilt>
        <div class="screen-glass">
          ${clips
            .map(
              (clip, index) => `<video class="screen-clip${index === 0 ? " on" : ""}" data-screen-clip="${clip.id}" muted loop playsinline preload="none"
                 width="1280" height="720" data-poster="/assets/demo/video/${clip.id}.jpg" data-src="/assets/demo/video/${clip.id}.mp4" aria-hidden="true"></video>`,
            )
            .join("\n          ")}
        </div>
      </div>
      <figcaption class="screen-switch" role="group" aria-label="${esc(r.tabsLabel)}">
        ${clips.map((clip, index) => `<button type="button" data-screen-tab="${clip.id}" aria-pressed="${index === 0}">${esc(clip.label)}</button>`).join("\n        ")}
        <span class="screen-note">${esc(t.home.screenNote)}</span>
      </figcaption>
    </figure>`;
}

/* Where each scene of the film looks: the moment of the recording (s) and the
   point to zoom to, as fractions of the frame, with the zoom. Geometry is not
   copy, so it lives here; the words are in i18n home.film.scenes. */
const FILM = [
  { t: 1.5, x: 0.4, y: 0.5, z: 1.45 },
  { t: 6.6, x: 0.5, y: 0.49, z: 2.3 },
  { t: 10, x: 0.5, y: 0.55, z: 1.9 },
  { t: 15.6, x: 0.5, y: 0.5, z: 1.35 },
  { t: 40, x: 0.5, y: 0.45, z: 1.6 },
];

/** The film: the recording held still on a stage while the scenes scroll past it,
    the camera moving to what each scene talks about. */
function film(t) {
  const f = t.home.film;
  if (f.scenes.length !== FILM.length) throw new Error(`film: ${FILM.length} shots, ${f.scenes.length} scenes`);
  return `<section class="film" data-film aria-labelledby="film-h">
    <div class="film-in">
      <div class="film-text">
        <h2 class="band-h" id="film-h">${esc(f.title)}</h2>
        <p class="band-text">${esc(f.lede)}</p>
        <ol class="film-steps">
          ${f.scenes
            .map(
              (scene, index) => `<li class="film-step" data-scene="${index}" data-t="${FILM[index].t}" data-x="${FILM[index].x}" data-y="${FILM[index].y}" data-z="${FILM[index].z}">
            <span class="step-n">${index + 1}</span>
            <div><h3>${esc(scene.title)}</h3><p>${inline(scene.text)}</p></div>
          </li>`,
            )
            .join("\n          ")}
        </ol>
      </div>
      <div class="film-stage">
        <div class="film-frame">
          <video class="film-video" data-film-video muted playsinline preload="none" width="1280" height="720"
                 data-poster="/assets/demo/video/classic.jpg" data-src="/assets/demo/video/classic.mp4" aria-hidden="true"></video>
        </div>
        <p class="film-caption" data-film-caption aria-hidden="true">${esc(f.scenes[0].title)}</p>
      </div>
    </div>
  </section>`;
}

/** The installer, as a slide show of its real screens. */
function tour(t) {
  const page = t.installPage;
  const slides = page.steps.filter((step) => step.id !== "run").map((step) => ({ step, shot: step.shots[0] }));
  return `<section class="band tour" data-tour aria-labelledby="tour-h">
    <h2 class="band-h" id="tour-h">${esc(t.home.tourTitle)}</h2>
    <p class="band-text">${esc(t.home.tourText)}</p>
    <div class="tour-stage">
      ${slides
        .map(
          ({ step, shot }, index) => `<figure class="tour-slide${index === 0 ? " on" : ""}" data-slide="${index}">
        <img src="/assets/install/${esc(shot.id)}.webp" width="1500" height="900" loading="lazy" decoding="async" alt="${esc(shot.alt)}">
        <figcaption><span class="step-n">${esc(step.n)}</span> ${esc(step.term)}</figcaption>
      </figure>`,
        )
        .join("\n      ")}
    </div>
    <div class="tour-nav" data-tour-nav hidden>
      <button type="button" data-tour-prev aria-label="${esc(t.home.prev)}">←</button>
      ${slides.map((_, index) => `<button type="button" class="tour-dot" data-tour-go="${index}" aria-label="${index + 1}"></button>`).join("")}
      <button type="button" data-tour-next aria-label="${esc(t.home.next2)}">→</button>
    </div>
    <p class="start-more"><a href="${esc(t.dir)}install/">${esc(t.home.guide)}</a></p>
  </section>`;
}

function home(t, facts) {
  const h = t.home;
  const vars = { providers: facts.providers.total };
  return `<section class="start" aria-labelledby="word">
    <div class="start-head">
      <h1 class="word" id="word">Kvist</h1>
      <p class="start-lede">${esc(h.lede)}</p>
      <p class="start-facts">${esc(h.facts)}</p>
      <div class="start-install" id="install">
        <h2 class="start-h">${esc(h.installTitle)}</h2>
        ${installTabs(t)}
        <p class="start-note">${esc(h.installNote)}</p>
      </div>
    </div>
    ${heroScreen(t)}
  </section>

  <section class="band" aria-labelledby="next-h">
    <h2 class="band-h" id="next-h">${esc(h.nextTitle)}</h2>
    <ol class="next rise">
      ${h.next.map((line, index) => `<li><span class="step-n">${index + 1}</span><span>${inline(line)}</span></li>`).join("\n      ")}
    </ol>
  </section>

  ${film(t)}

  <section class="band" aria-labelledby="why-h">
    <h2 class="band-h" id="why-h">${esc(h.whyTitle)}</h2>
    <dl class="why rise">
      ${h.why.map((item) => `<div><dt>${esc(item.term)}</dt><dd>${inline(item.text, vars)}</dd></div>`).join("\n      ")}
    </dl>
  </section>

  ${tour(t)}

  <section class="band band-links">
    <p><a href="${esc(CLOUD_URL)}" rel="noopener">${esc(h.cloud)}</a></p>
    <p><a href="${esc(t.dir)}how/">${esc(h.how)}</a></p>
  </section>`;
}

function footer(t) {
  return `<footer class="colophon colophon-short">
  <div class="colophon-in">
    <p>${esc(t.home.footer)}</p>
    <p><a href="${REPO}">github.com/davud-d/Kvist</a></p>
  </div>
</footer>`;
}

function contents(t, vars) {
  const c = t.contents;
  return `<nav class="toc" id="contents" aria-labelledby="contents-title">
    <h2 class="toc-title" id="contents-title">${esc(c.title)}</h2>
    <ol>
      ${c.items
        .map(
          (item) => `<li><a href="#${esc(item.id)}"><span class="toc-n">§ ${esc(item.n)}</span><span class="toc-t">${esc(item.title)}</span><span class="toc-dots" aria-hidden="true"></span><span class="toc-x">${inline(item.text, vars)}</span></a></li>`,
        )
        .join("\n      ")}
    </ol>
  </nav>`;
}

/* -- chapters ------------------------------------------------------------ */

function chapter(t, id, body, vars) {
  const entry = t.contents.items.find((item) => item.id === id);
  const block = t[id];
  return `<section class="ch" id="${esc(id)}" aria-labelledby="${esc(id)}-h" data-chapter="§ ${esc(entry.n)} · ${esc(entry.title)}">
    <p class="ch-n" aria-hidden="true">§ ${esc(entry.n)}</p>
    <h2 class="ch-h" id="${esc(id)}-h">${esc(block.title)}</h2>
    <p class="ch-lead">${inline(block.lead, vars)}</p>
    ${body}
  </section>`;
}

/** Fig. 2: the loop, drawn in type and rules so it reflows instead of shrinking. */
function loopFigure(t) {
  const f = t.loop.figure;
  const node = (name, note, extra = "") =>
    `<div class="lp-node${extra}"><b>${esc(name)}</b>${note ? `<span>${esc(note)}</span>` : ""}</div>`;
  return `<figure class="fig wide loop-fig">
      <div class="lp" role="img" aria-label="${esc(f.text)}">
        ${node(f.request, "")}
        ${node(f.router, f.roles)}
        ${node(f.model, f.modelNote)}
        ${node(f.executor, f.executorNote, " lp-gate")}
        ${node(f.folder, f.folderNote)}
        <div class="lp-ask"><span>${esc(f.asks)}</span></div>
        <div class="lp-back"><span>${esc(f.results)} · ${esc(f.resultsNote)}</span></div>
        <div class="lp-out"><span>${esc(f.answer)}</span></div>
      </div>
      ${figcaption(f.caption, f.text)}
    </figure>`;
}

function boundaryTable(t) {
  const b = t.boundary.table;
  return `<figure class="fig wide">
      <table class="ledger">
        <thead><tr>${b.head.map((cell) => `<th scope="col">${esc(cell)}</th>`).join("")}</tr></thead>
        <tbody>
          ${b.rows
            .map(([ask, what, where]) => `<tr><td><code>${esc(ask)}</code></td><td>${inline(what)}</td><td><code class="where">${esc(where)}</code></td></tr>`)
            .join("\n          ")}
        </tbody>
      </table>
      ${figcaption(b.caption, b.text)}
    </figure>`;
}

function journalFigure(t) {
  const f = t.journal.figure;
  return `<figure class="fig journal" data-journal>
      <div class="jr-plate">
        <table class="jr">
          <thead><tr>${f.header.map((cell) => `<th scope="col">${esc(cell)}</th>`).join("")}<th scope="col"><span class="visually-hidden">/revert</span></th></tr></thead>
          <tbody>
            ${f.rows
              .map(
                ([time, action, path, lines, after]) =>
                  `<tr><td>${esc(time)}</td><td>${esc(action)}</td><td>${esc(path)}</td><td>${esc(lines)}</td><td class="jr-mark" data-after="${esc(after)}"></td></tr>`,
              )
              .join("\n            ")}
          </tbody>
        </table>
        <p class="jr-cmd"><button type="button" data-revert data-undo="${esc(f.undo)}" hidden>${esc(f.button)}</button></p>
      </div>
      ${figcaption(f.caption, f.text)}
    </figure>`;
}

function providersFigure(t, facts, vars) {
  const f = t.models.figure;
  return `<figure class="fig wide providers">
      <div class="pv">
        <div class="pv-core"><h3>${esc(f.core)}</h3><ul>${facts.providers.core.map((p) => `<li>${esc(p.name)}</li>`).join("")}</ul></div>
        <div class="pv-manual"><h3>${esc(f.manual)}</h3><ul>${facts.providers.manual.map((p) => `<li>${esc(p.name)}</li>`).join("")}</ul></div>
        <p class="pv-own">${esc(f.own)}</p>
      </div>
      ${figcaption(f.caption, f.text, vars)}
    </figure>`;
}

/** A README cell: Markdown code spans become <code>, the rest is text. */
const mdCell = (text) => esc(text).replace(/`([^`]+)`/g, "<code>$1</code>");

function outboundTable(t, facts) {
  const o = t.outbound;
  const table = facts.outbound[t.lang];
  return `<figure class="fig wide">
      <table class="ledger outbound">
        <thead><tr>${o.head.map((cell) => `<th scope="col">${esc(cell)}</th>`).join("")}</tr></thead>
        <tbody>
          ${table.rows
            .map(
              ([what, where, address, when]) =>
                `<tr><td>${mdCell(what)}<span class="ob-where">${esc(o.where)} ${mdCell(where)}</span></td><td class="ob-addr">${mdCell(address)}</td><td>${mdCell(when)}</td></tr>`,
            )
            .join("\n          ")}
        </tbody>
      </table>
      ${figcaption(o.caption, o.text)}
    </figure>`;
}

/** Fig. 7: the recordings, one per interface. Both <video> elements are in the
    markup; main.js adds the switch. Nothing is fetched until play. */
function runFigure(t) {
  const r = t.run;
  const clips = [
    { id: "classic", label: r.tabClassic },
    { id: "claude", label: r.tabClaude },
  ];
  return `<figure class="fig wide run" data-clips>
      <div class="run-tabs" role="group" aria-label="${esc(r.tabsLabel)}">
        ${clips.map((clip, index) => `<button type="button" data-clip-tab="${clip.id}" aria-pressed="${index === 0}">${esc(clip.label)}</button>`).join("\n        ")}
      </div>
      <div class="run-plate">
        ${clips
          .map(
            (clip) => `<video class="clip" data-clip="${clip.id}" controls playsinline preload="none" width="1280" height="720"
               poster="/assets/demo/video/${clip.id}.jpg" aria-label="${esc(clip.label)}">
          <source src="/assets/demo/video/${clip.id}.mp4" type="video/mp4">
        </video>`,
          )
          .join("\n        ")}
      </div>
      ${figcaption(r.caption, r.text)}
    </figure>`;
}

/* -- the pages ----------------------------------------------------------- */

export function render({ t, css, buildId, facts }) {
  const links = `<a href="${esc(t.dir)}install/">${esc(t.nav.install)}</a>
      <a href="${esc(t.dir)}how/">${esc(t.nav.how)}</a>
      <a href="${esc(CLOUD_URL)}" rel="noopener">${esc(t.nav.cloud)}</a>`;
  return tidy(`<!DOCTYPE html>
<html lang="${esc(t.lang)}" class="no-js home" data-offer="${esc(t.other.lang)}">
<head>
${head({ t, css, meta: t.meta, path: t.dir, otherPath: t.other.dir })}
</head>
<body>
<a class="skip" href="#install">${esc(t.nav.skip)}</a>
${masthead({ t: { ...t, nav: { ...t.nav, running: "" } }, home: t.dir, links })}
${langbar(t, t.other.dir)}
<main>
  ${home(t, facts)}
</main>
${footer(t)}
<script type="module" src="/assets/app.js?v=${buildId}"></script>
</body>
</html>
`);
}

/** How it works: the manual for the curious, every claim cited to the code. */
export function renderHow({ t, css, buildId, facts }) {
  const page = t.howPage;
  const path = `${t.dir}how/`;
  const otherPath = `${t.other.dir}how/`;
  const vars = {
    providers: facts.providers.total,
    reads: facts.limits.reads,
    others: facts.limits.others,
    parallel: facts.limits.parallel,
    effortCount: facts.effort.length,
    effort: facts.effort.map((level) => (level === "false" ? t.models.effortOff : level)).join(", "),
  };
  const links = `<a href="#contents">${esc(t.nav.contents)}</a>
      <a href="${esc(t.dir)}install/">${esc(t.nav.install)}</a>
      <a href="${esc(CLOUD_URL)}" rel="noopener">${esc(t.nav.cloud)}</a>`;

  const chapters = [
    chapter(t, "loop", `${loopFigure(t)}\n    ${t.loop.rows.map((item) => row(item, vars)).join("\n    ")}`, vars),
    chapter(
      t,
      "boundary",
      `<div class="row">${gate(t)}</div>
    ${t.boundary.rows.map((item) => row(item, vars)).join("\n    ")}
    ${boundaryTable(t)}
    <div class="row"><p class="erratum"><b class="term">${esc(t.boundary.limits.term)}.</b> ${esc(t.boundary.limits.text)}</p></div>`,
      vars,
    ),
    chapter(t, "journal", `${journalFigure(t)}\n    ${t.journal.rows.map((item) => row(item, vars)).join("\n    ")}`, vars),
    chapter(t, "models", `${providersFigure(t, facts, vars)}\n    ${t.models.rows.map((item) => row(item, vars)).join("\n    ")}`, vars),
    chapter(t, "outbound", `${outboundTable(t, facts)}\n    ${t.outbound.rows.map((item) => row(item, vars)).join("\n    ")}`, vars),
  ];

  return tidy(`<!DOCTYPE html>
<html lang="${esc(t.lang)}" class="no-js how" data-offer="${esc(t.other.lang)}">
<head>
${head({ t, css, meta: page.meta, path, otherPath })}
</head>
<body>
<a class="skip" href="#contents">${esc(t.nav.contents)}</a>
${masthead({ t, home: t.dir, links })}
${langbar(t, otherPath)}
<main>
  <section class="ch ch-first" aria-labelledby="how-h">
    <h1 class="ch-h" id="how-h">${esc(page.h1)}</h1>
    <p class="ch-lead">${esc(page.lede)}</p>
    <p><a class="more" href="${esc(t.dir)}">${esc(page.back)}</a></p>
  </section>
  ${contents(t, vars)}
  ${chapters.join("\n\n  ")}
</main>
${colophon(t)}
<script type="module" src="/assets/app.js?v=${buildId}"></script>
</body>
</html>
`);
}

export { SITE, BOOT };

/* -- the install page ---------------------------------------------------- */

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
  start: { size: FULL, boxes: [[450, 390, 600, 72], [450, 488, 600, 22], [1148, 846, 325, 26], [28, 846, 115, 26, "r"]] },
  task: { size: FULL, boxes: [[450, 390, 600, 72]] },
  commands: { size: FULL, boxes: [[450, 127, 600, 238]] },
};

const pct = (value, whole) => `${((value / whole) * 100).toFixed(3)}%`;

/** A screenshot plate with numbered outlines and the legend that explains them.
    The outlines are positioned in percentages of the image, so they stay on
    their targets at any width; the numbers carry the meaning. */
function shot(item, plateWord, number) {
  const { size, boxes } = SHOTS[item.id];
  if (boxes.length !== item.marks.length) {
    throw new Error(`shot "${item.id}": ${boxes.length} boxes, ${item.marks.length} legend lines`);
  }
  const [w, h] = size;
  return `<figure class="fig wide shot">
        <div class="shot-frame" style="aspect-ratio:${w}/${h}">
          <img src="/assets/install/${esc(item.id)}.webp" width="${w}" height="${h}" loading="lazy" decoding="async" alt="${esc(item.alt)}">
          ${boxes
            .map(
              ([x, y, bw, bh, side], index) =>
                `<span class="shot-mark${side === "r" ? " shot-mark-r" : ""}" aria-hidden="true" style="left:${pct(x, w)};top:${pct(y, h)};width:${pct(bw, w)};height:${pct(bh, h)}"><i>${index + 1}</i></span>`,
            )
            .join("\n          ")}
        </div>
        <figcaption><b>${esc(plateWord)} ${esc(number)}.</b> ${esc(item.alt)}
          <ol class="legend">
            ${item.marks.map((text) => `<li>${esc(text)}</li>`).join("\n            ")}
          </ol>
        </figcaption>
      </figure>`;
}

export function renderInstall({ t, css, buildId }) {
  const page = t.installPage;
  const path = `${t.dir}install/`;
  const otherPath = `${t.other.dir}install/`;
  const links = `<a href="${esc(t.dir)}">${esc(t.nav.label)}</a>
      <a href="${esc(CLOUD_URL)}" rel="noopener">${esc(t.nav.cloud)}</a>`;
  let plate = 0;

  const steps = page.steps.map((step) => {
    const shots = step.shots.map((item) => {
      plate += 1;
      return shot(item, page.plate, plate);
    });
    return `<section class="ch istep" id="${esc(step.id)}" aria-labelledby="${esc(step.id)}-h" data-chapter="${esc(page.stepWord)} ${esc(step.n)} · ${esc(step.term)}">
    <p class="ch-n" aria-hidden="true">${esc(step.n)}</p>
    <h2 class="ch-h" id="${esc(step.id)}-h"><span class="visually-hidden">${esc(page.stepWord)} ${esc(step.n)}. </span>${esc(step.term)}</h2>
    <p class="ch-lead">${esc(step.text)}</p>
    ${(step.cmds ?? []).map((cmd) => `<div class="row">${command(t, cmd.cmd, cmd.label)}</div>`).join("\n    ")}
    ${step.note ? `<div class="row"><p class="erratum">${esc(step.note)}</p></div>` : ""}
    ${shots.join("\n    ")}
  </section>`;
  });

  return tidy(`<!DOCTYPE html>
<html lang="${esc(t.lang)}" class="no-js install" data-offer="${esc(t.other.lang)}">
<head>
${head({ t, css, meta: page.meta, path, otherPath })}
</head>
<body>
<a class="skip" href="#${esc(page.steps[0].id)}">${esc(page.skip)}</a>
${masthead({ t: { ...t, nav: { ...t.nav, running: page.running } }, home: t.dir, links })}
${langbar(t, otherPath)}
<main>
  <section class="ch ch-first" aria-labelledby="install-h">
    <h1 class="ch-h" id="install-h">${esc(page.h1)}</h1>
    <p class="ch-lead">${esc(page.lede)}</p>
    <div class="row">
      <div><p class="step-term">${esc(page.needTitle)}</p><ul class="plain">${page.need.map((item) => `<li>${esc(item)}</li>`).join("")}</ul></div>
      <div class="note" role="note"><span class="note-head">${esc(page.caveat.term)}</span><span>${esc(page.caveat.text)}</span></div>
    </div>
  </section>

  ${steps.join("\n\n  ")}

  <section class="ch">
    <div class="row"><p><b class="term">${esc(page.cloud.term)}</b> ${esc(page.cloud.text)} <a href="${esc(CLOUD_URL)}" rel="noopener">${esc(page.cloud.link)}</a></p>
    <div class="note" role="note"><span>${esc(page.alt)}</span></div></div>
    <div class="row"><p><a class="more" href="${esc(t.dir)}">← ${esc(page.back)}</a></p></div>
  </section>
</main>
${colophon(t)}
<script type="module" src="/assets/app.js?v=${buildId}"></script>
</body>
</html>
`);
}
