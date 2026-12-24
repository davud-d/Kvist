// The landing page, rendered at build time per locale: what Kvist does on the left and at work on the right, then the plans
// side by side. The buttons are links and the demonstration arrives finished, so the page says all of it before its one
// script (js/landing.js, which only replays the work) or without it.

import { counted, renderDemo, RUNS, timesInPlan } from "./demo.mjs";
import { previewWorkMinutes, workHours } from "./work.mjs";

const esc = (text) => String(text).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]);

function duration(minutes, t) {
  if (!minutes) return t.pricing.none;
  if (minutes % 60 === 0) return t.units.h.replace("{h}", minutes / 60);
  return t.units.min.replace("{m}", minutes);
}

// What the page says until the server puts its own PLATEGA_PRICE_* in their place (web.py, _own_prices).
const RUB = { start: 1290, pro: 3290, max: 8290 };
const spaced = (n) => String(n).replace(/\B(?=(\d{3})+(?!\d))/g, "\u00a0");

function price(t, plan) {
  const p = t.pricing;
  return `<span class="usd">${esc(p.perMonth.replace("{p}", plan.price_usd))}</span><span class="rub">${esc(p.perMonthRub).replace("{p}", `<!--rub:${plan.id}-->${spaced(RUB[plan.id])}<!--/rub-->`)}</span>`;
}

function table(t, plans) {
  const p = t.pricing;
  const rows = plans.map((plan) => `<tr>
<th scope="row">${esc(p.planNames[plan.id])}</th>
<td${plan.id === "trial" ? ' class="now"' : ""}>${plan.id === "trial" ? esc(p.trialPerWeek) : price(t, plan)}</td>
<td>${workHours(plan.hours)}</td>
<td>${plan.vcpu} vCPU (shared) · ${plan.memory_gb} GB</td>
<td>${plan.disk_gb} GB</td>
<td>${plan.max_parallel_tasks}</td>
<td>${esc(duration(plan.command_minutes, t))}</td>
<td>${esc(duration(plan.background_minutes, t))}</td>
</tr>`).join("\n");
  return `<div class="table-scroll"><table class="plans">
<thead><tr><th scope="col">${esc(p.colPlan)}</th><th scope="col">${esc(p.colPrice)}</th><th scope="col">${esc(p.colHours)}</th><th scope="col">${esc(p.colMachine)}</th><th scope="col">${esc(p.colDisk)}</th><th scope="col">${esc(p.colParallel)}</th><th scope="col">${esc(p.colCommand)}</th><th scope="col">${esc(p.colBackground)}</th></tr></thead>
<tbody>
${rows}
</tbody></table></div>`;
}

function paidCards(t, plans) {
  const p = t.pricing;
  // What the hours hold is said in work the visitor has just watched being done, at the time it really took.
  const [deck, report] = RUNS[t.lang];
  const holds = (plan) => p.holds.replace("{a}", counted(timesInPlan(deck, plan), deck.many, t.lang)).replace("{b}", counted(timesInPlan(report, plan), report.many, t.lang));
  const cards = plans.filter((plan) => plan.id !== "trial").map((plan) => `<div class="card plan${plan.id === "start" ? " chosen" : ""}">
<h3 class="h3">${esc(p.planNames[plan.id])}</h3>
<p class="price">${price(t, plan)}</p>
<p>${esc(p.paidHours.replace("{h}", workHours(plan.hours)))}<br><span class="small">${esc(holds(plan))}</span></p>
<p class="small">${esc(p.paidOwn.replace("{h}", plan.hours))}</p>
<p class="plan-go"><a class="btn ${plan.id === "start" ? "" : "ghost "}wide" href="/auth/choose?next=/start">${esc(p.pay)}</a></p>
</div>`).join("\n");
  return `<h2 class="h2" id="paid-title">${esc(p.paidTitle)}</h2>
<p class="lede">${esc(p.paidLede)}</p>
<div class="plan-row">
${cards}
</div>
<p class="small rub-note">${esc(p.rubNote)}</p>`;
}

export function renderPricing(t, catalog, styles) {
  const p = t.pricing;
  const startPlan = catalog.plans.find((plan) => plan.id === "start");
  const start = startPlan && { ...startPlan, price_rub: RUB.start };
  const other = t.lang === "ru" ? "en" : "ru";
  return `<!doctype html>
<html lang="${t.lang}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>${esc(t.meta.title)}</title>
<meta name="description" content="${esc(t.meta.description)}">
<link rel="icon" href="data:,">
<style>${styles}</style>
<script type="module" src="/assets/landing.js"></script>
</head>
<body class="landing">
<!--season-->
<a class="skip" href="#main">${esc(t.common.skip)}</a>
<input class="cur-box" type="checkbox" id="cur"${t.lang === "ru" ? " checked" : ""} aria-label="${esc(p.curSwitch)}">
<header class="top"><div class="wrap top-row">
<a class="mark" href="/"><span class="dot" aria-hidden="true"></span>${esc(t.common.brand)}<span class="sub">${esc(t.common.cloud)}</span></a>
<nav class="nav"><!--guest--><a class="chip" href="/auth/choose?next=/workspace/">${esc(p.signIn)}</a><!--/guest--><!--member--><a class="chip" href="/workspace/">${esc(p.signedIn)}</a><!--/member--><label class="chip cur-switch" for="cur" title="${esc(p.curSwitch)}"><span class="usd">$</span><span class="rub">₽</span> ⇄</label> <a class="chip" href="/?lang=${other}" hreflang="${other}" lang="${other}" aria-label="${esc(t.common.otherLangName)}">${esc(t.common.otherLang)}</a></nav>
</div></header>
<main class="wrap" id="main">
<section class="hero">
<div class="hero-words">
<h1 class="h1">${esc(p.title)}</h1>
<p class="lede">${esc(p.lede)}</p>
<!--cta--><p><a class="btn hero-go" href="/auth/choose?next=/workspace/">${esc(p.cta)}</a></p><!--/cta-->
<!--google-->
<p class="small">${esc(p.note.replace("{n}", previewWorkMinutes()))}</p>
<p class="small"><a href="/auth/github/login?next=/workspace/">${esc(p.githubLink)}</a> · ${esc(p.fine)}</p>
</div>
${start ? renderDemo(t.lang, p.demo, start) : ""}
</section>
<section class="plans-part">
${start ? paidCards(t, catalog.plans) : ""}
<details class="compare"><summary>${esc(p.compare)}</summary>
${table(t, catalog.plans)}
</details>
<h2 class="h3 how-title">${esc(p.howTitle)}</h2>
<ul class="how">${p.how.map((line) => `<li>${esc(line)}</li>`).join("")}</ul>
<!--gmail-->
</section>
</main>
<footer class="foot"><div class="wrap row">
<a href="/terms">${esc(t.common.terms)}</a>
<a href="/privacy">${esc(t.common.privacy)}</a>
<a href="mailto:support&#64;kvist.site">support<span>&#64;</span>kvist.site</a>
<a href="https://t.me/brmalov">@brmalov</a>
<a href="https://kvist.site">${esc(t.common.site)}</a>
<a href="https://github.com/davud-d/Kvist/tree/main/cloud">${esc(t.common.source)}</a>
</div></footer>
</body>
</html>
`;
}
