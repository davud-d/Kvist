import assert from "node:assert/strict";
import { test } from "node:test";
import { createFeed, madeThisTurn, reduce } from "../../js/feed.js";
import { paywallReason, starterLabel } from "../../js/funnel.js";
import { LABELS, mainOffer, offers, startCountry } from "../../js/paymentpicker.js";
import { splitAtLink } from "../../js/support.js";
import { refusedFile, uploadProblem } from "../../js/uploads.js";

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
