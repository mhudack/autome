import { formatResultValue, type BiomarkerTrend } from '../../hooks/useBloodTests'

/** Pure reference-range formatters, kept out of LabTrendChart.tsx so pages
 *  that draw custom SVG charts (/blood, /supplements) don't pull Recharts
 *  (vendor-charts, ~446 kB) just to format a range string. */

export function formatRange(
  low: number | null | undefined,
  high: number | null | undefined,
  comparator?: string | null,
): string {
  if (low != null && high != null) return `${formatResultValue(low)}–${formatResultValue(high)}`
  if (high != null) return `${comparator === '<=' ? '≤' : '<'} ${formatResultValue(high)}`
  if (low != null) return `${comparator === '>=' ? '≥' : '>'} ${formatResultValue(low)}`
  return '—'
}

export function deriveRange(
  trend: BiomarkerTrend,
): { low: number | null; high: number | null; comparator: string | null } {
  const pts = trend.data_points
  const lastDefined = (pick: (dp: (typeof pts)[number]) => number | null | undefined) => {
    for (let i = pts.length - 1; i >= 0; i--) {
      const v = pick(pts[i])
      if (v != null) return v
    }
    return null
  }
  let comparator: string | null = null
  for (let i = pts.length - 1; i >= 0; i--) {
    const dp = pts[i]
    if ((dp.range_low != null) !== (dp.range_high != null)) {
      comparator = dp.range_comparator ?? null
      break
    }
  }
  return {
    low: lastDefined((dp) => dp.range_low),
    high: lastDefined((dp) => dp.range_high),
    comparator,
  }
}
