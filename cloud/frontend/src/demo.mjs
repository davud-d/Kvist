// The landing page's demonstration: real work of Kvist, replayed. The tasks, the steps with their seconds and the results are
// taken from recorded runs (site/src/showcase.json; the reconciliation is a run on Kvist Cloud itself, December 21); only the
// companies in them are invented. Without a script the page shows the finished work; js/landing.js plays how it was made.
import { readFileSync } from "node:fs";
import { DEFAULT_COEF } from "./work.mjs";

// The files each run began from, as they were: {lang: {run: [name, text]}}.
const GIVEN = JSON.parse(readFileSync(new URL("demo-given.json", import.meta.url), "utf8"));

const range = (n, name) => Array.from({ length: n }, (_, i) => `${name}-${i + 1}.webp`);

const UNPAID = [
  ["002", "ИП Абдыкадыров Н.", 17900, 17900], ["016", "ООО «Зелёный двор»", 22800, 22800], ["018", "ИП Ким Е. С.", 51400, 51400],
  ["021", "ООО «Город-Сервис»", 9200, 9200], ["025", "ООО «Белый камень»", 54000, 27000], ["032", "ИП Осмонова Ж.", 76500, 76500],
  ["035", "ИП Смирнова А. В.", 45400, 45400], ["044", "ООО «Зелёный двор»", 79500, 39700],
];

/** `seconds` is the whole run; `seen`: when there was first a result to look at; a step is [second it began, words]. `own`: made on a model the person connected. */
export const RUNS = {
  ru: [
    { id: "deck", tab: "Презентация", many: ["презентация", "презентации", "презентаций"], seconds: 1325, seen: 784, file: "Пион — итоги 3 квартала.pptx", slides: range(7, "ru-deck-slide"),
      task: "Сделай презентацию к пятничной встрече по заметкам из заметки.md. 6-8 слайдов, красиво и аккуратно, файлом .pptx.",
      steps: [[6, "Прочитала заметки"], [422, "Собрала слайды"], [784, "Осмотрела каждый слайд и поправила"], [1271, "Проверила готовый файл"]] },
    { id: "report", tab: "Отчёт в Excel", many: ["отчёт", "отчёта", "отчётов"], seconds: 579, seen: 292, file: "отчёт.xlsx", slides: range(3, "ru-report-sheet"), sheet: true,
      task: "Каждый понедельник я полдня руками свожу отчёт по продажам из этих выгрузок. Автоматизируй: одна команда, и готов отчёт.xlsx — итоги по точкам, по неделям, топ товаров и график.",
      steps: [[15, "Разобралась в выгрузках"], [118, "Написала сборку отчёта"], [292, "Собрала и посмотрела, как выглядит"], [417, "Пересобрала и проверила"]] },
    { id: "site", tab: "Сайт", many: ["сайт", "сайта", "сайтов"], seconds: 547, seen: 414, file: "index.html", page: "ru-landing",
      task: "Сделай лендинг для моей кофейни, всё про нас в файле «о нас.txt». Чтобы было красиво и нормально открывалось с телефона.",
      steps: [[6, "Прочитала рассказ о кофейне"], [284, "Сверстала страницу"], [414, "Посмотрела её на большом экране"], [470, "Проверила итоговую вёрстку"]] },
    { id: "bills", tab: "Сверка счетов", seconds: 436, seen: 294, own: "GPT-6.3 Astra", file: "Сверка за ноябрь 2026.xlsx", unpaid: UNPAID,
      task: "Сверь счета за ноябрь с выпиской и сведи в таблицу: что оплачено, что нет",
      steps: [[28, "Прочитала выписку из банка"], [51, "Открыла все 47 счетов"], [114, "Нашла платёж к каждому счёту"], [399, "Сверила таблицу с исходными файлами"]] },
  ],
  en: [
    { id: "deck", tab: "Presentation", many: ["presentation", "presentations"], seconds: 1361, seen: 543, file: "Petal-and-Co-Q3-Review.pptx", slides: range(7, "en-deck-slide"),
      task: "Make a presentation for Friday's meeting from notes.md. 6-8 slides, clean and beautiful, as a .pptx file.",
      steps: [[11, "Read the notes"], [419, "Built the slides"], [543, "Looked at every slide and fixed it"], [1193, "Checked the finished file"]] },
    { id: "report", tab: "Excel report", many: ["report", "reports"], seconds: 229, seen: 206, file: "report.xlsx", slides: range(2, "en-report-sheet"), sheet: true,
      task: "Every Monday I build the sales report from these exports by hand, it takes half a day. Automate it: one command that makes report.xlsx with totals per store, per week, top products and a chart.",
      steps: [[11, "Read the exports"], [21, "Looked for quirks in them"], [203, "Built the report"], [215, "Checked the numbers"]] },
    { id: "site", tab: "Website", many: ["website", "websites"], seconds: 1432, seen: 1135, file: "index.html", page: "en-landing",
      task: "Write a landing page for my coffee shop, everything about us is in about.txt. Make it beautiful and make it work on phones.",
      steps: [[13, "Read about the shop"], [354, "Checked that the colours read well"], [672, "Built the page"], [1135, "Looked at it and fixed a detail"]] },
  ],
};

const esc = (text) => String(text).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]);
const spaced = (n) => String(n).replace(/\B(?=(\d{3})+(?!\d))/g, "\u00a0");

/** How many such pieces of work the plan's hours hold on the model inside the plan. */
export const timesInPlan = (run, plan) => Math.floor((plan.hours * 3600) / DEFAULT_COEF / run.seconds);

/** "27 презентаций", "1 report": the count with the word in its form. */
export function counted(n, forms, lang) {
  if (lang !== "ru") return `${n} ${forms[n === 1 ? 0 : 1]}`;
  const [ten, hundred] = [n % 10, n % 100];
  return `${n} ${forms[ten === 1 && hundred !== 11 ? 0 : ten >= 2 && ten <= 4 && (hundred < 12 || hundred > 14) ? 1 : 2]}`;
}

function image(name, { eager = false, alt = "" } = {}) {
  return `<img src="/assets/demo/${name}" alt="${esc(alt)}" decoding="async" ${eager ? 'fetchpriority="high"' : 'loading="lazy"'}>`;
}

function result(run, first, d) {
  if (run.slides) {
    return `<div class="demo-main${run.sheet ? " sheet" : ""}">${run.slides.map((name, i) => `<span class="demo-slide${i ? "" : " on"}">${image(name, { eager: first && !i, alt: `${run.file}, ${i + 1}` })}</span>`).join("")}</div>
<div class="demo-thumbs">${run.slides.map((name, i) => `<button type="button" class="${i ? "" : "on"}" data-slide="${i}" aria-label="${esc(`${d.sheet} ${i + 1}`)}">${image(name)}</button>`).join("")}</div>`;
  }
  if (run.page) {
    return `<div class="demo-main site"><div class="demo-page">${image(`${run.page}-desktop.webp`, { alt: run.file })}</div><div class="demo-phone">${image(`${run.page}-phone.webp`)}</div></div>`;
  }
  const left = run.unpaid.reduce((sum, row) => sum + row[3], 0);
  return `<div class="demo-main bills"><p class="demo-total"><strong>${spaced(left)}&nbsp;₽</strong> осталось получить по ${run.unpaid.length} счетам из 47</p>
<table><thead><tr><th>№</th><th>Покупатель</th><th>Счёт</th><th>Остаток</th></tr></thead><tbody>${run.unpaid.map(([n, who, sum, rest]) => `<tr><td>${n}</td><td>${esc(who)}</td><td>${spaced(sum)}</td><td>${spaced(rest)}</td></tr>`).join("")}</tbody></table></div>`;
}

/** The left side of "was, became": the person's own files, shown while Kvist works on them. */
function given(run, lang) {
  if (run.unpaid) return `<div class="demo-given">${image("bills-given.webp")}</div>`;
  const [name, text] = GIVEN[lang][run.id];
  return `<div class="demo-given"><pre><b>${esc(name)}</b>\n\n${esc(text)}</pre></div>`;
}

/** What this work took out of the Start plan, in the page's two currencies. */
function cost(run, d, start) {
  if (run.own) return d.own.replace("{model}", run.own);
  const share = run.seconds / ((start.hours * 3600) / DEFAULT_COEF);
  return d.cost.replace("{p}", `<span class="usd">$${(start.price_usd * share).toFixed(2)}</span><span class="rub">${Math.round(start.price_rub * share)}&nbsp;₽</span>`);
}

export function renderDemo(lang, d, start) {
  const runs = RUNS[lang];
  const panel = (run, i) => `<section class="demo-run" id="demo-${run.id}" role="tabpanel" aria-labelledby="tab-${run.id}" data-seconds="${run.seconds}" data-seen="${run.seen}"${i ? " hidden" : ""}>
<p class="demo-task">${esc(run.task)}</p>
<div class="demo-work"><ol>${run.steps.map(([at, words]) => `<li data-at="${at}">${esc(words)}</li>`).join("")}</ol><p class="demo-clock"><b>${Math.floor(run.seconds / 60)}:${String(run.seconds % 60).padStart(2, "0")}</b></p></div>
<div class="demo-result">${given(run, lang)}<div class="demo-made">${result(run, i === 0, d)}</div></div>
<p class="demo-foot"><span class="demo-file">${esc(run.file)}</span><span>${cost(run, d, start)}</span></p>
</section>`;
  return `<div class="demo" data-demo>
<div class="demo-tabs" role="tablist" aria-label="${esc(d.label)}">${runs.map((run, i) => `<button type="button" role="tab" id="tab-${run.id}" aria-controls="demo-${run.id}" aria-selected="${i === 0}"${i ? ' tabindex="-1"' : ""}>${esc(run.tab)}</button>`).join("")}</div>
<div class="demo-window">${runs.map(panel).join("\n")}</div>
<p class="demo-note">${esc(d.note)}</p>
</div>`;
}
