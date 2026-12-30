// Everything the shop does, in one file.
import { type Item, priceWithTax } from "./pricing.js";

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

// Names that moved to other modules. Old imports still find them here.
export { TAX_RATE, type Item, type Cents, priceWithTax } from "./pricing.js";
export { findItem } from "./search.js";
