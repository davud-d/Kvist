import assert from "node:assert/strict";
import { test } from "node:test";
import { api } from "../../js/api.js";
import { createFeed, madeThisTurn, reduce } from "../../js/feed.js";
import { paywallReason, starterLabel } from "../../js/funnel.js";
import { LABELS, mainOffer, offers, openingOffer, startCountry } from "../../js/paymentpicker.js";
import { splitAtLink } from "../../js/support.js";
import { ownWords } from "../../js/home.js";
import { arrived, banner, cannotRun, holds } from "../../js/rules.js";
import { STARTERS } from "../../js/starters.js";
import { refusedFile, refusedForGood, uploadProblem } from "../../js/uploads.js";

test("M10: a computer still being made or woken is said as that, not as a failed file", () => {
  assert.equal(uploadProblem({ status: 409, code: "no_machine" }), "file machine waking");
  assert.equal(uploadProblem({ status: 409, code: "machine_waking" }), "file machine waking");
  assert.equal(uploadProblem({ status: 409, code: "runner_update_needed" }), "file update");
  assert.equal(uploadProblem({ status: 415 }), "file type");
  assert.equal(uploadProblem({ status: 500 }), "file failed");
});

test("L12: a refusal names the file, a long name keeps its beginning and its extension", () => {
  assert.equal(refusedFile("выписка.xlsx", "нет"), "выписка.xlsx: нет");
  const long = refusedFile("очень-длинное-название-файла-с-выписками-за-весь-год.xlsx", "нет");
  assert.match(long, /^очень-.*…\.xlsx: нет$/);
  assert.ok(long.length < 50);
});

test("M1: the Done line takes the files of the turn that just ended, and none from an earlier turn", () => {
  const feed = createFeed();
  reduce(feed, { type: "user", text: "make it" });
  feed.items.push({ kind: "files", files: ["out/a.xlsx", "b.pdf"], id: 99 });
  assert.deepEqual(madeThisTurn(feed), ["out/a.xlsx", "b.pdf"]);
  reduce(feed, { type: "user", text: "just talk" });
  assert.deepEqual(madeThisTurn(feed), []);
  assert.deepEqual(madeThisTurn(createFeed()), []);
});

test("L11: no preselected crypto; a way the server does not offer is not a tile", () => {
  assert.equal(mainOffer([{ id: 13, price: "5" }, { id: 2, price: "450" }]).id, 2);
  assert.equal(mainOffer([{ id: 13, price: "5" }]).id, 13, "crypto when it is the only way");
  const charge = { methods: [13, 2], prices: { start: "450" }, currency: "RUB" };
  assert.equal(startCountry({ charge, finik: { prices: {} } }, "start"), "RU", "Kyrgyzstan with only crypto comes after Russia's ordinary ways");
  assert.deepEqual(offers({ charge, finik: { prices: {} } }, "start", "KG").filter((o) => o.price).map((o) => o.id), [13]);
  for (const labels of [LABELS.ru, LABELS.en]) assert.ok(labels.KG.length > 2 && labels.RU.length > 2, "the buttons say the country's name");
});

test("funnel labels: the page reports only a reason and a line number", () => {
  assert.equal(paywallReason({ status: "trialing" }), "trial_out");
  assert.equal(paywallReason({ status: "active" }), "hours_out");
  assert.equal(starterLabel("accounting", 1), "accounting.2");
  assert.equal(starterLabel("shop", "file"), "shop.4");
  assert.match(starterLabel("business", 0), /^[a-z_]+(\.[0-9]{1,2})?$/);
});

test("L9: the words of the support link stay inside the sentence in either language", () => {
  assert.deepEqual(splitAtLink("If you have moved, {link}."), ["If you have moved, ", "."]);
  assert.deepEqual(splitAtLink("Если вы переехали, {link}."), ["Если вы переехали, ", "."]);
  assert.deepEqual(splitAtLink("no link here"), ["no link here", ""]);
});

test("a file refused for itself is not sent again; anything else may pass on a second try", () => {
  assert.deepEqual([400, 413, 415].map((status) => refusedForGood({ status })), [true, true, true]);
  assert.deepEqual([0, 409, 429, 502, 504].map((status) => refusedForGood({ status })), [false, false, false, false, false]);
  assert.equal(uploadProblem({ status: 0, code: "offline" }), "file offline");
  assert.equal(uploadProblem({ status: 400, code: "bad_path" }), "file name");
  assert.equal(uploadProblem({ status: 402, code: "no_hours" }), "file no time");
  assert.equal(uploadProblem({ status: 409, code: "machine_suspended" }), "machine suspended long");
  assert.equal(uploadProblem({ status: 507, code: "disk_full" }), "file disk full");
});

test("a starter line takes the place of another one and never of the person's own words", () => {
  const [first] = STARTERS[0].lines;
  assert.equal(ownWords("my words"), "my words");
  assert.equal(ownWords(first.ru), "");
  assert.equal(ownWords(`my words\n\n${first.en}`), "my words");
  assert.equal(ownWords(`${first.en} and more`), `${first.en} and more`, "a line the person changed is theirs");
});

test("a payment has arrived only when the account holds what was bought", () => {
  const trial = { sub: { plan: "trial", period_start: "a", can_renew: false, purchased_seconds: 0 }, searches: { bought: 2 } };
  const buying = (kind, account) => ({ kind, before: holds(account) });
  for (const kind of ["start", "hours", "searches"]) assert.equal(arrived(buying(kind, trial), trial), false, `${kind}: nothing has changed`);
  assert.equal(arrived(buying("start", trial), { ...trial, sub: { ...trial.sub, plan: "start", period_start: "b" } }), true);
  assert.equal(arrived(buying("hours", trial), { ...trial, sub: { ...trial.sub, purchased_seconds: 36000 } }), true);
  assert.equal(arrived(buying("searches", trial), { ...trial, searches: { bought: 102 } }), true);
  // Renewing near the end of the period: the new one waits behind it, and the plan on the account stays the same.
  const ending = { sub: { plan: "start", period_start: "a", can_renew: true, purchased_seconds: 0 }, searches: null };
  assert.equal(arrived(buying("start", ending), ending), false);
  assert.equal(arrived(buying("pro", ending), { ...ending, sub: { ...ending.sub, can_renew: false } }), true);
});

test("while a payment is being looked for the page says that, not that the time is out", () => {
  const account = { ready: true, sub: { status: "trialing", balance_seconds: 0 }, key: { set: true }, machines: [] };
  assert.equal(banner({ account }).id, "hours");
  assert.equal(banner({ account: { ...account, paying: true } }).id, "paying");
});

test("an answer that is not the server's (a proxy's page, no network) still says something a person can act on", async (context) => {
  const answers = [() => new Response("<html>502 Bad Gateway</html>", { status: 502 }), () => Promise.reject(new TypeError("Failed to fetch"))];
  for (const answer of answers) {
    context.mock.method(globalThis, "fetch", async () => answer());
    await assert.rejects(api("/api/tasks"), (error) => /try again/i.test(error.localized));
    context.mock.restoreAll();
  }
});

test("a price told before the ways to pay are on screen is the one they open on", () => {
  const charge = { methods: [2, 13], prices: { start: "1290" }, currency: "RUB" };
  const finik = { prices: { start: "1390" }, currency: "KGS" };
  assert.equal(openingOffer({ charge, finik, suggested_country: "RU" }, "start").currency, "RUB");
  assert.equal(openingOffer({ charge, finik, suggested_country: "KG" }, "start").currency, "KGS");
  assert.equal(openingOffer({ charge: null, finik: null }, "start"), undefined);
});

test("Remote is not counted in hours: only Kvist's own models there need a bought pack", () => {
  const remote = { status: "active", plan: "remote", unmetered: true, balance_seconds: 0 };
  assert.equal(cannotRun({ sub: remote, key: { set: true } }), null, "an own key works with no hours at all");
  assert.equal(cannotRun({ sub: remote, key: { set: true, builtin: true } }), "no_hours");
  assert.equal(cannotRun({ sub: { ...remote, balance_seconds: 36_000 }, key: { set: true, builtin: true } }), null);
  assert.equal(cannotRun({ sub: { ...remote, unmetered: false }, key: { set: true } }), "no_hours");
});

test("a plan that ran out while its renewal was begun is not a payment", () => {
  const ending = { sub: { plan: "start", period_start: "a", can_renew: true, purchased_seconds: 0 }, searches: { bought: 0 } };
  const buying = { kind: "start", before: holds(ending) };
  assert.equal(arrived(buying, { sub: { status: "none", balance_seconds: 0 }, searches: { bought: 0 } }), false);
  assert.equal(arrived(buying, { ...ending, sub: { ...ending.sub, can_renew: false } }), true, "the renewal waits behind the plan");
  assert.equal(arrived(buying, { ...ending, sub: { ...ending.sub, period_start: "b" } }), true, "or has begun already");
});

test("an hour pack bought as the period turned over counts from the new period's zero", () => {
  const bought = (start, seconds) => ({ sub: { plan: "start", period_start: start, purchased_seconds: seconds }, searches: null });
  const buying = { kind: "hours", before: holds(bought("a", 36_000)) };
  assert.equal(arrived(buying, bought("b", 36_000)), true);
  assert.equal(arrived(buying, bought("b", 0)), false);
  assert.equal(arrived(buying, bought("a", 36_000)), false);
});
