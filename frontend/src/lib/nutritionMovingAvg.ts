/**
 * 14-day trailing moving average helpers for nutrition graphs (HUD-530).
 *
 * Conventions (matching THEME.md and panelKit.tsx):
 * - 14-day calendar trailing window: [date - 13d, date] inclusive.
 * - Lookback fetch: displayDays + 13 (e.g. 43 days for a 30-day chart) so Day 1
 *   of the visible chart already has a full 14-day trailing window with no
 *   left-edge truncation.
 * - Minimum valid days guard: 7 of 14 days (matches THEME.md / DemoJournal's
 *   14-day moving average rule) so sparse or warming-up windows never spike on
 *   1–2 isolated days.
 * - Unfinished today is excluded via `excludeDate`: partial intake on the
 *   current day never drags down the 14-day moving average or emits a distorted
 *   trailing point on today.
 */

export const NUTRITION_MA_WINDOW = 14
export const NUTRITION_MA_MIN_DAYS = 7
export const NUTRITION_MA_LOOKBACK = NUTRITION_MA_WINDOW - 1

const ISO_DATE_RE = /^(\d{4})-(\d{2})-(\d{2})$/
const MS_PER_DAY = 86_400_000

/** Number of days to fetch so a `displayDays` chart has a full trailing
 *  14-day moving average starting on its first visible day. */
export function nutritionFetchDays(displayDays: number): number {
  return Math.max(1, Math.floor(displayDays)) + NUTRITION_MA_LOOKBACK
}

/** Return the trailing `displayDays` slice for rendering and header summaries
 *  while leaving earlier lookback days strictly for moving-average warm-up. */
export function sliceVisibleNutritionDays<T>(allDays: readonly T[], displayDays: number): T[] {
  const n = Math.floor(displayDays)
  if (n <= 0 || allDays.length === 0) return []
  return allDays.length > n ? allDays.slice(allDays.length - n) : allDays.slice()
}

/** Parse a YYYY-MM-DD calendar date into an integer UTC day index, or null. */
export function parseIsoDayNumber(iso: string): number | null {
  const m = ISO_DATE_RE.exec(iso)
  if (!m) return null
  const y = Number(m[1])
  const mo = Number(m[2])
  const d = Number(m[3])
  const ms = Date.UTC(y, mo - 1, d)
  const dt = new Date(ms)
  if (dt.getUTCFullYear() !== y || dt.getUTCMonth() !== mo - 1 || dt.getUTCDate() !== d) {
    return null
  }
  return Math.floor(ms / MS_PER_DAY)
}

export interface NutritionMovingAverageOptions {
  /** Calendar window length in days (default 14). */
  window?: number
  /** Minimum valid days required inside the window to emit a value (default 7). */
  minValues?: number
  /** ISO date (YYYY-MM-DD) for unfinished today; this date and any later date
   *  are excluded from window inputs and emit null. */
  excludeDate?: string | null
}

/**
 * Compute a trailing calendar-day moving average over `historyDays` and align
 * the result 1:1 with `visibleDays` by `date`.
 *
 * Uses calendar-day distance (`curDay - prevDay < window`), so missing/unlogged
 * days or pre-filtered sparse arrays never stretch the window past 14 calendar
 * days. Rounds to 1 decimal place (matching `panelKit.tsx`'s `movingAverage`).
 */
export function computeNutritionMovingAverage<T extends { date: string }>(
  historyDays: readonly T[],
  visibleDays: readonly T[],
  getValue: (day: T) => number | null | undefined,
  options: NutritionMovingAverageOptions = {},
): (number | null)[] {
  if (visibleDays.length === 0) return []
  const window = Math.max(1, Math.floor(options.window ?? NUTRITION_MA_WINDOW))
  const minValues = Math.max(1, Math.floor(options.minValues ?? NUTRITION_MA_MIN_DAYS))
  const excludeNum = options.excludeDate ? parseIsoDayNumber(options.excludeDate) : null

  // Merge historyDays and visibleDays by date (visibleDays takes precedence on
  // overlap so callers passing only visibleDays work identically).
  const byDate = new Map<string, { date: string; dayNum: number; val: number | null }>()
  const ingest = (list: readonly T[]) => {
    for (const row of list) {
      const dayNum = parseIsoDayNumber(row.date)
      if (dayNum == null) continue
      const raw = getValue(row)
      const val = raw != null && Number.isFinite(raw) ? raw : null
      byDate.set(row.date, { date: row.date, dayNum, val })
    }
  }
  ingest(historyDays)
  ingest(visibleDays)

  const ordered = Array.from(byDate.values()).sort((a, b) => a.dayNum - b.dayNum)
  const maByDate = new Map<string, number | null>()

  for (let i = 0; i < ordered.length; i++) {
    const cur = ordered[i]
    if (excludeNum != null && cur.dayNum >= excludeNum) {
      maByDate.set(cur.date, null)
      continue
    }
    let sum = 0
    let count = 0
    for (let j = i; j >= 0; j--) {
      const prev = ordered[j]
      if (cur.dayNum - prev.dayNum >= window) break
      if (excludeNum != null && prev.dayNum >= excludeNum) continue
      if (prev.val != null) {
        sum += prev.val
        count += 1
      }
    }
    maByDate.set(cur.date, count >= minValues ? Math.round((sum / count) * 10) / 10 : null)
  }

  return visibleDays.map((d) => maByDate.get(d.date) ?? null)
}

/** Return the most recent finite non-null moving-average value, or null. */
export function latestMovingAverage(values: readonly (number | null | undefined)[]): number | null {
  for (let i = values.length - 1; i >= 0; i--) {
    const v = values[i]
    if (v != null && Number.isFinite(v)) return v
  }
  return null
}

/** Trim only leading and trailing empty rows while preserving all intervening
 *  gap rows so categorical charts (`connectNulls={false}`) break across unlogged
 *  gaps instead of bridging them as adjacent points. */
export function trimEmptyChartEdges<T>(
  rows: readonly T[],
  hasValue: (row: T) => boolean,
): T[] {
  let first = -1
  let last = -1
  for (let i = 0; i < rows.length; i++) {
    if (hasValue(rows[i])) {
      if (first === -1) first = i
      last = i
    }
  }
  return first === -1 ? [] : rows.slice(first, last + 1)
}

/** Build an SVG path that breaks cleanly across null gaps and omits single-point
 *  segments (matching Recharts `connectNulls={false}`). */
export function buildSegmentedLinePath(
  values: readonly (number | null | undefined)[],
  toX: (i: number) => number,
  toY: (v: number) => number,
): string {
  const segments: string[] = []
  let current: string[] = []

  const flush = () => {
    if (current.length >= 2) {
      segments.push(`M${current[0]} ${current.slice(1).map((pt) => `L${pt}`).join(' ')}`)
    }
    current = []
  }

  for (let i = 0; i < values.length; i++) {
    const v = values[i]
    if (v == null || !Number.isFinite(v)) {
      flush()
      continue
    }
    const x = toX(i)
    const y = toY(v)
    if (!Number.isFinite(x) || !Number.isFinite(y)) {
      flush()
      continue
    }
    current.push(`${x.toFixed(1)},${y.toFixed(1)}`)
  }
  flush()
  return segments.join(' ')
}
