import assert from "node:assert/strict";
import { test } from "node:test";

import { TAX, discount, priceWithTax, withTax } from "../lib/index.js";
import { report } from "../lib/report.js";

test("adds tax and takes discounts", () => {
  assert.equal(TAX, 0.2);
  assert.equal(withTax(100), 120);
  assert.equal(priceWithTax, withTax);
  assert.equal(discount(100, 10), 90);
  assert.equal(report([100]), "total 1.20, with ten off 1.08");
});
