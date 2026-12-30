// The till, all in one file.

function roundCents(value) {
  return Math.round(value);
}

/** Tax on every sale, as a fraction. */
export const TAX = 0.2;

export function withTax(cents) {
  return roundCents(cents * (1 + TAX));
}

export function discount(cents, percent) {
  return roundCents(cents * (1 - percent / 100));
}
