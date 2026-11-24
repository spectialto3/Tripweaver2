import type { Cost, Run } from './tripsV2'

const priceFormatter = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 2 })

/** A missing price is distinct from an explicitly listed zero price. */
export function listedCostLabel(costs: Cost[]): string | null {
  if (!costs.length) return null
  let lower = 0
  let upper = 0
  for (const cost of costs) {
    const units = cost.quantity * (cost.nights ?? 1)
    lower += cost.lower * units
    upper += cost.upper * units
  }
  const minimum = priceFormatter.format(lower)
  const maximum = priceFormatter.format(upper)
  return minimum === maximum ? `${minimum} 元` : `${minimum}–${maximum} 元`
}

export function hasCurrentPlanConflict(validations: Run['validations']): boolean {
  return Boolean(validations?.[validations.length - 1]?.verdict === 'FAIL')
}
