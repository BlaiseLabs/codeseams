// Runs the shop from the command line.
import * as shop from "./index.js";
import { findItem } from "./search.js";
import type { Item } from "./pricing.js";

const STOCK: Item[] = [{ name: "Green Tea", cents: 250 }];

export function main(query: string): string {
  const item = findItem(STOCK, query);
  return item ? `${shop.title(item.name)} ${shop.priceWithTax(item)}` : "not found";
}
