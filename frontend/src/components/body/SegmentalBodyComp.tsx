import {
  Suspense,
  lazy,
  useMemo,
  useRef,
  useState,
  type PointerEvent as ReactPointerEvent,
} from 'react'
import { Link } from 'react-router-dom'
import {
  useWithingsSegmental,
  type BodyScanWholeBody,
  type RegionalMuscleLoad,
  type SegmentKey,
  type SegmentValues,
  type SegmentalScanPoint,
  type SegmentalSymmetry,
  type TrainableRegion,
  type WithingsSegmentalTraining,
} from '../../hooks/useWithings'
import { useTheme } from '../../contexts/ThemeContext'
import { formatDay } from '../../lib/datetime'
import {
  bodyWeightLabel,
  formatVolume,
  roundHalf,
  toBodyWeight,
  type BodyWeightUnit,
  type LiftingUnit,
} from '../../lib/units'
import { niceTicks, tickDecimals } from '../../lib/bodyDaily'
import { useMeasuredWidth } from '../charts/calmPanelKit'
import { longTickLabel, longTicks } from '../charts/dateTicks'
import { togglePillCls } from '../common/controls'
import { SkeletonBlock } from '../common/ModuleSkeleton'
import { localDay, shiftDay } from '../../hooks/useToday'
import { RANGE_OPTIONS } from './BodyCompCharts'
import type { AnatomyFigure } from '../../hooks/useWorkouts'
import {
  BODY_SEGMENT_IDS,
  BODY_SEGMENT_LABELS,
  MUSCLE_HEATMAP_PALETTE,
  MUSCLE_INTENSITY_LABELS,
  type BodySegmentId,
} from '../workouts/muscleAnatomyPaths'
import {
  METRIC_META,
  REGION_LABELS,
  SEGMENT_TO_REGION,
  averageSegmentsInWindow,
  buildSegmentalTrendSeries,
  buildTrainingSpineDates,
  computeBodyWaterSplit,
  computePeriodChange,
  computeRegionWindowTotals,
  computeRollingTraining7d,
  dateToUtcMs,
  formatSetsBadge,
  segmentChangeColor,
  segmentMetricColor,
  type ReadoutMode,
  type SegmentalMetric,
  type SegmentalTrendPoint,
  type SegmentalTrendResult,
  type TrendSeriesKey,
} from '../../lib/segmentalComp'

const HumanBody3D = lazy(() => import('./HumanBody3D'))

type TrendFocus = 'all' | 'selected' | 'arms' | 'legs'
type TrendMode = 'delta' | 'actual'

const READOUT_MODES: { id: ReadoutMode; label: string }[] = [
  { id: 'last', label: 'Last scan' },
  { id: 'avg7', label: '7d avg' },
  { id: 'avg14', label: '14d avg' },
  { id: 'change', label: 'Change' },
]

const CAMERA_PRESETS: { id: string; label: string; yawDeg: number; pitchDeg: number }[] = [
  { id: 'front', label: 'Front', yawDeg: 0, pitchDeg: 5 },
  { id: 'three-quarter', label: '3/4', yawDeg: -24, pitchDeg: 7 },
  { id: 'side', label: 'Side', yawDeg: -88, pitchDeg: 6 },
  { id: 'back', label: 'Back', yawDeg: 180, pitchDeg: 5 },
]

// Distinct line colors when multiple regions/segments are overlaid simultaneously.
// Single-segment focus uses the active metric's primary red (muscle) or amber/yellow (fat).
const SERIES_LINE_COLORS: Record<TrendSeriesKey, { light: string; dark: string }> = {
  torso: { light: '#b91c1c', dark: '#f87171' },
  arms: { light: '#d97706', dark: '#fbbf24' },
  legs: { light: '#0f766e', dark: '#2dd4bf' },
  left_arm: { light: '#d97706', dark: '#fbbf24' },
  right_arm: { light: '#7c2d12', dark: '#fb923c' },
  left_leg: { light: '#0f766e', dark: '#2dd4bf' },
  right_leg: { light: '#4338ca', dark: '#818cf8' },
}

const SERIES_LABELS: Record<TrendSeriesKey, string> = {
  ...BODY_SEGMENT_LABELS,
  arms: 'Arms',
  legs: 'Legs',
}

function isRightLimb(key: TrendSeriesKey): boolean {
  return key === 'right_arm' || key === 'right_leg'
}

function isSeriesSelected(key: TrendSeriesKey, selectedSegment: BodySegmentId): boolean {
  if (key === 'arms') return selectedSegment === 'left_arm' || selectedSegment === 'right_arm'
  if (key === 'legs') return selectedSegment === 'left_leg' || selectedSegment === 'right_leg'
  return key === selectedSegment
}

const TRAINING_COLOR = { light: '#dc2626', dark: '#f87171' }

function segmentMassUnit(wu: BodyWeightUnit): BodyWeightUnit {
  return wu === 'kg' ? 'kg' : 'lb'
}

function formatSegValue(
  value: number | null | undefined,
  metric: SegmentalMetric,
  wu: BodyWeightUnit,
): string {
  if (value == null || !Number.isFinite(value)) return '—'
  if (metric === 'fat_ratio') return `${value.toFixed(1)}%`
  const displayUnit = segmentMassUnit(wu)
  const v = toBodyWeight(value, displayUnit)
  return `${v.toFixed(1)} ${bodyWeightLabel(displayUnit)}`
}

function formatSignedFixed1(raw: number, suffix: string): string {
  const r = roundHalf(raw, 1)
  const norm = Object.is(r, -0) ? 0 : r
  const sign = norm > 0 ? '+' : norm < 0 ? '−' : ''
  return `${sign}${Math.abs(norm).toFixed(1)}${suffix}`
}

function formatSegDelta(
  delta: number | null | undefined,
  metric: SegmentalMetric,
  wu: BodyWeightUnit,
): string {
  if (delta == null || !Number.isFinite(delta)) return '—'
  if (metric === 'fat_ratio') {
    return formatSignedFixed1(delta, ' pts')
  }
  const displayUnit = segmentMassUnit(wu)
  return formatSignedFixed1(toBodyWeight(delta, displayUnit), ` ${bodyWeightLabel(displayUnit)}`)
}

function formatShortDate(day: string): string {
  return formatDay(day, { month: 'short', day: 'numeric', year: 'numeric' })
}

function formatCompactDate(day: string): string {
  return formatDay(day, { month: 'short', day: 'numeric' })
}

function formatSymmetryDelta(diffKg: number | null, pct: number | null, wu: BodyWeightUnit): string {
  if (diffKg == null) return '—'
  const displayUnit = segmentMassUnit(wu)
  const massStr = formatSignedFixed1(toBodyWeight(diffKg, displayUnit), ` ${bodyWeightLabel(displayUnit)}`)
  const pctStr = pct != null ? ` (${formatSignedFixed1(pct, '%')})` : ''
  return `${massStr}${pctStr}`
}

/** Selected region's constituent muscle load from Workouts -> Muscles. */
function RegionTrainingPanel({
  selectedSegment,
  training,
  windowKey,
  anchorDate,
  lu,
  dark,
}: {
  selectedSegment: BodySegmentId
  training: WithingsSegmentalTraining | null | undefined
  windowKey: '7' | '14'
  anchorDate: string
  lu: LiftingUnit
  dark: boolean
}) {
  if (!training || !training.has_data) return null
  const region: TrainableRegion = SEGMENT_TO_REGION[selectedSegment]
  const palette = dark ? MUSCLE_HEATMAP_PALETTE.dark : MUSCLE_HEATMAP_PALETTE.light
  const muscles: RegionalMuscleLoad[] = (training.muscles?.[windowKey] ?? [])
    .filter((m) => m.region === region)
    .sort((a, b) => b.effective_sets - a.effective_sets || b.volume_kg - a.volume_kg)

  const worked = muscles.filter((m) => m.effective_sets > 0)
  // Use deduplicated regional totals from `training.daily` so compound lifts
  // never double-count tonnage across muscles in the same region.
  const regionTotals = computeRegionWindowTotals(
    training.daily ?? [],
    anchorDate,
    Number(windowKey),
    region,
  )

  return (
    <div
      className="rounded-xl border border-neutral-100 dark:border-neutral-800/80 bg-neutral-50/70 dark:bg-neutral-950/60 px-3 py-2.5 space-y-2"
      data-testid="region-training-panel"
    >
      <div className="flex items-center justify-between gap-2 flex-wrap">
        <div className="flex items-center gap-2 min-w-0">
          <span
            className="inline-block w-2 h-2 rounded-full shrink-0"
            style={{ backgroundColor: dark ? TRAINING_COLOR.dark : TRAINING_COLOR.light }}
            aria-hidden="true"
          />
          <span className="text-[10px] font-semibold uppercase tracking-[0.14em] text-neutral-700 dark:text-neutral-200">
            {REGION_LABELS[region]} lifting · {windowKey}d
          </span>
          <span className="text-[10.5px] tabular-nums text-neutral-500 dark:text-neutral-400">
            {worked.length}/{muscles.length} muscles
            {regionTotals.effectiveSets > 0 ? ` · ${regionTotals.effectiveSets.toFixed(1)} sets` : ''}
            {regionTotals.volumeKg > 0 ? ` · ${formatVolume(regionTotals.volumeKg, lu)}` : ''}
          </span>
        </div>
        <Link
          to="/workouts?tab=muscles"
          className="text-[10.5px] text-neutral-500 dark:text-neutral-400 hover:text-neutral-900 dark:hover:text-white underline decoration-dotted underline-offset-2"
        >
          Muscles map →
        </Link>
      </div>

      {muscles.length > 0 ? (
        <div className="flex flex-wrap gap-1.5">
          {muscles.map((m) => {
            const swatch = palette.levels[m.level] ?? palette.levels.none
            const setsBadge = formatSetsBadge(m.effective_sets)
            const active = setsBadge !== '0'
            const secSets = Math.max(0, Number((m.effective_sets - m.direct_sets).toFixed(1)))
            const levelLabel = MUSCLE_INTENSITY_LABELS[m.level] ?? m.level
            const tip = `${m.label}: ${levelLabel} (${m.direct_sets} direct${secSets > 0 ? ` + ${secSets} secondary` : ''} = ${m.effective_sets} effective sets in ${windowKey}d)`
            return (
              <span
                key={m.id}
                title={tip}
                className={`inline-flex items-center gap-1.5 rounded-full border px-2 py-0.5 text-[10.5px] tabular-nums ${
                  active
                    ? 'border-neutral-200 dark:border-neutral-700 bg-white dark:bg-black text-neutral-800 dark:text-neutral-100'
                    : 'border-neutral-100 dark:border-neutral-800/80 bg-transparent text-neutral-400 dark:text-neutral-500'
                }`}
              >
                <span
                  className="inline-block w-2 h-2 rounded-[2px] border border-neutral-200/80 dark:border-neutral-700 shrink-0"
                  style={{ backgroundColor: swatch }}
                  aria-hidden="true"
                />
                <span>{m.label}</span>
                <span className={active ? 'font-semibold' : ''}>
                  {setsBadge}
                </span>
              </span>
            )
          })}
        </div>
      ) : (
        <p className="text-[11px] text-neutral-500 dark:text-neutral-400">
          {regionTotals.effectiveSets > 0
            ? `${regionTotals.effectiveSets.toFixed(1)} effective sets logged.`
            : `No ${REGION_LABELS[region].toLowerCase()} lifting sets in the last ${windowKey} days.`}
        </p>
      )}
    </div>
  )
}

/** Synced SVG trend graph for segmental composition (Option A: EWMA smoothed,
 *  MAD outlier rejection, 3-region All with % change, ±1σ band on single segment)
 *  + aligned regional training volume sub-band. */
function SegmentalTrendGraph({
  fullSeries,
  series,
  trainingDaily,
  hasTraining,
  metric,
  selectedSegment,
  onSelectSegment,
  scrubIdx,
  onScrubIdx,
  wu,
  lu,
  dark,
}: {
  fullSeries: SegmentalScanPoint[]
  series: SegmentalScanPoint[]
  trainingDaily: NonNullable<WithingsSegmentalTraining['daily']>
  hasTraining: boolean
  metric: SegmentalMetric
  selectedSegment: BodySegmentId
  onSelectSegment: (seg: BodySegmentId) => void
  scrubIdx: number | null
  onScrubIdx: (idx: number | null) => void
  wu: BodyWeightUnit
  lu: LiftingUnit
  dark: boolean
}) {
  const [focus, setFocus] = useState<TrendFocus>('all')
  const [mode, setMode] = useState<TrendMode>('delta')
  const wrapRef = useRef<HTMLDivElement>(null)
  const width = useMeasuredWidth(wrapRef, 520)

  const visibleKeys: TrendSeriesKey[] = useMemo(() => {
    if (focus === 'selected') return [selectedSegment]
    if (focus === 'arms') return ['left_arm', 'right_arm']
    if (focus === 'legs') return ['left_leg', 'right_leg']
    return ['torso', 'arms', 'legs']
  }, [focus, selectedSegment])

  const trainingRegionFilter: TrainableRegion | 'all' = useMemo(() => {
    if (focus === 'selected') return SEGMENT_TO_REGION[selectedSegment]
    if (focus === 'arms') return 'arms'
    if (focus === 'legs') return 'legs'
    return 'all'
  }, [focus, selectedSegment])

  const displayUnit = segmentMassUnit(wu)
  const unitLabel = bodyWeightLabel(displayUnit)
  const isAllPctMode = focus === 'all' && metric !== 'fat_ratio'
  const usePctDelta = mode === 'delta' && isAllPctMode
  const isSingleFocus = visibleKeys.length === 1

  const toDisplayUnit = (val: number | null | undefined): number | null => {
    if (val == null || !Number.isFinite(val)) return null
    const out = metric === 'fat_ratio' ? val : toBodyWeight(val, displayUnit)
    return Number.isFinite(out) ? out : null
  }

  // Warm up time-aware EWMA + MAD outlier rejection on full history, then slice
  // to the visible window so the left edge never jumps and bad scans are rejected.
  const trendByKey = useMemo(() => {
    const out: Partial<Record<TrendSeriesKey, SegmentalTrendResult>> = {}
    for (const key of visibleKeys) {
      out[key] = buildSegmentalTrendSeries(fullSeries, series, metric, key)
    }
    return out
  }, [fullSeries, series, metric, visibleKeys])

  const toPlottedVal = (
    canonicalVal: number | null | undefined,
    baselineTrend: number | null,
  ): number | null => {
    if (canonicalVal == null || !Number.isFinite(canonicalVal)) return null
    if (mode === 'actual') return toDisplayUnit(canonicalVal)
    if (baselineTrend == null || !Number.isFinite(baselineTrend)) return null
    if (usePctDelta) {
      const pct = baselineTrend > 0.01 ? ((canonicalVal - baselineTrend) / baselineTrend) * 100 : NaN
      return Number.isFinite(pct) ? pct : null
    }
    const diff = canonicalVal - baselineTrend
    const out = metric === 'fat_ratio' ? diff : toBodyWeight(diff, displayUnit)
    return Number.isFinite(out) ? out : null
  }

  // Rolling 7d training load on a continuous calendar spine across the range
  // so non-daily weighers never lose training volume ramps between BIA scans.
  const scanDates = useMemo(() => series.map((s) => s.date), [series])
  const trainingSpineDates = useMemo(() => {
    if (!scanDates.length) return []
    return buildTrainingSpineDates(scanDates[0], scanDates[scanDates.length - 1], scanDates)
  }, [scanDates])
  const trainingSeries = useMemo(
    () => (hasTraining ? computeRollingTraining7d(trainingDaily, trainingSpineDates, trainingRegionFilter) : []),
    [hasTraining, trainingDaily, trainingSpineDates, trainingRegionFilter],
  )
  const trainingByDate = useMemo(() => {
    const m = new Map<string, (typeof trainingSeries)[number]>()
    for (const pt of trainingSeries) m.set(pt.date, pt)
    return m
  }, [trainingSeries])
  const showTrainingBand = hasTraining && trainingSeries.some((p) => p.effectiveSets7d > 0)

  const datesMs = useMemo(() => series.map((s) => dateToUtcMs(s.date)), [series])
  const trainDatesMs = useMemo(() => trainingSeries.map((s) => dateToUtcMs(s.date)), [trainingSeries])
  const { minMs, maxMs } = useMemo(() => {
    let lo = Infinity
    let hi = -Infinity
    for (const ms of datesMs) {
      if (!Number.isFinite(ms)) continue
      if (ms < lo) lo = ms
      if (ms > hi) hi = ms
    }
    return Number.isFinite(lo) && Number.isFinite(hi) ? { minMs: lo, maxMs: hi } : { minMs: 0, maxMs: 0 }
  }, [datesMs])
  const msSpan = Math.max(1, maxMs - minMs)

  const padL = metric === 'fat_ratio' && mode === 'delta' ? 54 : 46
  const padR = 14
  const padT = 12
  const padB = showTrainingBand ? 8 : 24
  const chartH = showTrainingBand ? 186 : 204
  const plotW = Math.max(120, width - padL - padR)
  const plotH = chartH - padT - padB

  const xForMs = (ms: number) => {
    if (!Number.isFinite(ms) || !Number.isFinite(minMs) || !Number.isFinite(maxMs) || maxMs <= minMs) {
      return padL + plotW / 2
    }
    return padL + ((ms - minMs) / msSpan) * plotW
  }

  const xAt = (i: number) => {
    if (series.length <= 1) return padL + plotW / 2
    const ms = datesMs[i]
    if (!Number.isFinite(ms) || maxMs <= minMs) return padL + (i / (series.length - 1)) * plotW
    return xForMs(ms)
  }

  // Outlier-proof Y-axis domain: always fits smoothed trends + single-segment ±1σ band;
  // raw dots only expand the scale when non-outlier and within 2.5σ of trend.
  const domainVals: number[] = []
  for (const key of visibleKeys) {
    const res = trendByKey[key]
    if (!res) continue
    for (const pt of res.points) {
      const tPlot = toPlottedVal(pt.trend, res.baselineTrend)
      if (tPlot != null && Number.isFinite(tPlot)) domainVals.push(tPlot)
      if (isSingleFocus && pt.band) {
        const bLo = toPlottedVal(pt.band[0], res.baselineTrend)
        const bHi = toPlottedVal(pt.band[1], res.baselineTrend)
        if (bLo != null && Number.isFinite(bLo)) domainVals.push(bLo)
        if (bHi != null && Number.isFinite(bHi)) domainVals.push(bHi)
      }
      if (
        isSingleFocus &&
        !pt.outlier &&
        pt.raw != null &&
        pt.trend != null &&
        (res.sd == null || Math.abs(pt.raw - pt.trend) <= 2.5 * res.sd)
      ) {
        const rPlot = toPlottedVal(pt.raw, res.baselineTrend)
        if (rPlot != null && Number.isFinite(rPlot)) domainVals.push(rPlot)
      }
    }
  }

  let yMin = domainVals.length ? Math.min(...domainVals) : -1
  let yMax = domainVals.length ? Math.max(...domainVals) : 1
  if (mode === 'delta') {
    yMin = Math.min(yMin, 0)
    yMax = Math.max(yMax, 0)
  }
  const minSpan = usePctDelta
    ? 4.0
    : metric === 'fat_ratio'
      ? 2.0
      : displayUnit === 'kg'
        ? 1.0
        : 2.0
  if (yMax - yMin < minSpan) {
    const mid = (yMin + yMax) / 2
    yMin = mid - minSpan / 2
    yMax = mid + minSpan / 2
  } else {
    const pad = (yMax - yMin) * 0.12
    yMin -= pad
    yMax += pad
  }
  if (mode === 'actual' && yMin < 0) yMin = 0

  const yScale = niceTicks(yMin, yMax, 4)
  const yDec = tickDecimals(yScale.step)
  const yDomMin = Math.min(yMin, yScale.ticks[0] ?? yMin)
  const yDomMax = Math.max(yMax, yScale.ticks[yScale.ticks.length - 1] ?? yMax)
  const yAt = (v: number) => padT + plotH - ((v - yDomMin) / Math.max(0.001, yDomMax - yDomMin)) * plotH

  // Training sub-band geometry (shared X axis!)
  const trainH = 88
  const trainTop = 10
  const trainBot = trainH - 22
  const trainPlotH = Math.max(24, trainBot - trainTop)
  const trainMaxRaw = showTrainingBand
    ? Math.max(4, ...trainingSeries.map((p) => p.effectiveSets7d))
    : 10
  const trainScale = niceTicks(0, trainMaxRaw * 1.12, 3)
  const trainDomMax = Math.max(trainMaxRaw * 1.08, trainScale.ticks[trainScale.ticks.length - 1] ?? trainMaxRaw)
  const trainYAt = (v: number) => trainTop + trainPlotH - (Math.max(0, v) / Math.max(1, trainDomMax)) * trainPlotH

  const xTicks = useMemo(() => {
    if (!series.length) return []
    if (series.length === 1) return [{ i: 0, label: formatCompactDate(series[0].date) }]
    const dates = series.map((s) => s.date)
    const { ticks, years } = longTicks(dates, width < 420 ? 3 : 5)
    const idxByDate = new Map(dates.map((d, i) => [d, i]))
    return ticks.map((d, n) => ({
      i: idxByDate.get(d) ?? 0,
      label: longTickLabel(d, n, years),
    }))
  }, [series, width])

  const updateScrubFromEvent = (e: ReactPointerEvent<SVGSVGElement>) => {
    if (!series.length) return
    const rect = e.currentTarget.getBoundingClientRect()
    const x = ((e.clientX - rect.left) / Math.max(1, rect.width)) * width
    const frac = Math.max(0, Math.min(1, (x - padL) / plotW))
    if (series.length === 1 || maxMs <= minMs) {
      onScrubIdx(0)
      return
    }
    const targetMs = minMs + frac * msSpan
    let bestIdx = 0
    let bestDist = Infinity
    for (let i = 0; i < datesMs.length; i++) {
      const dist = Math.abs(datesMs[i] - targetMs)
      if (dist < bestDist) {
        bestDist = dist
        bestIdx = i
      }
    }
    onScrubIdx(bestIdx)
  }

  const activeIdx = scrubIdx != null && scrubIdx >= 0 && scrubIdx < series.length ? scrubIdx : null
  const activePoint = activeIdx != null ? series[activeIdx] : null
  const activeTrainPoint = activePoint ? trainingByDate.get(activePoint.date) ?? null : null
  const latestTrainPoint = trainingSeries.length ? trainingSeries[trainingSeries.length - 1] : null
  const meta = METRIC_META[metric]
  const yTickSuffix = usePctDelta
    ? '%'
    : metric === 'fat_ratio'
      ? mode === 'delta'
        ? ' pts'
        : '%'
      : ''

  const strokeForKey = (key: TrendSeriesKey): string => {
    if (isSingleFocus) {
      return dark ? meta.accentDark : meta.accentLight
    }
    return dark ? SERIES_LINE_COLORS[key].dark : SERIES_LINE_COLORS[key].light
  }

  const buildTrendPath = (points: SegmentalTrendPoint[], baseline: number | null) => {
    let d = ''
    let prevSeg: number | null = null
    for (let i = 0; i < points.length; i++) {
      const pt = points[i]
      const v = toPlottedVal(pt.trend, baseline)
      if (v == null || !Number.isFinite(v)) continue
      const x = xAt(i)
      const y = yAt(v)
      if (!Number.isFinite(x) || !Number.isFinite(y)) continue
      const cmd = prevSeg == null || pt.seg !== prevSeg ? 'M' : 'L'
      d += `${cmd}${x.toFixed(1)},${y.toFixed(1)} `
      prevSeg = pt.seg
    }
    return d.trim()
  }

  const buildBandPath = (points: SegmentalTrendPoint[], baseline: number | null) => {
    let out = ''
    let upper: string[] = []
    let lower: string[] = []
    let curSeg: number | null = null
    const flush = () => {
      if (upper.length >= 2) {
        out += `M${upper.join(' L')} L${lower.reverse().join(' L')} Z `
      }
      upper = []
      lower = []
      curSeg = null
    }
    for (let i = 0; i < points.length; i++) {
      const pt = points[i]
      if (!pt.band || pt.seg < 0) continue
      const rawHi = toPlottedVal(pt.band[1], baseline)
      const rawLo = toPlottedVal(pt.band[0], baseline)
      if (rawHi == null || rawLo == null || !Number.isFinite(rawHi) || !Number.isFinite(rawLo)) continue
      const hi = Math.max(yDomMin, Math.min(yDomMax, rawHi))
      const lo = Math.max(yDomMin, Math.min(yDomMax, rawLo))
      const x = xAt(i)
      const yHi = yAt(hi)
      const yLo = yAt(lo)
      if (!Number.isFinite(x) || !Number.isFinite(yHi) || !Number.isFinite(yLo)) continue
      if (curSeg != null && pt.seg !== curSeg) flush()
      curSeg = pt.seg
      upper.push(`${x.toFixed(1)},${yHi.toFixed(1)}`)
      lower.push(`${x.toFixed(1)},${yLo.toFixed(1)}`)
    }
    flush()
    return out.trim()
  }

  const singleRes = isSingleFocus ? trendByKey[visibleKeys[0]] ?? null : null
  const singleSdDisplay = singleRes?.sd != null ? toDisplayUnit(singleRes.sd) : null
  const singleActivePt = activeIdx != null && singleRes ? singleRes.points[activeIdx] ?? null : null

  const handleSelectSeries = (key: TrendSeriesKey) => {
    if (key === 'arms') {
      if (selectedSegment !== 'left_arm' && selectedSegment !== 'right_arm') onSelectSegment('left_arm')
      return
    }
    if (key === 'legs') {
      if (selectedSegment !== 'left_leg' && selectedSegment !== 'right_leg') onSelectSegment('left_leg')
      return
    }
    onSelectSegment(key)
  }

  const trainLinePath = useMemo(() => {
    if (!showTrainingBand) return ''
    let d = ''
    for (let i = 0; i < trainingSeries.length; i++) {
      const x = xForMs(trainDatesMs[i])
      const y = trainYAt(trainingSeries[i].effectiveSets7d)
      d += `${i === 0 ? 'M' : 'L'}${x.toFixed(1)},${y.toFixed(1)} `
    }
    return d.trim()
  }, [showTrainingBand, trainingSeries, trainDatesMs, width, padL, trainDomMax, minMs, maxMs])

  const trainAreaPath = useMemo(() => {
    if (!showTrainingBand || trainingSeries.length < 2) return ''
    const firstX = xForMs(trainDatesMs[0]).toFixed(1)
    const lastX = xForMs(trainDatesMs[trainDatesMs.length - 1]).toFixed(1)
    return `${trainLinePath} L${lastX},${trainBot.toFixed(1)} L${firstX},${trainBot.toFixed(1)} Z`
  }, [showTrainingBand, trainingSeries, trainDatesMs, trainLinePath, trainBot, width, padL, minMs, maxMs])

  const trainStroke = dark ? TRAINING_COLOR.dark : TRAINING_COLOR.light

  return (
    <div ref={wrapRef} className="space-y-2.5" data-testid="segmental-trend-graph">
      {/* Graph header + focus/mode controls */}
      <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2">
        <div className="flex items-center gap-2 flex-wrap min-w-0">
          <h3 className="text-[11px] font-semibold uppercase tracking-[0.16em] text-neutral-900 dark:text-white">
            {meta.label} over time
          </h3>
          {activePoint ? (
            <span className="text-[11px] tabular-nums text-neutral-600 dark:text-neutral-300">
              · {formatShortDate(activePoint.date)}
            </span>
          ) : series.length >= 2 ? (
            <span className="text-[10.5px] tabular-nums text-neutral-400 dark:text-neutral-500">
              · 21d trend · {series.length} scans
              {isSingleFocus && singleSdDisplay != null
                ? ` · ±${singleSdDisplay.toFixed(1)}${metric === 'fat_ratio' ? ' pts' : ` ${unitLabel}`} daily swing`
                : ''}
            </span>
          ) : null}
        </div>

        <div className="flex items-center gap-2 overflow-x-auto pb-0.5 sm:pb-0 -mx-1 px-1 sm:mx-0 sm:px-0">
          <div role="radiogroup" aria-label="Trend focus" className="inline-flex items-center gap-1 shrink-0">
            {(
              [
                ['all', 'All'],
                ['selected', BODY_SEGMENT_LABELS[selectedSegment]],
                ['arms', 'Arms'],
                ['legs', 'Legs'],
              ] as [TrendFocus, string][]
            ).map(([id, label]) => (
              <button
                key={id}
                type="button"
                role="radio"
                aria-checked={focus === id}
                onClick={() => setFocus(id)}
                className={`${togglePillCls(focus === id)} shrink-0`}
              >
                {label}
              </button>
            ))}
          </div>

          <span aria-hidden="true" className="h-4 w-px bg-neutral-200 dark:bg-neutral-800 shrink-0" />

          <div role="radiogroup" aria-label="Scale mode" className="inline-flex items-center gap-1 shrink-0">
            <button
              type="button"
              role="radio"
              aria-checked={mode === 'delta'}
              onClick={() => setMode('delta')}
              className={`${togglePillCls(mode === 'delta')} shrink-0`}
            >
              {isAllPctMode ? 'Change %' : 'Change'}
            </button>
            <button
              type="button"
              role="radio"
              aria-checked={mode === 'actual'}
              onClick={() => setMode('actual')}
              className={`${togglePillCls(mode === 'actual')} shrink-0`}
            >
              Actual
            </button>
          </div>
        </div>
      </div>

      {/* Interactive region/segment legend pills + scrub readout */}
      <div className="flex flex-wrap items-center gap-1.5">
        {visibleKeys.map((key) => {
          const res = trendByKey[key]
          const stroke = strokeForKey(key)
          const isSelected = isSeriesSelected(key, selectedSegment)
          const ptAtScrub = activeIdx != null && res ? res.points[activeIdx] ?? null : null
          const dashedLegend = !isSingleFocus && isRightLimb(key)

          let readout = '—'
          let emphasis = false
          if (activeIdx != null) {
            if (ptAtScrub && ptAtScrub.trend != null) {
              const plottedVal = toPlottedVal(ptAtScrub.trend, res?.baselineTrend ?? null)
              const actualVal = toDisplayUnit(ptAtScrub.trend)
              if (mode === 'delta' && plottedVal != null) {
                const deltaStr = usePctDelta
                  ? formatSignedFixed1(plottedVal, '%')
                  : formatSignedFixed1(plottedVal, metric === 'fat_ratio' ? ' pts' : ` ${unitLabel}`)
                readout =
                  actualVal != null
                    ? `${deltaStr} (${actualVal.toFixed(1)}${metric === 'fat_ratio' ? '%' : ` ${unitLabel}`})`
                    : deltaStr
              } else if (actualVal != null) {
                readout = `${actualVal.toFixed(1)}${metric === 'fat_ratio' ? '%' : ` ${unitLabel}`}`
              }
              emphasis = true
            }
          } else if (res) {
            if (usePctDelta && res.deltaPct != null) {
              readout = formatSignedFixed1(res.deltaPct, '%')
              emphasis = res.significant
            } else if (res.delta != null) {
              readout = formatSegDelta(res.delta, metric, wu)
              emphasis = res.significant
            }
          }

          return (
            <button
              key={key}
              type="button"
              onClick={() => handleSelectSeries(key)}
              className={`inline-flex items-center gap-1.5 rounded-full border px-2 py-0.5 text-[10.5px] tabular-nums transition-colors ${
                isSelected
                  ? 'border-neutral-900 dark:border-white bg-neutral-900/5 dark:bg-white/10 text-neutral-900 dark:text-white font-medium'
                  : 'border-neutral-200 dark:border-neutral-800 text-neutral-600 dark:text-neutral-400 hover:border-neutral-400 dark:hover:border-neutral-600'
              }`}
            >
              {dashedLegend ? (
                <span
                  className="inline-block w-3 border-t-2 border-dashed shrink-0"
                  style={{ borderColor: stroke }}
                  aria-hidden="true"
                />
              ) : (
                <span
                  className="inline-block w-2 h-2 rounded-full shrink-0"
                  style={{ backgroundColor: stroke }}
                  aria-hidden="true"
                />
              )}
              <span>{SERIES_LABELS[key]}</span>
              <span
                className={
                  emphasis
                    ? 'font-semibold text-neutral-900 dark:text-white'
                    : 'text-neutral-400 dark:text-neutral-500'
                }
              >
                {readout}
              </span>
            </button>
          )
        })}

        {isSingleFocus && singleActivePt && singleActivePt.raw != null && (
          <span
            data-testid="segmental-raw-readout"
            className="text-[10.5px] tabular-nums text-neutral-500 dark:text-neutral-400 ml-0.5"
          >
            Scan {formatSegValue(singleActivePt.raw, metric, wu)}
            {singleActivePt.outlier ? ' (outlier)' : ''}
          </span>
        )}
      </div>

      {/* Main Segmental Trend SVG */}
      {series.length < 2 ? (
        <div className="py-7 text-center text-xs text-neutral-500 dark:text-neutral-400 border border-dashed border-neutral-200 dark:border-neutral-800 rounded-xl">
          {series.length === 1
            ? `1 scan in this range (${formatShortDate(series[0].date)}). Pick a wider range to plot trends.`
            : 'No segmental scans in this date range. Try a wider window.'}
        </div>
      ) : (
        <div
          className="space-y-0"
          onPointerLeave={(e) => {
            if (e.pointerType === 'mouse') onScrubIdx(null)
          }}
        >
          <svg
            width="100%"
            height={chartH}
            viewBox={`0 0 ${width} ${chartH}`}
            role="img"
            aria-label={`Segmental ${meta.label} trend graph`}
            className="block select-none touch-pan-y cursor-crosshair overflow-visible"
            onPointerDown={updateScrubFromEvent}
            onPointerMove={(e) => {
              if (e.pointerType === 'mouse' || e.buttons > 0) updateScrubFromEvent(e)
            }}
          >
            {yScale.ticks.map((t) => {
              const y = yAt(t)
              const isZero = mode === 'delta' && Math.abs(t) < 1e-6
              return (
                <g key={t}>
                  <line
                    x1={padL}
                    x2={width - padR}
                    y1={y}
                    y2={y}
                    strokeWidth={isZero ? 1.2 : 1}
                    strokeDasharray={isZero ? '3 3' : undefined}
                    className={
                      isZero
                        ? 'stroke-neutral-900/25 dark:stroke-neutral-100/25'
                        : 'stroke-neutral-900/[0.07] dark:stroke-neutral-100/[0.09]'
                    }
                  />
                  <text
                    x={padL - 7}
                    y={y + 3}
                    textAnchor="end"
                    fontSize={9.5}
                    className="fill-neutral-400 dark:fill-neutral-500 tabular-nums"
                  >
                    {mode === 'delta' && t > 0 ? `+${t.toFixed(yDec)}` : t.toFixed(yDec)}
                    {yTickSuffix}
                  </text>
                </g>
              )
            })}

            {activeIdx != null && (
              <line
                x1={xAt(activeIdx)}
                x2={xAt(activeIdx)}
                y1={padT}
                y2={chartH - padB}
                strokeWidth={1.1}
                className="stroke-neutral-900/35 dark:stroke-neutral-100/35"
              />
            )}

            {/* ±1σ BIA noise band + faint raw scan dots in single-segment focus */}
            {isSingleFocus && singleRes && (() => {
              const stroke = strokeForKey(visibleKeys[0])
              const bandD = buildBandPath(singleRes.points, singleRes.baselineTrend)
              return (
                <g data-testid="segmental-noise-band">
                  {bandD && (
                    <path d={bandD} fill={stroke} fillOpacity={dark ? 0.14 : 0.1} stroke="none" />
                  )}
                  {singleRes.points.map((pt, i) => {
                    if (pt.raw == null || pt.outlier) return null
                    const v = toPlottedVal(pt.raw, singleRes.baselineTrend)
                    if (v == null || !Number.isFinite(v)) return null
                    const clipped = v < yDomMin || v > yDomMax
                    const cy = yAt(Math.max(yDomMin, Math.min(yDomMax, v)))
                    return clipped ? (
                      <circle
                        key={`raw-${i}`}
                        cx={xAt(i)}
                        cy={cy}
                        r={2}
                        fill="none"
                        stroke={stroke}
                        strokeWidth={1}
                        strokeOpacity={0.45}
                      />
                    ) : (
                      <circle
                        key={`raw-${i}`}
                        cx={xAt(i)}
                        cy={cy}
                        r={2}
                        fill={stroke}
                        fillOpacity={dark ? 0.36 : 0.3}
                      />
                    )
                  })}
                </g>
              )
            })()}

            {/* Smoothed EWMA trend lines */}
            {visibleKeys.map((key) => {
              const res = trendByKey[key]
              if (!res) return null
              const d = buildTrendPath(res.points, res.baselineTrend)
              const stroke = strokeForKey(key)
              const isSelected = isSeriesSelected(key, selectedSegment)
              const segCounts = new Map<number, number>()
              for (const pt of res.points) {
                if (pt.trend != null && pt.seg >= 0) {
                  segCounts.set(pt.seg, (segCounts.get(pt.seg) ?? 0) + 1)
                }
              }
              const isolatedDots: { i: number; v: number }[] = []
              for (let i = 0; i < res.points.length; i++) {
                const pt = res.points[i]
                if (pt.trend != null && pt.seg >= 0 && segCounts.get(pt.seg) === 1) {
                  const v = toPlottedVal(pt.trend, res.baselineTrend)
                  if (v != null && Number.isFinite(v)) isolatedDots.push({ i, v })
                }
              }
              return (
                <g key={key}>
                  {d && (
                    <path
                      d={d}
                      fill="none"
                      stroke={stroke}
                      strokeWidth={isSelected || isSingleFocus ? 2.4 : 1.75}
                      strokeOpacity={isSelected || visibleKeys.length <= 2 ? 0.96 : 0.78}
                      strokeDasharray={!isSingleFocus && isRightLimb(key) ? '4 3' : undefined}
                      strokeLinecap="round"
                      strokeLinejoin="round"
                    />
                  )}
                  {isolatedDots.map(({ i, v }) => (
                    <circle
                      key={`iso-${i}`}
                      cx={xAt(i)}
                      cy={yAt(v)}
                      r={3.5}
                      fill={stroke}
                    />
                  ))}
                </g>
              )
            })}

            {activeIdx != null &&
              visibleKeys.map((key) => {
                const res = trendByKey[key]
                const pt = res?.points[activeIdx]
                if (!res || !pt) return null
                const v = toPlottedVal(pt.trend, res.baselineTrend)
                if (v == null || !Number.isFinite(v)) return null
                const cx = xAt(activeIdx)
                const cy = yAt(v)
                if (!Number.isFinite(cx) || !Number.isFinite(cy)) return null
                const stroke = strokeForKey(key)
                const isSelected = isSeriesSelected(key, selectedSegment)
                const rawPlot =
                  isSingleFocus && !pt.outlier && pt.raw != null
                    ? toPlottedVal(pt.raw, res.baselineTrend)
                    : null
                const rawCy = rawPlot != null && rawPlot >= yDomMin && rawPlot <= yDomMax ? yAt(rawPlot) : NaN
                return (
                  <g key={`pt-${key}`}>
                    {Number.isFinite(rawCy) && (
                      <circle
                        cx={cx}
                        cy={rawCy}
                        r={3.2}
                        fill="none"
                        stroke={stroke}
                        strokeWidth={1.5}
                      />
                    )}
                    <circle
                      cx={cx}
                      cy={cy}
                      r={isSelected || isSingleFocus ? 4.2 : 3.2}
                      fill={stroke}
                      strokeWidth={1.6}
                      className="stroke-white dark:stroke-black"
                    />
                  </g>
                )
              })}

            {!showTrainingBand &&
              xTicks.map(({ i, label }, idx) => (
                <text
                  key={`${i}-${idx}`}
                  x={xAt(i)}
                  y={chartH - 5}
                  textAnchor={
                    xTicks.length === 1
                      ? 'middle'
                      : idx === 0
                        ? 'start'
                        : idx === xTicks.length - 1
                          ? 'end'
                          : 'middle'
                  }
                  fontSize={9.5}
                  className="fill-neutral-400 dark:fill-neutral-500 tabular-nums"
                >
                  {label}
                </text>
              ))}
          </svg>

          {/* Synced Regional Training Load Sub-Band (shares exact calendar X-axis & crosshair) */}
          {showTrainingBand && (
            <div
              className="pt-2 border-t border-neutral-100 dark:border-neutral-800/80"
              data-testid="training-load-band"
            >
              <div className="flex items-center justify-between gap-2 flex-wrap mb-1">
                <div className="flex items-center gap-1.5 text-[10px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
                  <span
                    className="inline-block w-2 h-2 rounded-full shrink-0"
                    style={{ backgroundColor: trainStroke }}
                    aria-hidden="true"
                  />
                  <span className="font-semibold text-neutral-700 dark:text-neutral-200">
                    {trainingRegionFilter === 'all'
                      ? 'Training load · All regions'
                      : `Training load · ${REGION_LABELS[trainingRegionFilter]}`}
                  </span>
                  <span>(7d effective sets)</span>
                </div>

                <div className="text-[10.5px] tabular-nums text-neutral-600 dark:text-neutral-300">
                  {activeTrainPoint ? (
                    <span>
                      <strong className="font-semibold text-neutral-900 dark:text-white">
                        {activeTrainPoint.effectiveSets7d.toFixed(1)} sets/7d
                      </strong>
                      {activeTrainPoint.volumeKg7d > 0 && (
                        <span> · {formatVolume(activeTrainPoint.volumeKg7d, lu)}</span>
                      )}
                      {trainingRegionFilter === 'all' && (
                        <span className="text-neutral-400 dark:text-neutral-500">
                          {' '}
                          (Torso {activeTrainPoint.byRegion7d.torso.effective_sets.toFixed(0)} · Arms{' '}
                          {activeTrainPoint.byRegion7d.arms.effective_sets.toFixed(0)} · Legs{' '}
                          {activeTrainPoint.byRegion7d.legs.effective_sets.toFixed(0)})
                        </span>
                      )}
                    </span>
                  ) : (
                    <span>
                      Latest{' '}
                      <strong className="font-semibold text-neutral-900 dark:text-white">
                        {(latestTrainPoint?.effectiveSets7d ?? 0).toFixed(1)} sets/7d
                      </strong>
                      {(latestTrainPoint?.volumeKg7d ?? 0) > 0 && (
                        <span> · {formatVolume(latestTrainPoint!.volumeKg7d, lu)}</span>
                      )}
                    </span>
                  )}
                </div>
              </div>

              <svg
                width="100%"
                height={trainH}
                viewBox={`0 0 ${width} ${trainH}`}
                role="img"
                aria-label={`Rolling 7-day ${trainingRegionFilter} training load`}
                className="block select-none touch-pan-y cursor-crosshair overflow-visible"
                onPointerDown={updateScrubFromEvent}
                onPointerMove={(e) => {
                  if (e.pointerType === 'mouse' || e.buttons > 0) updateScrubFromEvent(e)
                }}
              >
                {trainScale.ticks.map((t) => {
                  const y = trainYAt(t)
                  return (
                    <g key={`tr-${t}`}>
                      <line
                        x1={padL}
                        x2={width - padR}
                        y1={y}
                        y2={y}
                        strokeWidth={1}
                        className="stroke-neutral-900/[0.06] dark:stroke-neutral-100/[0.08]"
                      />
                      <text
                        x={padL - 7}
                        y={y + 3}
                        textAnchor="end"
                        fontSize={9}
                        className="fill-neutral-400 dark:fill-neutral-500 tabular-nums"
                      >
                        {Math.round(t)}
                      </text>
                    </g>
                  )
                })}

                {activeIdx != null && (
                  <line
                    x1={xAt(activeIdx)}
                    x2={xAt(activeIdx)}
                    y1={trainTop}
                    y2={trainBot}
                    strokeWidth={1.1}
                    className="stroke-neutral-900/35 dark:stroke-neutral-100/35"
                  />
                )}

                {trainAreaPath && (
                  <path d={trainAreaPath} fill={trainStroke} fillOpacity={dark ? 0.18 : 0.12} />
                )}
                {trainLinePath && (
                  <path
                    d={trainLinePath}
                    fill="none"
                    stroke={trainStroke}
                    strokeWidth={1.8}
                    strokeLinecap="round"
                    strokeLinejoin="round"
                  />
                )}

                {activeIdx != null && activeTrainPoint && (
                  <circle
                    cx={xAt(activeIdx)}
                    cy={trainYAt(activeTrainPoint.effectiveSets7d)}
                    r={3.5}
                    fill={trainStroke}
                    strokeWidth={1.5}
                    className="stroke-white dark:stroke-black"
                  />
                )}

                {xTicks.map(({ i, label }, idx) => (
                  <text
                    key={`tx-${i}-${idx}`}
                    x={xAt(i)}
                    y={trainH - 5}
                    textAnchor={
                      xTicks.length === 1
                        ? 'middle'
                        : idx === 0
                          ? 'start'
                          : idx === xTicks.length - 1
                            ? 'end'
                            : 'middle'
                    }
                    fontSize={9.5}
                    className="fill-neutral-400 dark:fill-neutral-500 tabular-nums"
                  >
                    {label}
                  </text>
                ))}
              </svg>
            </div>
          )}
        </div>
      )}
    </div>
  )
}

function WholeBodyExtrasStrip({
  wholeBody,
  wu,
}: {
  wholeBody: BodyScanWholeBody | null | undefined
  wu: BodyWeightUnit
}) {
  if (!wholeBody) return null
  const displayUnit = segmentMassUnit(wu)
  const unit = bodyWeightLabel(displayUnit)
  const items: { label: string; value: string; sub?: string; title?: string }[] = []

  if (wholeBody.visceral_fat != null && Number.isFinite(wholeBody.visceral_fat)) {
    items.push({
      label: 'Visceral fat',
      value: wholeBody.visceral_fat.toFixed(1),
      sub: 'Deep organ fat index',
    })
  }
  if (wholeBody.basal_metabolic_rate != null && Number.isFinite(wholeBody.basal_metabolic_rate)) {
    items.push({
      label: 'Resting burn',
      value: `${Math.round(wholeBody.basal_metabolic_rate).toLocaleString('en-US')}`,
      sub: 'kcal/day at rest',
      title: 'Basal metabolic rate (calories burned per day at rest)',
    })
  }
  if (wholeBody.metabolic_age != null && Number.isFinite(wholeBody.metabolic_age)) {
    items.push({ label: 'Metabolic age', value: `${Math.round(wholeBody.metabolic_age)}`, sub: 'years' })
  }
  const waterSplit = computeBodyWaterSplit(wholeBody.intracellular_water, wholeBody.extracellular_water)
  if (waterSplit) {
    const icw = toBodyWeight(wholeBody.intracellular_water!, displayUnit)
    const ecw = toBodyWeight(wholeBody.extracellular_water!, displayUnit)
    const total = toBodyWeight(waterSplit.totalKg, displayUnit)
    items.push({
      label: 'Body water',
      value: `${total.toFixed(1)} ${unit}`,
      sub: `${waterSplit.insideCellsPct}% in cells · ${waterSplit.outsideCellsPct}% outside`,
      title: `Inside cells: ${icw.toFixed(1)} ${unit} · Outside cells: ${ecw.toFixed(1)} ${unit}`,
    })
  }

  if (!items.length) return null

  return (
    <div
      data-testid="whole-body-extras-strip"
      className="grid grid-cols-2 sm:grid-cols-4 gap-2 pt-3 border-t border-neutral-100 dark:border-neutral-800/80"
    >
      {items.map((item) => (
        <div
          key={item.label}
          title={item.title}
          className="rounded-xl border border-neutral-100 dark:border-neutral-800/80 bg-neutral-50/70 dark:bg-neutral-950/60 px-3 py-2"
        >
          <div className="text-[10px] uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500">
            {item.label}
          </div>
          <div className="mt-0.5 text-sm font-semibold tabular-nums text-neutral-900 dark:text-white">
            {item.value}
          </div>
          {item.sub && (
            <div className="text-[10px] text-neutral-400 dark:text-neutral-500">{item.sub}</div>
          )}
        </div>
      ))}
    </div>
  )
}

export function SegmentalBodyComp({
  initialDays = 90,
  wu,
  lu = 'kg',
}: {
  initialDays?: number
  wu: BodyWeightUnit
  lu?: LiftingUnit
}) {
  const { theme } = useTheme()
  const dark = theme === 'dark'
  // Always load full segmental + training history once so switching readout
  // averages and trend ranges is instant with zero refetch flicker.
  const { data, isLoading, isError } = useWithingsSegmental(3650)

  const [days, setDays] = useState<number>(initialDays)
  const [readoutMode, setReadoutMode] = useState<ReadoutMode>('avg7')
  const [metric, setMetric] = useState<SegmentalMetric>('muscle_mass')
  const [selectedSegment, setSelectedSegment] = useState<BodySegmentId>('torso')
  const [hoveredSegment, setHoveredSegment] = useState<BodySegmentId | null>(null)
  const [scrubIdx, setScrubIdx] = useState<number | null>(null)
  const [cameraTarget, setCameraTarget] = useState<{ yawDeg: number; pitchDeg: number; seq: number }>({
    yawDeg: -24,
    pitchDeg: 7,
    seq: 0,
  })
  const [activePreset, setActivePreset] = useState<string>('three-quarter')

  const today = localDay()
  const fullSeries = data?.series ?? []

  // Filter series to this module's attached date range
  const windowedSeries = useMemo(() => {
    if (!fullSeries.length) return []
    if (days >= 3650) return fullSeries
    const cutoff = shiftDay(today, -days)
    return fullSeries.filter((pt) => pt.date >= cutoff)
  }, [fullSeries, days, today])

  const effectiveScrubIdx =
    scrubIdx != null && scrubIdx >= 0 && scrubIdx < windowedSeries.length ? scrubIdx : null

  const anchorDate = useMemo(() => {
    if (effectiveScrubIdx != null) return windowedSeries[effectiveScrubIdx].date
    return data?.latest_date ?? fullSeries[fullSeries.length - 1]?.date ?? today
  }, [effectiveScrubIdx, windowedSeries, data?.latest_date, fullSeries, today])

  // Compute displayed segment breakdown & symmetry according to ReadoutMode
  const changeSnapshot = useMemo(
    () => computePeriodChange(windowedSeries, fullSeries),
    [windowedSeries, fullSeries],
  )

  const activeSnapshot = useMemo(() => {
    if (effectiveScrubIdx != null) {
      const pt = windowedSeries[effectiveScrubIdx]
      if (readoutMode === 'avg7') return averageSegmentsInWindow(fullSeries, pt.date, 7)
      if (readoutMode === 'avg14') return averageSegmentsInWindow(fullSeries, pt.date, 14)
      return averageSegmentsInWindow(fullSeries, pt.date, 1)
    }
    if (readoutMode === 'last') return averageSegmentsInWindow(fullSeries, anchorDate, 1)
    if (readoutMode === 'avg7') return averageSegmentsInWindow(fullSeries, anchorDate, 7)
    if (readoutMode === 'avg14') return averageSegmentsInWindow(fullSeries, anchorDate, 14)
    return changeSnapshot.current
  }, [effectiveScrubIdx, windowedSeries, fullSeries, readoutMode, anchorDate, changeSnapshot])

  const activeSegments: Partial<Record<SegmentKey, SegmentValues>> = activeSnapshot.segments
  const activeSymmetry: SegmentalSymmetry = activeSnapshot.symmetry

  // Automatically use user's profile anatomy (no manual Male/Female toggle)
  const figure: AnatomyFigure = data?.anatomy ?? 'male'

  // Compute per-segment 3D surface colors
  const segmentColors = useMemo<Record<BodySegmentId, string>>(() => {
    const isChangeView = readoutMode === 'change' && effectiveScrubIdx == null && changeSnapshot.hasComparison
    if (isChangeView) {
      const absVals = BODY_SEGMENT_IDS.map((seg) => changeSnapshot.deltas[seg][metric])
        .filter((v): v is number => v != null && Number.isFinite(v))
        .map((v) => Math.abs(v))
      const maxAbs = absVals.length ? Math.max(...absVals) : 1
      return {
        torso: segmentChangeColor(metric, changeSnapshot.deltas.torso[metric], maxAbs, dark, changeSnapshot.baseline.segments.torso?.[metric]),
        left_arm: segmentChangeColor(metric, changeSnapshot.deltas.left_arm[metric], maxAbs, dark, changeSnapshot.baseline.segments.left_arm?.[metric]),
        right_arm: segmentChangeColor(metric, changeSnapshot.deltas.right_arm[metric], maxAbs, dark, changeSnapshot.baseline.segments.right_arm?.[metric]),
        left_leg: segmentChangeColor(metric, changeSnapshot.deltas.left_leg[metric], maxAbs, dark, changeSnapshot.baseline.segments.left_leg?.[metric]),
        right_leg: segmentChangeColor(metric, changeSnapshot.deltas.right_leg[metric], maxAbs, dark, changeSnapshot.baseline.segments.right_leg?.[metric]),
      }
    }

    const vals = BODY_SEGMENT_IDS.map((seg) => activeSegments[seg]?.[metric]).filter(
      (v): v is number => v != null && Number.isFinite(v),
    )
    const minVal = vals.length ? Math.min(...vals) : 0
    const maxVal = vals.length ? Math.max(...vals) : 1

    return {
      torso: segmentMetricColor(metric, activeSegments.torso?.[metric] ?? null, minVal, maxVal, dark, figure),
      left_arm: segmentMetricColor(metric, activeSegments.left_arm?.[metric] ?? null, minVal, maxVal, dark, figure),
      right_arm: segmentMetricColor(metric, activeSegments.right_arm?.[metric] ?? null, minVal, maxVal, dark, figure),
      left_leg: segmentMetricColor(metric, activeSegments.left_leg?.[metric] ?? null, minVal, maxVal, dark, figure),
      right_leg: segmentMetricColor(metric, activeSegments.right_leg?.[metric] ?? null, minVal, maxVal, dark, figure),
    }
  }, [readoutMode, effectiveScrubIdx, changeSnapshot, activeSegments, metric, dark, figure])

  // Real Withings segmental body fat % driving live 3D écorché silhouette & definition morphing
  const segmentFatPct = useMemo(
    () => ({
      torso: activeSegments.torso?.fat_ratio ?? null,
      left_arm: activeSegments.left_arm?.fat_ratio ?? null,
      right_arm: activeSegments.right_arm?.fat_ratio ?? null,
      left_leg: activeSegments.left_leg?.fat_ratio ?? null,
      right_leg: activeSegments.right_leg?.fat_ratio ?? null,
    }),
    [activeSegments],
  )

  const wholeBodyFatPct = useMemo<number | null>(() => {
    let totalFat = 0
    let totalMass = 0
    for (const seg of BODY_SEGMENT_IDS) {
      const f = activeSegments[seg]?.fat_mass
      const l = activeSegments[seg]?.fat_free_mass
      if (f != null && l != null && Number.isFinite(f) && Number.isFinite(l) && f >= 0 && l >= 0 && f + l > 0) {
        totalFat += f
        totalMass += f + l
      }
    }
    if (totalMass > 0) return (totalFat / totalMass) * 100
    const ratios = BODY_SEGMENT_IDS.map((s) => activeSegments[s]?.fat_ratio).filter(
      (v): v is number => v != null && Number.isFinite(v),
    )
    return ratios.length ? ratios.reduce((a, b) => a + b, 0) / ratios.length : null
  }, [activeSegments])

  if (isLoading && !data) {
    return (
      <section className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-4 space-y-4">
        <SkeletonBlock className="h-4 w-56" />
        <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
          <SkeletonBlock className="h-[360px] w-full rounded-xl" />
          <SkeletonBlock className="h-[360px] w-full rounded-xl" />
        </div>
      </section>
    )
  }

  if (isError || !data || !data.has_data || !data.latest) {
    return null
  }

  const isChangeMode = readoutMode === 'change' && effectiveScrubIdx == null && changeSnapshot.hasComparison
  const meta = METRIC_META[metric]
  const rangeOptLabel = RANGE_OPTIONS.find((o) => o.value === days)?.label ?? `${days}d`

  const readoutBadgeText = (() => {
    if (effectiveScrubIdx != null) {
      const dt = formatShortDate(windowedSeries[effectiveScrubIdx].date)
      if (readoutMode === 'avg7') return `7d avg ending ${dt} (${activeSnapshot.scanCount} ${activeSnapshot.scanCount === 1 ? 'scan' : 'scans'})`
      if (readoutMode === 'avg14') return `14d avg ending ${dt} (${activeSnapshot.scanCount} ${activeSnapshot.scanCount === 1 ? 'scan' : 'scans'})`
      return `Scan on ${dt}`
    }
    if (readoutMode === 'change' && !changeSnapshot.hasComparison) {
      return `Need ≥2 scans in ${rangeOptLabel} for change`
    }
    if (isChangeMode) {
      const bStart = changeSnapshot.baseline.startDate
      const cEnd = changeSnapshot.current.endDate
      return bStart && cEnd
        ? `Net change (${rangeOptLabel}) · ${formatCompactDate(bStart)} → ${formatCompactDate(cEnd)}`
        : `Net change (${rangeOptLabel})`
    }
    if (readoutMode === 'avg7' || readoutMode === 'avg14') {
      const wLabel = readoutMode === 'avg7' ? '7d avg' : '14d avg'
      const span =
        activeSnapshot.startDate && activeSnapshot.endDate && activeSnapshot.startDate !== activeSnapshot.endDate
          ? `${formatCompactDate(activeSnapshot.startDate)} – ${formatCompactDate(activeSnapshot.endDate)}`
          : activeSnapshot.endDate
            ? formatShortDate(activeSnapshot.endDate)
            : ''
      return `${wLabel} · ${activeSnapshot.scanCount} ${activeSnapshot.scanCount === 1 ? 'scan' : 'scans'}${span ? ` (${span})` : ''}`
    }
    return activeSnapshot.endDate ? `Last scan · ${formatShortDate(activeSnapshot.endDate)}` : 'Last scan'
  })()

  const legendGradient = (() => {
    if (isChangeMode) {
      if (metric === 'fat_ratio' || metric === 'fat_mass') {
        return dark
          ? 'linear-gradient(90deg, #34d399, #52525b, #facc15)'
          : 'linear-gradient(90deg, #059669, #cbd5e1, #eab308)'
      }
      return dark
        ? 'linear-gradient(90deg, #60a5fa, #52525b, #ef4444)'
        : 'linear-gradient(90deg, #2563eb, #cbd5e1, #dc2626)'
    }
    if (metric === 'muscle_mass') {
      return dark
        ? 'linear-gradient(90deg, #5c1c22, #dc2626, #f87171)'
        : 'linear-gradient(90deg, #fecaca, #ef4444, #991b1b)'
    }
    if (metric === 'fat_ratio' || metric === 'fat_mass') {
      return dark
        ? 'linear-gradient(90deg, #4a3d10, #eab308, #fde047)'
        : 'linear-gradient(90deg, #fef9c3, #fde047, #ca8a04)'
    }
    return dark
      ? 'linear-gradient(90deg, #334155, #94a3b8, #e2e8f0)'
      : 'linear-gradient(90deg, #cbd5e1, #64748b, #1e293b)'
  })()

  const legendLabels: [string, string] = isChangeMode
    ? ['Loss', 'Gain']
    : metric === 'fat_ratio'
      ? ['Leaner', 'Higher fat %']
      : ['Lower', 'Higher']

  const trainingWindowKey: '7' | '14' = readoutMode === 'avg14' || readoutMode === 'change' ? '14' : '7'

  return (
    <section
      data-testid="segmental-body-comp"
      className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 overflow-clip"
    >
      {/* Header Row 1: Title + Metric Toggle (Muscle=Red, Fat=Yellow) */}
      <div className="px-4 py-3 border-b border-neutral-100 dark:border-neutral-800/80 flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2.5">
        <div className="min-w-0">
          <div className="flex items-center gap-2 flex-wrap">
            <h2 className="text-[11px] font-semibold uppercase tracking-[0.16em] text-neutral-900 dark:text-white">
              Segmental Body Composition
            </h2>
            {data.latest.device_model && (
              <span className="text-[10px] uppercase tracking-[0.12em] text-neutral-400 dark:text-neutral-500">
                · {data.latest.device_model}
              </span>
            )}
          </div>
          <div className="mt-0.5 text-[10.5px] tabular-nums text-neutral-500 dark:text-neutral-400 flex items-center gap-2 flex-wrap">
            <span>
              {data.total_scans} scans · {data.first_date ? formatShortDate(data.first_date) : ''} —{' '}
              {data.latest_date ? formatShortDate(data.latest_date) : ''}
            </span>
            {data.anatomy_source === 'default' && (
              <Link
                to="/health-history"
                className="text-neutral-600 dark:text-neutral-300 underline decoration-dotted underline-offset-2 hover:text-neutral-900 dark:hover:text-white"
              >
                Set sex in Health History
              </Link>
            )}
          </div>
        </div>

        {/* Metric pills */}
        <div role="radiogroup" aria-label="Segmental metric" className="inline-flex items-center gap-1 flex-wrap">
          {(['muscle_mass', 'fat_ratio', 'fat_mass', 'fat_free_mass'] as SegmentalMetric[]).map((m) => {
            const mInfo = METRIC_META[m]
            const active = metric === m
            return (
              <button
                key={m}
                type="button"
                role="radio"
                aria-checked={active}
                onClick={() => setMetric(m)}
                className={`${togglePillCls(active)} inline-flex items-center gap-1.5`}
              >
                <span
                  className="inline-block w-2 h-2 rounded-full shrink-0"
                  style={{ backgroundColor: mInfo.dotColor }}
                  aria-hidden="true"
                />
                {mInfo.short}
              </button>
            )
          })}
        </div>
      </div>

      {/* Header Row 2: Module-Attached Readout Window & Trend Range Controls */}
      <div className="px-4 py-2.5 border-b border-neutral-100 dark:border-neutral-800/80 bg-neutral-50/60 dark:bg-neutral-950/40 flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2">
        <div className="flex items-center gap-2 flex-wrap">
          <span className="text-[10px] font-semibold uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500">
            Body view
          </span>
          <div role="radiogroup" aria-label="Body readout averaging window" className="inline-flex items-center gap-1 flex-wrap">
            {READOUT_MODES.map((opt) => (
              <button
                key={opt.id}
                type="button"
                role="radio"
                aria-checked={readoutMode === opt.id}
                onClick={() => {
                  setReadoutMode(opt.id)
                  setScrubIdx(null)
                }}
                className={togglePillCls(readoutMode === opt.id)}
              >
                {opt.label}
              </button>
            ))}
          </div>
        </div>

        <div className="flex items-center gap-2 flex-wrap">
          <span className="text-[10px] font-semibold uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500">
            Range
          </span>
          <div role="group" aria-label="Segmental trend date range" className="inline-flex items-center gap-1 overflow-x-auto">
            {RANGE_OPTIONS.map((opt) => (
              <button
                key={opt.value}
                type="button"
                onClick={() => {
                  setDays(opt.value)
                  setScrubIdx(null)
                }}
                aria-pressed={days === opt.value}
                className={togglePillCls(days === opt.value)}
              >
                {opt.label}
              </button>
            ))}
          </div>
        </div>
      </div>

      {/* Main Content: Sculpted 3D Human Body + 5-Segment Breakdown + Regional Training */}
      <div className="p-4 space-y-5">
        <div className="grid grid-cols-1 lg:grid-cols-[minmax(0,1.02fr)_minmax(0,1fr)] gap-5 items-start">
          {/* Left: Real 3D WebGL Sculpted Human Body */}
          <div className="rounded-2xl border border-neutral-100 dark:border-neutral-800/90 bg-gradient-to-b from-neutral-50/90 to-white dark:from-neutral-950/90 dark:to-black p-3.5 space-y-2.5">
            <div className="flex items-center justify-between gap-2 flex-wrap">
              <div className="inline-flex items-center gap-1">
                {CAMERA_PRESETS.map((p) => (
                  <button
                    key={p.id}
                    type="button"
                    onClick={() => {
                      setActivePreset(p.id)
                      setCameraTarget((prev) => ({
                        yawDeg: p.yawDeg,
                        pitchDeg: p.pitchDeg,
                        seq: prev.seq + 1,
                      }))
                    }}
                    aria-pressed={activePreset === p.id}
                    className={togglePillCls(activePreset === p.id)}
                  >
                    {p.label}
                  </button>
                ))}
              </div>

              <div className="flex items-center gap-1.5 text-[10.5px] tabular-nums text-neutral-500 dark:text-neutral-400">
                <span>{readoutBadgeText}</span>
                {effectiveScrubIdx != null && (
                  <button
                    type="button"
                    onClick={() => setScrubIdx(null)}
                    className="rounded-full border border-neutral-200 dark:border-neutral-700 px-2 py-0.5 text-[10px] text-neutral-600 dark:text-neutral-300 hover:text-neutral-900 dark:hover:text-white"
                  >
                    Reset
                  </button>
                )}
              </div>
            </div>

            <Suspense
              fallback={
                <div className="h-[350px] sm:h-[400px] flex items-center justify-center">
                  <SkeletonBlock className="h-[310px] w-[170px] rounded-full" />
                </div>
              }
            >
              <HumanBody3D
                figure={figure}
                dark={dark}
                metric={metric}
                segmentColors={segmentColors}
                segmentFatPct={segmentFatPct}
                wholeBodyFatPct={wholeBodyFatPct}
                muscleLoads={data.training?.muscles?.[trainingWindowKey]}
                selectedSegment={selectedSegment}
                hoveredSegment={hoveredSegment}
                onSelect={setSelectedSegment}
                onHover={setHoveredSegment}
                cameraTarget={cameraTarget}
              />
            </Suspense>

            {/* Color Scale Legend + 3D Orbit Hint */}
            <div className="flex items-center justify-between gap-3 pt-1.5 border-t border-neutral-100 dark:border-neutral-800/80 text-[10px] text-neutral-400 dark:text-neutral-500 flex-wrap">
              <span>Drag to rotate 360° · click any region</span>
              <div className="inline-flex items-center gap-2">
                <span>{legendLabels[0]}</span>
                <span
                  className="inline-block h-2 w-20 rounded-full border border-neutral-200/80 dark:border-neutral-800"
                  style={{ background: legendGradient }}
                  aria-hidden="true"
                />
                <span>{legendLabels[1]}</span>
              </div>
            </div>
          </div>

          {/* Right: 5 Interactive Segment Cards + Symmetry + Selected Region Training Load */}
          <div className="space-y-3">
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
              {BODY_SEGMENT_IDS.map((seg) => {
                const sv = activeSegments[seg]
                const isSelected = selectedSegment === seg
                const isTorso = seg === 'torso'
                const swatch = segmentColors[seg]
                const segDelta = changeSnapshot.deltas[seg][metric]
                const share =
                  metric === 'muscle_mass'
                    ? sv?.muscle_share_pct
                    : metric === 'fat_mass'
                      ? sv?.fat_share_pct
                      : metric === 'fat_free_mass'
                        ? sv?.fat_free_share_pct
                        : null

                return (
                  <button
                    key={seg}
                    type="button"
                    onClick={() => setSelectedSegment(seg)}
                    onMouseEnter={() => setHoveredSegment(seg)}
                    onMouseLeave={() => setHoveredSegment((prev) => (prev === seg ? null : prev))}
                    className={`${isTorso ? 'sm:col-span-2 ' : ''}text-left rounded-xl border px-3 py-2.5 transition-all ${
                      isSelected
                        ? 'border-neutral-900 dark:border-white bg-neutral-900/[0.03] dark:bg-white/[0.05] shadow-sm'
                        : 'border-neutral-100 dark:border-neutral-800/90 hover:border-neutral-300 dark:hover:border-neutral-700 bg-white dark:bg-black'
                    }`}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <div className="flex items-center gap-2 min-w-0">
                        <span
                          className="inline-block w-2.5 h-2.5 rounded-full shrink-0 border border-black/10 dark:border-white/15"
                          style={{ backgroundColor: swatch }}
                          aria-hidden="true"
                        />
                        <span className="text-[11px] font-semibold uppercase tracking-[0.12em] text-neutral-800 dark:text-neutral-100 truncate">
                          {BODY_SEGMENT_LABELS[seg]}
                        </span>
                      </div>
                      {isChangeMode ? (
                        <span className="text-[10px] tabular-nums text-neutral-400 dark:text-neutral-500">
                          Now {formatSegValue(sv?.[metric], metric, wu)}
                        </span>
                      ) : share != null ? (
                        <span className="text-[10px] tabular-nums text-neutral-400 dark:text-neutral-500">
                          {share.toFixed(1)}% of total
                        </span>
                      ) : null}
                    </div>

                    <div className="mt-1.5 flex items-baseline justify-between gap-2">
                      <span
                        className="text-lg font-semibold tabular-nums"
                        style={{
                          color: isChangeMode
                            ? undefined
                            : dark
                              ? meta.accentDark
                              : meta.accentLight,
                        }}
                      >
                        {isChangeMode
                          ? formatSegDelta(segDelta, metric, wu)
                          : formatSegValue(sv?.[metric], metric, wu)}
                      </span>
                      <span className="text-[11px] tabular-nums text-neutral-500 dark:text-neutral-400">
                        {metric === 'muscle_mass'
                          ? `Fat ${formatSegValue(sv?.fat_ratio, 'fat_ratio', wu)}`
                          : `Muscle ${formatSegValue(sv?.muscle_mass, 'muscle_mass', wu)}`}
                      </span>
                    </div>

                    <div className="mt-1 flex items-center gap-3 text-[10.5px] tabular-nums text-neutral-400 dark:text-neutral-500 flex-wrap">
                      <span>Fat {formatSegValue(sv?.fat_mass, 'fat_mass', wu)}</span>
                      <span>·</span>
                      <span>Fat-free {formatSegValue(sv?.fat_free_mass, 'fat_free_mass', wu)}</span>
                    </div>
                  </button>
                )
              })}
            </div>

            {/* Bilateral Symmetry Strip (unambiguous L − R, no editorializing) */}
            <div className="rounded-xl border border-neutral-100 dark:border-neutral-800/80 bg-neutral-50/70 dark:bg-neutral-950/60 px-3 py-2.5 grid grid-cols-1 sm:grid-cols-2 gap-2.5 text-[11px]">
              <div>
                <div className="text-[10px] uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500">
                  Arms muscle (L − R)
                </div>
                <div className="mt-0.5 font-semibold tabular-nums text-neutral-900 dark:text-white">
                  {formatSymmetryDelta(
                    activeSymmetry.arms_muscle_diff_kg,
                    activeSymmetry.arms_muscle_pct_diff,
                    wu,
                  )}
                </div>
              </div>
              <div>
                <div className="text-[10px] uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500">
                  Legs muscle (L − R)
                </div>
                <div className="mt-0.5 font-semibold tabular-nums text-neutral-900 dark:text-white">
                  {formatSymmetryDelta(
                    activeSymmetry.legs_muscle_diff_kg,
                    activeSymmetry.legs_muscle_pct_diff,
                    wu,
                  )}
                </div>
              </div>
            </div>

            {/* Selected Region Workouts -> Muscles Breakdown */}
            <RegionTrainingPanel
              selectedSegment={selectedSegment}
              training={data.training}
              windowKey={trainingWindowKey}
              anchorDate={today}
              lu={lu}
              dark={dark}
            />
          </div>
        </div>

        {/* Synced Segmental Trend Graph + Aligned Regional Training Load Over Time */}
        <div className="pt-4 border-t border-neutral-100 dark:border-neutral-800/80">
          <SegmentalTrendGraph
            fullSeries={fullSeries}
            series={windowedSeries}
            trainingDaily={data.training?.daily ?? []}
            hasTraining={Boolean(data.training?.has_data)}
            metric={metric}
            selectedSegment={selectedSegment}
            onSelectSegment={setSelectedSegment}
            scrubIdx={effectiveScrubIdx}
            onScrubIdx={setScrubIdx}
            wu={wu}
            lu={lu}
            dark={dark}
          />
        </div>

        {/* Body Scan Whole-Body Extras */}
        <WholeBodyExtrasStrip wholeBody={data.whole_body} wu={wu} />
      </div>
    </section>
  )
}
