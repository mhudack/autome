// What moves the scale, under the weight and body fat lanes (HUD-560):
// calorie balance, steps, zone 2+ minutes and strength tonnage, a bar per
// Monday week on the chart's own day spine, so one hover reads all of them.
// Weekly at every range: balance drives the slope of weight, not its level,
// and a day's weight is mostly water (personal-trainer review). Pure, so
// test_body_drivers.py runs it in node.
import { shiftDay } from '../hooks/useToday'

export type DriverKey = 'balance' | 'protein' | 'steps' | 'zone2' | 'lifted'

export interface DriverInput {
  key: DriverKey
  /** Value by YYYY-MM-DD; a day that's absent or null wasn't measured.
   *  For balance this is calories eaten; the chart subtracts maintenance. */
  byDate: Map<string, number | null>
  /** The first day the data covers. A week reaching before it is partial. */
  from?: string
}

export interface Bucket {
  /** First and last spine index the bucket covers. */
  i0: number
  i1: number
  /** The mean per measured day (balance, protein, steps) or the week's total
   *  (zone 2, lifted). */
  value: number | null
  /** A week cut short: by the spine (the current week, or the first), or by
   *  the start of the data. */
  partial: boolean
  /** Number of measured days inside this bucket (for hover context on sparse/partial weeks). */
  measured?: number
}

/** Rates are averaged over a week; amounts are added up. */
const RATE: Record<DriverKey, boolean> = { balance: true, protein: true, steps: true, zone2: false, lifted: false }
/** A weekly rate needs this many measured days, so one logged day isn't a week. */
export const MIN_RATE_DAYS = 3
/** kcal in a unit of body weight: 7,700 a kg, 3,500 a lb. */
export const KCAL_PER = { kg: 7700, lb: 3500 } as const
/** Maintenance looks back this many days from each week's end… */
export const MAINT_WINDOW_DAYS = 56
/** …and needs this many logged days, at least MIN_MAINT_SPAN days apart at
 *  the ends: water moves the trend ±1 lb, ±250 kcal/day over 14 days but
 *  ±60 over 56 (personal-trainer review). */
export const MIN_MAINT_LOGGED = 14
export const MIN_MAINT_SPAN = 28

/** Monday of the week holding `day` (YYYY-MM-DD). */
export function mondayOf(day: string): string {
  return shiftDay(day, -((new Date(`${day}T00:00:00Z`).getUTCDay() + 6) % 7))
}

export function bucketize(spine: string[], input: DriverInput): Bucket[] {
  const val = (d: string) => {
    if (input.from && d < input.from) return null
    const v = input.byDate.get(d)
    return v == null || !Number.isFinite(v) ? null : v
  }
  const out: Bucket[] = []
  let i = 0
  while (i < spine.length) {
    const wk = mondayOf(spine[i])
    let j = i
    while (j + 1 < spine.length && mondayOf(spine[j + 1]) === wk) j++
    const vals = spine.slice(i, j + 1).map(val).filter((v): v is number => v != null)
    let value: number | null = null
    if (RATE[input.key]) {
      if (vals.length >= MIN_RATE_DAYS) value = vals.reduce((a, b) => a + b, 0) / vals.length
    } else if (vals.length) {
      value = vals.reduce((a, b) => a + b, 0)
    }
    const cut = !!input.from && spine[i] < input.from
    const bucket: Bucket = { i0: i, i1: j, value, partial: j - i + 1 < 7 || cut }
    if (vals.length > 0) bucket.measured = vals.length
    out.push(bucket)
    i = j + 1
  }
  return out
}

/** The bucket holding spine index `i`. */
export function bucketAt(buckets: Bucket[], i: number): Bucket | null {
  return buckets.find((b) => b.i0 <= i && i <= b.i1) ?? null
}

/** Bar scale: symmetric about zero for a signed series (balance), else from
 *  zero. Never empty, so a lane of zeros still has an axis. */
export function driverDomain(buckets: Bucket[], signed: boolean): [number, number] {
  const vals = buckets.map((b) => b.value).filter((v): v is number => v != null)
  const m = Math.max(0, ...vals.map((v) => (signed ? Math.abs(v) : v)))
  const top = m > 0 ? m : 1
  return signed ? [-top, top] : [0, top]
}

/** Visual bar scale that resists a single outlier week squashing the whole
 *  lane (e.g. one -1,000 kcal travel week flattening 6 months of normal bars).
 *  For unsigned amount lanes, ignores zero-value weeks so inactive stretches
 *  before a user started tracking don't depress P90 and clamp normal weeks.
 *  When >= 6 active bars exist and the peak exceeds 1.75× P90, clamps the
 *  visual ceiling to 1.25× P90; clipped bars get an indicator cap and hover
 *  always prints the exact value. */
export function driverVisualDomain(
  buckets: Bucket[],
  signed: boolean,
): { domain: [number, number]; clamped: boolean } {
  const vals = buckets
    .map((b) => b.value)
    .filter((v): v is number => v != null && Number.isFinite(v) && (signed || v > 0))
  if (!vals.length) return { domain: signed ? [-1, 1] : [0, 1], clamped: false }
  const mags = vals.map((v) => (signed ? Math.abs(v) : v)).sort((a, b) => a - b)
  const peak = mags[mags.length - 1]
  if (!(peak > 0)) return { domain: signed ? [-1, 1] : [0, 1], clamped: false }
  if (mags.length >= 6) {
    const p90 = mags[Math.min(mags.length - 1, Math.floor((mags.length - 1) * 0.9))]
    if (p90 > 0 && peak > p90 * 1.75) {
      const top = Math.min(peak, p90 * 1.25)
      return { domain: signed ? [-top, top] : [0, top], clamped: true }
    }
  }
  return { domain: signed ? [-peak, peak] : [0, peak], clamped: false }
}

/** Median of non-null bucket values (excluding partial weeks when at least
 *  3 full weeks exist; pass `positiveOnly = true` for sparse amount lanes so
 *  inactive zero-weeks don't drag the reference down). */
export function driverMedian(buckets: Bucket[], positiveOnly = false): number | null {
  const ok = (v: number | null): v is number => v != null && Number.isFinite(v) && (!positiveOnly || v > 0)
  const full = buckets.filter((b) => !b.partial && ok(b.value)).map((b) => b.value as number)
  const vals = full.length >= 3 ? full : buckets.map((b) => b.value).filter(ok)
  if (vals.length < 3) return null
  const s = [...vals].sort((a, b) => a - b)
  const mid = Math.floor(s.length / 2)
  return s.length % 2 ? s[mid] : (s[mid - 1] + s[mid]) / 2
}

/** Plausible human maintenance bounds (kcal/day) and default recency ceiling
 *  (days from `today` to the week's Sunday) so stale or noisy estimates are
 *  never surfaced as current. */
export const MIN_PLAUSIBLE_MAINT = 500
export const MAX_PLAUSIBLE_MAINT = 10_000
export const MAX_MAINT_AGE_DAYS = 35

/** Most recent plausible (and recent, when `today` is supplied) estimated
 *  maintenance from a `weeklyMaintenance` map. */
export function latestMaintenance(
  maint: Map<string, number>,
  today?: string,
  maxAgeDays = MAX_MAINT_AGE_DAYS,
): { week: string; value: number } | null {
  let bestWeek: string | null = null
  let bestVal: number | null = null
  for (const [wk, v] of maint) {
    if (!Number.isFinite(v) || v < MIN_PLAUSIBLE_MAINT || v > MAX_PLAUSIBLE_MAINT) continue
    if (bestWeek == null || wk > bestWeek) {
      bestWeek = wk
      bestVal = v
    }
  }
  if (bestWeek == null || bestVal == null) return null
  if (today) {
    const sunday = shiftDay(bestWeek, 6)
    const age = (Date.parse(`${today}T00:00:00Z`) - Date.parse(`${sunday}T00:00:00Z`)) / 86_400_000
    if (age > maxAgeDays) return null
  }
  return { week: bestWeek, value: bestVal }
}

/** Whether a lane has anything to say in the window: a measured value, and
 *  for an amount, one above zero (a year of zero lifting isn't a lane). */
export function hasSignal(buckets: Bucket[], key: DriverKey): boolean {
  return buckets.some((b) => b.value != null && (RATE[key] || b.value > 0))
}

/** Maintenance calories estimated from the person's own intake and weight
 *  over the days logged on the spine: mean intake minus the energy of the
 *  trend's change (MacroFactor's method). A wearable can report a deficit
 *  even when weight is stable. Null without MIN_MAINT_DAYS logged days
 *  spanning MIN_MAINT_SPAN days, or without a trend at both ends. */
export function maintenance(
  spine: { date: string; trend: number | null }[],
  intake: Map<string, number | null>,
  kcalPerUnit: number,
): number | null {
  const logged = spine.filter((d) => {
    const v = intake.get(d.date)
    return v != null && Number.isFinite(v)
  })
  if (logged.length < MIN_MAINT_LOGGED) return null
  const withTrend = logged.filter((d) => d.trend != null)
  if (withTrend.length < 2) return null
  const a = withTrend[0]
  const b = withTrend[withTrend.length - 1]
  const span = (Date.parse(`${b.date}T00:00:00Z`) - Date.parse(`${a.date}T00:00:00Z`)) / 86_400_000
  if (span < MIN_MAINT_SPAN) return null
  const mean = logged.reduce((s, d) => s + (intake.get(d.date) as number), 0) / logged.length
  return mean - (kcalPerUnit * ((b.trend as number) - (a.trend as number))) / span
}

/** Maintenance for each Monday week holding a logged day, from the trailing
 *  MAINT_WINDOW_DAYS ending that Sunday (or the last trend day): a figure
 *  that moves as the person's weight does, and the same week gets the same
 *  figure whatever range the chart shows. `rows` is the full trend history. */
export function weeklyMaintenance(
  rows: { date: string; trend: number | null }[],
  intake: Map<string, number | null>,
  kcalPerUnit: number,
): Map<string, number> {
  const out = new Map<string, number>()
  const weeks = new Set([...intake.keys()].map(mondayOf))
  for (const wk of weeks) {
    const end = shiftDay(wk, 6)
    const start = shiftDay(end, -(MAINT_WINDOW_DAYS - 1))
    const m = maintenance(rows.filter((r) => r.date >= start && r.date <= end), intake, kcalPerUnit)
    if (m != null) out.set(wk, m)
  }
  return out
}

/** Trailing N-day average for daily rate drivers (calorie balance, protein, steps).
 *  Warms up from `byDate` before `spine[0]` so Day 1 already reflects the full
 *  trailing window. Requires `minValues` measured days inside the window so a
 *  single logged day doesn't draw a spurious spike. */
export function trailingAverageSeries(
  spine: string[],
  byDate: Map<string, number | null>,
  {
    windowDays = 7,
    minValues = MIN_RATE_DAYS,
    positiveOnly = false,
  }: { windowDays?: number; minValues?: number; positiveOnly?: boolean } = {},
): (number | null)[] {
  return spine.map((date) => {
    let sum = 0
    let count = 0
    for (let k = 0; k < windowDays; k++) {
      const d = shiftDay(date, -k)
      const v = byDate.get(d)
      if (v != null && Number.isFinite(v) && (!positiveOnly || v > 0)) {
        sum += v
        count++
      }
    }
    return count >= minValues ? sum / count : null
  })
}

/** Trailing N-day rolling sum for cumulative drivers (Zone 2+ minutes, strength
 *  tonnage). Requires the full N-day window to sit inside `from` (when known)
 *  so the leftmost days of a 1 yr / All chart never draw a false ramp-up from 0.
 *  When `today` is supplied and `today` itself has no logged activity yet, uses
 *  the trailing N days ending yesterday so the rightmost point doesn't dip every
 *  morning before training. */
export function trailingSumSeries(
  spine: string[],
  byDate: Map<string, number | null>,
  {
    windowDays = 7,
    from,
    today,
  }: { windowDays?: number; from?: string; today?: string } = {},
): (number | null)[] {
  return spine.map((date) => {
    const todayVal = today && date === today ? byDate.get(today) : undefined
    const endDate = today && date === today && (todayVal == null || todayVal <= 0) ? shiftDay(date, -1) : date
    const startDate = shiftDay(endDate, -(windowDays - 1))
    if (from && startDate < from) return null
    let sum = 0
    for (let k = 0; k < windowDays; k++) {
      const v = byDate.get(shiftDay(endDate, -k))
      if (v != null && Number.isFinite(v) && v > 0) sum += v
    }
    return sum
  })
}

export interface PhotoMatch<T extends { id: number; date: string }> {
  photo: T | null
  relation: 'exact' | 'prior' | 'after' | 'none'
  badge: string | null
  diffDays: number | null
  earliest: T | null
}

/** Match the most appropriate progress photo for a hovered date:
 *  1. Exact-day photo (latest if multiple on that date)
 *  2. If a photo exists within 3 days *after* `date` and the most recent prior
 *     photo is >7 days older (or absent), prefer the nearby upcoming shot
 *     (e.g. "1d later" beats "89d earlier")
 *  3. Most recent photo taken before `date`
 *  4. Earliest photo if within 7 days after `date`
 *  5. Otherwise `null` (so dates well before the first photo never show a future shot). */
export function matchPhotoForDate<T extends { id: number; date: string }>(
  date: string,
  photos: T[],
): PhotoMatch<T> {
  if (!photos.length) {
    return { photo: null, relation: 'none', badge: null, diffDays: null, earliest: null }
  }
  const asc = [...photos].sort((a, b) => (a.date < b.date ? -1 : a.date > b.date ? 1 : a.id - b.id))
  const toEpoch = (d: string) => Math.round(Date.parse(`${d}T00:00:00Z`) / 86_400_000)

  let exact: T | null = null
  let prior: T | null = null
  let nextAfter: T | null = null
  for (const p of asc) {
    if (p.date === date) exact = p
    else if (p.date < date) prior = p
    else if (!nextAfter) nextAfter = p
  }
  if (exact) {
    return { photo: exact, relation: 'exact', badge: 'Exact day', diffDays: 0, earliest: asc[0] }
  }
  const priorDiff = prior ? toEpoch(date) - toEpoch(prior.date) : Infinity
  const afterDiff = nextAfter ? toEpoch(nextAfter.date) - toEpoch(date) : Infinity
  if (nextAfter && afterDiff <= 3 && priorDiff > 7) {
    return { photo: nextAfter, relation: 'after', badge: `${afterDiff}d later`, diffDays: afterDiff, earliest: asc[0] }
  }
  if (prior) {
    return { photo: prior, relation: 'prior', badge: `${priorDiff}d earlier`, diffDays: priorDiff, earliest: asc[0] }
  }
  if (nextAfter && afterDiff <= 7) {
    return { photo: nextAfter, relation: 'after', badge: `${afterDiff}d later`, diffDays: afterDiff, earliest: asc[0] }
  }
  return { photo: null, relation: 'none', badge: null, diffDays: null, earliest: asc[0] }
}

/** Trailing N-day mean of measured values ending on `endDate` (for the 4-week read). */
export function trailingMean(
  byDate: Map<string, number | null>,
  endDate: string,
  days = 28,
  minDays = 5,
): number | null {
  let sum = 0
  let count = 0
  for (let k = 0; k < days; k++) {
    const v = byDate.get(shiftDay(endDate, -k))
    if (v != null && Number.isFinite(v)) {
      sum += v
      count++
    }
  }
  return count >= minDays ? sum / count : null
}

export interface PhotoBfPoint {
  idx: number
  id: number
  date: string
  low: number
  high: number
  mid: number
}

/** Extract chronological photo body-fat range points aligned to `dates`.
 *  If multiple photos share a date, picks the highest `id` (latest upload). */
export function photoBfSeries<
  T extends { id: number; date: string; bfLow?: number | null; bfHigh?: number | null; bfMid?: number | null },
>(dates: string[], photos: T[]): PhotoBfPoint[] {
  if (!dates.length || !photos.length) return []
  const idxByDate = new Map(dates.map((d, i) => [d, i]))
  const byIdx = new Map<number, PhotoBfPoint>()
  const asc = [...photos].sort((a, b) => (a.date < b.date ? -1 : a.date > b.date ? 1 : a.id - b.id))
  for (const p of asc) {
    const idx = idxByDate.get(p.date)
    if (idx == null) continue
    const lo = p.bfLow != null && Number.isFinite(p.bfLow) ? p.bfLow : null
    const hi = p.bfHigh != null && Number.isFinite(p.bfHigh) ? p.bfHigh : null
    const rawMid = p.bfMid != null && Number.isFinite(p.bfMid) ? p.bfMid : null
    let low: number
    let high: number
    let mid: number
    if (lo != null && hi != null) {
      low = Math.min(lo, hi)
      high = Math.max(lo, hi)
      mid = rawMid ?? (low + high) / 2
    } else if (rawMid != null) {
      low = rawMid
      high = rawMid
      mid = rawMid
    } else {
      continue
    }
    byIdx.set(idx, { idx, id: p.id, date: p.date, low, high, mid })
  }
  return [...byIdx.values()].sort((a, b) => a.idx - b.idx)
}

export interface ScanBfPoint {
  idx: number
  id: number
  date: string
  scanType: 'inbody' | 'dexa'
  bodyFatPct: number
  label: string
}

/** Extract chronological InBody & DEXA body-fat points aligned to `dates`.
 *  Preserves multiple modalities on the same date; if two scans of the same
 *  modality share a date, keeps the latest upload (`id`). */
export function scanBfSeries<
  T extends { id: number; date: string; scanType: 'inbody' | 'dexa'; bodyFatPct: number | null; label?: string },
>(dates: string[], scans: T[]): ScanBfPoint[] {
  if (!dates.length || !scans.length) return []
  const idxByDate = new Map(dates.map((d, i) => [d, i]))
  const byKey = new Map<string, ScanBfPoint>()
  const asc = [...scans].sort((a, b) => (a.date < b.date ? -1 : a.date > b.date ? 1 : a.id - b.id))
  for (const s of asc) {
    const idx = idxByDate.get(s.date)
    if (idx == null || s.bodyFatPct == null || !Number.isFinite(s.bodyFatPct)) continue
    byKey.set(`${s.scanType}:${idx}`, {
      idx,
      id: s.id,
      date: s.date,
      scanType: s.scanType,
      bodyFatPct: s.bodyFatPct,
      label: s.label || (s.scanType === 'dexa' ? 'DEXA' : 'InBody'),
    })
  }
  return [...byKey.values()].sort((a, b) => (a.idx !== b.idx ? a.idx - b.idx : a.scanType < b.scanType ? -1 : 1))
}

/** Expand a body-fat % Y-axis domain so independent readings (progress photo
 *  ranges, InBody/DEXA scans) sit cleanly inside the plot without clipping. */
export function expandBodyFatDomain(
  baseDomain: [number, number],
  hasBase: boolean,
  extraValues: number[],
): [number, number] {
  const finite = extraValues.filter((v) => Number.isFinite(v))
  if (!finite.length) return baseDomain
  const extraMin = Math.min(...finite)
  const extraMax = Math.max(...finite)
  if (!hasBase) {
    let lo = Math.max(0, extraMin - 1)
    let hi = extraMax + 1
    if (hi - lo < 4) {
      const mid = (lo + hi) / 2
      lo = Math.max(0, mid - 2)
      hi = lo + 4
    }
    return [lo, hi]
  }
  const pad = 0.8
  return [
    Math.min(baseDomain[0], Math.max(0, extraMin - pad)),
    Math.max(baseDomain[1], extraMax + pad),
  ]
}
