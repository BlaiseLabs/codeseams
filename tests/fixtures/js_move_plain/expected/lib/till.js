// The till, all in one file.

export function roundCents(value) {
  return Math.round(value);
}

export function discount(cents, percent) {
  return roundCents(cents * (1 - percent / 100));
}

// Names that moved to other modules. Old imports still find them here.
export { TAX, withTax } from "./tax.js";
