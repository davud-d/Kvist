# kvist.site — the manual

*(Русская версия: [README.ru.md](README.ru.md))*

Six static pages — `/`, `/install/` and `/how/` in English, the same under
`/ru/` in Russian — built by one Node script. No framework, no CSS library, no
third-party request at runtime.

The start page (`/`) is for someone who heard of Kvist a minute ago: one
sentence on what it is, the install command for their system (tabs: Linux/macOS,
Windows, a request for Claude Code or Codex; the visitor's own system opens
first), three steps, four reasons, a real run. No jargon. Everything for the
curious lives on `/how/`, the manual described below.

Every command below is written for **fish**.

## The idea

`/how/` is a manual, not a brochure. A closed product sells magic; a free one
can show its mechanism, and a person can only control what they understand. So
the page is set like a printed manual: a dictionary entry for a cover, numbered
sections, figures, a ledger of every outbound address, a colophon.

Three rules carry it:

- **Every claim has a source.** A paragraph that the code makes true carries, in
  its margin, the path of that code in the repository, linked. The build fails if
  a cited path does not exist. Numbers — providers, effort levels, how many
  actions one response may ask for — are read from the source at build time
  (`src/data.mjs`), so the page cannot drift from the code it describes.
- **Two inks.** Black is Kvist's. Red is the rubric — in old service books the red
  ink told the reader what to do — and here it marks the reader's part and
  nothing else: commands to type, answers to give, the place where Kvist stops
  and asks, the focus ring. A red used for decoration would stop meaning that.
- **The reader decides.** The first thing on the page that moves is the reader's
  answer: Fig. 1 is Kvist's approval box, and a stamp lands only when they press
  Yes or No (the third request is never a question, so it stamps itself). Fig. 4
  is a journal that `/revert` strikes through. The colophon counts the files the
  page loaded, from the browser's own record, and would name another address if
  one were ever contacted.

Paper is the default theme; carbon is the same page at night. Plates — the
recordings, screenshots, the approval box — are the software itself, so they
stay dark in both, like photographs in a book.

## Build and look at it

```fish
cd site
npm install
node build.mjs --serve
```

`http://localhost:4173/`, `/ru/`, `/install/` and `/ru/install/`. `node build.mjs`
alone builds into `dist/` and stops. The dev server computes the inline script's
hash when it starts: restart it after editing `BOOT` in `src/template.mjs`.

The build refuses to finish if a gate fails: the two locales must have the same
key set, every text token pair must clear 4.5:1, every cited source path must
exist, and the four weight budgets must hold. A screenshot legend with a
different number of lines than its outlined boxes also fails it.

## Layout

```
site/
  build.mjs              renders the four pages into dist/, checks the budgets
  src/
    tokens.css           every colour on the site, and nothing else has one
    base.css             the faces (and their metric-matched fallbacks), reset, type
    components.css       masthead, cover, gate, chapters, figures, install, colophon
    template.mjs         both pages, rendered once per locale; the outlined
                         boxes of each screenshot are the SHOTS table there
    data.mjs             facts read from the repository at build time
    i18n/*.json          copy; installPage drives /install/
    agent-install.md     /install.md: install steps for an AI agent (Claude
                         Code, Codex) that the install.agent request points to
    js/main.js           theme, language offer, copy buttons, running head,
                         the recordings' switch, the journal's /revert
    js/gate.js           Fig. 1, the approval and its stamp
    js/colophon.js       the colophon's live count of loaded files
  assets/
    fonts/               Literata and JetBrains Mono subsets, Latin and Cyrillic
    og.png, favicon.png  drawn by tools/og.mjs, copied by the build
    install/             the install page's screenshots (WebP, 1500 px wide)
    demo/video/          the two recordings of a real run, and their posters
    demo/*               the recording pipeline (fixture, driver, stub gateway)
  tools/
    contrast.mjs         WCAG over every token pair, plus the carbon rule floor
    i18n-check.mjs       locale key parity
    og.mjs               the social card and the tab icon, set in a browser
    audit.mjs            widths, themes, no-JS, the fold, the gate, keyboard
    perf.mjs             LCP, CLS and bytes under Fast 3G
    cast-compile.mjs     cast -> compact replay JSON (the recording pipeline)
    vt.mjs               the terminal emulator cast-compile runs the cast through
  dist/                  the built site — this is what gets deployed
  deploy/                the nginx snippet the deploy includes, generated too
```

## Writing copy

The copy's own markup, applied after escaping (`inline()` in `template.mjs`):
`` `code` ``, `[[rubric]]` for red ink, `*italic*`. `{name}` fills a fact from
`data.mjs`; an unknown name fails the build. A paragraph with a source is an
object with `text`, an optional `note` for the margin and `src`, a list of paths
from the repository root.

Russian copy addresses the reader as «вы», like the README, and Kvist is
feminine («она»).

## Changing the palette

Everything is in `src/tokens.css`. Nothing else names a colour — not a
component, not the stamp, not the screenshot outlines. After any edit:

```fish
node tools/contrast.mjs
```

It prints every pair that carries text and exits non-zero below 4.5:1. It also
holds the carbon theme's rules to the `#1a1a1a` brightness floor — below that a
hairline disappears on a display at brightness 35. It runs again inside
`node build.mjs`. After a change to the palette, the fonts or the cover's words,
run `node tools/og.mjs` to redraw the social card and the tab icon.

## Fonts

Literata (TypeTogether) for the text and the display, JetBrains Mono for
everything the terminal says. Both SIL OFL 1.1, subset into Latin and Cyrillic
files; `assets/fonts/README.txt` says how they were cut. Until they arrive,
Georgia stands in at Literata's measured widths (`size-adjust` in `base.css`),
so lines break where they will break and nothing moves when the swap happens.

## Retaking the install page's screenshots

They are real screens, not mock-ups. Take them on a private X server, never the
desktop: `Xvfb :97`, a `kitty` on it, the release `install.sh` served by
`scripts/release/mock_release_server.py` (`KVIST_RELEASE_URL` points the script
at it), and a clean HOME. Run the installer inside `bwrap --tmpfs /home --bind
<scratch> /home/dev` so every path on screen reads `/home/dev/...`, not yours.
Grab the window with `import -window <id>`, convert to WebP into
`assets/install/`, and set each image's outlined boxes in `SHOTS`
(`src/template.mjs`): pixels in that image, one box per legend line.

The last screens (`start`, `task`, `commands`) run the real `kvist` against
`demo/stub_gateway.py` on port 20129 with a config from
`demo/seed-config.py <home> ready`, which is why they name a local provider.

## Checks

```fish
node tools/audit.mjs   # widths, both locales, both themes, no-JS, the fold, the gate, keyboard
node tools/perf.mjs    # LCP, CLS, transferred bytes under Fast 3G
npx html-validate dist/index.html dist/ru/index.html \
                  dist/install/index.html dist/ru/install/index.html
```

`audit.mjs` and `perf.mjs` use the system Chrome when one is installed rather
than downloading a second copy.

## Deploying

`dist/` is the document root. Nothing is generated at request time, so any
static host serves it.

`deploy/security-headers.conf` is written by the build. It carries the CSP, HSTS
and the rest, and it is generated rather than kept here because the policy names
the digest of the inline script — a hand-copied digest goes stale the first time
that script is edited, and a stale digest is a page that stops theming itself.
On nginx, include it in every `location` that sets a header of its own:
`add_header` does not inherit into a block that adds headers, so a `location`
with a `Cache-Control` line and no `include` silently ships no CSP.

Nothing is content-hashed, so HTML should stay fresh (`max-age=0,
must-revalidate`) while assets revalidate. The `location` for HTML must also
match `index.html`: `index` redirects the directory URI to the file internally
and the location is matched again on the file, so matching only the directory
means its `Cache-Control` never ships. Fonts can be cached as immutable.

Behind a CDN, keep HTML minifiers and script deferral (Cloudflare's Rocket
Loader and the like) off: the theme and the language offer are decided by an
inline script in `<head>` that has to run before the first paint. If the origin
only accepts the CDN, test the proxy's address (`$realip_remote_addr` on
nginx), not the visitor's one that `real_ip` puts into `$remote_addr`, or the
allow list refuses everyone.

## Things worth knowing before editing

- The install command must stay visible without scrolling at 1366×768.
  `audit.mjs` asserts it.
- No text under 14 px anywhere; `audit.mjs` asserts that too.
- The page is complete with JavaScript off: every figure is in the first HTML
  response, the gate shows its first request, the copy buttons stay hidden.
- Widths are stated in `em`, never `ch`. A `ch` resolves against whichever font
  is active, so it measures one thing before the webfont arrives and another
  after — which reflows paragraphs under the reader.
- The language offer is decided before the first paint (`data-offer` on
  `<html>` and `BOOT`): shown later, it would push the whole page down.
