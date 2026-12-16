# kvist.site — the landing page

Four static pages — `/` and `/install/` in English, `/ru/` and `/ru/install/` in
Russian — built by one Node script. No framework, no CSS library, no
third-party request at runtime.

The front page sells by showing: a film of real Kvist runs (a request typed in
one sentence, the run sped up, the file it made opened), the results
themselves, a savings calculator, and then how to install. On phones the film
comes right after the headline, and the calls to action point to Kvist Cloud
and to sending the link to a computer — nobody installs an agent on a phone.

The look is Kvist's own and nothing generic: the cyan `>_` mark on deep teal
(`branding/icon.svg`), the pixel wordmark, the squirrel, and the sunset valley
from the Ink interface as the film's desktop. Dark by default, light by the
switch in the header (remembered; applied before the first paint). One button
colour, one radius family, no gradients on text, no glass, no decorative
motion: what moves is the film and the headline line it swaps.

Every command below is written for **fish**.

## Build and look at it

```fish
cd site
npm install
node build.mjs --serve
```

`http://localhost:4173/`, `/ru/`, `/install/` and `/ru/install/`. `node build.mjs`
alone builds into `dist/` and stops.

The build refuses to finish if a gate fails: the two locales must have the same
key set, every text token pair must clear 4.5:1, and the four weight budgets
must hold. A screenshot legend with a different number of lines than its
outlined boxes also fails it.

## Layout

```
site/
  build.mjs              renders the four pages into dist/, checks the budgets
  src/
    tokens.css           every colour on the site, and nothing else has one
    base.css             fonts, reset, type, page frame
    components.css       header, hero and film, results, savings, sections,
                         install page, footer
    template.mjs         both pages, rendered once per locale; the outlined
                         boxes of each install screenshot are the SHOTS table
    showcase.json        the recorded runs: prompts, timings, results (generated)
    i18n/*.json          copy; scenes.* names each run, installPage drives /install/
    agent-install.md     /install.md: install steps for an AI agent
    js/film.js           the film: desktop, camera, pointer, result windows
    js/main.js           run viewer, savings, copy and share, theme, nav state
  assets/
    fonts/               Golos Text (variable) and JetBrains Mono 400 subsets
    brand/               the mark, the squirrel, the film's wallpaper, the social
                         card — made from the repo's art (brand/README.txt)
    showcase/            the recording pipeline (below) and media/, its output
    install/             the install page's screenshots (WebP, 1500 px wide)
    demo/                the stub gateway and config the install shots use
  tools/
    contrast.mjs         WCAG over every token pair
    i18n-check.mjs       locale key parity
    audit.mjs            widths, both locales, no-JS, reduced motion, keyboard
    perf.mjs             LCP, CLS and bytes under Fast 3G
  dist/                  the built site — this is what gets deployed
  deploy/                the nginx snippet the deploy includes, generated too
```

## The film and the showcase runs

Everything the film and the results section show is a real Kvist run: the
request is the one typed, the steps and the answer are the run's own, the file
is what it left in the folder. The request is typed key by key at a person's
pace, with one slip put right, and shown at that pace. The film is a guided
tour: up to six key moments picked from the run's own journal, each shown
slowly with a fast-forward between, the pointer leading to each and its
description listed under the headline with the run's real time. Added on top
are the pointer and the caption, which keeps the real clock and says how much
faster each part is shown. Only clean runs are used: the request arrived intact,
the turn ended with a good result, nothing was left for the person to answer,
and at most two slips the run corrected itself (shell syntax the sandbox
refused, a check that exited nonzero). A run that is not clean is recorded
again from a fresh folder, never edited.

Each run records in its own private X server with `kitty`, in Kvist Glass or
Kvist Space, against a config made for recording: a model key and nothing else,
so no name, memory or history of a real person reaches the screen.

Record **one run at a time**. Kitty draws in software there, and with other
recordings beside it the interface redraws every few hundred milliseconds: the
request then appears in chunks of three or four letters though the keys go in
one by one, and the work jerks. The runs on the site were recorded in parallel,
so their typing was retaken on a quiet machine with `retype.py`: the same
request, typed at the same rhythm into the same interface, in a fresh copy of
the same folder, stopped before Enter. The clip shows that typing and joins the
run's own recording at Enter.

```fish
# once: a config with only a model key (the first-run setup writes it)
env KVIST_CONFIG_DIR=/tmp/kvist-rec-config kvist --setup

# a private screen per run
Xvfb :97 -screen 0 1920x1200x24 -nolisten tcp &

# record until clean (fresh workspace and .venv each attempt, at most 4)
cd assets/showcase
env KVIST_CONFIG_DIR=/tmp/kvist-rec-config SHOWCASE_WORK=/tmp/demo \
    python3 retry.py 97 glass petal-q3 en-deck

# check one by hand: every action, the answer, the cost
python3 review.py /tmp/demo/Documents/petal-q3

# clips, posters, result pictures and src/showcase.json
python3 build.py runs.json
```

| file | what it does |
|------|--------------|
| `fixtures.py` | the starting folders: meeting notes, twelve sales exports, eleven scanned papers, a note about a cafe |
| `prompts.json` | the requests, word for word, in both languages; the run viewer offers them to copy |
| `record.py` | starts Kvist in kitty on the given display, types the request key by key through kitty's remote-control socket (a typist's rhythm, one slip corrected), waits for the turn's end in the session journal, records with ffmpeg |
| `retry.py` | runs `record.py` until a run passes (`BENIGN` and `MAX_STUMBLES` say what a slip is) |
| `retype.py` | retakes a clean run's typing on a quiet machine into `typing.mp4`, which `build.py` uses up to Enter |
| `review.py` | lists the run's actions from `.kvist/sessions/*.events.jsonl`, with the cost |
| `build.py` | cuts the clip (typing as it was, the run squeezed to 7 s, a hold on the answer) and a longer one for the viewer, renders the result (slides and sheets through LibreOffice, the page through Chrome) |

`runs.json` lists runs per locale; each replaces the scene with its id and the others stay, in the film's order (deck, report, papers, landing):
`{"en": [{"id": "deck", "folder": "petal-q3", "ws": "<workspace>", "out": "<recording>"}, …]}`.
A papers run also names the folder it sorted into (`root`) and its table
(`table`). Where the pointer clicks is a fraction of the recorded screen per
interface (`POINTS` in `build.py`); a run can override it with `points`.

The film reads its timings from the clip itself (`typeAt`, `enterAt`,
`doneAt`): the pointer clicks into the field when the recording starts typing,
not when a timer guesses it does.

## Changing the palette

Everything is in `src/tokens.css`: a dark block, a light block over it, and the
parts that do not follow the theme (the film's desktop, the paper result
windows, the terminal command rows). Nothing else on the site — not a
component, not the film, not the SVG pointer — names a colour. After any edit:

```fish
node tools/contrast.mjs
```

It prints every token pair that carries text, in both themes, and exits
non-zero below 4.5:1.
It runs again inside `node build.mjs`.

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
node tools/audit.mjs   # widths, both locales, no-JS, reduced motion, theme, keyboard
node tools/perf.mjs    # LCP, CLS, transferred bytes under Fast 3G
npx html-validate dist/index.html dist/ru/index.html \
                  dist/install/index.html dist/ru/install/index.html
```

Both use the system Chrome when one is installed rather than downloading a
second copy.

## Deploying

`dist/` is the document root. Nothing is generated at request time, so any
static host serves it.

Git keeps each clip once, as H.264 MP4. The build encodes a VP9 WebM next to
every MP4 that has none (the Firefox family, Waterfox above all, plays only
that), so the machine that builds for a deploy needs ffmpeg; the first build
after a clone spends some minutes on it. Without ffmpeg the page offers MP4
alone. The raw recordings (40–520 MB each) and the run folders stay with
whoever recorded them; everything else needed to record again is here.

`deploy/security-headers.conf` is written by the build. It carries the CSP, HSTS
and the rest, and it is generated rather than kept here because the policy names
the digest of the inline script in `<head>` — a hand-copied digest goes stale
the first time that script is edited. On nginx, include it in every `location`
that sets a header of its own: `add_header` does not inherit into a block that
adds headers, so a `location` with a `Cache-Control` line and no `include`
silently ships no CSP.

Nothing is content-hashed, so HTML should stay fresh (`max-age=0,
must-revalidate`) while assets revalidate. The `location` for HTML must also
match `index.html`. Fonts can be cached as immutable. The clips need range
requests, which nginx answers by default.

Behind a CDN, keep HTML minifiers and script deferral (Cloudflare's Rocket
Loader and the like) off: the inline script has to run before the first paint.
If the origin only accepts the CDN, test the proxy's address
(`$realip_remote_addr` on nginx), not the visitor's one that `real_ip` puts
into `$remote_addr`, or the allow list refuses everyone.

## Things worth knowing before editing

- Widths are stated in `em`, never `ch`. A `ch` resolves against whichever font
  is active, so it measures one thing before the webfont arrives and another
  after — which reflows paragraphs under the reader.
- The film's desktop is 1600×1000 of its own pixels; `film.js` scales it to the
  view (cover, so a portrait phone crops it) and the camera is one transform on
  it. Result previews are sized in `cqw`, so the same markup fills a window in
  the film and a card in the results.
- The film's sound (`js/sound.js`) is synthesised with Web Audio, nothing is
  downloaded: a rising pick-pick-PICK when the camera goes somewhere new, a soft
  pick on a click, a quiet looping tune while the run works and a chord at the
  end. It is off until the reader turns it on with the speaker under the film.
- The film pauses when it is off screen or the tab is hidden, and does not
  play at all under reduced motion: the poster and the result stay, the tabs
  switch them.
- The page is complete without JavaScript: the results, the prompts, the
  savings at their defaults and the install commands are in the HTML; the
  film's view shows the first poster and the "watch" links go to the video file.
