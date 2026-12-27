# Kvist Cloud

*(Русская версия: [README.ru.md](README.ru.md))*

A subscription where every customer gets a cloud machine running Kvist. The customer pastes their
own model key, writes a task, and the agent does it on the machine. The machine sleeps between
tasks; the customer pays for the hours the agent works.

This folder is the MVP: the control server, the runner that lives on each machine, and the web
frontend. Everything runs on one computer; on a server each customer's machine is a KVM virtual machine made by
`backend/kvist_cloud/providers/libvirt.py` ([docs/DEPLOY.md](docs/DEPLOY.md)). The design is in
[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Run it locally

```bash
./cloud/scripts/dev.sh
```

Then open <http://127.0.0.1:8740>. The script creates `cloud/.venv`, builds the frontend, makes
local secrets once (in `cloud/.cloud-data/dev-secrets.env`, mode 0600, never printed), starts a
fake model on port 8799 and the server on port 8740.

* **Sign in:** without a configured GitHub app the button signs in the local user `dev`
  (`AUTH_DEV_LOGIN`, loopback only). For real sign-in, create a GitHub OAuth App with callback URL
  `http://127.0.0.1:8740/auth/github/callback` and put `GITHUB_CLIENT_ID` and `GITHUB_CLIENT_SECRET`
  in `cloud/.env`. If using another `PORT`, use that port in the callback URL. Never commit the secret.
  For a deployed server use `<PUBLIC_URL>/auth/github/callback` and HTTPS. A real GitHub account
  can start a trial only once and strictly after one calendar month.
* **Card:** billing is off unless `cloud/.env` says `BILLING_ENABLED=true` (see Payments below). Off, the
  payment step is a stub: press "Skip (dev)". Nothing else to pass: no flags, no variables.
* **Model:** pick "Other", base URL `http://127.0.0.1:8799/v1`, model `fake-model`, any key of
  8+ characters. The fake model plays a short script through the **real Kvist core**: it writes
  `CLOUD_NOTES.md`, reads it back and answers. Nothing leaves the computer.
* **Admin:** <http://127.0.0.1:8740/admin> is the admin panel: people (plans, hours, admin rights, stopping a machine, bans), funnel conversion and open disputes.

Without the core installed, `dev.sh` uses a scripted stand-in for Kvist by itself
(`runner/tests/fake_kvist.py`); `--fake-kvist` forces it, for working on the UI without the core.

The real core runs from the repository's own `.venv` (`python -m kernel`). If it is missing:

```bash
python3 -m venv .venv && .venv/bin/python -m pip install -r requirements.txt
```

Needs Python 3.11+, Node 20+, git. `systemd-run --user` is used for the machine's CPU and
memory limits when it works; without it the runner logs a warning and runs without them.

### The trying stand

```bash
./cloud/scripts/stand.sh          # go on with the stand's account
./cloud/scripts/stand.sh --fresh  # begin as a new person; the vendors' keys are kept
```

The whole way of a customer at <http://127.0.0.1:8750> (phone page: `/m/`): sign-in, plans, payment, a task on a built-in model.
Paste an OpenRouter key at `/admin` (Model vendors), or a vendor's own: the models are real and **spend real money there**. Only
Platega is a stand-in, with its own page and a "Pay" button. Paying by SBP marks the account as Russian, which closes Claude for
it; crypto does not. It never reads `cloud/.env`, keeps its data in `cloud/.cloud-data/stand` and runs on loopback only.

From December 20 to January 8 the start pages snow and greet, and a holiday line stands first among the starters
(`mobile/js/season.js`, `web.is_new_year`). It turns itself off.

## Layout

```
backend/kvist_cloud/   the control server (FastAPI, SQLAlchemy 2, Alembic)
  main.py              app assembly          config.py   settings, from the environment only
  auth.py              GitHub OAuth, cookies secrets.py  Fernet vault, log scrubbing
  keys.py              model keys, key check machines.py machines, background creation, idle sleep
  gateway.py           runners' WebSocket    tasks.py    tasks API, status from Kvist's events
  events.py            live fan-out          ledger.py   append-only hours ledger, feed, disputes
  limits.py            queue, hours running out          billing.py  Platega callbacks (off by default)
  wallet.py            Apple Pay / Google Pay via Stripe (off by default)
  freedompay.py        Freedom Pay's hosted page, signed callbacks (off by default)
  funnel.py            funnel steps, conversion          exports.py  archive export
  web.py               the built frontend, CSP, gzip     providers/  base, local, libvirt, remote
backend/migrations/    Alembic; the ledger's no-UPDATE/no-DELETE triggers live here
runner/kvist_runner/   the process on a machine: WebSocket, heartbeat, one Kvist per task
frontend/              vanilla JS + esbuild; build.mjs checks locales, contrast and budgets
workspace/             the workspace window (a copy of Kvist Pixel) on the cloud: served at /workspace/ (old /pixel/ links redirect there), see workspace/README.md
mobile/                the phone page, served at /m (and inside the Android and iOS apps in ../frontends/cloud-android, cloud-ios): see mobile/README.md
scripts/dev.sh         the one-command local run    scripts/fake_model.py  the fake model
scripts/deploy.sh, activate_release.sh, activate_frontend.sh, smoke_prod.sh, gen-secrets.sh, rotate_master_key.sh   shipping, see docs/DEPLOY.md
scripts/backup*.sh, restore.sh, setup_backup_host.sh   backups, see docs/BACKUP.md
deploy/systemd, deploy/nginx   the service, the proxy and the backup timers
```

## Configuration

Environment variables only. The required ones:

| Variable | Meaning |
| --- | --- |
| `KVIST_CLOUD_SESSION_SECRET` | signs session cookies, 32+ characters |
| `KVIST_CLOUD_MASTER_KEY` | Fernet key(s) for model keys at rest; comma-separated to rotate, the first encrypts |
| `PUBLIC_URL` | the server's own address (`https://…` turns on secure cookies) |

Optional: `DATABASE_URL` (default SQLite in `KVIST_CLOUD_DATA_DIR`), `GITHUB_CLIENT_ID` /
`GITHUB_CLIENT_SECRET`, `BILLING_ENABLED` with the `PLATEGA_*` variables below;
`MACHINE_PROVIDER` (`local`), `KVIST_COMMAND`, `RUNNER_COMMAND`, `HEARTBEAT_SECONDS` (15),
`HEARTBEAT_MAX_GAP_SECONDS` (45), `MACHINE_IDLE_SLEEP_SECONDS` (900), `PROVIDER_OUTAGE_SECONDS`
(300), `HOURS_GRACE_SECONDS` (300), `ADMIN_GITHUB_LOGINS`, and the dev-only `AUTH_DEV_LOGIN`,
`ALLOW_LOCAL_ENDPOINTS` (both refused unless `PUBLIC_URL` is loopback).

### Payments (Platega)

Variables are read from the process environment and, below it, from `cloud/.env` (or the file named by
`KVIST_CLOUD_ENV_FILE`). Copy `cloud/env.example` to `cloud/.env`, fill it in and keep it out of git:
`.env` is in `.gitignore`. A real environment variable wins over the file.

| Variable | Meaning |
| --- | --- |
| `BILLING_ENABLED` | `true` turns payments on; then everything below except the optional ones is required |
| `PLATEGA_MERCHANT_ID` | the merchant UUID (`X-MerchantId`, Platega cabinet: Settings) |
| `PLATEGA_SECRET` | the API key (`X-Secret`); server-side only |
| `PLATEGA_PRICE_START` / `_PRO` / `_MAX` / `_HOURS` / `_REMOTE` | what each purchase costs, e.g. `1500.00`; `_REMOTE` is the price of a whole year |
| `PLATEGA_CURRENCY` | optional, default `RUB` |
| `PLATEGA_PAYMENT_METHODS` | optional, comma-separated, in the order the picker shows them; default `2,11,12,13` (SBP, cards, international, crypto); also `3` ERIP, `14` Sberpay |
| `PLATEGA_BASE_URL` | optional, default `https://app.platega.io` |

The callback URL (cabinet: Settings → Callback URLs) is `<PUBLIC_URL>/billing/platega/callback`; it must
be public HTTPS.

**What the backend trusts.** Platega signs nothing: a callback carries only the two static headers. So the
server treats it as a doorbell. It checks the headers (constant-time), reads *only* the transaction id from
the body, and asks Platega itself (`GET /transaction/{id}` with our credentials) for the status, amount and
currency. A plan or hours are granted only if that record belongs to a `billing_checkouts` row our server
created for a signed-in user, `status` is `CONFIRMED`, and amount, currency and payload match the row
exactly. The amounts come from the server's own settings; the browser sends only a plan name and is never
trusted for a price, a return address or a user. Processing is idempotent (a checkout is paid once, in any
order of duplicates), a payment that cannot be applied or does not match is held as `mismatch` /
`needs_review` with a log line instead of crediting, and `CANCELED` / `CHARGEBACKED` (re-checked at Platega)
take back hours or end the plan. If a callback never arrives, the page's "check my payment" call
(`POST /api/billing/sync`) and a five-minute background pass look the payment up the same way.

Things that follow from Platega's model, not choices:

- Payments are one-off. A plan lasts 30 days and does **not** renew by itself; the person pays again
  (the Renew button appears in the last 3 days, and the next month starts when this one ends).
- The trial is free and needs no card (Platega has no card verification). It is limited to one per
  account, to GitHub accounts older than a month. Paying replaces a running trial.
- `PARTIALLY_REFUNDED` and `DISPUTED` callbacks cannot be verified through the status endpoint, so they
  change nothing; handle them by hand in the Platega cabinet and in the ledger.
- Prices are charged in `PLATEGA_CURRENCY`; the dollar figures in the plan table are only the catalogue.

### Photos in messages

A message may carry photos (the `kvist-image-goal` envelope of `docs/vision.md`, the same one the other interfaces use). A crafted
picture is an attack on a parser, and the control server holds every customer's secrets, so it never decodes pixels:
[`images.py`](backend/kvist_cloud/images.py) reads the *structure* of a PNG or JPEG, checks every length and checksum, inflates a
PNG's data in bounded pieces to the exact size its header promises (a bomb is refused, never held), drops text, EXIF, ICC profiles,
animation and whatever follows the end of the file (a polyglot loses its second life), and writes the picture again. Only PNG and
JPEG, decided by the bytes, never by the declared type; at most 8 photos, 5 MB each, 20 MB together, 25 megapixels. The envelope is
recognised by the core's own rule (JSON, any spacing, any key order), so another spelling of it is no way around the check. The
history keeps the photos' names, not pixels (the first message's photos wait in `tasks.start_envelope`). The page also shrinks every
photo to a JPEG of at most 2048 px before sending, which bakes in the camera's turn and removes the metadata at the source; the
server does not trust that. Kvist's core on the machine still decodes the rewritten file with its own library: that is the
customer's own machine, and the file it meets is plainer than what came in.

### Finik QR (KGS)

Enable alongside Platega for the website and mobile page. For a Kyrgyz individual entrepreneur, [open the account](https://www.finik.kg/onboarding/)
and use [Keys → Generate key → WEB](https://www.finik.kg/en/documentation/web-sdk/reference/).
Upload only the public RSA key. Keep the private PEM (at least 2048 bits, literal \n between lines), API key and account ID
in server secrets. Set the FINIK_* prices in env.example in som, then FINIK_ENABLED=true. The search pack is optional.
International Visa acceptance needs separate approval.

Use FINIK_BETA=true with beta credentials on an isolated test database only. Simulated payments grant real access there.
Check that PUBLIC_URL is the external HTTPS origin and POST /billing/finik/result reaches the server with signature and
x-api-* headers intact. Test /api/finik/checkout on web and mobile, verify that the signed event includes data.accountId,
fields.paymentId and transactionId, and replay the event to confirm one grant. Redirects never grant access.
Missing account details are rejected. Reconcile missing events and refunds in the merchant dashboard.
Use separate production credentials and FINIK_BETA=false for live payments.

### Freedom Pay (freedompay.kg)

Freedom Pay's **hosted payment page**, the Merchant API of [docs.freedompay.kz](https://docs.freedompay.kz) (the `.kg` host serves
Kyrgyzstan). Off unless `FREEDOMPAY_ENABLED=true` (variables in `env.example`; the merchant id and the payment secret key are in its
personal account). The phone page shows it under "pay another way"; the person pays in the system browser, where Freedom Pay shows its
cards and, where the merchant has them connected, **Apple Pay and Google Pay**. Its documentation describes no way to hand a wallet
token to a merchant's server except the PCI DSS Gateway API, whose wallet-token request is not in what we could read: so the apps'
own wallet sheets (below) stay on Stripe, and ask Freedom Pay's manager whether they are meant to be used with it.

The rule is Platega's, with a stronger doorbell: a purchase is a `BillingCheckout` row the server made (`POST /api/freedompay/checkout`,
price from `FREEDOMPAY_PRICE_*`); the callback `POST /billing/freedompay/result` carries an MD5 signature over the script name, the sorted
values and the secret key, and is credited only if the signature is right and the order, payment id, amount and currency are the row's;
answered `ok` either way. A callback that never came is made up for by `get_status3.php` when the person comes back
(`POST /api/billing/sync`). Not built: refunds and chargebacks (do them in the cabinet and in the ledger by hand), and a background sweep.
Tests use `backend/tests/freedompay_fake.py`, built from the docs: they cannot verify the account's settings, the callback URL
(`<PUBLIC_URL>/billing/freedompay/result`, give it to the manager) or which currency a Kyrgyz merchant may charge.

### Apple Pay and Google Pay (Stripe)

The phone apps open the operating system's own payment sheet; the money goes through Stripe, because a wallet's token can only
be charged by a processor that accepts it (Platega's documentation shows no such method). Off unless `WALLET_ENABLED=true`
(variables in `env.example`); Platega stays for everything else. Prices default to the plan table in USD (`WALLET_PRICE_*`).

1. Stripe dashboard: the API keys (`STRIPE_SECRET_KEY`, `STRIPE_PUBLISHABLE_KEY`; a test and a live key must not be mixed), and a
   webhook endpoint `<PUBLIC_URL>/billing/stripe/webhook` for `payment_intent.succeeded`, `charge.refunded` and
   `charge.dispute.created` (its signing secret is `STRIPE_WEBHOOK_SECRET`).
2. Google Pay needs nothing for `TEST`; for production see `frontends/cloud-android/README.md`. Apple Pay needs a Merchant ID and its
   certificate uploaded to Stripe: `frontends/cloud-ios/README.md`.

**What the backend trusts.** The same rule as for Platega, with a stronger doorbell. A purchase exists only as a `BillingCheckout`
row the server made (`POST /api/wallet/checkout`, the price is the server's); the phone returns a wallet token
(`POST /api/wallet/pay`), the server turns it into a Stripe token (Google's already is one; Apple's goes to `POST /v1/tokens`),
creates and confirms a PaymentIntent with an idempotency key made from the checkout, and credits only if Stripe's own answer
says `succeeded` for exactly that amount, currency and checkout token. Stripe's webhook is signed, and is still only used to look
at the PaymentIntent again (an app closed after paying is credited that way); a full refund or a dispute takes the purchase back.
A card that wants its bank's extra step cannot do it in a wallet sheet: the PaymentIntent is cancelled and the person is told to
pay another way.

Not verified against Stripe itself (no keys here; tests use `backend/tests/stripe_fake.py`): that Stripe accepts an Apple Pay token
at `POST /v1/tokens` with `pk_token` the way its iOS library sends it, and the exact account behaviour of `allow_redirects=never`.
Run one test-mode payment from a phone before switching anything on.

### Sign in with Apple

The App Store asks for it next to GitHub ([`apple.py`](backend/kvist_cloud/apple.py)). The iOS app shows Apple's own sheet;
a browser gets Apple's page when a Services ID is set. An account made with Apple alone has no trial until a GitHub account
older than a month is connected (the account sheet's "Connect GitHub", in a browser); the paid plans can be bought straight
away without it. Deleting the account revokes Apple's token, as Apple requires.

Off unless `APPLE_SIGNIN_ENABLED=true`. In the developer account: turn on Sign in with Apple for the App ID `site.kvist.cloud`,
make a key with it ticked (`APPLE_KEY_ID`, the `.p8` file in `APPLE_PRIVATE_KEY_FILE`, readable by the server only), note the
`APPLE_TEAM_ID`; for the web, a Services ID (`APPLE_SERVICES_ID`) with `https://<cloud>/auth/apple/callback` as its return URL.

### Web search on the shared key

Kvist on customers' machines searches the web with the cloud's own Exa key (`EXA_API_KEY`), which never
leaves the server: a task gets its machine's search token and asks `POST /gateway/search`
(`backend/kvist_cloud/search.py`). Each account has 25 free searches in any 24 hours and 190 in any 7
days; past that it spends bought searches (a pack of 250 for $4.50, `plans.SEARCH_PACK_*`; they do not
expire). All accounts together stop at `SEARCH_DAILY_CAP` (2500 in any 24 hours), which no purchase lifts:
it is what the Exa balance can bear. When the free searches run out, the agent is told where to buy more
and the bell shows a notice with a button to the dashboard's search card. A customer who set a search key
of their own in Kvist (`/web-search-provider`) searches with it directly and spends nothing here.

The pack is sold where its price is set: `PLATEGA_PRICE_SEARCHES` and `FREEDOMPAY_PRICE_SEARCHES` (in their
currencies, optional: a server without them simply does not offer the pack there), `WALLET_PRICE_SEARCHES`
(defaults to $4.50). The dev stub sells it with `POST /api/billing/dev/buy-searches`. An admin gives or takes
back bought searches on a person's page in `/admin` (`POST /api/admin/users/{id}/searches`); the person gets
a notice when given some.

### Remote: the customer's own machine

A fourth plan for people who already have a computer: **$48 a year, paid once, no monthly charges**
(`PLATEGA_PRICE_REMOTE`, in your currency). The agent works there, not on a machine of ours, so no hours are
counted and no hour packs are sold. The cloud is the go-between: the customer's machine opens the
connection to us, and everything else (tasks, queue, the web workspace, history) works as for any plan.

How it connects: after paying, the dashboard's *Connect my machine* button makes the machine's row and
shows `runner.json` (`machine_id`, `gateway_url`, a token) **once**; the token is stored only as a hash.
The customer saves it on the computer with Kvist and runs `kvist-runner --config runner.json`, which dials
`/gateway/ws` like the runner on our machines. We never receive an ssh key or a password and never connect
out to an address a customer typed, which would turn the server into a scanner. Pressing the button again
issues a new token and drops the old connection, so a leaked config is cured by pressing it again. A
machine that is switched off shows as *offline* and is not given up on; tasks wait for it. The runner puts
no CPU or memory cap on the owner's own computer.

Not done yet: a way to install `kvist-runner` on someone else's computer (there is no published package),
and cleaning up a trial's machine of ours when the person moves to Remote (it is left alone and hidden).

Migration `0006` drops Paddle's tables (it only ever ran in sandbox) and the Paddle columns of
`subscriptions`; it cannot be reversed. Before enabling live billing, make a real test payment on your
merchant account: repository tests use a fake built from Platega's published API and cannot verify your
cabinet settings, the callback URL, or that Platega echoes `payload` in the status response (the check
tolerates its absence but rejects a different value).

Provider docs: [Platega API](https://docs.platega.io/),
[GitHub OAuth scopes](https://docs.github.com/en/apps/oauth-apps/building-oauth-apps/scopes-for-oauth-apps).

Trial eligibility uses GitHub's authenticated `created_at`, strictly older than one calendar month,
and a durable lifetime trial-use marker. Unknown ages fail closed until GitHub is reconnected.
Dev checkout/top-ups and synthetic renewals require `AUTH_DEV_LOGIN=true`, billing disabled, and a
loopback `PUBLIC_URL`. `MACHINE_PROVIDER=local` is restricted to loopback: it does **not** isolate
hostile tenants. `MACHINE_PROVIDER=libvirt` does: one KVM virtual machine per customer, with the network isolation
described in [docs/DEPLOY.md](docs/DEPLOY.md).

OAuth requests `read:user repo`. Existing users must reconnect GitHub and authorize `repo` (and any
organization access) to list and clone private repositories. OAuth's `repo` scope is broad; the token
is encrypted at rest, used in a GitHub-scoped Git header for cloning, and never written to the remote
URL or the agent environment. Repository inputs accept GitHub HTTPS URLs only (local file URLs are
a development-only exception). Authenticated fetch/push from the agent is not provided by this clone
integration; existing archive export remains available.

### Updates in place

A customer's machine is a thin layer over the disk image it was created from, so it would keep the Kvist it was
born with. Instead the server brings it up to the wheels in `WHEELS_DIR` (default `/opt/kvist-cloud/wheels`;
`UPDATE_IDLE_SECONDS`, default 1800) without a new image (`backend/kvist_cloud/updates.py`, `runner/kvist_runner/release.py`):

- A machine nobody has touched for 30 minutes (a sleeping one is woken, two per 30 s at most) is told to stage the
  release: the runner downloads the two wheels with its own token, checks their checksums, unpacks them into
  `releases/<id>/site` beside the running code and checks that Kvist and the runner import from there.
- Staging never touches a running task. Someone who comes back meanwhile works on the old Kvist.
- When staging is done the runner stops every running Kvist (killed after 5 s; the session is on disk), points
  `current-release` at the new release and restarts itself. Each stopped task reports `core_updated`, and the server
  continues it in the same session on the new Kvist as soon as the runner says hello again.
- Only the server decides that a machine is "updating", and only in answer to an `update` it sent; a runner's
  unasked `update_ready` or `core_updated` is ignored or becomes a plain pause. The page can read `updating`
  from `GET /api/machines`; no route sets it.
- It costs the customer nothing: hours are billed only for the intervals a running task's heartbeat names, and a
  task being switched is `starting`, not `running`. Out of hours, a switched task is paused, never resumed.
- Only the two wheels are replaced. A release that needs a dependency the image lacks fails its import check
  and is not switched on; that needs a new image (`scripts/deploy.sh` builds one when the wheels change).

## Checks

```bash
cd cloud/backend  && ../.venv/bin/python -m pytest && ../.venv/bin/ruff check .
cd cloud/runner   && ../.venv/bin/python -m pytest && ../.venv/bin/ruff check .
cd cloud/frontend && npm test && npm run build
node --test "cloud/workspace/tests/*.test.mjs"      # the pixel window's page logic
./cloud/frontend/tools/lighthouse.sh          # against a running dev.sh; METHOD=simulate for Lighthouse's model
```

`backend/tests/test_e2e_local.py` is the end-to-end test: a real server on a real port, the local
provider with a real runner, the funnel walked over HTTP, the task streamed over the browser's
WebSocket, the charge and the funnel checked. Its `real_core` variant does the same through the
real Kvist core; deselect it with `-m "not real_core"` when the core's environment is missing.

## Licence

GNU AGPL v3 or later, see [LICENSE](LICENSE) and [LICENSE-NOTIFY.md](LICENSE-NOTIFY.md).
The account pages use Golos Text on desktop and Kvist Mono on smaller screens. Both fonts are
under the SIL OFL, see `workspace/fonts/OFL-golostext.txt` and `frontend/src/fonts/OFL.txt`.

## Google sign-in and outgoing messages

Set the optional server variables in [env.example](env.example). Register a Google web OAuth client with
`<PUBLIC_URL>/auth/google/callback`, set `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET`, and enable the Gmail API
for sending. Google sign-in uses the verified profile. Gmail asks separately for `gmail.send`,
`gmail.readonly` (the person may withhold it) and offline access. With reading allowed, tasks get read-only `gmail`
tools (`kernel/cloud_mail_mcp.py`) that go through this server; a chat that has read mail cannot send automatically.
The encrypted refresh token stays on the server. Disconnecting Gmail or deleting the account deletes the saved token,
turns off its routes and revokes the grant at Google (kept while another account sends from the same address).
You can also revoke access in your Google account.

Starting a Google preview grants 20 minutes of agent work for 3 days, once per Google identity. Link a GitHub
account strictly older than one calendar month in Settings. If its trial is unused, an active preview grows to
5 hours over 7 days from the original start, preserving usage. After expiry, start the GitHub trial separately.
An identity fingerprint remains after deletion to prevent another preview.

For Telegram, enable Business mode in BotFather. Set `TELEGRAM_BOT_NAME`, `TELEGRAM_BOT_TOKEN` and a random
`TELEGRAM_WEBHOOK_SECRET`. Register `<PUBLIC_URL>/hooks/telegram` with setWebhook, passing that secret as
`secret_token` and requesting `message`, `business_connection` and `business_message` updates (register again if it was done without `message`, or the personal chat stays silent). Open the bot, press Start,
connect it in Telegram Business with reply permission, then paste its single-use code within 10 minutes.
After pairing, refresh the page when a contact writes. The server stores contact IDs, names and timestamps
for the recipient list. Only private chats with an incoming message in the previous 24 hours are eligible.

The same bot is the person's own chat with Kvist (`telegram_chat.py`), with no need for Business: Settings → Telegram →
Connect gives a one-time link for 15 minutes. Tasks can be given there; their answers and the errands' reports come
there. `/new` begins a task, a reply to one of the bot's messages goes on with its task, `/stop` disconnects.

Errands (`errands.py`) are work on a schedule. The person asks for one in a chat and the server keeps the schedule: when
it is due, it wakes the machine and starts Kvist in the errand's own chat. Times follow the person's time zone; the
plan's hours are spent as usual. Without hours a run is skipped; after three failures in a row the errand is paused.

In the browser, open Settings → Automatic sending (`/connections`), choose a dedicated Kvist chat and confirm
one recipient. Each new completed answer goes there automatically until stopped. The server sends plain text,
without attachments or tool output. It does not monitor inboxes or generate replies to incoming messages.
Check the latest status on the connections page. Ambiguous failures are not retried to avoid duplicates.
