// Day-by-day scale data for the Body comp chart (HUD-556, simplified in
// HUD-557): readings and the trend on one calendar spine, and the axis. Pure,
// so test_body_daily.py runs it in node. The trend itself is bodyTrend.ts's
// 5-day half-life EWMA — the same figure the Dashboard and Food Goals show.
import { shiftDay } from '../hooks/useToday'
import type { TrendRow } from './bodyTrend'

export interface Day {
  date: string
  /** The day's reading (several in a day are averaged); null on a day without one. */
  raw: number | null
  /** The EWMA trend, interpolated between readings. */
  trend: number | null
  /** EWMA segment id (increments after a >10-day gap). */
  seg?: number | null
  /** True on days interpolated across a >10-day no-reading gap. */
  gap?: boolean
}

/** One row per day from `from` to `through`, inclusive: the series' row where
 *  it has one, an empty day elsewhere. */
export function onSpine(rows: TrendRow[], from: string, through: string): Day[] {
  const byDate = new Map(rows.map((r) => [r.date, r]))
  const out: Day[] = []
  for (let d = from; d <= through; d = shiftDay(d, 1)) {
    const r = byDate.get(d)
    out.push({
      date: d,
      raw: r?.raw ?? null,
      trend: r?.trend ?? null,
      seg: r?.seg ?? null,
      gap: r?.gap ?? false,
    })
  }
  return out
}

/** Both lanes on one spine: the last `range` days through `today`, or for
 *  a range reaching past the first reading, from that reading. A lane counts
 *  as present only when it has a reading inside the window, so a
 *  series that stopped before it isn't drawn as an empty 0–1 axis. */
export function chartSpine(
  weight: TrendRow[],
  fatPct: TrendRow[],
  today: string,
  range: number,
): { w: Day[]; f: Day[]; hasW: boolean; hasF: boolean } {
  const firsts = [weight, fatPct]
    .map((rows) => rows.find((r) => r.raw != null)?.date)
    .filter((d): d is string => !!d)
    .sort()
  const windowStart = shiftDay(today, -range)
  const from = firsts.length && firsts[0] > windowStart ? firsts[0] : windowStart
  const w = onSpine(weight, from, today)
  const f = onSpine(fatPct, from, today)
  const present = (days: Day[]) => days.some((d) => d.raw != null)
  return { w, f, hasW: present(w), hasF: present(f) }
}

/** The y-axis for a window: the trend always fits; a reading fits when it is
 *  within `maxDotSd` noise-SDs of the trend (a guest on the scale or extreme
 *  BIA hydration spike is clipped with an edge caret, not chased). At least
 *  `minSpan` wide, padded 8%. */
export function dailyDomain(days: Day[], sd: number | null, minSpan: number, maxDotSd = 3): [number, number] {
  const v: number[] = []
  for (const d of days) {
    if (d.trend != null) v.push(d.trend)
    if (d.raw != null && (d.trend == null || sd == null || Math.abs(d.raw - d.trend) <= maxDotSd * sd)) v.push(d.raw)
  }
  if (!v.length) return [0, 1]
  let lo = Math.min(...v)
  let hi = Math.max(...v)
  if (hi - lo < minSpan) {
    const mid = (hi + lo) / 2
    lo = mid - minSpan / 2
    hi = mid + minSpan / 2
  }
  const pad = (hi - lo) * 0.08
  return [lo - pad, hi + pad]
}

/** Round-step ticks (1, 2 or 5 × 10ⁿ) inside [lo, hi]. Guarantees at least 2
 *  ticks when possible so a lane never collapses to a single unreadable label
 *  (e.g. a 6-point body-fat span stepping to 5 and printing only "15%").
 *  No 2.5: a whole-unit label can't say 82.5, and a stone label rounds to the pound. */
export function niceTicks(lo: number, hi: number, target = 3): { ticks: number[]; step: number } {
  const span = hi - lo
  if (!Number.isFinite(span) || !(span > 0) || !Number.isFinite(target) || !(target > 0)) return { ticks: [], step: 1 }
  const raw = span / target
  const mag = 10 ** Math.floor(Math.log10(raw))
  const ladder = [0.2, 0.5, 1, 2, 5, 10].map((m) => Number((m * mag).toPrecision(6)))
  const ticksFor = (step: number): number[] => {
    const out: number[] = []
    for (let v = Math.ceil(lo / step - 1e-9) * step; v <= hi + 1e-9; v += step) out.push(Number(v.toFixed(6)))
    return out
  }
  let idx = ladder.findIndex((s) => s >= raw - 1e-12)
  if (idx < 0) idx = ladder.length - 1
  let step = ladder[idx]
  let ticks = ticksFor(step)
  // Step down if the chosen round step leaves fewer than 2 ticks in view.
  while (ticks.length < 2 && idx > 0) {
    idx -= 1
    step = ladder[idx]
    ticks = ticksFor(step)
  }
  return { ticks, step }
}

/** Decimals a tick label needs to say its tick exactly. */
export function tickDecimals(step: number): number {
  return step >= 1 ? 0 : step >= 0.1 ? 1 : 2
}
