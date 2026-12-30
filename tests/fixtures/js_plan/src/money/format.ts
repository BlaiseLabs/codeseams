// Turn amounts in cents into text for people.

export type Cents = number;

export interface Money {
  cents: Cents;
  rounding: Rounding;
}

export enum Rounding {
  Up,
  Down,
}

export const CURRENCY = "EUR";

export function formatPrice(money: Money): string {
  const whole = money.rounding === Rounding.Up ? Math.ceil(money.cents / 100) : Math.floor(money.cents / 100);
  return `${whole} ${CURRENCY}`;
}
