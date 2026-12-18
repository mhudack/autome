// How old a measurement is and whether it is too old to read as current
// (HUD-340). The thresholds mirror backend/services/freshness.py; a test pins
// the two tables together.
export const FRESHNESS_DAYS = {
  weight: 30,
  blood_pressure: 90,
  vo2_max: 90,
  labs: 365,
} as const

export type FreshnessMetric = keyof typeof FRESHNESS_DAYS

function parseDay(value: string): Date | null {
  const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(value)
  if (!m) return null
  const y = Number(m[1])
  const mo = Number(m[2])
  const day = Number(m[3])
  if (y < 1000 || mo < 1 || mo > 12 || day < 1 || day > 31) return null
  const d = new Date(y, mo - 1, day)
  if (d.getFullYear() !== y || d.getMonth() !== mo - 1 || d.getDate() !== day) return null
  return d
}

/** Days from `value` (YYYY-MM-DD…) to `now`, or null when unparseable. */
export function daysSince(value: string | null | undefined, now: Date = new Date()): number | null {
  if (!value) return null
  const d = parseDay(value)
  if (!d) return null
  const today = new Date(now.getFullYear(), now.getMonth(), now.getDate())
  return Math.max(Math.round((today.getTime() - d.getTime()) / 86_400_000), 0)
}

export function isOutOfDate(
  metric: FreshnessMetric,
  value: string | null | undefined,
  now: Date = new Date(),
): boolean {
  // A value of unknown age is not current (the backend rules the same way).
  const days = daysSince(value, now)
  return days == null || days > FRESHNESS_DAYS[metric]
}

/** "Mar 4, 2026", or "Mar 4, 2026 · out of date" past the metric's threshold. */
export function measuredLabel(
  metric: FreshnessMetric,
  value: string | null | undefined,
  now: Date = new Date(),
): string | undefined {
  const d = value ? parseDay(value) : null
  if (!d) return 'Date unknown · out of date'
  const text = d.toLocaleDateString('en-US', { month: 'short', day: 'numeric', year: 'numeric' })
  return isOutOfDate(metric, value, now) ? `${text} · out of date` : text
}
