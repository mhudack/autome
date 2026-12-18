import type { TrendPoint } from '../../hooks/useWithings'

// The chart component that lived here was unused and went in HUD-425; the
// dashboard's Food & Body panel (CaltrackPanel) draws these points.

export interface WeightFatPoint {
  date: string
  weight: number | null
  fat: number | null
  /** Weight relative to the first reading in the window — what the bars plot. */
  weightDelta: number | null
}

/** Fold the two Withings series into one row per day across the whole window.
 *
 * The trend endpoints return raw measurements, so a day you stepped on the
 * scale twice yields two rows — keep the last. Weight and fat come back as
 * separate series that usually but not always share dates (a measurement can
 * carry weight with no fat reading), so readings are merged by date.
 *
 * Days with no reading still get a row BETWEEN readings. Scale readings are
 * sparse — ten in a month, days apart — and on a categorical axis dropping the
 * empty ones would space them evenly, stretching a one-day gap to the same
 * width as a six-day one. The gaps carry information, so they stay.
 *
 * The window is then trimmed to the first and last actual reading. Leaving it
 * running to today meant a fortnight off the scale drew a fortnight of empty
 * chart — the line stopping a third of the way across with the axis marching
 * on without it. Trimming the ends costs nothing the interior spacing was
 * protecting: what mattered was that a six-day gap look six times a one-day
 * gap, and it still does. */
export function mergeWeightFat(
  weight: TrendPoint[] | undefined,
  fat: TrendPoint[] | undefined,
  days: number,
): WeightFatPoint[] {
  const readings = new Map<string, { weight: number | null; fat: number | null }>()
  const at = (date: string) => {
    let r = readings.get(date)
    if (!r) {
      r = { weight: null, fat: null }
      readings.set(date, r)
    }
    return r
  }
  for (const p of weight ?? []) {
    if (p.value != null) at(p.date).weight = p.value
  }
  for (const p of fat ?? []) {
    if (p.value != null) at(p.date).fat = p.value
  }
  if (readings.size === 0) return []

  // Matches the backend window: `days` back from today, both ends inclusive.
  const rows: WeightFatPoint[] = []
  const cursor = new Date()
  cursor.setHours(12, 0, 0, 0) // midday, so a DST shift can't skip a day
  cursor.setDate(cursor.getDate() - days)
  for (let i = 0; i <= days; i++) {
    const y = cursor.getFullYear()
    const m = String(cursor.getMonth() + 1).padStart(2, '0')
    const d = String(cursor.getDate()).padStart(2, '0')
    const date = `${y}-${m}-${d}`
    const r = readings.get(date)
    rows.push({ date, weight: r?.weight ?? null, fat: r?.fat ?? null, weightDelta: null })
    cursor.setDate(cursor.getDate() + 1)
  }

  // Trim to the data. Everything before the first reading and after the last
  // is blank axis, and the trailing stretch grows by a day every day the scale
  // goes unused.
  const first = rows.findIndex((r) => r.weight != null || r.fat != null)
  if (first === -1) return []
  let last = rows.length - 1
  while (last > first && rows[last].weight == null && rows[last].fat == null) last--
  const trimmed = rows.slice(first, last + 1)

  // Bars are change from the first reading in the window, which gives them an
  // honest zero. Plotting absolute weight as bars would either start the axis
  // at 0 — thirty identical full-height bars — or truncate it, which makes bar
  // length misstate the proportion it appears to encode.
  const baseline = trimmed.find((r) => r.weight != null)?.weight
  if (baseline != null) {
    for (const r of trimmed) {
      if (r.weight != null) r.weightDelta = Math.round((r.weight - baseline) * 100) / 100
    }
  }
  return trimmed
}

/** Net change across the window for one series — first reading to last,
 * ignoring the days with no measurement. */
export function netChange(points: WeightFatPoint[], key: 'weight' | 'fat'): number | null {
  const values = points.map((p) => p[key]).filter((v): v is number => v != null)
  if (values.length < 2) return null
  return values[values.length - 1] - values[0]
}
