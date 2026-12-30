// Hold what a customer is buying.
import { formatPrice, type Money } from "./money/format.js";
import * as money from "./money";
import { log } from "@/log";

const price = formatPrice;

export class Cart {
  items: Money[] = [];

  add(item: Money): void {
    log(`added ${formatPrice(item)}`);
    this.items.push(item);
  }
}

export function total(cart: Cart): number;
export function total(cart: Cart, rounding: money.Rounding): number;
export function total(cart: Cart, rounding?: money.Rounding): number {
  return cart.items.reduce((sum, item) => sum + item.cents, rounding ?? 0);
}

export const { first, second: renamed } = { first: 1, second: 2 }, limit = 10;
const [smallest, , largest] = [1, 2, 3];

namespace Shipping {
  export const free = smallest + largest;
}

declare function audit(cart: Cart): void;

export default function checkout(cart: Cart): string {
  audit(cart);
  return price({ cents: total(cart), rounding: money.Rounding.Up }) + Shipping.free;
}
