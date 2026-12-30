// Adds tax to prices.

import { roundCents } from "./till.js";

/** Tax on every sale, as a fraction. */
export const TAX = 0.2;

export function withTax(cents) {
  return roundCents(cents * (1 + TAX));
}
