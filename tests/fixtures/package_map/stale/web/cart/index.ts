// Add up the items in a shopping cart.
export function total(prices: number[]): number {
  return prices.reduce((sum, price) => sum + price, 0)
}
