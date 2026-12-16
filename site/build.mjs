#!/usr/bin/env node
/**
 * build.mjs — renders the two locales into dist/ and checks the budgets.
 *
 *   node build.mjs            # build once
 *   node build.mjs --serve    # build, then serve dist/ on :4173 (PORT=<n> to change)
 *
 * The whole generator is this file plus src/template.mjs. esbuild does the two
 * things worth a tool — minifying the CSS and bundling the modules — and
 * nothing else is installed.
 */
import { build as esbuild, transform } from "esbuild";
import { gzipSync } from "node:zlib";
import {
  cpSync,
  existsSync,
  mkdirSync,
  readFileSync,
  readdirSync,
  rmSync,
  statSync,
  writeFileSync,
} from "node:fs";
import { createServer } from "node:http";
import { dirname, extname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { execFileSync } from "node:child_process";
import { createHash } from "node:crypto";
import { render, renderInstall, SITE, BOOT } from "./src/template.mjs";
import { resolveRequest } from "./tools/static-path.mjs";

const here = dirname(fileURLToPath(import.meta.url));
const dist = resolve(here, "dist");
const deploy = resolve(here, "deploy");

/* Budgets from the brief, in bytes after gzip. A build that breaks one fails. */
const BUDGET = {
  js: 40 * 1024,
  css: 30 * 1024,
  fonts: 90 * 1024,  // Golos Text (Latin + Cyrillic, variable) + mono 400 in two subsets
  firstScreen: 500 * 1024,  // includes the first clip's poster and the film's wallpaper
};

/* Every page the site publishes, for the sitemap. */
const PATHS = ["/", "/ru/", "/install/", "/ru/install/"];

const KB = (n) => `${(n / 1024).toFixed(1)} KB`;
const gz = (data) => gzipSync(Buffer.from(data), { level: 9 }).length;

/* -- gates ----------------------------------------------------------------- */

function gate(name, script) {
  try {
    execFileSync(process.execPath, [resolve(here, "tools", script)], {
      stdio: ["ignore", "pipe", "inherit"],
    });
    console.log(`  ${name}: pass`);
  } catch {
    console.error(`\nbuild stopped: ${name} failed — run node tools/${script}`);
    process.exit(1);
  }
}

/* -- the clips' WebM twins ------------------------------------------------- */

/**
 * Every clip is committed once, as H.264 in MP4. The Firefox family needs VP9
 * (Waterfox has no H.264 at all), so the build encodes a WebM next to each MP4
 * that has none or an older one: git keeps the source, any machine with ffmpeg
 * makes the rest. The first build after a clone takes some minutes for this.
 * 14 CRF above the MP4's keeps terminal text readable at two thirds the size.
 */
const MEDIA = resolve(here, "assets/showcase/media");

function webmTwins() {
  for (const name of readdirSync(MEDIA).filter((file) => file.endsWith(".mp4")).sort()) {
    const mp4 = join(MEDIA, name);
    const webm = mp4.replace(/\.mp4$/, ".webm");
    if (existsSync(webm) && statSync(webm).mtimeMs >= statSync(mp4).mtimeMs) continue;
    const crf = name.endsWith("-full.mp4") ? "42" : "44";
    console.log(`  webm: ${name}`);
    try {
      execFileSync("ffmpeg", [
        "-v", "error", "-y", "-i", mp4, "-c:v", "libvpx-vp9", "-crf", crf, "-b:v", "0",
        "-row-mt", "1", "-cpu-used", "4", "-deadline", "good", "-an", webm,
      ], { stdio: "inherit" });
    } catch (error) {
      rmSync(webm, { force: true });
      console.log(`  webm: no ffmpeg or it failed (${error.code ?? error.status}); the page offers MP4 only`);
      return;
    }
  }
}

/** A scene names its WebM only if there is one; otherwise the page offers the MP4 alone. */
function withoutMissingWebm(recorded) {
  const exists = (path) => path && existsSync(join(MEDIA, path.split("/").pop()));
  for (const scenes of Object.values(recorded)) {
    for (const scene of scenes) {
      if (!exists(scene.clip.webm)) delete scene.clip.webm;
      if (!exists(scene.full.webm)) delete scene.full.webm;
    }
  }
  return recorded;
}

/* -- build ----------------------------------------------------------------- */

async function main() {
  console.log("gates");
  gate("locale keys", "i18n-check.mjs");
  gate("token contrast", "contrast.mjs");

  rmSync(dist, { recursive: true, force: true });
  mkdirSync(join(dist, "assets"), { recursive: true });

  const buildId = Date.now().toString(36);

  // The showcase: real recorded runs per locale (assets/showcase/build.py). A task with
  // no clean run in a locale borrows the other locale's run, marked as such on the page.
  // A clip's WebM twin is made here from its MP4 and is not kept in git.
  webmTwins();
  const recorded = withoutMissingWebm(JSON.parse(readFileSync(resolve(here, "src/showcase.json"), "utf8")));
  const ORDER = ["deck", "report", "papers", "landing"];
  const showcase = Object.fromEntries(
    ["en", "ru"].map((locale) => {
      const other = locale === "en" ? "ru" : "en";
      const scenes = ORDER.map((id) => {
        const own = recorded[locale]?.find((scene) => scene.id === id);
        if (own) return own;
        const borrowed = recorded[other]?.find((scene) => scene.id === id);
        return borrowed ? { ...borrowed, borrowed: other } : null;
      }).filter(Boolean);
      return [locale, scenes];
    }),
  );

  // CSS: three files, one inlined stylesheet, no request of its own.
  const rawCss = ["src/tokens.css", "src/base.css", "src/components.css"]
    .map((file) => readFileSync(resolve(here, file), "utf8"))
    .join("\n");
  const { code: css } = await transform(rawCss, {
    loader: "css",
    minify: true,
  });

  // JS: one module bundle.
  await esbuild({
    entryPoints: [resolve(here, "src/js/main.js")],
    bundle: true,
    format: "esm",
    target: ["chrome120", "firefox120", "safari17"],
    minify: true,
    outfile: join(dist, "assets/app.js"),
    legalComments: "none",
  });
  const js = readFileSync(join(dist, "assets/app.js"));

  // Assets.
  cpSync(resolve(here, "assets/fonts"), join(dist, "assets/fonts"), {
    recursive: true,
    dereference: true,
    filter: (src) => !src.endsWith("font-face.css"),
  });
  cpSync(resolve(here, "assets/showcase/media"), join(dist, "assets/showcase"), {
    recursive: true,
    dereference: true,
  });
  cpSync(resolve(here, "assets/install"), join(dist, "assets/install"), {
    recursive: true,
    dereference: true,
  });
  // The mark, the squirrel, the film's wallpaper and the social card: Kvist's own
  // pictures, made from branding/ and the interfaces (see assets/brand/README.txt).
  cpSync(resolve(here, "assets/brand"), join(dist, "assets/brand"), {
    recursive: true,
    dereference: true,
    filter: (src) => !src.endsWith("README.txt"),
  });
  // The install instructions an AI agent is pointed at from both install sections.
  cpSync(resolve(here, "src/agent-install.md"), join(dist, "install.md"));

  // Pages: the front page and the install page, once per locale.
  const pages = [];
  const write = (name, target, html) => {
    const full = join(dist, target);
    mkdirSync(dirname(full), { recursive: true });
    writeFileSync(full, html);
    pages.push({ name, target, html });
  };

  for (const locale of ["en", "ru"]) {
    const t = JSON.parse(
      readFileSync(resolve(here, `src/i18n/${locale}.json`), "utf8"),
    );
    const prefix = locale === "en" ? "" : "ru/";
    write(locale, `${prefix}index.html`, render({ t, css, buildId, scenes: showcase[locale] }));
    write(
      `${locale} install`,
      `${prefix}install/index.html`,
      renderInstall({ t, css, buildId }),
    );
  }

  writeFileSync(
    join(dist, "sitemap.xml"),
    `<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"
        xmlns:xhtml="http://www.w3.org/1999/xhtml">
${PATHS
  .map(
    (path) => {
      const en = path.startsWith("/ru/") ? path.replace("/ru/", "/") : path;
      const ru = path.startsWith("/ru/") ? path : `/ru${path}`;
      return `  <url>
    <loc>${SITE}${path}</loc>
    <xhtml:link rel="alternate" hreflang="en" href="${SITE}${en}"/>
    <xhtml:link rel="alternate" hreflang="ru" href="${SITE}${ru}"/>
    <xhtml:link rel="alternate" hreflang="x-default" href="${SITE}${en}"/>
  </url>`;
    },
  )
  .join("\n")}
</urlset>
`,
  );
  writeFileSync(
    join(dist, "robots.txt"),
    `User-agent: *\nAllow: /\n\nSitemap: ${SITE}/sitemap.xml\n`,
  );
  mkdirSync(deploy, { recursive: true });
  writeFileSync(join(deploy, "security-headers.conf"), securityHeaders());

  const firstPoster = Object.fromEntries(
    ["en", "ru"].map((locale) => [locale, showcase[locale][0].clip.poster.slice(1)]),
  );
  report({ css, js, pages, firstPoster });
}

/**
 * The nginx snippet the deploy includes, written by the build because only the
 * build knows the hash. The theme decision is an inline script — it has to run
 * before the first paint — so a policy that allows it has to name its digest,
 * and a hand-copied digest goes stale the first time that script is edited.
 *
 * The page makes no request off its own origin: no CDN, no analytics, no
 * webfont host. That is what makes a policy this narrow possible, and the
 * policy is what keeps it true — an added third-party script fails visibly
 * here rather than quietly shipping.
 *
 * style-src keeps 'unsafe-inline' and cannot drop it: the stylesheet is inlined
 * into <head>, the replay carries style attributes, and the player writes
 * element.style as it paints. Hashes do not cover attributes, so the honest
 * thing is to allow it and say why.
 */
/** The security headers as name → value, shared by the nginx snippet below and
    the dev server, so the two cannot drift apart. */
function securityHeaderValues() {
  const bootHash = createHash("sha256").update(BOOT, "utf8").digest("base64");
  return {
    "Content-Security-Policy": [
      "default-src 'none'",
      `script-src 'self' 'sha256-${bootHash}'`,
      "style-src 'self' 'unsafe-inline'",
      "img-src 'self' data:",
      "media-src 'self'",
      "font-src 'self'",
      "connect-src 'self'",
      "base-uri 'none'",
      "form-action 'none'",
      "frame-ancestors 'none'",
    ].join("; "),
    "Strict-Transport-Security": "max-age=31536000; includeSubDomains",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "Permissions-Policy": "geolocation=(), camera=(), microphone=(), interest-cohort=()",
  };
}

function securityHeaders() {
  const headers = securityHeaderValues();
  return `# Written by build.mjs — do not edit; the script hash is computed from
# the inline theme script and changes whenever that script does.
#
#   include /srv/kvist-site/security-headers.conf;
#
# add_header does not inherit into a location block that adds headers of its
# own, so this is included in each one that does.
${Object.entries(headers)
  .map(([name, value]) => `add_header ${name} "${value}" always;`)
  .join("\n")}
`;
}

/* -- report and budgets ---------------------------------------------------- */

/** Bytes of the actual font files; the licence and notes ship but do not count. */
function fontBytes(path) {
  let total = 0;
  for (const entry of readdirSync(path, { withFileTypes: true })) {
    if (!entry.name.endsWith(".woff2")) continue;
    total += statSync(join(path, entry.name)).size;
  }
  return total;
}

function report({ css, js, pages, firstPoster }) {
  const cssGz = gz(css);
  const jsGz = gz(js);
  const fonts = fontBytes(join(dist, "assets/fonts"));
  const ogSize = statSync(join(dist, "assets/brand/og.jpg")).size;

  console.log("\noutput");
  for (const page of pages) {
    console.log(
      `  ${page.name.padEnd(10)}dist/${page.target.padEnd(22)}` +
      `${KB(Buffer.byteLength(page.html)).padStart(9)} raw /${KB(gz(page.html)).padStart(9)} gzip`,
    );
  }

  /* First screen: the HTML response (CSS is inside it), the module, the fonts,
     the first clip's poster and the film's wallpaper. The clips themselves
     stream when the film is on screen, and og.jpg is never fetched by a
     visitor at all. */
  const html = Math.max(...pages.map((p) => gz(p.html)));
  const font = (name) => statSync(join(dist, `assets/fonts/${name}.woff2`)).size;
  const poster = Math.max(
    ...["en", "ru"].map((locale) => statSync(join(dist, firstPoster[locale])).size),
  );
  const wallpaper = statSync(join(dist, "assets/brand/valley.webp")).size;
  const firstScreen =
    html + jsGz + poster + wallpaper +
    font("golos-text") + font("kvist-mono-latin-400") + font("kvist-mono-cyrillic-400");

  const rows = [
    ["css (inlined)", cssGz, BUDGET.css],
    ["js bundle", jsGz, BUDGET.js],
    ["fonts, all files", fonts, BUDGET.fonts],
    ["first screen", firstScreen, BUDGET.firstScreen],
  ];

  console.log("\nbudget (gzip, fonts already compressed)");
  let broke = false;
  for (const [name, value, limit] of rows) {
    const ok = value <= limit;
    if (!ok) broke = true;
    console.log(
      `  ${name.padEnd(18)}${KB(value).padStart(9)} / ${KB(limit).padStart(9)}  ${ok ? "ok" : "OVER"}`,
    );
  }
  console.log(`  ${"og.jpg".padEnd(18)}${KB(ogSize).padStart(9)}`);

  const media = readdirSync(join(dist, "assets/showcase")).reduce(
    (sum, name) => sum + statSync(join(dist, "assets/showcase", name)).size,
    0,
  );
  console.log(`  ${"showcase media".padEnd(18)}${KB(media).padStart(9)} (streamed when seen)`);
  const shots = readdirSync(join(dist, "assets/install")).reduce(
    (sum, name) => sum + statSync(join(dist, "assets/install", name)).size,
    0,
  );
  console.log(`  ${"install shots".padEnd(18)}${KB(shots).padStart(9)} (lazy, below the fold)`);

  if (broke) {
    console.error("\nbuild stopped: a budget was exceeded");
    process.exit(1);
  }
  console.log("\nbuilt");
}

/* -- dev server ------------------------------------------------------------ */

const TYPES = {
  ".html": "text/html; charset=utf-8",
  ".js": "text/javascript; charset=utf-8",
  ".json": "application/json; charset=utf-8",
  ".woff2": "font/woff2",
  ".png": "image/png",
  ".jpg": "image/jpeg",
  ".webp": "image/webp",
  ".mp4": "video/mp4",
  ".webm": "video/webm",
  ".xml": "application/xml; charset=utf-8",
  ".txt": "text/plain; charset=utf-8",
  ".md": "text/markdown; charset=utf-8",
};

function serve(port = 4173) {
  /* The headers production relies on, minus Strict-Transport-Security — this
     server is plain HTTP, where HSTS is ignored. The pinned script hash still
     holds, because the inline theme script is served here too. */
  const headers = securityHeaderValues();
  delete headers["Strict-Transport-Security"];

  createServer((request, response) => {
    /* Only GET and HEAD are reads; refuse everything else before any file is
       touched so the server cannot be nudged into an unintended method. */
    if (request.method !== "GET" && request.method !== "HEAD") {
      response.writeHead(405, { allow: "GET, HEAD" }).end();
      return;
    }

    /* This one listens on every interface, so the containment rule is the only
       thing between dist/ and the network. It lives in tools/static-path.mjs. */
    const file = resolveRequest(dist, request.url);
    if (!file) {
      response.writeHead(403).end();
      return;
    }
    try {
      const whole = readFileSync(file);
      /* Browsers seek a <video> with Range requests; nginx answers them in
         production, so the dev server has to as well. */
      const range = /^bytes=(\d*)-(\d*)$/.exec(request.headers.range ?? "");
      const start = range && range[1] !== "" ? Number(range[1]) : 0;
      const end = range && range[2] !== "" ? Math.min(Number(range[2]), whole.length - 1) : whole.length - 1;
      const body = range ? whole.subarray(start, end + 1) : whole;
      response.writeHead(range ? 206 : 200, {
        ...headers,
        ...(range ? { "content-range": `bytes ${start}-${end}/${whole.length}` } : {}),
        "accept-ranges": "bytes",
        "content-type": TYPES[extname(file)] ?? "application/octet-stream",
        "cache-control": "no-store",
      });
      if (request.method === "HEAD") {
        response.end();
      } else {
        response.end(body);
      }
    } catch {
      response.writeHead(404, { "content-type": "text/plain" }).end("404");
    }
  }).listen(port, "0.0.0.0", () => {
    console.log(`\nserving dist/ on http://0.0.0.0:${port}/ and /ru/`);
  });
}

await main();
if (process.argv.includes("--serve")) serve(Number(process.env.PORT) || 4173);
