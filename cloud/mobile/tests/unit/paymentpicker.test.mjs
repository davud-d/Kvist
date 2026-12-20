import test from "node:test";
import assert from "node:assert/strict";
import { offers, LABELS } from "../../js/paymentpicker.js";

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
    assert.ok(labels.KG && labels.RU && labels.country && labels.method && labels.unavailable);
  }
});
