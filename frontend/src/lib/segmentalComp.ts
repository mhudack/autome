import type {
  RegionalTrainingDay,
  SegmentKey,
  SegmentValues,
  SegmentalScanPoint,
  SegmentalSymmetry,
  TrainableRegion,
} from '../hooks/useWithings'
import type { AnatomyFigure } from '../hooks/useWorkouts'
import { shiftDay } from '../hooks/useToday'
import { BODY_SEGMENT_IDS, type BodySegmentId } from '../components/workouts/muscleAnatomyPaths'

export type SegmentalMetric = 'muscle_mass' | 'fat_ratio' | 'fat_mass' | 'fat_free_mass'
export type ReadoutMode = 'last' | 'avg7' | 'avg14' | 'change'

export const SEGMENT_TO_REGION: Record<BodySegmentId, TrainableRegion> = {
  torso: 'torso',
  left_arm: 'arms',
  right_arm: 'arms',
  left_leg: 'legs',
  right_leg: 'legs',
}

export const REGION_LABELS: Record<TrainableRegion, string> = {
  torso: 'Torso',
  arms: 'Arms',
  legs: 'Legs',
}

export const METRIC_META: Record<
  SegmentalMetric,
  { label: string; short: string; kind: 'mass' | 'pct'; accentLight: string; accentDark: string; dotColor: string }
> = {
  muscle_mass: {
    label: 'Muscle Mass',
    short: 'Muscle',
    kind: 'mass',
    accentLight: '#b91c1c',
    accentDark: '#f87171',
    dotColor: '#dc2626',
  },
  fat_ratio: {
    label: 'Fat %',
    short: 'Fat %',
    kind: 'pct',
    accentLight: '#a16207',
    accentDark: '#facc15',
    dotColor: '#eab308',
  },
  fat_mass: {
    label: 'Fat Mass',
    short: 'Fat',
    kind: 'mass',
    accentLight: '#a16207',
    accentDark: '#facc15',
    dotColor: '#eab308',
  },
  fat_free_mass: {
    label: 'Fat-Free Mass',
    short: 'Fat-Free',
    kind: 'mass',
    accentLight: '#334155',
    accentDark: '#cbd5e1',
    dotColor: '#64748b',
  },
}

export function dateToUtcMs(day: string): number {
  return Date.parse(`${day.slice(0, 10)}T00:00:00Z`)
}

export function shiftIsoDay(day: string, deltaDays: number): string {
  return shiftDay(day, deltaDays)
}

function clamp(v: number, lo: number, hi: number): number {
  return Math.max(lo, Math.min(hi, v))
}

function lerpHex(hexA: string, hexB: string, t: number): string {
  const u = clamp(t, 0, 1)
  const a = parseInt(hexA.slice(1), 16)
  const b = parseInt(hexB.slice(1), 16)
  const r = Math.round(((a >> 16) & 255) + (((b >> 16) & 255) - ((a >> 16) & 255)) * u)
  const g = Math.round(((a >> 8) & 255) + (((b >> 8) & 255) - ((a >> 8) & 255)) * u)
  const bl = Math.round((a & 255) + ((b & 255) - (a & 255)) * u)
  return `#${((1 << 24) | (r << 16) | (g << 8) | bl).toString(16).slice(1)}`
}

function sampleRamp(stops: readonly string[], t: number): string {
  const u = clamp(t, 0, 1)
  const idx = u * (stops.length - 1)
  const lo = Math.floor(idx)
  const hi = Math.min(stops.length - 1, lo + 1)
  return lerpHex(stops[lo], stops[hi], idx - lo)
}

/**
 * Color for a segment in snapshot / average mode:
 * - Muscle Mass -> Red ramp
 * - Fat % / Fat Mass -> Yellow / gold ramp (sex-aware reference band for Fat %)
 * - Fat-Free Mass -> Neutral studio slate ramp
 */
export function segmentMetricColor(
  metric: SegmentalMetric,
  value: number | null,
  minVal: number,
  maxVal: number,
  dark: boolean,
  figure: AnatomyFigure,
): string {
  if (value == null || !Number.isFinite(value)) {
    return dark ? '#3f3f46' : '#cbd5e1'
  }

  let t: number
  if (metric === 'fat_ratio') {
    const lo = figure === 'female' ? 14 : 6
    const hi = figure === 'female' ? 44 : 36
    t = clamp((value - lo) / (hi - lo), 0, 1)
  } else {
    const span = maxVal - minVal
    t = span > 0.05 ? clamp((value - minVal) / span, 0, 1) : 0.62
  }

  if (metric === 'muscle_mass') {
    const stops = dark
      ? ['#5c1c22', '#991b1b', '#dc2626', '#f87171']
      : ['#fecaca', '#ef4444', '#dc2626', '#991b1b']
    return sampleRamp(stops, 0.14 + t * 0.86)
  }
  if (metric === 'fat_ratio' || metric === 'fat_mass') {
    const stops = dark
      ? ['#4a3d10', '#a16207', '#eab308', '#fde047']
      : ['#fef9c3', '#fde047', '#eab308', '#ca8a04']
    return sampleRamp(stops, 0.10 + t * 0.90)
  }
  const stops = dark
    ? ['#334155', '#475569', '#94a3b8', '#e2e8f0']
    : ['#cbd5e1', '#94a3b8', '#475569', '#1e293b']
  return sampleRamp(stops, 0.15 + t * 0.85)
}

/**
 * Diverging color for a segment in `Change` mode over the selected date range:
 * - Muscle / Fat-Free: positive gain -> red, steady -> neutral slate, loss -> cool slate-blue
 * - Fat % / Fat Mass: increase -> yellow/amber, steady -> neutral slate, decrease -> emerald
 *
 * For mass metrics, uses relative % change against baseline (when available) so
 * meaningful limb changes (+0.3 kg on a 4 kg arm = +7.5%) are not washed out by
 * larger torso kg magnitudes.
 */
export function segmentChangeColor(
  metric: SegmentalMetric,
  delta: number | null,
  maxAbsDelta: number,
  dark: boolean,
  baselineVal?: number | null,
): string {
  const neutral = dark ? '#52525b' : '#cbd5e1'
  if (delta == null || !Number.isFinite(delta)) return neutral

  let norm: number
  if (metric !== 'fat_ratio' && baselineVal != null && Number.isFinite(baselineVal) && baselineVal > 0.5) {
    // Ignore sub-0.05 kg BIA noise floor; saturate at ~8% relative change
    if (Math.abs(delta) < 0.05) return neutral
    const relPct = (delta / baselineVal) * 100
    norm = clamp(relPct / 8.0, -1, 1)
  } else {
    const scale = Math.max(metric === 'fat_ratio' ? 2.5 : 0.6, maxAbsDelta)
    norm = clamp(delta / scale, -1, 1)
  }
  if (Math.abs(norm) < 0.06) return neutral

  if (metric === 'fat_ratio' || metric === 'fat_mass') {
    if (norm > 0) {
      // Fat increase -> yellow/gold
      return lerpHex(neutral, dark ? '#facc15' : '#eab308', norm)
    }
    // Fat reduction -> calm emerald
    return lerpHex(neutral, dark ? '#34d399' : '#059669', -norm)
  }

  // Muscle / Fat-free: gain -> red, loss -> cool blue-slate
  if (norm > 0) {
    return lerpHex(neutral, dark ? '#ef4444' : '#dc2626', norm)
  }
  return lerpHex(neutral, dark ? '#60a5fa' : '#2563eb', -norm)
}

export function computeSymmetry(
  segments: Partial<Record<SegmentKey, SegmentValues>>,
): SegmentalSymmetry {
  const pair = (l: number | null | undefined, r: number | null | undefined): [number | null, number | null] => {
    if (l == null || r == null) return [null, null]
    const diff = Number((l - r).toFixed(2))
    const avg = (l + r) / 2
    const pct = avg > 0 ? Number(((diff / avg) * 100).toFixed(1)) : null
    return [diff, pct]
  }
  const [arms_muscle_diff_kg, arms_muscle_pct_diff] = pair(
    segments.left_arm?.muscle_mass,
    segments.right_arm?.muscle_mass,
  )
  const [legs_muscle_diff_kg, legs_muscle_pct_diff] = pair(
    segments.left_leg?.muscle_mass,
    segments.right_leg?.muscle_mass,
  )
  const [arms_fat_diff_kg, arms_fat_pct_diff] = pair(
    segments.left_arm?.fat_mass,
    segments.right_arm?.fat_mass,
  )
  const [legs_fat_diff_kg, legs_fat_pct_diff] = pair(
    segments.left_leg?.fat_mass,
    segments.right_leg?.fat_mass,
  )
  return {
    arms_muscle_diff_kg,
    arms_muscle_pct_diff,
    legs_muscle_diff_kg,
    legs_muscle_pct_diff,
    arms_fat_diff_kg,
    arms_fat_pct_diff,
    legs_fat_diff_kg,
    legs_fat_pct_diff,
  }
}

function attachShares(
  segments: Partial<Record<SegmentKey, SegmentValues>>,
): Partial<Record<SegmentKey, SegmentValues>> {
  const completeTotal = (field: 'muscle_mass' | 'fat_mass' | 'fat_free_mass'): number | null => {
    let sum = 0
    for (const seg of BODY_SEGMENT_IDS) {
      const v = segments[seg]?.[field]
      if (v == null || v <= 0) return null
      sum += v
    }
    return sum > 0 ? sum : null
  }
  const tm = completeTotal('muscle_mass')
  const tf = completeTotal('fat_mass')
  const tffm = completeTotal('fat_free_mass')
  const out: Partial<Record<SegmentKey, SegmentValues>> = {}
  for (const seg of BODY_SEGMENT_IDS) {
    const s = segments[seg]
    if (!s) continue
    out[seg] = {
      ...s,
      muscle_share_pct: s.muscle_mass != null && tm ? Number(((s.muscle_mass / tm) * 100).toFixed(1)) : null,
      fat_share_pct: s.fat_mass != null && tf ? Number(((s.fat_mass / tf) * 100).toFixed(1)) : null,
      fat_free_share_pct: s.fat_free_mass != null && tffm ? Number(((s.fat_free_mass / tffm) * 100).toFixed(1)) : null,
    }
  }
  return out
}

export interface AveragedSnapshot {
  segments: Partial<Record<SegmentKey, SegmentValues>>
  symmetry: SegmentalSymmetry
  scanCount: number
  startDate: string | null
  endDate: string | null
}

/** Average all daily scans inside `[anchorDate - (windowDays - 1), anchorDate]`. */
export function averageSegmentsInWindow(
  series: SegmentalScanPoint[],
  anchorDate: string,
  windowDays: number,
): AveragedSnapshot {
  if (!series.length) {
    return {
      segments: {},
      symmetry: computeSymmetry({}),
      scanCount: 0,
      startDate: null,
      endDate: null,
    }
  }
  const startIso = shiftIsoDay(anchorDate, -(Math.max(1, windowDays) - 1))
  let inWin = series.filter((pt) => pt.date >= startIso && pt.date <= anchorDate)
  if (!inWin.length) {
    // Fallback to nearest scan <= anchorDate (or latest scan)
    const before = series.filter((pt) => pt.date <= anchorDate)
    inWin = [before.length ? before[before.length - 1] : series[series.length - 1]]
  }

  const rawSegments: Partial<Record<SegmentKey, SegmentValues>> = {}
  const meanField = (seg: BodySegmentId, field: 'muscle_mass' | 'fat_mass' | 'fat_free_mass' | 'fat_ratio', digits: number) => {
    let sum = 0
    let count = 0
    for (const pt of inWin) {
      const v = pt.segments[seg]?.[field]
      if (v != null && Number.isFinite(v)) {
        sum += v
        count++
      }
    }
    return count > 0 ? Number((sum / count).toFixed(digits)) : null
  }

  for (const seg of BODY_SEGMENT_IDS) {
    const pos = inWin.find((pt) => pt.segments[seg]?.position != null)?.segments[seg]?.position ?? 0
    const mm = meanField(seg, 'muscle_mass', 2)
    const fm = meanField(seg, 'fat_mass', 2)
    const ffm = meanField(seg, 'fat_free_mass', 2)
    let fr = meanField(seg, 'fat_ratio', 1)
    if (fr == null && fm != null && ffm != null && fm + ffm > 0) {
      fr = Number(((fm / (fm + ffm)) * 100).toFixed(1))
    }
    if (mm != null || fm != null || ffm != null || fr != null) {
      rawSegments[seg] = {
        position: pos,
        muscle_mass: mm,
        fat_mass: fm,
        fat_free_mass: ffm,
        fat_ratio: fr,
      }
    }
  }

  const segments = attachShares(rawSegments)
  return {
    segments,
    symmetry: computeSymmetry(segments),
    scanCount: inWin.length,
    startDate: inWin[0].date,
    endDate: inWin[inWin.length - 1].date,
  }
}

export interface PeriodChangeSnapshot {
  /** End-of-range averaged segment values (so cards can show current value alongside delta). */
  current: AveragedSnapshot
  /** Start-of-range baseline averaged segment values. */
  baseline: AveragedSnapshot
  /** Per-segment delta (`current - baseline`) for each metric. */
  deltas: Record<BodySegmentId, Record<SegmentalMetric, number | null>>
  hasComparison: boolean
}

/**
 * Compare the trailing 14d average at the end of `rangeSeries` against the
 * initial 14d average at the start of `rangeSeries` (avoiding single-day BIA noise).
 * Falls back to single-point endpoints cleanly when the series is short.
 */
export function computePeriodChange(
  rangeSeries: SegmentalScanPoint[],
  fullSeries: SegmentalScanPoint[],
): PeriodChangeSnapshot {
  const emptyDeltas = (): Record<BodySegmentId, Record<SegmentalMetric, number | null>> => ({
    torso: { muscle_mass: null, fat_ratio: null, fat_mass: null, fat_free_mass: null },
    left_arm: { muscle_mass: null, fat_ratio: null, fat_mass: null, fat_free_mass: null },
    right_arm: { muscle_mass: null, fat_ratio: null, fat_mass: null, fat_free_mass: null },
    left_leg: { muscle_mass: null, fat_ratio: null, fat_mass: null, fat_free_mass: null },
    right_leg: { muscle_mass: null, fat_ratio: null, fat_mass: null, fat_free_mass: null },
  })

  if (rangeSeries.length < 2) {
    const anchor = rangeSeries[0]?.date ?? fullSeries[fullSeries.length - 1]?.date ?? ''
    const snap = anchor ? averageSegmentsInWindow(fullSeries, anchor, 1) : averageSegmentsInWindow([], '', 1)
    return { current: snap, baseline: snap, deltas: emptyDeltas(), hasComparison: false }
  }

  const firstDay = rangeSeries[0].date
  const lastDay = rangeSeries[rangeSeries.length - 1].date
  const spanDays = Math.max(1, Math.round((dateToUtcMs(lastDay) - dateToUtcMs(firstDay)) / 86_400_000))
  // Keep start & end averaging windows non-overlapping (at most 14d or ~1/3 of span)
  const avgDays = spanDays >= 30 ? 14 : spanDays >= 14 ? 7 : 1

  const endSnap = averageSegmentsInWindow(rangeSeries, lastDay, avgDays)
  // Baseline window runs forward `[firstDay, firstDay + avgDays - 1]` so it stays inside the selected range
  const baseEndDay = shiftIsoDay(firstDay, avgDays - 1)
  const baseSnap = averageSegmentsInWindow(rangeSeries, baseEndDay < lastDay ? baseEndDay : firstDay, avgDays)

  const deltas = emptyDeltas()
  const metrics: SegmentalMetric[] = ['muscle_mass', 'fat_ratio', 'fat_mass', 'fat_free_mass']
  for (const seg of BODY_SEGMENT_IDS) {
    for (const m of metrics) {
      const a = endSnap.segments[seg]?.[m]
      const b = baseSnap.segments[seg]?.[m]
      if (a != null && b != null) {
        const digits = m === 'fat_ratio' ? 1 : 2
        deltas[seg][m] = Number((a - b).toFixed(digits))
      }
    }
  }

  return {
    current: endSnap,
    baseline: baseSnap,
    deltas,
    hasComparison: true,
  }
}

/**
 * Sum deduplicated regional tonnage & effective sets across the trailing
 * `windowDays` ending on `anchorDate` from `trainingDaily`.
 */
export function computeRegionWindowTotals(
  trainingDaily: RegionalTrainingDay[],
  anchorDate: string,
  windowDays: number,
  region: TrainableRegion,
): { effectiveSets: number; volumeKg: number } {
  if (!trainingDaily.length || !anchorDate) return { effectiveSets: 0, volumeKg: 0 }
  const startIso = shiftIsoDay(anchorDate, -(Math.max(1, windowDays) - 1))
  let sets = 0
  let vol = 0
  for (const row of trainingDaily) {
    if (row.date >= startIso && row.date <= anchorDate) {
      sets += row.regions[region]?.effective_sets ?? 0
      vol += row.regions[region]?.volume_kg ?? 0
    }
  }
  return {
    effectiveSets: Number(sets.toFixed(1)),
    volumeKg: Number(vol.toFixed(1)),
  }
}

/**
 * Build a continuous calendar spine across `[firstDate, lastDate]` (daily for
 * <=120d, every 3d for <=365d, weekly beyond) unioned with `scanDates` so
 * non-daily weighers never lose training volume ramps between BIA scans.
 */
export function buildTrainingSpineDates(
  firstDate: string,
  lastDate: string,
  scanDates: string[],
): string[] {
  if (!firstDate || !lastDate) return scanDates
  const spanDays = Math.max(0, Math.round((dateToUtcMs(lastDate) - dateToUtcMs(firstDate)) / 86_400_000))
  const step = spanDays <= 120 ? 1 : spanDays <= 365 ? 3 : 7
  const set = new Set<string>(scanDates)
  for (let d = 0; d <= spanDays; d += step) {
    set.add(shiftIsoDay(firstDate, d))
  }
  set.add(lastDate)
  return Array.from(set).sort()
}

export interface RollingTrainingPoint {
  date: string
  effectiveSets7d: number
  volumeKg7d: number
  byRegion7d: Record<TrainableRegion, { effective_sets: number; volume_kg: number }>
}

/**
 * Compute trailing 7-day rolling effective sets & volume aligned to each calendar
 * `date` in `targetDates`, filtered to either a single `region` or `'all'`.
 */
export function computeRollingTraining7d(
  trainingDaily: RegionalTrainingDay[],
  targetDates: string[],
  region: TrainableRegion | 'all',
): RollingTrainingPoint[] {
  if (!targetDates.length) return []
  const byDate = new Map<string, RegionalTrainingDay>()
  for (const d of trainingDaily) {
    byDate.set(d.date, d)
  }

  return targetDates.map((day) => {
    const byRegion7d: Record<TrainableRegion, { effective_sets: number; volume_kg: number }> = {
      torso: { effective_sets: 0, volume_kg: 0 },
      arms: { effective_sets: 0, volume_kg: 0 },
      legs: { effective_sets: 0, volume_kg: 0 },
    }
    let totalSets = 0
    let totalVol = 0

    for (let offset = 0; offset < 7; offset++) {
      const dStr = shiftIsoDay(day, -offset)
      const row = byDate.get(dStr)
      if (!row) continue
      totalSets += row.total_sets
      totalVol += row.total_volume_kg
      for (const r of ['torso', 'arms', 'legs'] as const) {
        byRegion7d[r].effective_sets += row.regions[r]?.effective_sets ?? 0
        byRegion7d[r].volume_kg += row.regions[r]?.volume_kg ?? 0
      }
    }

    for (const r of ['torso', 'arms', 'legs'] as const) {
      byRegion7d[r].effective_sets = Number(byRegion7d[r].effective_sets.toFixed(1))
      byRegion7d[r].volume_kg = Number(byRegion7d[r].volume_kg.toFixed(1))
    }

    const effectiveSets7d =
      region === 'all' ? Number(totalSets.toFixed(1)) : byRegion7d[region].effective_sets
    const volumeKg7d =
      region === 'all' ? Number(totalVol.toFixed(1)) : byRegion7d[region].volume_kg

    return {
      date: day,
      effectiveSets7d,
      volumeKg7d,
      byRegion7d,
    }
  })
}

export type TrendSeriesKey = BodySegmentId | 'arms' | 'legs'

export const SEGMENTAL_HALF_LIFE_DAYS = 7
export const SEGMENTAL_GAP_DAYS = 30
export const SEGMENTAL_NOISE_WINDOW_DAYS = 365

const DAY_MS = 86_400_000
const OUTLIER_SD_MULT = 4
const OUTLIER_LEAN_REL_FLOOR = 0.025
const OUTLIER_FAT_REL_FLOOR = 0.04
const OUTLIER_MASS_MIN_KG = 0.15
const OUTLIER_PCT_MIN_FLOOR = 1.2
const OUTLIER_MIN_RESIDUALS = 5
const MAX_MASS_KG = 1000
const MAX_PCT = 100

function medianOf(vals: number[]): number {
  const s = [...vals].sort((a, b) => a - b)
  const m = Math.floor(s.length / 2)
  return s.length % 2 ? s[m] : (s[m - 1] + s[m]) / 2
}

function dayNum(dateIso: string): number {
  return Math.round(dateToUtcMs(dateIso) / DAY_MS)
}

function isSaneMetricValue(val: unknown, metric: SegmentalMetric): val is number {
  if (typeof val !== 'number' || !Number.isFinite(val) || val < 0) return false
  return val <= (metric === 'fat_ratio' ? MAX_PCT : MAX_MASS_KG)
}

function isHardGlitch(diff: number, ref: number, metric: SegmentalMetric): boolean {
  if (!Number.isFinite(diff) || !Number.isFinite(ref)) return true
  if (metric === 'fat_ratio') {
    return Math.abs(diff) > 10
  }
  const relLimit = metric === 'fat_mass' ? 0.35 : 0.25
  return Math.abs(diff) > Math.max(Math.abs(ref) * relLimit, 1.0)
}

/**
 * Extract a single scan's canonical value (kg for mass metrics, % for fat_ratio)
 * for either an individual body segment or a combined bilateral region (`arms` / `legs`).
 * Combined limb regions require BOTH left and right limbs present with sane finite
 * values on the scan so a partial or corrupt scan never creates a false cliff.
 */
export function extractSeriesMetric(
  pt: SegmentalScanPoint,
  key: TrendSeriesKey,
  metric: SegmentalMetric,
): number | null {
  const segs = pt?.segments
  if (!segs) return null
  if (key !== 'arms' && key !== 'legs') {
    const v = segs[key]?.[metric]
    return isSaneMetricValue(v, metric) ? v : null
  }
  const lSeg = segs[key === 'arms' ? 'left_arm' : 'left_leg']
  const rSeg = segs[key === 'arms' ? 'right_arm' : 'right_leg']
  if (!lSeg || !rSeg) return null

  if (metric === 'fat_ratio') {
    const lFm = lSeg.fat_mass
    const rFm = rSeg.fat_mass
    const lFfm = lSeg.fat_free_mass
    const rFfm = rSeg.fat_free_mass
    if (
      isSaneMetricValue(lFm, 'fat_mass') &&
      isSaneMetricValue(rFm, 'fat_mass') &&
      isSaneMetricValue(lFfm, 'fat_free_mass') &&
      isSaneMetricValue(rFfm, 'fat_free_mass') &&
      lFm + lFfm > 0 &&
      rFm + rFfm > 0
    ) {
      const denom = lFm + rFm + lFfm + rFfm
      const ratio = denom > 0 ? ((lFm + rFm) / denom) * 100 : NaN
      return isSaneMetricValue(ratio, 'fat_ratio') ? ratio : null
    }
    const lFr = lSeg.fat_ratio
    const rFr = rSeg.fat_ratio
    if (isSaneMetricValue(lFr, 'fat_ratio') && isSaneMetricValue(rFr, 'fat_ratio')) {
      const avg = (lFr + rFr) / 2
      return isSaneMetricValue(avg, 'fat_ratio') ? avg : null
    }
    return null
  }

  const lVal = lSeg[metric]
  const rVal = rSeg[metric]
  if (!isSaneMetricValue(lVal, metric) || !isSaneMetricValue(rVal, metric)) {
    return null
  }
  const sum = lVal + rVal
  return Number.isFinite(sum) && sum <= MAX_MASS_KG * 2 ? sum : null
}

export interface SegmentalTrendPoint {
  date: string
  /** Raw scan value in canonical kg (or % for fat_ratio); null when unavailable on that date. */
  raw: number | null
  /** Smoothed time-aware EWMA trend in canonical kg (or % for fat_ratio). */
  trend: number | null
  /** True when the raw scan was rejected as an electrode/contact outlier. */
  outlier: boolean
  /** EWMA continuity segment ID (increments after a >SEGMENTAL_GAP_DAYS gap). */
  seg: number
  /** ±1σ one-step-ahead noise band around `trend`, when ≥3 residuals exist. */
  band: [number, number] | null
}

export interface SegmentalTrendResult {
  points: SegmentalTrendPoint[]
  /** Trailing 1-year one-step-ahead residual SD (in canonical kg or %). */
  sd: number | null
  /** Smoothed trend at the first valid point in `windowedSeries`. */
  baselineTrend: number | null
  /** Smoothed trend at the last valid point in `windowedSeries`. */
  latestTrend: number | null
  /** `latestTrend - baselineTrend` in canonical kg (or pp for fat_ratio). */
  delta: number | null
  /** `(delta / baselineTrend) * 100` for mass metrics when `baselineTrend > 0`. */
  deltaPct: number | null
  /** True when `|delta|` exceeds the trailing 1-year BIA noise floor (`sd`). */
  significant: boolean
}

/**
 * Time-aware EWMA with scale-invariant MAD outlier rejection and a hard
 * physiological jump guard (protecting even the first few scans in a segment
 * from bad electrode contact). All math runs in canonical kg (or %).
 */
export function segmentalEwma(
  rawPoints: { date: string; value: number }[],
  metric: SegmentalMetric,
  halfLifeDays = SEGMENTAL_HALF_LIFE_DAYS,
): { trend: number[]; segment: number[]; outliers: boolean[]; sd: number | null } {
  const n = rawPoints.length
  if (!n) return { trend: [], segment: [], outliers: [], sd: null }

  const hl = Number.isFinite(halfLifeDays) && halfLifeDays > 0 ? halfLifeDays : SEGMENTAL_HALF_LIFE_DAYS
  const trend: number[] = []
  const segment: number[] = []
  const outliers: boolean[] = []

  const seedAt = (idx: number): number => {
    const startD = dayNum(rawPoints[idx].date)
    const vals: number[] = []
    if (Number.isFinite(rawPoints[idx].value)) vals.push(rawPoints[idx].value)
    for (let j = idx + 1; j < Math.min(n, idx + 3); j++) {
      const dj = dayNum(rawPoints[j].date)
      if (!Number.isFinite(dj) || (Number.isFinite(startD) && dj - startD > SEGMENTAL_GAP_DAYS)) break
      if (Number.isFinite(rawPoints[j].value)) vals.push(rawPoints[j].value)
    }
    if (!vals.length) return NaN
    if (vals.length < 3) return vals[0]
    const med = medianOf(vals)
    const clean = vals.filter((v) => !isHardGlitch(v - med, med, metric))
    const avg = clean.length ? clean.reduce((a, b) => a + b, 0) / clean.length : med
    return Number.isFinite(avg) ? avg : med
  }

  let seg = 0
  let segResiduals: number[] = []
  let lastValidDay = dayNum(rawPoints[0].date)
  let seeded = false

  for (let i = 0; i < n; i++) {
    const p = rawPoints[i]
    const curDay = dayNum(p.date)
    const valFinite = Number.isFinite(p.value)
    const isStart =
      !seeded ||
      (Number.isFinite(curDay) && Number.isFinite(lastValidDay) && curDay - lastValidDay > SEGMENTAL_GAP_DAYS)

    if (isStart) {
      if (seeded) {
        seg += 1
        segResiduals = []
      }
      const seed = seedAt(i)
      if (!Number.isFinite(seed)) {
        trend.push(NaN)
        segment.push(seg)
        outliers.push(true)
        continue
      }
      const startGlitch = !valFinite || isHardGlitch(p.value - seed, seed, metric)
      trend.push(seed)
      segment.push(seg)
      outliers.push(startGlitch)
      lastValidDay = curDay
      seeded = true
      continue
    }

    const prev = trend[i - 1]
    if (!valFinite) {
      trend.push(prev)
      outliers.push(true)
      segment.push(seg)
      continue
    }

    const diff = p.value - prev
    let isOutlier = isHardGlitch(diff, prev, metric)
    if (!isOutlier && segResiduals.length >= OUTLIER_MIN_RESIDUALS) {
      const recent = segResiduals.slice(-60)
      const med = medianOf(recent)
      const mad = medianOf(recent.map((r) => Math.abs(r - med)))
      const massRelFloor = metric === 'fat_mass' ? OUTLIER_FAT_REL_FLOOR : OUTLIER_LEAN_REL_FLOOR
      const robustSd =
        metric === 'fat_ratio'
          ? Math.max(1.4826 * mad, OUTLIER_PCT_MIN_FLOOR)
          : Math.max(1.4826 * mad, Math.abs(prev) * massRelFloor, OUTLIER_MASS_MIN_KG)
      isOutlier = Math.abs(diff) > OUTLIER_SD_MULT * robustSd
    }

    if (isOutlier) {
      trend.push(prev)
      outliers.push(true)
    } else {
      const rawGap = Number.isFinite(curDay) && Number.isFinite(lastValidDay) ? curDay - lastValidDay : 1
      const effGap = rawGap <= 0 ? 1 : Math.min(rawGap, hl)
      const alpha = 1 - Math.pow(0.5, effGap / hl)
      const next = prev + alpha * diff
      trend.push(Number.isFinite(next) ? next : prev)
      segResiduals.push(diff)
      outliers.push(false)
      lastValidDay = curDay
    }
    segment.push(seg)
  }

  // Trailing 1-year one-step-ahead residual SD (skipping segment starts and rejected outliers)
  const endDay = dayNum(rawPoints[n - 1].date)
  const residuals: number[] = []
  for (let i = 1; i < n; i++) {
    if (segment[i] !== segment[i - 1] || outliers[i]) continue
    const prevT = trend[i - 1]
    if (!Number.isFinite(rawPoints[i].value) || !Number.isFinite(prevT)) continue
    const d = dayNum(rawPoints[i].date)
    if (Number.isFinite(endDay) && Number.isFinite(d) && endDay - d < SEGMENTAL_NOISE_WINDOW_DAYS) {
      const r = rawPoints[i].value - prevT
      if (Number.isFinite(r)) residuals.push(r)
    }
  }
  let sd: number | null = null
  if (residuals.length >= 3) {
    const mean = residuals.reduce((a, b) => a + b, 0) / residuals.length
    const variance = residuals.reduce((a, b) => a + (b - mean) ** 2, 0) / (residuals.length - 1)
    const computed = Math.sqrt(variance)
    sd = Number.isFinite(computed) ? computed : null
  }

  return { trend, segment, outliers, sd }
}

/**
 * Warm up the time-aware EWMA + MAD outlier filter on `fullSeries`, then slice
 * and align the smoothed points 1:1 with `windowedSeries`.
 */
export function buildSegmentalTrendSeries(
  fullSeries: SegmentalScanPoint[],
  windowedSeries: SegmentalScanPoint[],
  metric: SegmentalMetric,
  key: TrendSeriesKey,
  halfLifeDays = SEGMENTAL_HALF_LIFE_DAYS,
): SegmentalTrendResult {
  const validFull: { date: string; value: number }[] = []
  for (const pt of fullSeries) {
    if (!Number.isFinite(dateToUtcMs(pt.date))) continue
    const v = extractSeriesMetric(pt, key, metric)
    if (v != null) validFull.push({ date: pt.date, value: v })
  }
  validFull.sort((a, b) => (a.date < b.date ? -1 : a.date > b.date ? 1 : 0))

  const { trend, segment, outliers, sd } = segmentalEwma(validFull, metric, halfLifeDays)
  const byDate = new Map<string, { raw: number; trend: number; outlier: boolean; seg: number }>()
  for (let i = 0; i < validFull.length; i++) {
    byDate.set(validFull[i].date, {
      raw: validFull[i].value,
      trend: trend[i],
      outlier: outliers[i],
      seg: segment[i],
    })
  }

  const points: SegmentalTrendPoint[] = windowedSeries.map((pt) => {
    const hit = byDate.get(pt.date)
    if (!hit || !Number.isFinite(hit.trend)) {
      return { date: pt.date, raw: null, trend: null, outlier: false, seg: -1, band: null }
    }
    const bandHi = sd != null ? (metric === 'fat_ratio' ? Math.min(MAX_PCT, hit.trend + sd) : hit.trend + sd) : null
    const bandLo = sd != null ? Math.max(0, hit.trend - sd) : null
    return {
      date: pt.date,
      raw: hit.raw,
      trend: hit.trend,
      outlier: hit.outlier,
      seg: hit.seg,
      band: bandLo != null && bandHi != null ? [bandLo, bandHi] : null,
    }
  })

  let firstIdx = -1
  let lastIdx = -1
  for (let i = 0; i < points.length; i++) {
    if (points[i].trend != null) {
      if (firstIdx < 0) firstIdx = i
      lastIdx = i
    }
  }

  const baselineTrend = firstIdx >= 0 ? points[firstIdx].trend : null
  const latestTrend = lastIdx >= 0 ? points[lastIdx].trend : null
  const hasSpan = firstIdx >= 0 && lastIdx > firstIdx && baselineTrend != null && latestTrend != null
  const delta = hasSpan ? latestTrend - baselineTrend : null
  const deltaPct =
    delta != null && baselineTrend != null && baselineTrend > 0.01 && metric !== 'fat_ratio'
      ? (delta / baselineTrend) * 100
      : null
  const significant = sd != null && delta != null && Math.abs(delta) > sd

  return {
    points,
    sd,
    baselineTrend,
    latestTrend,
    delta,
    deltaPct,
    significant,
  }
}

/**
 * Format effective lifting sets for muscle pills using explicit "set"/"sets"
 * wording (never bare "s", which reads as seconds to laypeople).
 */
export function formatSetsBadge(effectiveSets: number): string {
  if (!Number.isFinite(effectiveSets) || effectiveSets <= 0) return '0'
  const rounded = Number(effectiveSets.toFixed(1))
  if (rounded <= 0) return '0'
  if (rounded === 1) return '1 set'
  return `${Number.isInteger(rounded) ? rounded : rounded.toFixed(1)} sets`
}

/**
 * Compute plain-English total body water and inside/outside-cell percentages
 * from raw intracellular/extracellular water (in kg). Percentages always sum to 100%.
 */
export function computeBodyWaterSplit(
  intracellularKg: number | null | undefined,
  extracellularKg: number | null | undefined,
): { totalKg: number; insideCellsPct: number; outsideCellsPct: number } | null {
  if (
    intracellularKg == null ||
    extracellularKg == null ||
    !Number.isFinite(intracellularKg) ||
    !Number.isFinite(extracellularKg) ||
    intracellularKg < 0 ||
    extracellularKg < 0
  ) {
    return null
  }
  const totalKg = intracellularKg + extracellularKg
  if (!Number.isFinite(totalKg) || totalKg <= 0 || totalKg > MAX_MASS_KG) return null
  const outsideCellsPct = Math.round((extracellularKg / totalKg) * 100) || 0
  const insideCellsPct = 100 - outsideCellsPct
  return { totalKg, insideCellsPct, outsideCellsPct }
}
