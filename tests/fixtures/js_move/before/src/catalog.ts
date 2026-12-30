// Everything the shop does, in one file.
import { slug } from "./text.js";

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

export function findItem(items: Item[], query: string): Item | undefined {
  const wanted = slug(query);
  return items.find((item) => slug(item.name) === wanted);
}

export class Basket {
  readonly items: Item[] = [];

  add(item: Item): this {
    this.items.push(item);
    return this;
  }
}

export function receipt(basket: Basket): string {
  return basket.items.map((item) => `${item.name}: ${priceWithTax(item)}`).join("\n");
}
