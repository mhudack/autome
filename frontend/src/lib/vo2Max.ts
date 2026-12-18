/**
 * Shared VO2 max classification & display helpers (FRIEND/ACSM norms).
 * Used across Biometrics, Dashboard, Workouts, and Biological Age so every
 * surface agrees on peer medians, tier labels, and source names.
 */
import { isOutOfDate } from './freshness'

export function normalizeBioSex(sex: string | null | undefined): 'male' | 'female' | null {
  const s = (sex || '').trim().toLowerCase()
  if (s === 'male' || s === 'm' || s === 'xy') return 'male'
  if (s === 'female' || s === 'f' || s === 'xx') return 'female'
  return null
}

/** Age- and sex-adjusted FRIEND/ACSM reference VO2 max median (mL/kg/min). */
export function referenceVo2Median(age: number, sex: 'male' | 'female'): number {
  const isFemale = sex === 'female'
  const base = isFemale ? 36.5 : 43.0
  const slope = isFemale ? 0.28 : 0.34
  return Math.max(18, base - Math.max(0, age - 25) * slope)
}

export function classifyVo2Tier(vo2: number, age: number, sex: 'male' | 'female'): string {
  const med = referenceVo2Median(age, sex)
  const ratio = vo2 / med
  if (ratio >= 1.28) return 'Elite (Top 5% for age)'
  if (ratio >= 1.12) return 'High (Top 20% for age)'
  if (ratio >= 0.96) return 'Above average for age'
  if (ratio >= 0.84) return 'Below average for age'
  return 'Low for age'
}

export function shortVo2Tier(vo2: number, age: number | null | undefined, sex: string | null | undefined): {
  label: string
  tone: 'good' | 'bad' | 'neutral'
} | null {
  if (age == null || !Number.isFinite(age)) return null
  const knownSex = normalizeBioSex(sex)
  if (!knownSex) return null
  const med = referenceVo2Median(age, knownSex)
  const ratio = vo2 / med
  if (ratio >= 1.28) return { label: 'Elite · Top 5%', tone: 'good' }
  if (ratio >= 1.12) return { label: 'High · Top 20%', tone: 'good' }
  if (ratio >= 0.96) return { label: 'Above avg', tone: 'neutral' }
  if (ratio >= 0.84) return { label: 'Below avg', tone: 'neutral' }
  return { label: 'Low for age', tone: 'bad' }
}

export function vo2SourceName(source: string | null | undefined, method?: string | null): string {
  if (source === 'lab' || (method && method.toLowerCase().includes('lab'))) return 'Lab / CPET'
  if (source === 'oura') return 'Oura'
  if (source === 'apple_health') return 'Apple Watch'
  return method || 'Wearable'
}

function parseStrictIsoDay(day: string | null | undefined): [number, number, number] | null {
  if (!day) return null
  const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(day)
  if (!m) return null
  const y = Number(m[1])
  const mo = Number(m[2])
  const d = Number(m[3])
  if (y < 1000 || mo < 1 || mo > 12 || d < 1 || d > 31) return null
  const check = new Date(Date.UTC(y, mo - 1, d))
  if (check.getUTCFullYear() !== y || check.getUTCMonth() !== mo - 1 || check.getUTCDate() !== d) {
    return null
  }
  return [y, mo, d]
}

/** Parse a backend `as_of` YYYY-MM-DD date into a local Date, falling back to `now`. */
export function parseIsoAsOfDate(asOf: string | null | undefined, fallback: Date = new Date()): Date {
  const parts = parseStrictIsoDay(asOf)
  return parts ? new Date(parts[0], parts[1] - 1, parts[2]) : fallback
}

/** True when a VO2 max payload's latest reading is older than the freshness threshold (90d). */
export function isVo2OutOfDate(
  vo2: {
    latest?: { day?: string | null } | null
    freshness?: { out_of_date?: boolean } | null
  } | null | undefined,
  now: Date = new Date(),
): boolean {
  if (!vo2?.latest?.day) return true
  if (typeof vo2.freshness?.out_of_date === 'boolean') return vo2.freshness.out_of_date
  return isOutOfDate('vo2_max', vo2.latest.day, now)
}

/** Consistent VO2 max measured-date subtitle driven by the same `outOfDate` boolean. */
export function formatVo2MeasuredLabel(day: string | null | undefined, outOfDate: boolean): string {
  const text = formatVo2AxisDay(day, true)
  if (!text) return 'Date unknown · out of date'
  return outOfDate ? `${text} · out of date` : text
}

/** UTC midnight epoch (ms) for a valid YYYY-MM-DD day string, or null when unparseable/invalid. */
export function vo2DayEpoch(day: string | null | undefined): number | null {
  const parts = parseStrictIsoDay(day)
  if (!parts) return null
  return Date.UTC(parts[0], parts[1] - 1, parts[2])
}

/** True if any date in `days` falls outside the current calendar year or spans multiple years. */
export function vo2SeriesNeedsYear(days: string[], now: Date = new Date()): boolean {
  const curYear = now.getFullYear()
  const years = new Set<number>()
  for (const d of days) {
    const parts = parseStrictIsoDay(d)
    if (!parts) continue
    if (parts[0] !== curYear) return true
    years.add(parts[0])
  }
  return years.size > 1
}

/** Axis/hover date label for VO2 max points: includes year when outside the current year. */
export function formatVo2AxisDay(day: string | null | undefined, includeYear: boolean): string {
  const parts = parseStrictIsoDay(day)
  if (!parts) return ''
  const d = new Date(parts[0], parts[1] - 1, parts[2])
  return d.toLocaleDateString('en-US', includeYear
    ? { month: 'short', day: 'numeric', year: 'numeric' }
    : { month: 'short', day: 'numeric' })
}

/** Snap pointer X inside an SVG rect to the nearest finite plotted point X coordinate. */
export function nearestPointIndex(
  clientX: number,
  rect: DOMRect,
  viewWidth: number,
  xs: number[],
): number | null {
  if (
    !xs.length ||
    !Number.isFinite(clientX) ||
    !Number.isFinite(rect.left) ||
    !Number.isFinite(rect.width) ||
    !Number.isFinite(viewWidth) ||
    rect.width <= 0 ||
    viewWidth <= 0
  ) {
    return null
  }
  const svgX = ((clientX - rect.left) / rect.width) * viewWidth
  if (!Number.isFinite(svgX)) return null
  let best: number | null = null
  let bestDist = Infinity
  for (let i = 0; i < xs.length; i++) {
    const x = xs[i]
    if (!Number.isFinite(x)) continue
    const dist = Math.abs(x - svgX)
    if (dist < bestDist) {
      bestDist = dist
      best = i
    }
  }
  return best
}
