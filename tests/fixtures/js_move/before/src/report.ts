// Writes the daily report.
import {
  Basket,
  priceWithTax,
  receipt,
  type Item,
} from "@/catalog";
import { title } from "@/text";

export function daily(items: Item[]): string {
  const basket = new Basket();
  items.forEach((item) => basket.add(item));
  return `${title("daily report")}\n${receipt(basket)}\nfirst: ${priceWithTax(items[0])}`;
}
