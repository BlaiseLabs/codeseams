// Prices items with tax.

/** Tax on every sale, as a fraction. */
export const TAX_RATE = 0.2; // changes every April

/** One thing the shop sells. */
export interface Item {
  name: string;
  cents: number;
}

export type Cents = number;

function round(value: number): Cents {
  return Math.round(value);
}

export function priceWithTax(item: Item): Cents {
  // Round to whole cents at the end only.
  return round(item.cents * (1 + TAX_RATE));
}
