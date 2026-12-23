# Kvist Cloud on a phone (`/m`)

*(Русская версия: [README.ru.md](README.ru.md))*

The phone page of Kvist Cloud: a chat with the agent, built for what the cloud sells (hours, a machine that sleeps and wakes,
projects, a model key) rather than for a generic assistant. Black, and surfaces told apart by tone alone, as the phone's own apps are drawn: no
outlines, no glass, no gradients, the system typeface (the agent's words in Golos Text); colour appears only for states (working, done, failed). Plain files, no bundler: `cloud/frontend/build.mjs` copies this folder to `dist/mobile` and
the server serves it at `/m`, `/m/s/<session id>` and `/m/p/<project id>` (one page for all of them).

Behind the start screen, and never under text that is read, is the night sky ([`js/stars.js`](js/stars.js)): stars all around the phone in 3D, drawn at the screen's own
pixel density. The phone is a window into it: turning the phone looks around the sky (the gyroscope; iOS asks once, on the
first touch, and the iOS app grants it to the cloud's own page), and the near stars drift slowly past the far ones. Without a
gyroscope the view turns by itself, very slowly. The pointer (a mouse, or a finger while it touches) reaches in too: the eye
moves a little after it, so near stars slide against far ones, the stars around it part and brighten, and a click or a tap
sends a wave through them; under reduced motion the sky stands still. The graphics chip draws it, so it keeps up with a screen of 120 Hz or 240 Hz; where it is
not shown it does not run, and on a device too slow for it it stands still.

It runs in any phone browser (and can be added to the home screen), and inside the Android and iOS apps
([`frontends/cloud-android`](../../frontends/cloud-android), [`frontends/cloud-ios`](../../frontends/cloud-ios)), which add the
operating system's own payment sheets.

## Screens

* **Start** (`/m/`): what the agent is for, the project it will work in, what is still to set up (plan, model key, project) or four
  things to ask it. The composer is docked at the bottom, never floating over the conversation. A message is in the
  conversation the moment it is sent, before the server has it, and flies there from the box in one unbroken movement (460 ms,
  [`js/flight.js`](js/flight.js)); with the first one the start screen's words drift away. Nothing blocks touches, and it is off under
  reduced motion. A message the server refuses goes back into the box.
  The heading in the middle speaks while the box is empty ([`js/hints.js`](js/hints.js), the same file as the workspace's,
  where it is the field's placeholder; the box at the bottom keeps its own words): its words are erased and a line is typed out letter by
  letter, wrapping to two rows at most (the room for both is kept, so nothing moves), stays (the first one and every line about now for 2–3 minutes, others sometimes only 15–25 s, never three
  short ones in a row), and is erased in quick bursts before the next. Lines about now come every other time while they
  hold: the hour, the weekday, dates of the year, the person's tasks, the trial's last day, a year with Kvist, a first
  visit or a return after a week; three lines to each, each said once a visit. A line that does not fit is skipped. A touch or a key in the field stops it with the whole line standing; a hidden page stops it, and coming
  back types a new line. Under reduced motion lines change whole.
* **Session** (`/m/s/<id>`): your messages, the agent's answers as flat Markdown, and its work folded into one line per turn
  ("Worked for 2 min · 6 steps") that opens into the steps. What the agent asks ([`js/questions.js`](js/questions.js)) is a
  sheet grown out of the bottom edge: its own question as rows over the field, which takes an answer in the person's words, an approval
  in the field's place. Answered, a question stays as two lines of the conversation. What was asked in another session comes as a notice
  over the bar; an approval opens from it into a sheet with the command and the two answers. The round button is *send*, and *pause* while the agent works and the box is empty.
  The answers are Markdown as GitHub draws it ([`js/web/markdown.js`](js/web/markdown.js), the workspace's renderer): headings,
  nested lists with task boxes, quotes and alerts, tables, code with a copy button, formulas (KaTeX, the workspace's copy,
  loaded only once an answer holds one, [`js/math.js`](js/math.js)). A wide table scrolls sideways in its frame with its first
  column pinned and shades at the edges that hide more ([`js/tables.js`](js/tables.js)); it stays where it was scrolled while
  the answer is still being written. They are set in Golos Text (tall lowercase letters, drawn for Cyrillic), code in
  JetBrains Mono; both under the SIL OFL 1.1 ([`fonts/`](fonts)).
* **First path.** The start screen is one question ("What can I do for you?", still, until the second visit of this browser), a row of four occupations and three first tasks as plain lines ([`js/starters.js`](js/starters.js), the same file as the workspace's, a test holds them together). A line puts its words in the box and selects the `[bracketed]` part; a line about a picture opens the photo picker too. Nothing opens by itself after the terms: the trial starts with them on the server. The model, the depth and the folder are hidden until the person chose one (`key.builtin_default`, two or more projects).
* **Documents.** The plus menu has a third item, *File* (Excel, Word, PDF, CSV, text; no folders on a phone). Each file is sent at once, one request, to `POST /api/projects/{id}/files` (`default` before there is a project of the person's own) and named in the message by the path the server answers with (`files: [...]`, [`js/attachments.js`](js/attachments.js), [`js/uploads.js`](js/uploads.js)). Three go at a time. A file refused for itself (its kind, size or name) is dropped with the reason; one that a lost network or a computer still being made stopped stays, marked, and goes by itself when the phone is back, or with a tap. What is chosen and not sent survives a reload, as the typed words do ([`js/held.js`](js/held.js)).
* **When the time runs out** under a task, one sheet opens by itself for that pause ([`timeUpSheet`](js/sheets/billing.js)): what the trial did, the one plan to take, the way to pay. Time is told as work, not wallet: "about 9 h of work" (wallet seconds over the model's rate, [`js/format.js`](js/format.js)).
* **Back from paying.** A browser goes to the payment page in the same tab (phones block a tab opened after a network answer); the apps open the system browser. What was being bought is remembered ([`js/paying.js`](js/paying.js)); on the way back the page says that it is checking, and says "paid" only when the account really holds the purchase.
* **Drawer**: chats by day (by project once there are two), and the account strip with the work left.
* **Sheets**: account (work left, language, legal), **Advanced** ([`js/sheets/advanced.js`](js/sheets/advanced.js): model, depth, folders, own model key, keys for your programs ([`js/sheets/sdkkeys.js`](js/sheets/sdkkeys.js), shown once with a copy button), GitHub, the machine), plans, paying, the model list (the built-in models with what the time left buys on each, those a country locks, then own connections), new project.

## Paying with the phone's wallet

The page never holds a card. In the apps it asks the server for a checkout (`POST /api/wallet/checkout`), the server names the price
and builds the sheet's request, the app opens Google Pay or Apple Pay with it and returns a token, the page sends the token to the
server (`POST /api/wallet/pay`), the server charges it through Stripe and credits only what Stripe confirms
([`wallet.py`](../backend/kvist_cloud/wallet.py)). In a plain browser there is no wallet and the other ways to pay (Platega) show.

The apps give the page `window.KvistHost` ([`js/native.js`](js/native.js) is the one place that uses it):

| Call | Arguments | Answer |
| --- | --- | --- |
| `wallets` | | `["google_pay"]` or `["apple_pay"]` or `[]` |
| `pay` | `{wallet, request, environment}` | `{token}` or `{cancelled: true}` or `{error}` |
| `payDone` | `{wallet, ok}` | nothing (Apple's sheet waits for it; Google's closes by itself) |
| `signIn` | `{provider}`: `google` or `github` | `{started: true}` once the app has taken the sign-in over (the system browser signs in, the app reloads the page signed in); `null`: the page signs in the ordinary way |
| `appleSignIn` | `{nonce}` (the server's) | `{identityToken, authorizationCode, name}` or `{cancelled: true}` or `{error}`; iOS only |
| `open` `copy` `share` `haptic` | `{url}` `{text}` `{text}` `{kind}` | nothing |

Besides `platform`, the host sets `store: true` in the Google Play and App Store builds. Then the page sells nothing and points
nowhere to buy: no plans, prices or buy buttons, and the banners only say what the account lacks (Apple's 3.1.3(f) for a free
companion of a paid web service; Google Play's payments policy for an app without Play Billing). Hours bought on the site work as
everywhere. A browser and the sideloaded apps from the GitHub release sell as before.

## Deleting the account

The app stores want it inside the app, so it is at the bottom of the account sheet, asked twice. The server
([`account.py`](../backend/kvist_cloud/account.py)) signs the person out everywhere, puts the machine to sleep and stops the plan
from renewing; the account itself is erased 90 days later (the law asks for the wait). Signing in again before then cancels it,
and the page says so once. Payment records stay, as the privacy policy says.

## In an IDE panel

The VS Code and JetBrains side panel switches between "Cloud" and "Local" at the top (the switch and its motion are in
[`frontends/ide/vscode/webview/cloud.tsx`](../../frontends/ide/vscode/webview/cloud.tsx), a three-beat curve of 50, 75 and 30 ms).
The IDE embeds the same page. The composer keeps its model and reasoning controls visible while typing.

A frame has no `KvistHost`; the panel around it is the host, with the same calls over `postMessage` (`{kvistCloud: {id, name, args}}` up,
`{kvistCloudReply: {id, result}}` back). It answers `signIn`, `open` and `copy`, and anything else with `null`. Signing in: GitHub's page
refuses frames, so the plugin opens `/auth/app/start?nonce=N&port=P` in the system browser, the cloud hands the code to the plugin's
listener at `http://127.0.0.1:P/signed-in` (RFC 8252), and the frame trades the code and N for its cookie. That is a separate
`kc_ide_session`, `SameSite=None; Secure; Partitioned`, because a Lax cookie never reaches a cross-site frame. Other sites get nothing
from it: it is keyed to the IDE's top-level page, the API wants `X-Kvist-Client`, and the WebSocket checks Origin. Only `/m` may be framed,
and only by `vscode-webview:`, `vscode-file:` and `file:` (the JCEF page); the rest of the site stays `frame-ancestors 'none'`.
The cloud's address is `kvist.cloudUrl` in VS Code and `-Dkvist.cloud.url` / `KVIST_CLOUD_URL` in JetBrains; `https://cloud.kvist.site` by default.

## Tests

```bash
cd cloud/mobile && npm ci && npm test            # unit tests: Markdown, the event feed, rules, formats, translations

# The page in a real browser against a real server (tests/server.py: a real runner, the scripted Kvist, a fake Stripe):
cd cloud/frontend && npm ci && node build.mjs
cd ../mobile && npx playwright install chromium webkit
PYTHON=<python with cloud/backend and cloud/runner installed> WEBKIT=1 node tests/browser/run.mjs
```

`node tests/browser/impatient.mjs` (same variables) drives this page and the web workspace the way a hurried person on a bad
network does: pressing send twice, typing while a message is on its way, losing the link in the middle of an answer, going back
with a sheet open. A bug of that kind gets a probe there first, for both pages.

`KVIST_ONLY='<regex>'` runs some scenarios, `SHOTS=<dir>` keeps a screenshot of each. `PLAYWRIGHT_MODULE` and
`CHROMIUM_EXECUTABLE` point at an installed Playwright and browser. The scenarios drive the first run, a question from the agent,
pausing, buying a plan with each wallet, a declined card and a closed sheet, a plain browser, Russian, and every phone width from
320 to 430 px. The workflow [`cloud-mobile.yml`](../../.github/workflows/cloud-mobile.yml) runs these and the two apps' tests
and nothing else.
