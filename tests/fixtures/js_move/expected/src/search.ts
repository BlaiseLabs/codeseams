// Finds items by their name.

import { type Item } from "./pricing.js";

export function findItem(items: Item[], query: string): Item | undefined {
  const wanted = slug(query);
  return items.find((item) => slug(item.name) === wanted);
}

export function slug(text: string): string {
  return text.trim().toLowerCase().replace(/\s+/g, "-");
}
