// Body-composition trend math (HUD-249). Pure, so it can be tested in node.
import { shiftDay } from '../hooks/useToday'
import { formatDay } from './datetime'
import { chartBodyWeight, chartBodyWeightToKg, formatBodyWeight, formatBodyWeightDelta, type BodyWeightUnit } from './units'

export interface DayValue {
  date: string // YYYY-MM-DD
  value: number
}

export interface TrendRow {
  date: string
  raw: number | null
  trend: number | null
  band: [number, number] | null
  seg: number | null
  /** Interpolated inside a gap over GAP_DAYS: drawn, but no figure to show. */
  gap: boolean
}

export const GAP_DAYS = 10
export const NOISE_WINDOW_DAYS = 365
// About a 14-day moving average: an EWMA has the same
// mean lag as an N-day SMA at alpha = 2/(N+1), which for N = 14 is a half-life
// of 4.85 days. It was 7 for weight and 21 for fat and lean.
export const HALF_LIFE_DAYS = 5

const DAY_MS = 86_400_000

function dayNum(d: string): number {
  return Math.round(Date.parse(`${d.slice(0, 10)}T00:00:00Z`) / DAY_MS)
}

function dayStr(n: number): string {
  return shiftDay('1970-01-01', n)
}

/** Fat mass = weight × fat %, lean mass = weight × (1 − fat %), on the days
 *  that have both a weight and a fat %. */
export function composition(
  weight: DayValue[],
  fatPct: DayValue[],
): { fat: DayValue[]; lean: DayValue[] } {
  const pct = new Map(fatPct.map((p) => [p.date, p.value]))
  const fat: DayValue[] = []
  const lean: DayValue[] = []
  for (const w of weight) {
    const p = pct.get(w.date)
    if (p == null) continue
    fat.push({ date: w.date, value: (w.value * p) / 100 })
    lean.push({ date: w.date, value: (w.value * (100 - p)) / 100 })
  }
  return { fat, lean }
}

/** Robust outlier floor: scale-invariant (15% of body weight at 4×) so kg and
 *  lb make the exact same outlier decision, with a 1.5 floor (6 pts at 4×) for
 *  body-fat percentage series. */
const OUTLIER_SD_MULT = 4
const OUTLIER_REL_FLOOR = 0.0375
const OUTLIER_MIN_FLOOR = 1.5
const OUTLIER_MIN_RESIDUALS = 5

function medianOf(vals: number[]): number {
  const s = [...vals].sort((a, b) => a - b)
  const m = Math.floor(s.length / 2)
  return s.length % 2 ? s[m] : (s[m - 1] + s[m]) / 2
}

/** Time-aware EWMA: alpha = 1 − 0.5^(min(gap, halfLife) / halfLife).
 *  Capping the effective step at `halfLife` (max alpha 0.5) prevents a single
 *  noisy post-travel weigh-in after a 6–10 day gap from getting 70–75% weight
 *  and drawing a fake spike. Extreme single-day outliers (>4 robust SDs off
 *  prior trend, e.g. a guest on the scale) are held at the prior trend and do
 *  not advance `lastValidDay` (so a guest mid-vacation cannot suppress a real
 *  restart) and are excluded from `residualSd`.
 *  A reading more than GAP_DAYS after the previous accepted one starts a new
 *  segment (the trend restarts at the reading) so nothing carries across missing data.
 *  Input must be one reading per day, sorted. */
export function ewma(points: DayValue[], halfLife: number): { trend: number[]; segment: number[]; outliers: boolean[] } {
  const trend: number[] = []
  const segment: number[] = []
  const outliers: boolean[] = []
  let seg = 0
  let segResiduals: number[] = []
  let lastValidDay = 0
  points.forEach((p, i) => {
    const curDay = dayNum(p.date)
    if (i === 0) {
      trend.push(p.value)
      segment.push(0)
      outliers.push(false)
      lastValidDay = curDay
      return
    }
    const gap = curDay - lastValidDay
    if (gap > GAP_DAYS) {
      seg += 1
      segResiduals = []
      trend.push(p.value)
      outliers.push(false)
      lastValidDay = curDay
    } else {
      const prev = trend[i - 1]
      const diff = p.value - prev
      let isOutlier = false
      if (segResiduals.length >= OUTLIER_MIN_RESIDUALS) {
        const recent = segResiduals.slice(-60)
        const med = medianOf(recent)
        const mad = medianOf(recent.map((r) => Math.abs(r - med)))
        const robustSd = Math.max(1.4826 * mad, Math.abs(prev) * OUTLIER_REL_FLOOR, OUTLIER_MIN_FLOOR)
        isOutlier = Math.abs(diff) > OUTLIER_SD_MULT * robustSd
      }
      if (isOutlier) {
        trend.push(prev)
        outliers.push(true)
      } else {
        const alpha = 1 - Math.pow(0.5, Math.min(gap, halfLife) / halfLife)
        trend.push(prev + alpha * diff)
        segResiduals.push(diff)
        outliers.push(false)
        lastValidDay = curDay
      }
    }
    segment.push(seg)
  })
  return { trend, segment, outliers }
}

/** Standard deviation of the one-step-ahead residual (reading − the trend
 *  before it was seen) over the trailing window ending at the last reading;
 *  scoring a reading against a trend that already includes it would narrow the
 *  band. It is the noise of a single reading around the trend, not a
 *  confidence interval on the trend, which averages many readings and is much
 *  steadier. Segment starts and rejected outliers are skipped. Null with fewer
 *  than 3 residuals. */
export function residualSd(
  points: DayValue[],
  trend: number[],
  segment: number[],
  outliers?: boolean[],
): number | null {
  if (!points.length) return null
  const end = dayNum(points[points.length - 1].date)
  const res: number[] = []
  points.forEach((p, i) => {
    if (i === 0 || segment[i] !== segment[i - 1] || outliers?.[i]) return
    if (end - dayNum(p.date) < NOISE_WINDOW_DAYS) res.push(p.value - trend[i - 1])
  })
  if (res.length < 3) return null
  const mean = res.reduce((a, b) => a + b, 0) / res.length
  const v = res.reduce((a, b) => a + (b - mean) ** 2, 0) / (res.length - 1)
  return Math.sqrt(v)
}

/** One row per calendar day from the first reading to `through`. The trend is
 *  interpolated between consecutive readings, across a gap longer than
 *  GAP_DAYS too, so the line and band are continuous (HUD-271); the EWMA
 *  still restarts after such a gap. */
export function buildRows(
  points: DayValue[],
  halfLife: number,
  through: string,
): { rows: TrendRow[]; sd: number | null; outliers: boolean[] } {
  if (!points.length) return { rows: [], sd: null, outliers: [] }
  const { trend, segment, outliers } = ewma(points, halfLife)
  const sd = residualSd(points, trend, segment, outliers)
  const raw = new Map(points.map((p) => [p.date, p.value]))
  const at = new Map(points.map((p, i) => [dayNum(p.date), i]))
  const first = dayNum(points[0].date)
  const last = dayNum(points[points.length - 1].date)
  const rows: TrendRow[] = []
  let prev = 0
  for (let n = first; n <= Math.max(last, dayNum(through)); n++) {
    const date = dayStr(n)
    let t: number | null = null
    let gap = false
    if (n <= last) {
      const i = at.get(n)
      if (i != null) {
        t = trend[i]
        prev = i
      } else {
        const next = points.findIndex((p, j) => j > prev && dayNum(p.date) > n)
        if (next > 0) {
          const a = dayNum(points[prev].date)
          const b = dayNum(points[next].date)
          t = trend[prev] + ((trend[next] - trend[prev]) * (n - a)) / (b - a)
          gap = b - a > GAP_DAYS
        }
      }
    }
    rows.push({
      date,
      raw: raw.get(date) ?? null,
      trend: t,
      band: t != null && sd != null ? [t - sd, t + sd] : null,
      seg: t != null ? segment[at.get(n) ?? prev] : null,
      gap,
    })
  }
  return { rows, sd, outliers }
}

/** The trend now, and its change over the last `days` days (null when the
 *  series doesn't reach back that far). `significant` is true only when the
 *  change exceeds the noise band. */
export function trendDelta(
  rows: TrendRow[],
  sd: number | null,
  days = 28,
): { value: number | null; delta: number | null; significant: boolean; asOf: string | null; endDate: string | null } {
  let i = rows.length - 1
  while (i >= 0 && rows[i].trend == null) i--
  if (i < 0) return { value: null, delta: null, significant: false, asOf: null, endDate: null }
  const value = rows[i].trend as number
  // The date the figure is as of, only when it is stale (no reading in 10+ days).
  const asOf = rows.length - 1 - i > GAP_DAYS ? rows[i].date : null
  const j = i - days
  const past = j >= 0 && rows[j].seg === rows[i].seg ? rows[j].trend : null
  if (past == null) return { value, delta: null, significant: false, asOf, endDate: rows[i].date }
  const delta = value - past
  return { value, delta, significant: sd != null && Math.abs(delta) > sd, asOf, endDate: rows[i].date }
}

/** A fixed axis from the trend and its band (raw outliers are clipped, not
 *  chased): whole units, at least `minSpan` wide. */
export function fixedDomain(rows: TrendRow[], minSpan: number): [number, number] {
  const v = rows.flatMap((r) => (r.band ? r.band : r.trend != null ? [r.trend] : []))
  if (!v.length) return [0, 1]
  let lo = Math.floor(Math.min(...v)) - 1
  let hi = Math.ceil(Math.max(...v)) + 1
  if (hi - lo < minSpan) {
    const mid = (hi + lo) / 2
    lo = Math.floor(mid - minSpan / 2)
    hi = lo + minSpan
  }
  return [lo, hi]
}

/** Readings per calendar day, averaged when there are several, so weight and
 *  fat % pair up by day. Sorted. */
export function cleanDaily(s: { date: string; value: number | null }[] | undefined): DayValue[] {
  const byDay = new Map<string, number[]>()
  for (const d of s ?? []) {
    if (d.value == null) continue
    const day = d.date.slice(0, 10)
    byDay.set(day, [...(byDay.get(day) ?? []), d.value])
  }
  return [...byDay]
    .sort(([a], [b]) => (a < b ? -1 : 1))
    .map(([date, v]) => ({ date, value: v.reduce((a, b) => a + b, 0) / v.length }))
}

// `mass` panels are in the person's body-weight unit (HUD-425): plotted as
// `chartBodyWeight` numbers (kg, or pounds for lb and stone) and formatted
// through lib/units.
export const PANELS = [
  // Weight has no good direction, so its delta is never colored.
  { key: 'weight' as const, title: 'Weight', unit: 'mass', deltaUnit: 'mass', goodWhenUp: null },
  // A change in body fat % is in percentage points (HUD-273).
  { key: 'pct' as const, title: 'Body fat', unit: '%', deltaUnit: 'pts', goodWhenUp: false },
  { key: 'fat' as const, title: 'Fat mass', unit: 'mass', deltaUnit: 'mass', goodWhenUp: false },
  { key: 'lean' as const, title: 'Lean mass', unit: 'mass', deltaUnit: 'mass', goodWhenUp: true },
]

export type PanelKey = (typeof PANELS)[number]['key']

export interface PanelData {
  all: TrendRow[]
  sd: number | null
  domain: [number, number]
  shown: TrendRow[]
}

/** Scale canonical-kg trend rows and residual SD to the requested display unit. */
function scaleMass(
  built: { rows: TrendRow[]; sd: number | null },
  wu: BodyWeightUnit,
): { rows: TrendRow[]; sd: number | null } {
  if (wu === 'kg') return built
  const k = chartBodyWeight(1, wu)
  return {
    sd: built.sd != null ? built.sd * k : null,
    rows: built.rows.map((r) => ({
      ...r,
      raw: r.raw != null ? r.raw * k : null,
      trend: r.trend != null ? r.trend * k : null,
      band: r.band ? [r.band[0] * k, r.band[1] * k] : null,
    })),
  }
}

/** Every panel's rows over the full history (the band is a trailing year and
 *  the trend needs its warm-up), and the last `days` days to draw, with raw
 *  readings outside the fixed axis clipped. Mass panels run EWMA & outlier
 *  detection in canonical kg before scaling to `wu`, guaranteeing exact
 *  kg/lb/st invariance and TS↔Python parity. Fat % and derived masses are
 *  dropped on days whose weight reading was flagged as a guest outlier. */
export function bodyPanels(
  weight: { date: string; value: number | null }[] | undefined,
  fatPct: { date: string; value: number | null }[] | undefined,
  today: string,
  days: number,
  wu: BodyWeightUnit = 'kg',
): Record<PanelKey, PanelData> {
  const wKg = cleanDaily(weight)
  const wBuilt = buildRows(wKg, HALF_LIFE_DAYS, today)
  const weightOutlierDays = new Set(
    wKg.filter((_, i) => wBuilt.outliers[i]).map((p) => p.date),
  )
  const pct = cleanDaily(fatPct).filter((p) => !weightOutlierDays.has(p.date))
  const { fat, lean } = composition(
    wKg.filter((p) => !weightOutlierDays.has(p.date)),
    pct,
  )
  const from = shiftDay(today, -days)
  const finalize = (built: { rows: TrendRow[]; sd: number | null }): PanelData => {
    const shown = built.rows.filter((r) => r.date >= from)
    const [lo, hi] = fixedDomain(shown, 4)
    return {
      all: built.rows,
      sd: built.sd,
      domain: [lo, hi],
      shown: shown.map((r) => (r.raw != null && (r.raw < lo || r.raw > hi) ? { ...r, raw: null } : r)),
    }
  }
  return {
    weight: finalize(scaleMass(wBuilt, wu)),
    pct: finalize(buildRows(pct, HALF_LIFE_DAYS, today)),
    fat: finalize(scaleMass(buildRows(fat, HALF_LIFE_DAYS, today), wu)),
    lean: finalize(scaleMass(buildRows(lean, HALF_LIFE_DAYS, today), wu)),
  }
}

/** The panels that have at least one reading. */
export function visiblePanels(panels: Record<PanelKey, PanelData>) {
  return PANELS.filter((p) => panels[p.key].all.some((r) => r.raw != null))
}

/** Current EWMA trend + 4-week delta for weight (kg) and body fat (%).
 *  Uses the exact same 5-day half-life EWMA as `bodyPanels` so the dashboard
 *  tiles, Food & Body panel, Food Goals, and Body Composition page always
 *  show the same figure. */
export function headlineTrends(
  weight: { date: string; value: number | null }[] | undefined,
  fatPct: { date: string; value: number | null }[] | undefined,
  today: string,
) {
  const wKg = cleanDaily(weight)
  const w = buildRows(wKg, HALF_LIFE_DAYS, today)
  const weightOutlierDays = new Set(
    wKg.filter((_, i) => w.outliers[i]).map((p) => p.date),
  )
  const p = buildRows(cleanDaily(fatPct).filter((d) => !weightOutlierDays.has(d.date)), HALF_LIFE_DAYS, today)
  return {
    weight: trendDelta(w.rows, w.sd),
    pct: trendDelta(p.rows, p.sd),
  }
}

type Headline = ReturnType<typeof trendDelta>

/** The body figures a summary shows (Dashboard tiles, Food Goals), from the
 *  same trend as Body comp, with one source per figure set:
 *  - while the trend is loading, nothing (no flash of another source);
 *  - with a weight trend, weight and fat % both come from the trend, and the
 *    4-week deltas are the trend's (null when it doesn't reach back 28 days
 *    in one segment, never a different backend figure under the same label);
 *  - with no trend at all, the latest reading and the backend's 30-day change.
 *  Weight has no good direction, so only fat % carries a tone, and only when
 *  its change clears the noise band. */
export function headlineFigures(
  t: { weight: Headline; pct: Headline; isLoading: boolean },
  fallback: { weight?: number | null; fatRatio?: number | null; weightChange?: number | null; fatChange?: number | null },
) {
  if (t.isLoading) {
    return { loading: true, fromTrend: false, weight: null, weightDelta: null, fat: null, fatDelta: null,
             fatTone: null as 'good' | 'bad' | null, asOf: null as string | null }
  }
  const fromTrend = t.weight.value != null
  const fat = fromTrend ? t.pct.value : fallback.fatRatio ?? null
  const fatDelta = fromTrend ? t.pct.delta : fallback.fatChange ?? null
  const fatTone: 'good' | 'bad' | null =
    fromTrend && t.pct.delta != null && t.pct.significant ? (t.pct.delta > 0 ? 'bad' : 'good') : null
  return {
    loading: false,
    fromTrend,
    weight: fromTrend ? t.weight.value : fallback.weight ?? null,
    weightDelta: fromTrend ? t.weight.delta : fallback.weightChange ?? null,
    fat,
    fatDelta,
    fatTone,
    asOf: fromTrend ? t.weight.asOf : null,
  }
}

/** A figure with its unit: "18.3%", and for a mass panel "75.5 kg",
 *  "213.2 lb" or "15 st 3 lb" (`v` in `chartBodyWeight` numbers). */
export const withUnit = (v: number, unit: string, wu: BodyWeightUnit = 'kg') =>
  unit === 'mass' ? formatBodyWeight(chartBodyWeightToKg(v, wu), wu) : `${v.toFixed(1)}${unit === '%' ? '%' : ` ${unit}`}`

/** A mass panel's figure apart from its unit, for `Metric`. */
export function massParts(v: number | null, wu: BodyWeightUnit): { value: string | null; unit: string } {
  if (v == null) return { value: null, unit: wu }
  const text = formatBodyWeight(chartBodyWeightToKg(v, wu), wu)
  const cut = text.lastIndexOf(' ')
  return { value: text.slice(0, cut), unit: text.slice(cut + 1) }
}

/** The 4-week change under a tile's figure. Colored only when it exceeds the
 *  noise band (HUD-249); inside the band it is muted gray. */
export function deltaSub(
  d: { delta: number | null; significant: boolean },
  goodWhenUp: boolean | null,
  unit: string,
  wu: BodyWeightUnit = 'kg',
): { sub?: string; subClass?: string } {
  if (d.delta == null) return {}
  let sub: string
  let zero: boolean
  if (unit === 'mass') {
    const text = formatBodyWeightDelta(chartBodyWeightToKg(d.delta, wu), wu)
    zero = !/^[+−]/.test(text)
    sub = `${text} 4w`
  } else {
    const shown = (Math.abs(d.delta) < 0.05 ? 0 : d.delta).toFixed(1)
    zero = Number(shown) === 0
    sub = `${Number(shown) > 0 ? '+' : ''}${shown} ${unit} 4w`
  }
  if (!d.significant || goodWhenUp == null || zero) {
    return { sub, subClass: 'text-neutral-500 dark:text-neutral-400' }
  }
  const good = goodWhenUp ? d.delta > 0 : d.delta < 0
  return {
    sub,
    subClass: good ? 'text-green-600 dark:text-green-400' : 'text-red-600 dark:text-red-400',
  }
}

export interface TooltipLines {
  date: string
  trend: string | null
  /** "No reading" when the day has none; `reading` is then null. */
  reading: string | null
  range: string | null
}

/** What the tooltip says for one day (HUD-474): the date (with the year on
 *  ranges over a year), the trend the line draws that day (interpolated inside
 *  a gap too), the day's reading, and the band as "lo – hi unit". Rounded the
 *  same as the headline. `row` is the unclipped row, so a reading outside the
 *  axis still shows. */
export function tooltipLines(row: TrendRow, unit: string, wu: BodyWeightUnit = 'kg', withYear = false): TooltipLines {
  const day = formatDay(row.date, { weekday: 'short', day: 'numeric', month: 'short' })
  const date = withYear ? `${day} '${row.date.slice(2, 4)}` : day
  let range: string | null = null
  if (row.band) {
    if (unit === 'mass') {
      // "94.1 – 96.3 kg"; stone ends keep their own units ("15 st 2 lb – 15 st 4 lb").
      const lo = withUnit(row.band[0], unit, wu)
      const hi = withUnit(row.band[1], unit, wu)
      range = wu === 'st' ? `${lo} – ${hi}` : `${lo.slice(0, lo.lastIndexOf(' '))} – ${hi}`
    } else {
      range = `${row.band[0].toFixed(1)} – ${row.band[1].toFixed(1)}${unit === '%' ? '%' : ` ${unit}`}`
    }
  }
  return {
    date,
    trend: row.trend != null ? withUnit(row.trend, unit, wu) : null,
    reading: row.raw != null ? withUnit(row.raw, unit, wu) : null,
    range,
  }
}

/** The tooltip for the hovered day: `label` is the chart's x value, looked up
 *  in the unclipped rows. The year shows on ranges longer than 90 days. */
export function tooltipForLabel(
  rows: TrendRow[],
  label: unknown,
  unit: string,
  wu: BodyWeightUnit,
  days: number,
): TooltipLines | null {
  if (typeof label !== 'string') return null
  const day = label.slice(0, 10)
  const row = rows.find((r) => r.date === day)
  return row ? tooltipLines(row, unit, wu, days > 90) : null
}
