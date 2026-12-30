// Builds the till report.
import { format } from './money.js'
import { discount } from './till.js'
import { withTax } from './tax.js'

export function report(prices) {
  const total = prices.map(withTax).reduce((sum, cents) => sum + cents, 0)
  return `total ${format(total)}, with ten off ${format(discount(total, 10))}`
}
