import test from "node:test";
import assert from "node:assert/strict";
import { offers, LABELS, startCountry } from "../../js/paymentpicker.js";

for (const plan of ["start", "pro", "max", "hours", "searches", "remote"]) {
  test(`country and provider quotes for ${plan}`, () => {
    const charge = { methods: [2, 13, 11], prices: { [plan]: "450" }, currency: "RUB" };
    const finik = { prices: { [plan]: "500" }, currency: "KGS" };
    const kg = offers({ charge, finik }, plan, "KG");
    const ru = offers({ charge, finik }, plan, "RU");
    assert.deepEqual(kg, [{ id: "finik", price: "500", currency: "KGS" }, { id: 13, price: "450", currency: "RUB" }]);
    assert.deepEqual(ru.map(o => o.id), charge.methods);
    assert.deepEqual(kg[1], ru[1]);
    assert.equal(offers({ charge }, plan, "KG")[0].price, undefined);
    assert.deepEqual(offers({ finik }, plan, "KG"), [kg[0]]);
    assert.deepEqual(offers({ finik }, plan, "RU"), []);
  });
}

test("both languages cover every payment tile and country", () => {
  for (const labels of [LABELS.ru, LABELS.en]) {
    for (const id of ["finik", 2, 3, 11, 12, 13, 14]) {
      assert.ok(labels[id][0] && labels[id][1]);
    }
    assert.ok(labels.KG && labels.RU && labels.OTHER && labels.country && labels.method && labels.unavailable);
  }
});

test("the picker opens on the country the server suggested, when it has a way to pay there", () => {
  const charge = { methods: [2, 12], prices: { start: "450" }, currency: "RUB" };
  const finik = { prices: { start: "500" }, currency: "KGS" };
  assert.equal(startCountry({ charge, finik, suggested_country: "RU" }, "start"), "RU");
  assert.equal(startCountry({ charge, finik, suggested_country: "KG" }, "start"), "KG");
  assert.equal(startCountry({ charge, suggested_country: "KG" }, "start"), "RU", "no Finik: the first country with a way");
  assert.equal(startCountry({ charge, finik }, "start"), "KG");
  assert.deepEqual(offers({ charge }, "start", "OTHER").map(o => o.id), [12]);
  assert.equal(startCountry({ charge: { methods: [12], prices: { start: "9" } } }, "start"), "RU", "12 is also in the Russian list");
});
