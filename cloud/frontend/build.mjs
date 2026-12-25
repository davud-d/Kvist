// Builds dist/: the app bundle, the HTML shell and the prerendered pricing pages, with the CSS
// inlined. Refuses to finish when a gate fails: locale parity, contrast, the first-screen budget.
//
//   node build.mjs          build
//   node build.mjs --watch  rebuild on change (dev)
import { build, transform } from "esbuild";
import { cpSync, existsSync, mkdirSync, readFileSync, rmSync, watch, writeFileSync } from "node:fs";
import { gzipSync } from "node:zlib";
import { checkContrast } from "./tools/contrast.mjs";
import { checkLocales } from "./tools/i18n-check.mjs";

const SRC = new URL("./src/", import.meta.url);
const DIST = new URL("./dist/", import.meta.url);
const WORKSPACE = new URL("../workspace/", import.meta.url);
const MOBILE = new URL("../mobile/", import.meta.url);
// The page of a food order: the same files Kvist serves on a person's own computer. Beside the chat they come from here, and
// only the order's data from the person's machine.
const ORDER_PAGE = new URL("../../kernel/food/page_files/", import.meta.url);
const BUDGET_BYTES = 100 * 1024;
// pyftsubset ../workspace/fonts/GolosText.woff2 --no-hinting --flavor=woff2 --output-file=src/fonts/golos-ui.woff2
//   --unicodes=U+0020-007E,U+00A0-00BF,U+0401,U+0410-044F,U+0451,U+2116,U+2000-206F,U+20AC,U+20BD,U+2212
const FONT = "golos-ui.woff2";
const read = (name) => readFileSync(new URL(name, SRC), "utf8");
const esc = (text) => String(text).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]);

async function css() {
  const source = ["tokens.css", "base.css", "app.css", "desktop.css"].map(read).concat(["css/payment.css", "css/season.css"].map((name) => readFileSync(new URL(name, MOBILE), "utf8"))).join("\n");
  const { code } = await transform(source, { loader: "css", minify: true });
  return code.trim();
}

function shell(styles, lang) {
  const t = JSON.parse(read(`i18n/${lang}.json`));
  return `<!doctype html>
<html lang="${lang}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Kvist Cloud</title>
<meta name="description" content="${esc(t.meta.description)}">
<meta name="robots" content="noindex">
<link rel="icon" href="/workspace/icon.svg">
<script src="/workspace/js/appearance.js"></script>
<style>${styles}</style>
<script type="module" src="/assets/app.js"></script>
<script id="boot" type="application/json">null</script>
</head>
<body>
<a class="skip" href="#main">${esc(t.common.skip)}</a>
<div id="app"><header class="top"><div class="wrap top-row"><a class="mark" href="/"><span class="dot" aria-hidden="true"></span>${esc(t.common.brand)}<span class="sub">${esc(t.common.cloud)}</span></a></div></header><main class="wrap" id="main"><span class="skeleton line" style="width:60%"></span><span class="skeleton line" style="width:40%"></span></main></div>
<noscript><p class="wrap">Kvist Cloud needs JavaScript for this page. / Для этой страницы нужен JavaScript.</p></noscript>
</body>
</html>
`;
}

function gz(text) {
  return gzipSync(Buffer.from(text)).length;
}

async function buildOnce() {
  const problems = [
    ...checkLocales(new URL("i18n/", SRC)), ...checkLocales(new URL("i18n/", SRC), "admin."),
    ...checkContrast(new URL("tokens.css", SRC)).failures, ...checkContrast(new URL("desktop.css", SRC)).failures,
  ];
  if (problems.length) throw new Error(`gates failed:\n${problems.join("\n")}`);

  rmSync(DIST, { recursive: true, force: true });
  mkdirSync(new URL("assets/fonts/", DIST), { recursive: true });
  cpSync(new URL("demo/", SRC), new URL("assets/demo/", DIST), { recursive: true });
  cpSync(new URL("js/landing.js", SRC), new URL("assets/landing.js", DIST));
  cpSync(new URL("gmail.svg", SRC), new URL("assets/gmail.svg", DIST));
  cpSync(new URL(`fonts/${FONT}`, SRC), new URL(`assets/fonts/${FONT}`, DIST));
  cpSync(new URL("fonts/OFL-golostext.txt", WORKSPACE), new URL("assets/fonts/OFL-golostext.txt", DIST));
  cpSync(new URL("fonts/OFL.txt", SRC), new URL("assets/fonts/OFL.txt", DIST));
  // The UI uses the original Latin glyphs without ligatures (pyftsubset --unicodes='*' --layout-features='').
  const mono = ["ui", "cyrillic"].flatMap(script => [400, 700].map(weight => `kvist-mono-${script}-${weight}.woff2`));
  for (const name of mono) cpSync(new URL(`fonts/${name}`, SRC), new URL(`assets/fonts/${name}`, DIST));
  const fontSize = name => readFileSync(new URL(`fonts/${name}`, SRC)).length;
  const fontBytes = Math.max(fontSize(FONT), mono.reduce((sum, name) => sum + fontSize(name), 0));
  const appearanceBytes = readFileSync(new URL("js/appearance.js", WORKSPACE)).length;
  // The workspace page is plain files (no bundler), served as they are under /workspace.
  cpSync(WORKSPACE, new URL("workspace/", DIST), { recursive: true, filter: (from) => !/\/(tests|node_modules)(\/|$)/.test(from) });
  // The phone app is plain files too, served under /m.
  cpSync(MOBILE, new URL("mobile/", DIST), { recursive: true, filter: (from) => !/\/(tests|node_modules|package(-lock)?\.json)(\/|$)/.test(from) });
  cpSync(ORDER_PAGE, new URL("order/", DIST), { recursive: true });
  const styles = await css();
  const { metafile } = await build({
    metafile: true,
    entryPoints: [new URL("js/app.js", SRC).pathname],
    bundle: true,
    minify: true,
    format: "esm",
    target: "es2020",
    // Screens loaded on demand (the admin's) become chunks next to app.js, outside the first-screen budget.
    splitting: true,
    outdir: new URL("assets/", DIST).pathname,
    chunkNames: "[name]-[hash]",
    legalComments: "none",
  });
  // Include shared chunks loaded by app.js, but leave lazy screens out.
  const initial = new Set(Object.keys(metafile.outputs).filter((file) => file.endsWith("/app.js")));
  for (const file of initial) {
    for (const entry of metafile.outputs[file].imports) {
      if (entry.kind === "import-statement" && !entry.external) initial.add(entry.path);
    }
  }
  const jsBytes = [...initial].reduce((bytes, file) => bytes + gz(readFileSync(file)), 0);
  const iconBytes = gz(readFileSync(new URL("icon.svg", WORKSPACE)));
  const report = [];
  for (const lang of ["en", "ru"]) {
    const html = shell(styles, lang);
    writeFileSync(new URL(`app.${lang}.html`, DIST), html);
    report.push([`app (${lang})`, gz(html) + iconBytes + jsBytes + fontBytes + appearanceBytes]);
  }
  const pricing = new URL("pricing.mjs", SRC);
  if (existsSync(pricing)) {
    const { renderPricing } = await import(`${pricing.href}?t=${Date.now()}`);
    const plans = JSON.parse(read("plans.json"));
    for (const lang of ["en", "ru"]) {
      const html = renderPricing(JSON.parse(read(`i18n/${lang}.json`)), plans, styles);
      writeFileSync(new URL(`pricing.${lang}.html`, DIST), html);
      report.push([`pricing (${lang})`, gz(html) + iconBytes + fontBytes]);
    }
  }
  const over = report.filter(([, bytes]) => bytes > BUDGET_BYTES);
  for (const [name, bytes] of report) {
    console.log(`${name.padEnd(16)} first screen ${(bytes / 1024).toFixed(1).padStart(6)} KB (budget 100 KB)`);
  }
  console.log(`initial JS ${(jsBytes / 1024).toFixed(1)} KB gzip, css ${(gz(styles) / 1024).toFixed(1)} KB gzip`);
  if (over.length) throw new Error(`over budget: ${over.map(([name]) => name).join(", ")}`);
}

try {
  await buildOnce();
} catch (error) {
  console.error(String(error.message || error));
  process.exit(1);
}

if (process.argv.includes("--watch")) {
  let timer = null;
  watch(SRC, { recursive: true }, () => {
    clearTimeout(timer);
    timer = setTimeout(() => buildOnce().then(() => console.log("rebuilt"), (error) => console.error(error.message)), 150);
  });
  console.log("watching src/ …");
}
