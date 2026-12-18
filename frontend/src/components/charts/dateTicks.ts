import { formatDay } from '../../lib/datetime'

// Long-date-axis tick helpers, Recharts-free so custom-SVG panels (Body comp,
// HUD-556) can use them without pulling vendor-charts. panelKit re-exports them.

/** Ticks for a long date axis (weeks to years) that can't collide at phone
 *  width (343px): at most `max` evenly spaced month starts, or year starts
 *  once the span passes 13 months. Values are taken from `dates`, so they
 *  work on a category axis. */
export function longTicks(dates: string[], max = 5): { ticks: string[]; years: boolean } {
  const sorted = [...dates].filter(Boolean).sort()
  if (sorted.length < 2) return { ticks: sorted, years: false }
  const monthIndex = (d: string) => Number(d.slice(0, 4)) * 12 + Number(d.slice(5, 7))
  const years = monthIndex(sorted[sorted.length - 1]) - monthIndex(sorted[0]) > 13
  const unit = years ? 4 : 7 // "2025" vs "2025-10"
  const firsts: string[] = []
  let last = ''
  for (const d of sorted) {
    const k = d.slice(0, unit)
    if (k !== last) { firsts.push(d); last = k }
  }
  // The first point's month (or year) began before the data did, so its tick
  // could sit right against the next one; it goes when there are others.
  const starts = firsts.length > 2 ? firsts.slice(1) : firsts
  const step = Math.ceil(starts.length / max)
  return { ticks: starts.filter((_, i) => i % step === 0), years }
}

/** "Feb", with the year on the first tick and at January ("Jan '26");
 *  "2026" on a years axis. */
export function longTickLabel(v: string, i: number, years: boolean): string {
  if (years) return v.slice(0, 4)
  const m = formatDay(v, { month: 'short' })
  return i === 0 || v.slice(5, 7) === '01' ? `${m} '${v.slice(2, 4)}` : m
}

/** Tick text that starts at its tick instead of centering on it when the tick
 *  sits within `EDGE_PX` of the left edge, so "Nov '25" isn't clipped to
 *  "ov '25" at the start of the axis. */
export const EDGE_PX = 30
export function edgeAwareAnchor(x: number): 'start' | 'middle' {
  return x < EDGE_PX ? 'start' : 'middle'
}

