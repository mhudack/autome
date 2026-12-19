import { useEffect, useId, useMemo, useRef, useState, type PointerEvent, type ReactNode } from 'react'
import { dateTickIndices, scrubDayIndex, useMeasuredWidth } from '../charts/calmPanelKit'
import { BAD, fmtDay, GOOD, MACRO_COLORS, median, PALETTE } from '../charts/colors'
import { longTickLabel, longTicks } from '../charts/dateTicks'
import { togglePillCls } from '../common/controls'
import { Metric, MetricSlab } from '../common/Metric'
import { formatDay } from '../../lib/datetime'
import { isOutOfDate } from '../../lib/freshness'
import { bodyPanels, deltaSub, massParts, trendDelta, withUnit } from '../../lib/bodyTrend'
import { chartSpine, dailyDomain, niceTicks, tickDecimals, type Day } from '../../lib/bodyDaily'
import {
  bodyWeightTick,
  volumeChart,
  volumeChartLabel,
  type BodyWeightUnit,
  type LiftingUnit,
} from '../../lib/units'
import {
  expandBodyFatDomain,
  KCAL_PER,
  latestMaintenance,
  matchPhotoForDate,
  MAX_PLAUSIBLE_MAINT,
  MIN_PLAUSIBLE_MAINT,
  mondayOf,
  photoBfSeries,
  scanBfSeries,
  trailingAverageSeries,
  trailingMean,
  trailingSumSeries,
  weeklyMaintenance,
  type DriverInput,
} from '../../lib/bodyDrivers'

// Body Comp (Calm Bands + 7-day trailing lines + large photo hover):
// - 4-tile headline slab (Weight, Body fat, Est. lean, Est. maint.)
// - Deterministic 4-week narrative read
// - Dual-axis Body Composition hero band (Weight solid ink + Body Fat % dashed teal,
//   matching the Dashboard's BiometricsPanel) with photo markers along the bottom
// - Pure 7-day trailing line bands underneath (Calorie balance, Protein, Zone 2+,
//   Strength · Lifted, and optional Steps) sharing one calendar axis and crosshair
// - Large mouseover photo inspector showing the most recent / appropriate progress
//   photo as you scrub across dates

const FAT_COLOR = PALETTE[1]
const PHOTO_BF_COLOR = PALETTE[2]
const INBODY_COLOR = PALETTE[0]
const DEXA_COLOR = PALETTE[3]
const PROTEIN_COLOR = MACRO_COLORS.protein
const ZONE2_COLOR = PALETTE[2]
const STEPS_COLOR = PALETTE[3]
const STRENGTH_COLOR = PALETTE[4]
const OURA_COLOR = '#4E82B4'
const BAL_DEADBAND = 100

const INK_STROKE = 'stroke-neutral-900 dark:stroke-neutral-100'
const INK_FILL = 'fill-neutral-900 dark:fill-neutral-100'
const AXIS_TEXT = 'fill-neutral-400 dark:fill-neutral-500 tabular-nums'
const GRID = 'stroke-neutral-900/[0.07] dark:stroke-neutral-100/[0.09]'
const ZERO_RULE = 'stroke-neutral-900/20 dark:stroke-neutral-100/25'
const REF_RULE = 'stroke-neutral-900/18 dark:stroke-neutral-100/22'
const CROSSHAIR = 'stroke-neutral-900/30 dark:stroke-neutral-100/35'
const HALO = 'stroke-white dark:stroke-black'

const EMPTY_MAP = new Map<string, number | null>()

// Lightweight LRU blob-URL cache for hover progress photos so scrubbing across
// dates switches images at 60fps with zero white/pulse flicker or refetches.
const HOVER_PHOTO_CACHE = new Map<string, string>()
const MAX_HOVER_CACHE = 24

function cacheHoverUrl(src: string, blobUrl: string) {
  if (HOVER_PHOTO_CACHE.has(src)) {
    HOVER_PHOTO_CACHE.delete(src)
  } else if (HOVER_PHOTO_CACHE.size >= MAX_HOVER_CACHE) {
    const oldest = HOVER_PHOTO_CACHE.keys().next().value
    if (oldest) {
      const oldUrl = HOVER_PHOTO_CACHE.get(oldest)
      HOVER_PHOTO_CACHE.delete(oldest)
      if (oldUrl) URL.revokeObjectURL(oldUrl)
    }
  }
  HOVER_PHOTO_CACHE.set(src, blobUrl)
}

function HoverPhotoImage({ src, alt }: { src: string; alt: string }) {
  const [displaySrc, setDisplaySrc] = useState<string | null>(() => HOVER_PHOTO_CACHE.get(src) ?? null)
  const [failed, setFailed] = useState(false)

  useEffect(() => {
    const cached = HOVER_PHOTO_CACHE.get(src)
    if (cached) {
      // Refresh LRU order
      cacheHoverUrl(src, cached)
      setFailed(false)
      setDisplaySrc(cached)
      return
    }
    const controller = new AbortController()
    let cancelled = false
    setFailed(false)
    fetch(src, { signal: controller.signal, headers: { Accept: 'image/*' } })
      .then((r) => (r.ok ? r.blob() : Promise.reject(new Error(String(r.status)))))
      .then((blob) => {
        if (cancelled) return
        const url = URL.createObjectURL(blob)
        cacheHoverUrl(src, url)
        setDisplaySrc(url)
      })
      .catch((err) => {
        if (cancelled || (err instanceof DOMException && err.name === 'AbortError')) return
        setFailed(true)
      })
    return () => {
      cancelled = true
      controller.abort()
    }
  }, [src])

  if (failed && !displaySrc) {
    return (
      <div className="w-full h-full flex items-center justify-center text-[10px] text-neutral-400 px-2 text-center">
        Photo unavailable
      </div>
    )
  }
  if (!displaySrc) {
    return <div className="w-full h-full bg-neutral-900 animate-pulse" />
  }
  return <img src={displaySrc} alt={alt} className="w-full h-full object-cover" />
}

/** The windows the range picker offers; All is capped at ten years. */
export const RANGE_OPTIONS = [
  { value: 30, label: '30d' },
  { value: 90, label: '90d' },
  { value: 182, label: '6 mo' },
  { value: 365, label: '1 yr' },
  { value: 3650, label: 'All' },
] as const

export interface PhotoMarker {
  id: number
  date: string
  rangeLabel: string | null
  bfLow?: number | null
  bfHigh?: number | null
  bfMid?: number | null
  firstMarker?: string | null
}

export interface ScanMarker {
  id: number
  date: string
  scanType: 'inbody' | 'dexa'
  bodyFatPct: number | null
  label?: string
}

const signedInt = (v: number, unit: string) =>
  `${v > 0.5 ? '+' : v < -0.5 ? '−' : ''}${Math.abs(Math.round(v)).toLocaleString('en-US')}${unit}`

const fmtPhotoRange = (low: number, high: number) => {
  const lo = low.toFixed(0)
  const hi = high.toFixed(0)
  return lo === hi ? `${lo}%` : `${lo}–${hi}%`
}

const fmtCompactK = (v: number) => (v >= 1000 ? `${(v / 1000).toFixed(1)}k` : `${Math.round(v)}`)

function segmentedPath(
  vals: (number | null)[],
  xAt: (i: number) => number,
  yAt: (v: number) => number,
  maxGap = 7,
): string {
  let d = ''
  let lastIdx = -999
  for (let i = 0; i < vals.length; i++) {
    const v = vals[i]
    if (v == null || !Number.isFinite(v)) continue
    const cmd = d && i - lastIdx <= maxGap ? 'L' : 'M'
    d += `${cmd}${xAt(i).toFixed(1)},${yAt(v).toFixed(1)} `
    lastIdx = i
  }
  return d.trim()
}

/** Build closed SVG area path segments to `baseY`, breaking cleanly across null gaps. */
function segmentedAreaPath(
  vals: (number | null)[],
  xAt: (i: number) => number,
  yAt: (v: number) => number,
  baseY: number,
  maxGap = 7,
): string {
  let out = ''
  let segStart = -1
  let segLast = -1
  let pts = ''
  const flush = () => {
    if (segStart >= 0 && segLast > segStart) {
      out += `${pts} L${xAt(segLast).toFixed(1)},${baseY.toFixed(1)} L${xAt(segStart).toFixed(1)},${baseY.toFixed(1)} Z `
    }
    segStart = -1
    segLast = -1
    pts = ''
  }
  for (let i = 0; i < vals.length; i++) {
    const v = vals[i]
    if (v == null || !Number.isFinite(v)) continue
    if (segLast >= 0 && i - segLast > maxGap) flush()
    if (segStart < 0) segStart = i
    pts += `${pts ? 'L' : 'M'}${xAt(i).toFixed(1)},${yAt(v).toFixed(1)} `
    segLast = i
  }
  flush()
  return out.trim()
}

/** Outlier-resistant ceiling for line scales so one extreme week doesn't flatten a 6mo/1yr band. */
function visualCeiling(vals: number[], floor: number): number {
  const pos = vals.filter((v) => Number.isFinite(v) && v > 0).sort((a, b) => a - b)
  if (!pos.length) return floor
  const peak = pos[pos.length - 1]
  if (pos.length >= 14) {
    const p92 = pos[Math.min(pos.length - 1, Math.floor((pos.length - 1) * 0.92))]
    if (p92 > 0 && peak > p92 * 1.8) {
      return Math.max(floor, Math.min(peak, p92 * 1.35))
    }
  }
  return Math.max(floor, peak)
}

function lastNonNull(vals: (number | null)[]): number | null {
  for (let i = vals.length - 1; i >= 0; i--) {
    const v = vals[i]
    if (v != null && Number.isFinite(v)) return v
  }
  return null
}

function SwatchDash({ color, ink, dashed }: { color?: string; ink?: boolean; dashed?: boolean }) {
  if (dashed) {
    return (
      <span
        aria-hidden="true"
        className="inline-block w-3 align-middle mr-1 border-t-2 border-dashed"
        style={{ borderColor: color }}
      />
    )
  }
  return (
    <span
      aria-hidden="true"
      className={`inline-block h-[2px] w-2.5 rounded-full align-middle mr-1 ${ink ? 'bg-neutral-900 dark:bg-neutral-100' : ''}`}
      style={ink ? undefined : { backgroundColor: color }}
    />
  )
}

function SwatchDot({ color, ink }: { color?: string; ink?: boolean }) {
  return (
    <span
      aria-hidden="true"
      className={`inline-block h-2 w-2 rounded-full align-middle mr-1 ${ink ? 'bg-neutral-900 dark:bg-neutral-100' : ''}`}
      style={ink ? undefined : { backgroundColor: color }}
    />
  )
}

function XAxis({
  dates,
  padL,
  padR,
  width,
  toX,
  y,
}: {
  dates: string[]
  padL: number
  padR: number
  width: number
  toX: (i: number) => number
  y: number
}) {
  const plotW = Math.max(1, width - padL - padR)
  let ticks: { i: number; label: string }[]
  if (dates.length <= 62) {
    ticks = dateTickIndices(dates.length, plotW).map((i) => ({ i, label: fmtDay(dates[i]) }))
  } else {
    const { ticks: t, years } = longTicks(dates, plotW < 420 ? 3 : 5)
    const index = new Map(dates.map((d, i) => [d, i]))
    ticks = t.map((d, n) => ({ i: index.get(d) ?? 0, label: longTickLabel(d, n, years) }))
  }
  return (
    <>
      {ticks.map(({ i, label }, n) => {
        const anchor =
          ticks.length === 1 ? 'middle' : n === 0 ? 'start' : n === ticks.length - 1 ? 'end' : 'middle'
        return (
          <text key={i} x={toX(i)} y={y} textAnchor={anchor} fontSize={10} className={AXIS_TEXT}>
            {label}
          </text>
        )
      })}
    </>
  )
}

function FourWeekRead({
  wDelta,
  fDelta,
  lDelta,
  wu,
  avgBal4w,
  avgProt4w,
}: {
  wDelta: ReturnType<typeof trendDelta>
  fDelta: ReturnType<typeof trendDelta>
  lDelta: ReturnType<typeof trendDelta>
  wu: BodyWeightUnit
  avgBal4w: number | null
  avgProt4w: number | null
}) {
  if (wDelta.delta == null && fDelta.delta == null) return null

  const massTxt = (d: { delta: number | null; significant: boolean }) =>
    deltaSub(d, null, 'mass', wu).sub?.replace(/ 4w$/, '') ?? null
  const ptsTxt = (d: { delta: number | null; significant: boolean }) =>
    deltaSub(d, null, 'pts', wu).sub?.replace(/ 4w$/, '') ?? null

  const wStr = massTxt(wDelta)
  // A weight-only sync can be newer than the last composition reading.
  const fStr = wStr && wDelta.endDate !== fDelta.endDate ? null : ptsTxt(fDelta)
  const lStr = wDelta.endDate === lDelta.endDate ? massTxt(lDelta) : null
  // Match deltaSub's formatted sign so stone's whole-lb rounding ("0 lb") reads as steady.
  const wSteady = wStr != null && !/^[+−]/.test(wStr)
  const fSteady = fStr != null && !/^[+−]/.test(fStr)
  const lSteady = lStr != null && !/^[+−]/.test(lStr)

  // Only pair current 4-week intake with the scale narrative when the scale reading is fresh.
  const staleScale = Boolean(
    (wDelta.asOf && isOutOfDate('weight', wDelta.asOf)) || (fDelta.asOf && isOutOfDate('weight', fDelta.asOf)),
  )
  const hasDrivers = !staleScale && (avgBal4w != null || avgProt4w != null)

  return (
    <div
      data-testid="four-week-read"
      className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 px-4 py-3 flex flex-wrap items-baseline gap-x-4 gap-y-1"
    >
      <span className="text-[10px] font-semibold uppercase tracking-[0.16em] text-neutral-400 dark:text-neutral-500 shrink-0">
        4-week read
      </span>
      <p className="m-0 flex-1 min-w-[240px] text-[13px] leading-snug text-neutral-600 dark:text-neutral-300 tabular-nums">
        {wStr != null ? (
          <>
            {wSteady ? (
              <>
                Weight <strong className="font-semibold text-neutral-900 dark:text-white">held steady</strong>
              </>
            ) : (
              <>
                Weight moved <strong className="font-semibold text-neutral-900 dark:text-white">{wStr}</strong>
              </>
            )}
            {fStr != null && (
              <>
                {' while body fat '}
                {fSteady ? (
                  <strong className="font-semibold text-neutral-900 dark:text-white">held steady</strong>
                ) : (
                  <>
                    {fDelta.significant ? 'moved ' : 'edged '}
                    <strong className="font-semibold text-neutral-900 dark:text-white">{fStr}</strong>
                  </>
                )}
              </>
            )}
            {lStr != null && !lSteady && fStr != null && (
              <>
                {' (est. lean '}
                <strong className="font-semibold text-neutral-900 dark:text-white">{lStr}</strong>
                {' from scale)'}
              </>
            )}
            {fStr == null && ' over the last 4 weeks'}
          </>
        ) : fSteady ? (
          <>
            Body fat <strong className="font-semibold text-neutral-900 dark:text-white">held steady</strong> over the
            last 4 weeks
          </>
        ) : (
          <>
            Body fat moved <strong className="font-semibold text-neutral-900 dark:text-white">{fStr}</strong> over the
            last 4 weeks
          </>
        )}
        {hasDrivers && (
          <>
            {' — averaging '}
            {avgBal4w != null && (
              <>
                <strong className="font-semibold text-neutral-900 dark:text-white">
                  {signedInt(avgBal4w, ' kcal/d')}
                </strong>
                {' vs est. maintenance'}
              </>
            )}
            {avgBal4w != null && avgProt4w != null && ' and '}
            {avgProt4w != null && (
              <>
                <strong className="font-semibold text-neutral-900 dark:text-white">
                  {Math.round(avgProt4w)} g/d
                </strong>
                {' protein'}
              </>
            )}
          </>
        )}
        .
      </p>
    </div>
  )
}

export function BodyCompCharts({
  weight,
  fatPct,
  today,
  range,
  onRangeChange,
  rangeLabel,
  wu,
  lu = 'kg',
  drivers = [],
  ouraBurnByDate,
  proteinGoal = null,
  zone2Goal = null,
  photos = [],
  onSelectPhoto,
  scans = [],
  onSelectScan,
  footer,
}: {
  weight: { date: string; value: number | null }[] | undefined
  fatPct: { date: string; value: number | null }[] | undefined
  today: string
  range: number
  /** Attached date-range control for this module's charts & driver lanes. */
  onRangeChange?: (days: number) => void
  rangeLabel?: string
  wu: BodyWeightUnit
  lu?: LiftingUnit
  /** Calories eaten, protein, steps, zone 2+ minutes and tonnage by day. */
  drivers?: DriverInput[]
  /** Optional Oura total burn (kcal/day) by date so Calorie Balance can overlay
   *  intake minus Oura burn alongside intake minus scale-derived maintenance. */
  ouraBurnByDate?: Map<string, number | null>
  proteinGoal?: number | null
  zone2Goal?: number | null
  /** Progress photos, plotted as error bars & midpoint trend and shown on hover. */
  photos?: PhotoMarker[]
  onSelectPhoto?: (photoId: number) => void
  /** Clinical InBody & DEXA scans, plotted on the shared body-fat % axis. */
  scans?: ScanMarker[]
  onSelectScan?: (scanId: number) => void
  footer?: ReactNode
}) {
  const panels = useMemo(() => bodyPanels(weight, fatPct, today, range, wu), [weight, fatPct, today, range, wu])
  const { w, f, hasW, hasF } = useMemo(
    () => chartSpine(panels.weight.all, panels.pct.all, today, range),
    [panels, today, range],
  )
  const wDomain = useMemo(
    () => dailyDomain(w, panels.weight.sd, wu === 'kg' ? 2 : 4, 3),
    [w, panels.weight.sd, wu],
  )
  const fDomain = useMemo(() => dailyDomain(f, panels.pct.sd, 2, 1.5), [f, panels.pct.sd])
  const leanByDate = useMemo(
    () => new Map(panels.lean.all.filter((r) => r.trend != null && !r.gap).map((r) => [r.date, r.trend as number])),
    [panels.lean.all],
  )
  const everW = panels.weight.all.some((r) => r.raw != null)
  const everF = panels.pct.all.some((r) => r.raw != null)

  const balanceInput = useMemo(() => drivers.find((d) => d.key === 'balance'), [drivers])
  const proteinInput = useMemo(() => drivers.find((d) => d.key === 'protein'), [drivers])
  const stepsInput = useMemo(() => drivers.find((d) => d.key === 'steps'), [drivers])
  const zone2Input = useMemo(() => drivers.find((d) => d.key === 'zone2'), [drivers])
  const liftedInput = useMemo(() => drivers.find((d) => d.key === 'lifted'), [drivers])

  // Maintenance estimated from the full trend history + intake (MacroFactor method).
  const maintMap = useMemo(
    () =>
      balanceInput
        ? weeklyMaintenance(panels.weight.all, balanceInput.byDate, wu === 'kg' ? KCAL_PER.kg : KCAL_PER.lb)
        : new Map<string, number>(),
    [balanceInput, panels.weight.all, wu],
  )
  const currentMaint = useMemo(() => latestMaintenance(maintMap, today), [maintMap, today])

  // Daily calorie balance map (eaten minus plausible estimated maintenance).
  const balanceByDate = useMemo(() => {
    const out = new Map<string, number | null>()
    if (!balanceInput) return out
    for (const [d, v] of balanceInput.byDate) {
      const m = maintMap.get(mondayOf(d))
      const plausible = m != null && Number.isFinite(m) && m >= MIN_PLAUSIBLE_MAINT && m <= MAX_PLAUSIBLE_MAINT
      out.set(d, v == null || !plausible ? null : v - m)
    }
    return out
  }, [balanceInput, maintMap])

  // Daily calorie balance vs Oura total burn on the exact same logged-food days.
  const ouraBalanceByDate = useMemo(() => {
    const out = new Map<string, number | null>()
    if (!balanceInput || !ouraBurnByDate) return out
    for (const [d, v] of balanceInput.byDate) {
      const burn = ouraBurnByDate.get(d)
      const plausible = burn != null && Number.isFinite(burn) && burn >= MIN_PLAUSIBLE_MAINT && burn <= MAX_PLAUSIBLE_MAINT
      out.set(d, v == null || !plausible ? null : v - burn)
    }
    return out
  }, [balanceInput, ouraBurnByDate])

  const avgBal4w = useMemo(() => trailingMean(balanceByDate, today, 28, 5), [balanceByDate, today])
  const avgProt4w = useMemo(
    () => (proteinInput ? trailingMean(proteinInput.byDate, today, 28, 5) : null),
    [proteinInput, today],
  )

  if (!everW && !everF) return null

  const wD = trendDelta(panels.weight.all, panels.weight.sd)
  const wWeek = trendDelta(panels.weight.all, panels.weight.sd, 7)
  const fD = trendDelta(panels.pct.all, panels.pct.sd)
  const lD = trendDelta(panels.lean.all, panels.lean.sd)
  const mp = massParts(wD.value, wu)
  const lp = massParts(lD.value, wu)
  const muted = 'text-neutral-500 dark:text-neutral-400'
  const change = (d: { delta: number | null; significant: boolean }) =>
    deltaSub(d, null, 'mass', wu).sub?.replace(/ 4w$/, '')

  const weightSubParts = [
    wWeek.delta != null && `${change(wWeek)} 1w`,
    wD.delta != null && `${change(wD)} 4w`,
  ].filter(Boolean)
  const weightSub = weightSubParts.length ? weightSubParts.join(' · ') : undefined

  const leanDeltaText = deltaSub(lD, null, 'mass', wu).sub
  const leanSub = leanDeltaText ? `From scale · ${leanDeltaText}` : 'Scale fat-free'

  const hasLean = everW && everF && lD.value != null
  const showMaintTile = currentMaint != null
  const slabCols =
    everW && everF
      ? hasLean && showMaintTile
        ? 'grid-cols-2 sm:grid-cols-4'
        : hasLean || showMaintTile
          ? 'grid-cols-3'
          : 'grid-cols-2 sm:grid-cols-4'
      : everW
        ? showMaintTile
          ? 'grid-cols-2 sm:grid-cols-4'
          : 'grid-cols-3'
        : 'grid-cols-1'

  return (
    <div className="space-y-4 sm:space-y-5">
      <div>
        <MetricSlab className={`${slabCols} rounded-2xl overflow-hidden bg-white dark:bg-black`}>
          {everW && everF && (hasLean || showMaintTile) ? (
            <>
              <Metric label="Weight" value={mp.value} unit={mp.unit} sub={weightSub} />
              <Metric
                label="Body fat"
                value={fD.value?.toFixed(1) ?? null}
                unit="%"
                {...deltaSub(fD, false, 'pts', wu)}
              />
              {hasLean && <Metric label="Est. lean" value={lp.value} unit={lp.unit} sub={leanSub} />}
              {showMaintTile && (
                <Metric
                  to="/food/goals"
                  label="Est. maint."
                  value={`~${Math.round(currentMaint.value).toLocaleString('en-US')}`}
                  unit="kcal/d"
                  sub="8w intake + trend"
                />
              )}
            </>
          ) : (
            <>
              {everW && (
                <>
                  <Metric label="Weight" value={mp.value} unit={mp.unit} />
                  <Metric label="1 week" value={wWeek.delta != null ? change(wWeek) : null} valueClass={muted} />
                  <Metric label="4 weeks" value={wD.delta != null ? change(wD) : null} valueClass={muted} />
                </>
              )}
              {everF && (
                <Metric
                  label="Body fat"
                  value={fD.value?.toFixed(1) ?? null}
                  unit="%"
                  {...deltaSub(fD, false, 'pts', wu)}
                />
              )}
              {everW && !everF && showMaintTile && (
                <Metric
                  to="/food/goals"
                  label="Est. maint."
                  value={`~${Math.round(currentMaint.value).toLocaleString('en-US')}`}
                  unit="kcal/d"
                  sub="8w intake + trend"
                />
              )}
            </>
          )}
        </MetricSlab>
        {(wD.asOf || fD.asOf) && (
          <div className="mt-1.5 text-[10px] uppercase tracking-[0.14em] tabular-nums text-neutral-400 dark:text-neutral-500">
            {[
              wD.asOf && `weight as of ${fmtDay(wD.asOf)}${isOutOfDate('weight', wD.asOf) ? ' · out of date' : ''}`,
              fD.asOf && `body fat as of ${fmtDay(fD.asOf)}${isOutOfDate('weight', fD.asOf) ? ' · out of date' : ''}`,
            ]
              .filter(Boolean)
              .join(' · ')}
          </div>
        )}
      </div>

      <FourWeekRead
        wDelta={wD}
        fDelta={fD}
        lDelta={lD}
        wu={wu}
        avgBal4w={avgBal4w}
        avgProt4w={avgProt4w}
      />

      <section className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 overflow-clip">
        {onRangeChange && (
          <div className="px-3 sm:px-4 py-2.5 border-b border-neutral-100 dark:border-neutral-800 flex items-center justify-between gap-2.5 flex-wrap">
            <div className="flex items-baseline gap-2 min-w-0 flex-wrap">
              <h2 className="text-[11px] font-semibold uppercase tracking-[0.16em] text-neutral-900 dark:text-white">
                Trends &amp; Drivers
              </h2>
              {rangeLabel && (
                <span className="text-[10px] uppercase tracking-[0.14em] tabular-nums text-neutral-400 dark:text-neutral-500">
                  {rangeLabel}
                </span>
              )}
            </div>
            <div className="flex gap-1 overflow-x-auto" role="group" aria-label="Trends date range">
              {RANGE_OPTIONS.map((opt) => (
                <button
                  key={opt.value}
                  type="button"
                  onClick={() => onRangeChange(opt.value)}
                  aria-pressed={range === opt.value}
                  className={togglePillCls(range === opt.value)}
                >
                  {opt.label}
                </button>
              ))}
            </div>
          </div>
        )}
        {!hasW && !hasF ? (
          <div className="py-10 text-center text-sm text-neutral-500 dark:text-neutral-400">No readings in this range</div>
        ) : (
          <CalmBodyBands
            w={hasW ? w : null}
            f={hasF ? f : null}
            wDomain={wDomain}
            fDomain={fDomain}
            today={today}
            wu={wu}
            lu={lu}
            leanByDate={leanByDate}
            maintMap={maintMap}
            intakeByDate={balanceInput?.byDate ?? EMPTY_MAP}
            balanceByDate={balanceByDate}
            ouraBurnByDate={ouraBurnByDate ?? EMPTY_MAP}
            ouraBalanceByDate={ouraBalanceByDate}
            proteinInput={proteinInput}
            stepsInput={stepsInput}
            zone2Input={zone2Input}
            liftedInput={liftedInput}
            proteinGoal={proteinGoal}
            zone2Goal={zone2Goal}
            photos={photos}
            onSelectPhoto={onSelectPhoto}
            scans={scans}
            onSelectScan={onSelectScan}
          />
        )}
      </section>
      {footer}
    </div>
  )
}

function BandHeader({
  title,
  subtitle,
  dotColor,
  meta,
}: {
  title: string
  subtitle?: string
  dotColor?: string
  meta: ReactNode
}) {
  return (
    <div className="mb-1.5 flex items-baseline justify-between gap-x-3 gap-y-0.5 flex-wrap">
      <span className="inline-flex items-baseline gap-1.5 text-[11px] font-semibold uppercase tracking-[0.15em] text-neutral-500 dark:text-neutral-400">
        {dotColor && <span aria-hidden="true" className="inline-block h-[7px] w-[7px] rounded-full shrink-0 self-center" style={{ backgroundColor: dotColor }} />}
        <span>{title}</span>
        {subtitle && (
          <span className="text-[10px] font-normal tracking-[0.12em] text-neutral-400 dark:text-neutral-500">
            · {subtitle}
          </span>
        )}
      </span>
      <span className="text-[11px] tabular-nums text-neutral-500 dark:text-neutral-400 inline-flex items-center flex-wrap justify-end gap-x-2.5 gap-y-0.5">
        {meta}
      </span>
    </div>
  )
}

function CalmBodyBands({
  w,
  f,
  wDomain,
  fDomain,
  today,
  wu,
  lu,
  leanByDate,
  maintMap,
  intakeByDate,
  balanceByDate,
  ouraBurnByDate,
  ouraBalanceByDate,
  proteinInput,
  stepsInput,
  zone2Input,
  liftedInput,
  proteinGoal,
  zone2Goal,
  photos,
  onSelectPhoto,
  scans,
  onSelectScan,
}: {
  w: Day[] | null
  f: Day[] | null
  wDomain: [number, number]
  fDomain: [number, number]
  today: string
  wu: BodyWeightUnit
  lu: LiftingUnit
  leanByDate: Map<string, number>
  maintMap: Map<string, number>
  intakeByDate: Map<string, number | null>
  balanceByDate: Map<string, number | null>
  ouraBurnByDate: Map<string, number | null>
  ouraBalanceByDate: Map<string, number | null>
  proteinInput?: DriverInput
  stepsInput?: DriverInput
  zone2Input?: DriverInput
  liftedInput?: DriverInput
  proteinGoal: number | null
  zone2Goal: number | null
  photos: PhotoMarker[]
  onSelectPhoto?: (photoId: number) => void
  scans: ScanMarker[]
  onSelectScan?: (scanId: number) => void
}) {
  const ref = useRef<HTMLDivElement>(null)
  const width = useMeasuredWidth(ref, 760)
  const [hoverIdx, setHoverIdx] = useState<number | null>(null)
  const [showSteps, setShowSteps] = useState(false)
  const clipUid = useId().replace(/:/g, '')

  // Track drag & pointer type so touch taps and desktop drags don't hijack into the photo modal.
  const pointerDownRef = useRef<{ x: number; type: string; dragged: boolean }>({ x: 0, type: 'mouse', dragged: false })

  const spineDays = w ?? f!
  const dates = useMemo(() => spineDays.map((d) => d.date), [spineDays])
  const count = dates.length
  const phone = width < 480
  const padL = phone ? 4 : 48
  const padR = phone ? 4 : 48
  const plotW = Math.max(80, width - padL - padR)
  const toX = (i: number) => padL + (i / Math.max(1, count - 1)) * plotW

  const hi = hoverIdx != null && hoverIdx >= 0 && hoverIdx < count ? hoverIdx : null
  const longRange = count > 120

  // ── 7-day trailing series (warmed up from full driver history) ──────────
  const balMa7 = useMemo(() => trailingAverageSeries(dates, balanceByDate, { windowDays: 7 }), [dates, balanceByDate])
  const ouraBalMa7 = useMemo(
    () => trailingAverageSeries(dates, ouraBalanceByDate, { windowDays: 7 }),
    [dates, ouraBalanceByDate],
  )
  const protMa7 = useMemo(
    () => (proteinInput ? trailingAverageSeries(dates, proteinInput.byDate, { windowDays: 7 }) : dates.map(() => null)),
    [dates, proteinInput],
  )
  const stepsMa7 = useMemo(
    () =>
      stepsInput
        ? trailingAverageSeries(dates, stepsInput.byDate, { windowDays: 7, positiveOnly: true })
        : dates.map(() => null),
    [dates, stepsInput],
  )
  const z2Trail7 = useMemo(
    () =>
      zone2Input
        ? trailingSumSeries(dates, zone2Input.byDate, { windowDays: 7, from: zone2Input.from, today })
        : dates.map(() => null),
    [dates, zone2Input, today],
  )
  const liftTrail7 = useMemo(
    () =>
      liftedInput
        ? trailingSumSeries(dates, liftedInput.byDate, { windowDays: 7, from: liftedInput.from, today })
        : dates.map(() => null),
    [dates, liftedInput, today],
  )

  const hasEmpCal = useMemo(() => balMa7.some((v) => v != null), [balMa7])
  const hasOuraCal = useMemo(() => ouraBalMa7.some((v) => v != null), [ouraBalMa7])
  const hasCal = hasEmpCal || hasOuraCal
  const hasProt = useMemo(() => protMa7.some((v) => v != null), [protMa7])
  const hasZ2 = useMemo(() => z2Trail7.some((v) => v != null && v > 0), [z2Trail7])
  const hasLift = useMemo(() => liftTrail7.some((v) => v != null && v > 0), [liftTrail7])
  const hasSteps = useMemo(() => stepsMa7.some((v) => v != null && v > 0), [stepsMa7])

  const showStepsBand = showSteps && hasSteps
  const lastBand: 'body' | 'cal' | 'prot' | 'z2' | 'lift' | 'steps' = showStepsBand
    ? 'steps'
    : hasLift
      ? 'lift'
      : hasZ2
        ? 'z2'
        : hasProt
          ? 'prot'
          : hasCal
            ? 'cal'
            : 'body'

  const photosByIdx = useMemo(() => {
    const byDate = new Map(dates.map((d, i) => [d, i]))
    const m = new Map<number, PhotoMarker>()
    for (const p of photos) {
      const idx = byDate.get(p.date)
      if (idx != null && !m.has(idx)) m.set(idx, p)
    }
    return m
  }, [dates, photos])

  const matchedHover = useMemo(
    () => (hi != null ? matchPhotoForDate(dates[hi], photos) : null),
    [hi, dates, photos],
  )
  const matchedPhoto = matchedHover?.photo ?? null

  const onPointerDownBand = (e: PointerEvent<SVGSVGElement>) => {
    pointerDownRef.current = { x: e.clientX, type: e.pointerType, dragged: false }
    const idx = scrubDayIndex(e.clientX, e.currentTarget.getBoundingClientRect(), padL, padR, width, count)
    if (idx != null && idx !== hoverIdx) setHoverIdx(idx)
  }

  const onPointerMoveBand = (e: PointerEvent<SVGSVGElement>) => {
    if (e.buttons > 0 && Math.abs(e.clientX - pointerDownRef.current.x) > 4) {
      pointerDownRef.current.dragged = true
    }
    const idx = scrubDayIndex(e.clientX, e.currentTarget.getBoundingClientRect(), padL, padR, width, count)
    if (idx != null && idx !== hoverIdx) setHoverIdx(idx)
  }

  const handleBandClick = (e: React.MouseEvent<SVGSVGElement>) => {
    if ((e.target as Element)?.closest('[data-photo-id],[data-scan-id]')) return
    // On touch devices, tapping a band scrubs/inspects; the photo card itself is tappable to open.
    if (pointerDownRef.current.type === 'touch' || pointerDownRef.current.dragged) return
    if (matchedPhoto && onSelectPhoto) onSelectPhoto(matchedPhoto.id)
  }

  const renderCrosshair = (top: number, bottom: number) =>
    hi != null ? (
      <line
        x1={toX(hi)}
        x2={toX(hi)}
        y1={top}
        y2={bottom}
        strokeWidth={1}
        strokeDasharray="2 2"
        className={CROSSHAIR}
      />
    ) : null

  const photoBfPoints = useMemo(() => photoBfSeries(dates, photos), [dates, photos])
  const photoBfByIdx = useMemo(() => new Map(photoBfPoints.map((pt) => [pt.idx, pt])), [photoBfPoints])
  const hasPhotoBf = photoBfPoints.length > 0

  const scanBfPoints = useMemo(() => scanBfSeries(dates, scans), [dates, scans])
  const scanBfByIdx = useMemo(() => {
    const m = new Map<number, typeof scanBfPoints>()
    for (const pt of scanBfPoints) {
      const list = m.get(pt.idx) ?? []
      list.push(pt)
      m.set(pt.idx, list)
    }
    return m
  }, [scanBfPoints])
  const inbodyPoints = useMemo(() => scanBfPoints.filter((s) => s.scanType === 'inbody'), [scanBfPoints])
  const dexaPoints = useMemo(() => scanBfPoints.filter((s) => s.scanType === 'dexa'), [scanBfPoints])
  const latestInbody = inbodyPoints.length ? inbodyPoints[inbodyPoints.length - 1] : null
  const latestDexa = dexaPoints.length ? dexaPoints[dexaPoints.length - 1] : null

  const effectiveFDomain = useMemo<[number, number]>(
    () =>
      expandBodyFatDomain(
        fDomain,
        Boolean(f),
        [
          ...photoBfPoints.flatMap((pt) => [pt.low, pt.high]),
          ...scanBfPoints.map((s) => s.bodyFatPct),
        ],
      ),
    [fDomain, f, photoBfPoints, scanBfPoints],
  )
  const hasAnyFatAxis = Boolean(f) || hasPhotoBf || scanBfPoints.length > 0

  // ── BAND 1: BODY COMPOSITION (Dual-axis Weight + Body Fat %) ────────────
  const bodyHasAxis = lastBand === 'body'
  const unplottedPhotoMarkers = useMemo(
    () => [...photosByIdx.entries()].filter(([idx]) => !photoBfByIdx.has(idx)),
    [photosByIdx, photoBfByIdx],
  )
  const hasBottomPhotoRail = unplottedPhotoMarkers.length > 0
  const bcH = (phone ? 154 : 192) + (bodyHasAxis ? 16 : 0)
  const bcTop = 10
  const bcBot = bcH - (hasBottomPhotoRail ? 18 : 8) - (bodyHasAxis ? 16 : 0)
  const toWY = (v: number) => bcTop + ((wDomain[1] - v) / (wDomain[1] - wDomain[0] || 1)) * (bcBot - bcTop)
  const toFY = (v: number) =>
    bcTop + ((effectiveFDomain[1] - v) / (effectiveFDomain[1] - effectiveFDomain[0] || 1)) * (bcBot - bcTop)
  const wTicks = useMemo(() => (w ? niceTicks(wDomain[0], wDomain[1], 3) : { ticks: [], step: 1 }), [w, wDomain])
  const fTicks = useMemo(
    () => (hasAnyFatAxis ? niceTicks(effectiveFDomain[0], effectiveFDomain[1], 3) : { ticks: [], step: 1 }),
    [hasAnyFatAxis, effectiveFDomain],
  )
  const wDec = tickDecimals(wTicks.step)
  const fDec = tickDecimals(fTicks.step)
  const dotR = count <= 45 ? 2.5 : count <= 120 ? 2 : 1.4
  const stepPx = plotW / Math.max(1, count - 1)

  const wPath = useMemo(() => (w ? segmentedPath(w.map((d) => d.trend), toX, toWY, 14) : ''), [w, width, wDomain, bcBot])
  const fPath = useMemo(
    () => (f ? segmentedPath(f.map((d) => d.trend), toX, toFY, 14) : ''),
    [f, width, effectiveFDomain, bcBot],
  )
  const photoBfPath = useMemo(() => {
    if (photoBfPoints.length < 2) return ''
    return photoBfPoints
      .map((pt, i) => `${i === 0 ? 'M' : 'L'}${toX(pt.idx).toFixed(1)},${toFY(pt.mid).toFixed(1)}`)
      .join(' ')
  }, [photoBfPoints, width, effectiveFDomain, bcBot])
  const inbodyPath = useMemo(() => {
    if (inbodyPoints.length < 2) return ''
    return inbodyPoints
      .map((pt, i) => `${i === 0 ? 'M' : 'L'}${toX(pt.idx).toFixed(1)},${toFY(pt.bodyFatPct).toFixed(1)}`)
      .join(' ')
  }, [inbodyPoints, width, effectiveFDomain, bcBot])
  const dexaPath = useMemo(() => {
    if (dexaPoints.length < 2) return ''
    return dexaPoints
      .map((pt, i) => `${i === 0 ? 'M' : 'L'}${toX(pt.idx).toFixed(1)},${toFY(pt.bodyFatPct).toFixed(1)}`)
      .join(' ')
  }, [dexaPoints, width, effectiveFDomain, bcBot])
  const latestPhotoBf = photoBfPoints.length ? photoBfPoints[photoBfPoints.length - 1] : null

  // Memoize static scatter dots so 60Hz hover on `All` (3,650d) never re-diffs thousands of circles.
  const staticBodyDots = useMemo(
    () => (
      <>
        {f &&
          f.map((d, i) => {
            if (d.raw == null) return null
            const cx = toX(i)
            if (d.raw >= effectiveFDomain[0] && d.raw <= effectiveFDomain[1]) {
              return <circle key={`f-${d.date}`} cx={cx} cy={toFY(d.raw)} r={dotR} fill={FAT_COLOR} fillOpacity={0.28} />
            }
            const above = d.raw > effectiveFDomain[1]
            const cy = above ? bcTop + 1 : bcBot - 1
            const pts = above
              ? `${cx},${cy} ${cx - 2.2},${cy + 3.4} ${cx + 2.2},${cy + 3.4}`
              : `${cx},${cy} ${cx - 2.2},${cy - 3.4} ${cx + 2.2},${cy - 3.4}`
            return <polygon key={`fc-${d.date}`} points={pts} fill={FAT_COLOR} fillOpacity={0.34} />
          })}
        {w &&
          w.map((d, i) => {
            if (d.raw == null) return null
            const cx = toX(i)
            if (d.raw >= wDomain[0] && d.raw <= wDomain[1]) {
              return <circle key={`w-${d.date}`} cx={cx} cy={toWY(d.raw)} r={dotR} fillOpacity={0.24} className={INK_FILL} />
            }
            const above = d.raw > wDomain[1]
            const cy = above ? bcTop + 1 : bcBot - 1
            const pts = above
              ? `${cx},${cy} ${cx - 2.2},${cy + 3.4} ${cx + 2.2},${cy + 3.4}`
              : `${cx},${cy} ${cx - 2.2},${cy - 3.4} ${cx + 2.2},${cy - 3.4}`
            return <polygon key={`wc-${d.date}`} points={pts} fillOpacity={0.3} className={INK_FILL} />
          })}
      </>
    ),
    [w, f, width, wDomain, effectiveFDomain, bcBot, dotR],
  )

  const latestW = w ? lastNonNull(w.map((d) => d.trend)) : null
  const latestF = f ? lastNonNull(f.map((d) => d.trend)) : null

  // ── BAND 2: CALORIE BALANCE (7d trailing avg: solid est. maint. + dashed Oura burn) ──
  const calHasAxis = lastBand === 'cal'
  const calH = calHasAxis ? 114 : 98
  const calTop = 10
  const calBot = calH - (calHasAxis ? 22 : 10)
  const calZeroY = calTop + (calBot - calTop) * 0.5
  const calHalf = (calBot - calTop) * 0.5
  const maxAbsBal = useMemo(() => {
    const vals = [...balMa7, ...ouraBalMa7]
      .filter((v): v is number => v != null && Number.isFinite(v))
      .map(Math.abs)
    return Math.ceil(visualCeiling(vals, 400) / 100) * 100
  }, [balMa7, ouraBalMa7])
  const toBalY = (v: number) => calZeroY - (Math.max(-maxAbsBal, Math.min(maxAbsBal, v)) / maxAbsBal) * calHalf

  const calAreaPath = useMemo(
    () => (hasEmpCal ? segmentedAreaPath(balMa7, toX, toBalY, calZeroY, 7) : ''),
    [hasEmpCal, balMa7, width, maxAbsBal, calZeroY],
  )
  const calLinePath = useMemo(
    () => (hasEmpCal ? segmentedPath(balMa7, toX, toBalY, 7) : ''),
    [hasEmpCal, balMa7, width, maxAbsBal, calZeroY],
  )
  const ouraLinePath = useMemo(
    () => (hasOuraCal ? segmentedPath(ouraBalMa7, toX, toBalY, 7) : ''),
    [hasOuraCal, ouraBalMa7, width, maxAbsBal, calZeroY],
  )
  const calSummary = useMemo(() => {
    const intakes = dates.map((d) => intakeByDate.get(d)).filter((v): v is number => v != null && v > 0)
    return {
      medIntake: median(intakes),
      latestEmp: lastNonNull(balMa7),
      latestOura: lastNonNull(ouraBalMa7),
    }
  }, [dates, intakeByDate, balMa7, ouraBalMa7])

  // ── BAND 3: PROTEIN (7d trailing avg vs goal) ───────────────────────────
  const protHasAxis = lastBand === 'prot'
  const protH = protHasAxis ? 104 : 88
  const protTop = 8
  const protBot = protH - (protHasAxis ? 22 : 8)
  const protStats = useMemo(() => {
    const daily = proteinInput
      ? dates.map((d) => proteinInput.byDate.get(d)).filter((v): v is number => v != null && Number.isFinite(v))
      : []
    const maVals = protMa7.filter((v): v is number => v != null && Number.isFinite(v))
    const med = median(daily)
    const isGoal = Boolean(proteinGoal && proteinGoal > 0)
    const ref = isGoal ? proteinGoal : med
    const hiV = Math.max((ref ?? 150) * 1.18, visualCeiling(maVals, 120) * 1.05)
    const loV = maVals.length
      ? Math.max(0, Math.floor((Math.min(ref != null ? ref * 0.65 : hiV, ...maVals) - 10) / 10) * 10)
      : 0
    return {
      med,
      ref,
      isGoal,
      hits: isGoal && ref != null ? daily.filter((v) => Math.round(v) >= ref).length : 0,
      days: daily.length,
      latest: lastNonNull(protMa7),
      lo: loV,
      hi: hiV,
    }
  }, [dates, proteinInput, protMa7, proteinGoal])
  const toPY = (v: number) => protTop + ((protStats.hi - v) / (protStats.hi - protStats.lo || 1)) * (protBot - protTop)
  const protPath = useMemo(
    () => (hasProt ? segmentedPath(protMa7, toX, toPY, 7) : ''),
    [hasProt, protMa7, width, protStats.lo, protStats.hi, protBot],
  )

  // ── BAND 4: ZONE 2+ CARDIO (7d trailing total vs weekly goal) ───────────
  const z2HasAxis = lastBand === 'z2'
  const z2H = z2HasAxis ? 102 : 86
  const z2Top = 10
  const z2Bot = z2H - (z2HasAxis ? 22 : 8)
  const z2Target = zone2Goal && zone2Goal > 0 ? zone2Goal : 150
  const z2Stats = useMemo(() => {
    const vals = z2Trail7.filter((v): v is number => v != null && Number.isFinite(v))
    return {
      max: Math.max(z2Target * 1.18, visualCeiling(vals, 60) * 1.08),
      hitDays: vals.filter((v) => v >= z2Target).length,
      coveredDays: vals.length,
      latest: lastNonNull(z2Trail7),
    }
  }, [z2Trail7, z2Target])
  const toZ2Y = (v: number) => z2Top + ((z2Stats.max - Math.max(0, Math.min(z2Stats.max, v))) / z2Stats.max) * (z2Bot - z2Top)
  const z2Path = useMemo(() => (hasZ2 ? segmentedPath(z2Trail7, toX, toZ2Y, 7) : ''), [hasZ2, z2Trail7, width, z2Stats.max, z2Bot])
  const z2Area = useMemo(() => (hasZ2 ? segmentedAreaPath(z2Trail7, toX, toZ2Y, z2Bot, 7) : ''), [hasZ2, z2Trail7, width, z2Stats.max, z2Bot])

  // ── BAND 5: STRENGTH · LIFTED (7d trailing total vs median) ─────────────
  const liftHasAxis = lastBand === 'lift'
  const liftH = liftHasAxis ? 102 : 86
  const liftTop = 10
  const liftBot = liftH - (liftHasAxis ? 22 : 8)
  const liftStats = useMemo(() => {
    const vals = liftTrail7.filter((v): v is number => v != null && Number.isFinite(v))
    const pos = vals.filter((v) => v > 0)
    return {
      max: visualCeiling(pos, 1000) * 1.1,
      med: pos.length >= 3 ? median(pos) : null,
      latest: lastNonNull(liftTrail7),
    }
  }, [liftTrail7])
  const toLY = (v: number) => liftTop + ((liftStats.max - Math.max(0, Math.min(liftStats.max, v))) / liftStats.max) * (liftBot - liftTop)
  const liftPath = useMemo(() => (hasLift ? segmentedPath(liftTrail7, toX, toLY, 7) : ''), [hasLift, liftTrail7, width, liftStats.max, liftBot])
  const liftArea = useMemo(() => (hasLift ? segmentedAreaPath(liftTrail7, toX, toLY, liftBot, 7) : ''), [hasLift, liftTrail7, width, liftStats.max, liftBot])

  // ── OPTIONAL BAND 6: STEPS (7d trailing avg) ────────────────────────────
  const stH = 102
  const stTop = 10
  const stBot = stH - 22
  const stStats = useMemo(() => {
    const vals = stepsMa7.filter((v): v is number => v != null && Number.isFinite(v))
    return {
      max: visualCeiling(vals, 10_000) * 1.08,
      med: vals.length >= 3 ? median(vals) : null,
      latest: lastNonNull(stepsMa7),
    }
  }, [stepsMa7])
  const toSY = (v: number) => stTop + ((stStats.max - Math.max(0, Math.min(stStats.max, v))) / stStats.max) * (stBot - stTop)
  const stPath = useMemo(
    () => (showStepsBand ? segmentedPath(stepsMa7, toX, toSY, 7) : ''),
    [showStepsBand, stepsMa7, width, stStats.max],
  )

  const fmtLifted = (kg: number) => `${volumeChart(kg, lu).toFixed(1)} ${volumeChartLabel(lu)}`
  const fmtLiftedTick = (kg: number) => {
    const v = volumeChart(kg, lu)
    return `${v < 10 ? v.toFixed(1) : Math.round(v)}${volumeChartLabel(lu)}`
  }

  // ── Hover Photo Inspector Card ──────────────────────────────────────────
  const hoverCard = (() => {
    if (hi == null) return null
    const d = dates[hi]
    const wDay = w?.[hi] ?? null
    const fDay = f?.[hi] ?? null
    const lean = leanByDate.get(d) ?? null
    const sideCls = hi / Math.max(1, count - 1) > 0.48 ? 'sm:left-14' : 'sm:right-14'
    const hasAnyPhotos = photos.length > 0
    const cal7 = balMa7[hi]
    const oura7 = ouraBalMa7[hi]
    const prot7 = protMa7[hi]
    const z27 = z2Trail7[hi]
    const lift7 = liftTrail7[hi]

    const driverSummaryParts = [
      hasEmpCal && hasOuraCal && oura7 != null && `Oura ${signedInt(oura7, ' kcal')}`,
      prot7 != null && `Prot ${Math.round(prot7)}g`,
      hasZ2 && z27 != null && `Z2 ${Math.round(z27)}m`,
      hasLift && lift7 != null && `Lift ${fmtLifted(lift7)}`,
    ].filter(Boolean)

    return (
      <div
        data-testid="hover-photo-card"
        className={`fixed sm:absolute top-[calc(3.5rem+env(safe-area-inset-top,0px))] inset-x-3 sm:inset-x-auto sm:top-6 ${sideCls} z-30 pointer-events-auto sm:pointer-events-none flex items-stretch gap-3 sm:gap-3.5 p-2.5 sm:p-3 sm:max-w-[440px] rounded-2xl border border-neutral-200 dark:border-neutral-800 bg-white/95 dark:bg-black/95 backdrop-blur-md shadow-lg dark:shadow-black/50 tabular-nums`}
      >
        {hasAnyPhotos &&
          (matchedPhoto ? (
            <button
              type="button"
              onClick={() => onSelectPhoto?.(matchedPhoto.id)}
              aria-label={`Open progress photo from ${fmtDay(matchedPhoto.date)}`}
              className="relative w-[96px] h-[128px] sm:w-[174px] sm:h-[232px] shrink-0 rounded-xl overflow-hidden border border-neutral-200 dark:border-neutral-800 bg-neutral-900 p-0 text-left sm:pointer-events-none"
            >
              <HoverPhotoImage
                src={`/api/progress-photos/${matchedPhoto.id}/image`}
                alt={`Progress photo from ${fmtDay(matchedPhoto.date)}`}
              />
              {matchedHover?.badge && (
                <span className="absolute top-1.5 left-1.5 max-w-[calc(100%-12px)] truncate rounded px-1.5 py-0.5 text-[8.5px] sm:text-[9.5px] font-medium tracking-wide bg-black/65 text-white">
                  {matchedHover.badge}
                </span>
              )}
              {matchedPhoto.rangeLabel && (
                <span className="absolute bottom-1.5 left-1.5 right-1.5 text-center rounded px-1.5 py-0.5 text-[9.5px] sm:text-[10.5px] font-semibold bg-black/60 text-white/95">
                  {matchedPhoto.rangeLabel}
                </span>
              )}
            </button>
          ) : (
            <div className="w-[76px] h-[96px] sm:w-[100px] sm:h-[120px] shrink-0 rounded-xl border border-dashed border-neutral-200 dark:border-neutral-800 bg-neutral-50 dark:bg-neutral-950 p-2 flex items-center justify-center text-center">
              <span className="text-[9.5px] leading-snug text-neutral-400 dark:text-neutral-500">
                No photo by {fmtDay(d)}
                {matchedHover?.earliest && (
                  <>
                    <br />
                    First: {fmtDay(matchedHover.earliest.date)}
                  </>
                )}
              </span>
            </div>
          ))}

        <div className="min-w-0 flex-1 flex flex-col justify-between gap-1.5 py-0.5 text-[11px] sm:text-[11.5px]">
          <div className="flex items-start justify-between gap-2">
            <div className="flex items-baseline gap-1.5 flex-wrap min-w-0">
              <span className="text-xs sm:text-[12.5px] font-bold text-neutral-900 dark:text-white">
                {formatDay(d, {
                  weekday: 'short',
                  month: 'short',
                  day: 'numeric',
                  ...(longRange ? { year: '2-digit' } : {}),
                })}
              </span>
              {matchedPhoto && (
                <span className="text-[10px] text-neutral-500 dark:text-neutral-400">
                  photo {fmtDay(matchedPhoto.date)}
                </span>
              )}
            </div>
            <button
              type="button"
              onClick={() => setHoverIdx(null)}
              aria-label="Close readout"
              className="sm:hidden shrink-0 rounded-full border border-neutral-200 dark:border-neutral-800 px-1.5 py-0.5 text-[9px] text-neutral-500 dark:text-neutral-400"
            >
              ✕
            </button>
          </div>

          <div className="grid grid-cols-2 gap-x-3 gap-y-1 text-neutral-500 dark:text-neutral-400">
            {wDay && (
              <span>
                Wt{' '}
                <strong className="font-semibold text-neutral-900 dark:text-white">
                  {wDay.trend != null ? withUnit(wDay.trend, 'mass', wu) : '—'}
                </strong>
              </span>
            )}
            {fDay && (
              <span>
                Scale BF{' '}
                <strong className="font-semibold" style={{ color: FAT_COLOR }}>
                  {fDay.trend != null ? `${fDay.trend.toFixed(1)}%` : '—'}
                </strong>
              </span>
            )}
            {matchedPhoto?.rangeLabel && (
              <span>
                Photo BF{' '}
                <strong className="font-semibold" style={{ color: PHOTO_BF_COLOR }}>
                  {matchedPhoto.rangeLabel}
                </strong>
              </span>
            )}
            {scanBfByIdx.get(hi)?.map((s) => (
              <button
                key={`hsc-${s.id}`}
                type="button"
                onClick={() => onSelectScan?.(s.id)}
                className="text-left hover:underline sm:pointer-events-auto"
              >
                {s.scanType === 'dexa' ? 'DEXA' : 'InBody'}{' '}
                <strong className="font-semibold" style={{ color: s.scanType === 'dexa' ? DEXA_COLOR : INBODY_COLOR }}>
                  {s.bodyFatPct.toFixed(1)}%
                </strong>
              </button>
            ))}
            {lean != null && (
              <span>
                Est. lean{' '}
                <strong className="font-semibold text-neutral-900 dark:text-white">
                  {withUnit(lean, 'mass', wu)}
                </strong>
              </span>
            )}
            {hasEmpCal && (
              <span>
                7d maint{' '}
                <strong className="font-semibold text-neutral-900 dark:text-white">
                  {cal7 != null ? signedInt(cal7, ' kcal') : '—'}
                </strong>
              </span>
            )}
            {!hasEmpCal && hasOuraCal && (
              <span>
                7d Oura{' '}
                <strong className="font-semibold" style={{ color: OURA_COLOR }}>
                  {oura7 != null ? signedInt(oura7, ' kcal') : '—'}
                </strong>
              </span>
            )}
          </div>

          {driverSummaryParts.length > 0 && (
            <div className="border-t border-neutral-100 dark:border-neutral-800 pt-1.5 text-[10px] sm:text-[10.5px] text-neutral-500 dark:text-neutral-400 leading-relaxed">
              7d · {driverSummaryParts.join(' · ')}
            </div>
          )}

          {matchedPhoto && (
            <div className="text-[10px] leading-snug text-neutral-400 dark:text-neutral-500 line-clamp-2">
              {matchedPhoto.firstMarker ? `${matchedPhoto.firstMarker} · ` : ''}
              <span className="hidden sm:inline">click to open photo</span>
              <span className="sm:hidden">tap photo to open</span>
            </div>
          )}
        </div>
      </div>
    )
  })()

  const hoveredMaint = hi != null ? maintMap.get(mondayOf(dates[hi])) ?? null : null
  const hoveredMaintOk =
    hoveredMaint != null &&
    Number.isFinite(hoveredMaint) &&
    hoveredMaint >= MIN_PLAUSIBLE_MAINT &&
    hoveredMaint <= MAX_PLAUSIBLE_MAINT
  const hoveredOuraBurn = hi != null ? ouraBurnByDate.get(dates[hi]) ?? null : null
  const hoveredOuraBurnOk =
    hoveredOuraBurn != null &&
    Number.isFinite(hoveredOuraBurn) &&
    hoveredOuraBurn >= MIN_PLAUSIBLE_MAINT &&
    hoveredOuraBurn <= MAX_PLAUSIBLE_MAINT

  return (
    <div ref={ref} data-calm-panel="body-comp">
      {/* Toolbar */}
      <div className="px-3 sm:px-4 py-2.5 border-b border-neutral-100 dark:border-neutral-800 flex items-center justify-between gap-2 flex-wrap">
        <span className="text-[11px] tabular-nums text-neutral-500 dark:text-neutral-400">
          7-day trailing lines · hover or drag to scrub{photos.length > 0 ? ' with matched progress photo' : ''}
        </span>
        {hasSteps && (
          <button
            type="button"
            onClick={() => setShowSteps((v) => !v)}
            aria-pressed={showSteps}
            className={togglePillCls(showSteps)}
          >
            {showSteps ? '✓ Steps' : '+ Steps'}
          </button>
        )}
      </div>

      {/* Synced Calm Bands */}
      <div className="relative divide-y divide-neutral-100 dark:divide-neutral-800" onPointerLeave={() => setHoverIdx(null)}>
        {hoverCard}

        {/* ── BAND 1: BODY COMPOSITION (Dual-axis Weight + Body Fat %) ── */}
        <div className="px-3 sm:px-4 pt-3.5 pb-2">
          <BandHeader
            title="Body Composition"
            meta={
              hi != null ? (
                <>
                  <strong className="font-semibold text-neutral-900 dark:text-white">
                    {formatDay(dates[hi], { weekday: 'short', month: 'short', day: 'numeric' })}
                  </strong>
                  {w && (
                    <span className="inline-flex items-center whitespace-nowrap">
                      <SwatchDot ink />
                      <strong className="font-semibold text-neutral-900 dark:text-white">
                        {w[hi].raw != null ? withUnit(w[hi].raw!, 'mass', wu) : '—'}
                      </strong>
                      {w[hi].trend != null && (
                        <span className="ml-1 text-neutral-400 dark:text-neutral-500">
                          (trend {withUnit(w[hi].trend!, 'mass', wu)})
                        </span>
                      )}
                    </span>
                  )}
                  {f && (
                    <span className="inline-flex items-center whitespace-nowrap">
                      <SwatchDash color={FAT_COLOR} dashed />
                      <strong className="font-semibold" style={{ color: FAT_COLOR }}>
                        {f[hi].raw != null ? `${f[hi].raw!.toFixed(1)}%` : '—'}
                      </strong>
                      {f[hi].trend != null && (
                        <span className="ml-1 text-neutral-400 dark:text-neutral-500">
                          (scale {f[hi].trend!.toFixed(1)}%)
                        </span>
                      )}
                    </span>
                  )}
                  {photoBfByIdx.get(hi) && (
                    <span className="inline-flex items-center whitespace-nowrap">
                      <SwatchDot color={PHOTO_BF_COLOR} />
                      <strong className="font-semibold" style={{ color: PHOTO_BF_COLOR }}>
                        {`${fmtPhotoRange(photoBfByIdx.get(hi)!.low, photoBfByIdx.get(hi)!.high)} photo`}
                      </strong>
                    </span>
                  )}
                  {scanBfByIdx.get(hi)?.map((s) => (
                    <span key={`bhsc-${s.id}`} className="inline-flex items-center whitespace-nowrap">
                      <SwatchDot color={s.scanType === 'dexa' ? DEXA_COLOR : INBODY_COLOR} />
                      <strong className="font-semibold" style={{ color: s.scanType === 'dexa' ? DEXA_COLOR : INBODY_COLOR }}>
                        {`${s.bodyFatPct.toFixed(1)}% ${s.scanType === 'dexa' ? 'DEXA' : 'InBody'}`}
                      </strong>
                    </span>
                  ))}
                </>
              ) : (
                <>
                  {w && (
                    <span className="inline-flex items-center whitespace-nowrap">
                      <SwatchDot ink />
                      <strong className="font-semibold text-neutral-900 dark:text-white">
                        {latestW != null ? withUnit(latestW, 'mass', wu) : '—'}
                      </strong>
                    </span>
                  )}
                  {f && (
                    <span className="inline-flex items-center whitespace-nowrap">
                      <SwatchDash color={FAT_COLOR} dashed />
                      <strong className="font-semibold" style={{ color: FAT_COLOR }}>
                        {latestF != null ? `${latestF.toFixed(1)}% scale` : '—'}
                      </strong>
                    </span>
                  )}
                  <span className="text-neutral-400 dark:text-neutral-500">
                    · 14d trend
                  </span>
                  {latestPhotoBf && (
                    <span className="inline-flex items-center whitespace-nowrap">
                      <SwatchDot color={PHOTO_BF_COLOR} />
                      <strong className="font-semibold" style={{ color: PHOTO_BF_COLOR }}>
                        {`${fmtPhotoRange(latestPhotoBf.low, latestPhotoBf.high)} photo`}
                      </strong>
                    </span>
                  )}
                  {latestInbody && (
                    <span className="inline-flex items-center whitespace-nowrap">
                      <SwatchDot color={INBODY_COLOR} />
                      <strong className="font-semibold" style={{ color: INBODY_COLOR }}>
                        {`${latestInbody.bodyFatPct.toFixed(1)}% InBody`}
                      </strong>
                    </span>
                  )}
                  {latestDexa && (
                    <span className="inline-flex items-center whitespace-nowrap">
                      <SwatchDot color={DEXA_COLOR} />
                      <strong className="font-semibold" style={{ color: DEXA_COLOR }}>
                        {`${latestDexa.bodyFatPct.toFixed(1)}% DEXA`}
                      </strong>
                    </span>
                  )}
                  {hasBottomPhotoRail && (
                    <span className="text-neutral-400 dark:text-neutral-500">· ○ photo</span>
                  )}
                </>
              )
            }
          />
          <svg
            width="100%"
            height={bcH}
            viewBox={`0 0 ${width} ${bcH}`}
            role="group"
            aria-label="Dual-axis weight and body fat percentage trends"
            className="block select-none touch-pan-y cursor-crosshair overflow-visible"
            onPointerMove={onPointerMoveBand}
            onPointerDown={onPointerDownBand}
            onClick={handleBandClick}
          >
            {/* Left Y-axis: weight */}
            {w &&
              wTicks.ticks.map((v) => {
                const ty = toWY(v)
                return (
                  <g key={`wt-${v}`}>
                    <line x1={padL} x2={width - padR} y1={ty} y2={ty} strokeWidth={1} className={GRID} />
                    <text
                      x={phone ? padL + 2 : padL - 7}
                      y={ty + (phone ? 9 : 3)}
                      textAnchor={phone ? 'start' : 'end'}
                      fontSize={phone ? 9 : 10}
                      className={AXIS_TEXT}
                    >
                      {bodyWeightTick(v, wu, wDec)}
                    </text>
                  </g>
                )
              })}

            {/* Right Y-axis: body fat % (scale BIA + independent photo estimates) */}
            {hasAnyFatAxis &&
              fTicks.ticks.map((v) => {
                const ty = toFY(v)
                return (
                  <g key={`ft-${v}`}>
                    {!w && <line x1={padL} x2={width - padR} y1={ty} y2={ty} strokeWidth={1} className={GRID} />}
                    <text
                      x={phone ? width - padR - 2 : width - padR + 7}
                      y={ty + (phone ? 9 : 3)}
                      textAnchor={phone ? 'end' : 'start'}
                      fontSize={phone ? 9 : 10}
                      fill={f ? FAT_COLOR : PHOTO_BF_COLOR}
                      className="tabular-nums"
                    >
                      {v.toFixed(fDec)}%
                    </text>
                  </g>
                )
              })}

            {renderCrosshair(bcTop - 2, bcBot + 2)}
            {staticBodyDots}

            {/* Body fat dashed teal trend */}
            {fPath && (
              <path
                d={fPath}
                fill="none"
                stroke={FAT_COLOR}
                strokeWidth={1.9}
                strokeDasharray="4 3"
                strokeLinecap="round"
                strokeLinejoin="round"
              />
            )}

            {/* Weight solid ink trend */}
            {wPath && (
              <>
                <path
                  d={wPath}
                  fill="none"
                  strokeWidth={4}
                  strokeOpacity={0.72}
                  strokeLinecap="round"
                  strokeLinejoin="round"
                  className={HALO}
                />
                <path
                  d={wPath}
                  fill="none"
                  strokeWidth={2.2}
                  strokeLinecap="round"
                  strokeLinejoin="round"
                  className={INK_STROKE}
                />
              </>
            )}

            {/* Independent progress photo BF% midpoint line + [low, high] error bars */}
            {photoBfPath && (
              <path
                d={photoBfPath}
                fill="none"
                stroke={PHOTO_BF_COLOR}
                strokeWidth={1.6}
                strokeOpacity={0.85}
                strokeLinecap="round"
                strokeLinejoin="round"
                data-series="photo-bf-line"
              />
            )}
            {photoBfPoints.map((pt) => {
              const cx = toX(pt.idx)
              const yLo = toFY(pt.low)
              const yHi = toFY(pt.high)
              const yMid = toFY(pt.mid)
              const isMatched = matchedPhoto?.id === pt.id
              return (
                <g
                  key={`pbf-${pt.id}`}
                  data-photo-id={pt.id}
                  data-series="photo-bf-point"
                  className="cursor-pointer"
                  onClick={(e) => {
                    e.stopPropagation()
                    onSelectPhoto?.(pt.id)
                  }}
                >
                  {pt.high > pt.low && (
                    <>
                      <line
                        x1={cx}
                        x2={cx}
                        y1={yHi}
                        y2={yLo}
                        stroke={PHOTO_BF_COLOR}
                        strokeWidth={isMatched ? 2 : 1.5}
                        strokeOpacity={isMatched ? 0.9 : 0.55}
                        strokeLinecap="round"
                      />
                      <line
                        x1={cx - 3}
                        x2={cx + 3}
                        y1={yHi}
                        y2={yHi}
                        stroke={PHOTO_BF_COLOR}
                        strokeWidth={1.3}
                        strokeOpacity={isMatched ? 0.9 : 0.55}
                      />
                      <line
                        x1={cx - 3}
                        x2={cx + 3}
                        y1={yLo}
                        y2={yLo}
                        stroke={PHOTO_BF_COLOR}
                        strokeWidth={1.3}
                        strokeOpacity={isMatched ? 0.9 : 0.55}
                      />
                    </>
                  )}
                  <circle
                    cx={cx}
                    cy={yMid}
                    r={isMatched ? 4.8 : 3.5}
                    fill={PHOTO_BF_COLOR}
                    strokeWidth={1.6}
                    className={HALO}
                  />
                </g>
              )
            })}

            {/* Clinical InBody (diamonds) & DEXA (squares) markers on shared BF% axis */}
            {inbodyPath && (
              <path
                d={inbodyPath}
                fill="none"
                stroke={INBODY_COLOR}
                strokeWidth={1.6}
                strokeOpacity={0.85}
                data-series="inbody-bf-line"
              />
            )}
            {dexaPath && (
              <path
                d={dexaPath}
                fill="none"
                stroke={DEXA_COLOR}
                strokeWidth={1.8}
                strokeOpacity={0.9}
                data-series="dexa-bf-line"
              />
            )}
            {scanBfPoints.map((s) => {
              const cx = toX(s.idx)
              const cy = toFY(s.bodyFatPct)
              const active = hi === s.idx
              const r = active ? 6 : 4.8
              const color = s.scanType === 'dexa' ? DEXA_COLOR : INBODY_COLOR
              // Diamond for InBody, square for DEXA (both SVG polygons)
              const pts =
                s.scanType === 'dexa'
                  ? `${cx - r * 0.8},${cy - r * 0.8} ${cx + r * 0.8},${cy - r * 0.8} ${cx + r * 0.8},${cy + r * 0.8} ${cx - r * 0.8},${cy + r * 0.8}`
                  : `${cx},${cy - r} ${cx + r},${cy} ${cx},${cy + r} ${cx - r},${cy}`
              return (
                <polygon
                  key={`sc-${s.id}`}
                  data-scan-id={s.id}
                  data-series={`${s.scanType}-bf-point`}
                  points={pts}
                  fill={color}
                  strokeWidth={1.6}
                  className={`${HALO} cursor-pointer`}
                  onClick={(e) => {
                    e.stopPropagation()
                    onSelectScan?.(s.id)
                  }}
                />
              )
            })}

            {/* Highlighted raw dots + active hover circles on trend lines */}
            {hi != null && f && f[hi].raw != null && f[hi].raw! >= effectiveFDomain[0] && f[hi].raw! <= effectiveFDomain[1] && (
              <circle cx={toX(hi)} cy={toFY(f[hi].raw!)} r={3.2} fill={FAT_COLOR} />
            )}
            {hi != null && w && w[hi].raw != null && w[hi].raw! >= wDomain[0] && w[hi].raw! <= wDomain[1] && (
              <circle cx={toX(hi)} cy={toWY(w[hi].raw!)} r={3.4} className={INK_FILL} />
            )}
            {hi != null && f && f[hi].trend != null && (
              <circle cx={toX(hi)} cy={toFY(f[hi].trend!)} r={3.6} fill={FAT_COLOR} strokeWidth={1.6} className={HALO} />
            )}
            {hi != null && w && w[hi].trend != null && (
              <circle cx={toX(hi)} cy={toWY(w[hi].trend!)} r={4} strokeWidth={1.6} className={`${INK_FILL} ${HALO}`} />
            )}

            {/* Clickable progress photo markers along bottom edge (photos without BF% estimate) */}
            {hasBottomPhotoRail &&
              unplottedPhotoMarkers.map(([idx, p]) => {
                const cx = toX(idx)
                const py = bcBot + 9
                const isMatched = matchedPhoto?.id === p.id
                if (stepPx < 5 && !isMatched) {
                  return (
                    <line
                      key={`pm-${p.id}`}
                      data-photo-id={p.id}
                      x1={cx}
                      x2={cx}
                      y1={py - 2.5}
                      y2={py + 2.5}
                      strokeWidth={1.25}
                      strokeLinecap="round"
                      className="stroke-neutral-400 dark:stroke-neutral-500 cursor-pointer"
                      onClick={(e) => {
                        e.stopPropagation()
                        onSelectPhoto?.(p.id)
                      }}
                    />
                  )
                }
                return (
                  <circle
                    key={`pm-${p.id}`}
                    data-photo-id={p.id}
                    cx={cx}
                    cy={py}
                    r={isMatched ? 3.8 : 2.3}
                    fill={isMatched ? FAT_COLOR : undefined}
                    strokeWidth={isMatched ? 1.5 : 1.15}
                    className={
                      isMatched
                        ? `${INK_STROKE} cursor-pointer`
                        : 'fill-white dark:fill-black stroke-neutral-400 dark:stroke-neutral-500 cursor-pointer'
                    }
                    onClick={(e) => {
                      e.stopPropagation()
                      onSelectPhoto?.(p.id)
                    }}
                  />
                )
              })}

            {bodyHasAxis && <XAxis dates={dates} padL={padL} padR={padR} width={width} toX={toX} y={bcH - 4} />}
          </svg>
        </div>

        {/* ── BAND 2: CALORIE BALANCE (7d trailing avg: est. maint. + Oura burn) ── */}
        {hasCal && (
          <div className={`px-3 sm:px-4 pt-3 ${calHasAxis ? 'pb-3' : 'pb-2'}`}>
            <BandHeader
              title="Calorie Balance"
              subtitle={
                hasEmpCal && !hasOuraCal
                  ? 'vs est. maint.'
                  : !hasEmpCal && hasOuraCal
                    ? 'vs Oura burn'
                    : '7d avg'
              }
              dotColor={GOOD}
              meta={
                hi != null ? (
                  <>
                    {hasEmpCal && (
                      <span className="inline-flex items-center whitespace-nowrap">
                        <SwatchDash ink />
                        est. maint.{' '}
                        <strong
                          className="ml-1 font-semibold"
                          style={{
                            color:
                              balMa7[hi] == null
                                ? undefined
                                : balMa7[hi]! < -BAL_DEADBAND
                                  ? GOOD
                                  : balMa7[hi]! > BAL_DEADBAND
                                    ? BAD
                                    : undefined,
                          }}
                        >
                          {balMa7[hi] != null ? signedInt(balMa7[hi]!, ' kcal/d') : '—'}
                        </strong>
                      </span>
                    )}
                    {hasOuraCal && (
                      <span className="inline-flex items-center whitespace-nowrap">
                        <SwatchDash color={OURA_COLOR} dashed />
                        Oura{' '}
                        <strong className="ml-1 font-semibold" style={{ color: OURA_COLOR }}>
                          {ouraBalMa7[hi] != null ? signedInt(ouraBalMa7[hi]!, ' kcal/d') : '—'}
                        </strong>
                      </span>
                    )}
                    {intakeByDate.get(dates[hi]) != null && (
                      <span>
                        day {Math.round(intakeByDate.get(dates[hi])!).toLocaleString('en-US')} kcal
                        {(hoveredMaintOk || hoveredOuraBurnOk) && (
                          <>
                            {' ('}
                            {[
                              hoveredMaintOk && `maint ~${Math.round(hoveredMaint!).toLocaleString('en-US')}`,
                              hoveredOuraBurnOk && `Oura ${Math.round(hoveredOuraBurn!).toLocaleString('en-US')}`,
                            ]
                              .filter(Boolean)
                              .join(' · ')}
                            {')'}
                          </>
                        )}
                      </span>
                    )}
                  </>
                ) : (
                  <>
                    {hasEmpCal && (
                      <span className="inline-flex items-center whitespace-nowrap">
                        <SwatchDash ink />
                        est. maint.{' '}
                        <strong className="ml-1 font-semibold text-neutral-900 dark:text-white">
                          {calSummary.latestEmp != null ? signedInt(calSummary.latestEmp, ' kcal/d') : '—'}
                        </strong>
                      </span>
                    )}
                    {hasOuraCal && (
                      <span className="inline-flex items-center whitespace-nowrap">
                        <SwatchDash color={OURA_COLOR} dashed />
                        Oura burn{' '}
                        <strong className="ml-1 font-semibold" style={{ color: OURA_COLOR }}>
                          {calSummary.latestOura != null ? signedInt(calSummary.latestOura, ' kcal/d') : '—'}
                        </strong>
                      </span>
                    )}
                    {calSummary.medIntake != null && (
                      <span>
                        median{' '}
                        <strong className="font-semibold text-neutral-900 dark:text-white">
                          {Math.round(calSummary.medIntake).toLocaleString('en-US')}
                        </strong>{' '}
                        kcal
                      </span>
                    )}
                  </>
                )
              }
            />
            <svg
              width="100%"
              height={calH}
              viewBox={`0 0 ${width} ${calH}`}
              role="img"
              aria-label={
                hasEmpCal && hasOuraCal
                  ? '7-day trailing calorie balance versus estimated maintenance and Oura burn'
                  : hasOuraCal
                    ? '7-day trailing calorie balance versus Oura burn'
                    : '7-day trailing calorie balance versus estimated maintenance'
              }
              className="block select-none touch-pan-y cursor-crosshair overflow-visible"
              onPointerMove={onPointerMoveBand}
              onPointerDown={onPointerDownBand}
              onClick={handleBandClick}
            >
              <defs>
                <clipPath id={`cal-pos-${clipUid}`}>
                  <rect x={0} y={0} width={width} height={calZeroY} />
                </clipPath>
                <clipPath id={`cal-neg-${clipUid}`}>
                  <rect x={0} y={calZeroY} width={width} height={Math.max(0, calH - calZeroY)} />
                </clipPath>
              </defs>
              <text
                x={phone ? padL + 2 : padL - 7}
                y={calTop + 5}
                textAnchor={phone ? 'start' : 'end'}
                fontSize={9.5}
                className={AXIS_TEXT}
              >
                +{maxAbsBal}
              </text>
              {!phone && (
                <text x={padL - 7} y={calZeroY + 3} textAnchor="end" fontSize={9.5} className={AXIS_TEXT}>
                  0
                </text>
              )}
              <text
                x={phone ? padL + 2 : padL - 7}
                y={calBot}
                textAnchor={phone ? 'start' : 'end'}
                fontSize={9.5}
                className={AXIS_TEXT}
              >
                −{maxAbsBal}
              </text>
              <line x1={padL} x2={width - padR} y1={calZeroY} y2={calZeroY} strokeWidth={1} className={ZERO_RULE} />
              {renderCrosshair(calTop - 2, calBot + 2)}
              {calAreaPath && (
                <>
                  <path d={calAreaPath} fill={BAD} fillOpacity={0.13} clipPath={`url(#cal-pos-${clipUid})`} />
                  <path d={calAreaPath} fill={GOOD} fillOpacity={0.15} clipPath={`url(#cal-neg-${clipUid})`} />
                </>
              )}
              {ouraLinePath && (
                <>
                  <path
                    d={ouraLinePath}
                    fill="none"
                    strokeWidth={3.4}
                    strokeOpacity={0.72}
                    strokeLinecap="round"
                    strokeLinejoin="round"
                    className={HALO}
                  />
                  <path
                    d={ouraLinePath}
                    fill="none"
                    stroke={OURA_COLOR}
                    strokeWidth={1.8}
                    strokeDasharray="4 3"
                    strokeLinecap="round"
                    strokeLinejoin="round"
                  />
                </>
              )}
              {calLinePath && (
                <>
                  <path
                    d={calLinePath}
                    fill="none"
                    strokeWidth={3.8}
                    strokeOpacity={0.82}
                    strokeLinecap="round"
                    strokeLinejoin="round"
                    className={HALO}
                  />
                  <path
                    d={calLinePath}
                    fill="none"
                    strokeWidth={2.1}
                    strokeLinecap="round"
                    strokeLinejoin="round"
                    className={INK_STROKE}
                  />
                </>
              )}
              {hi != null && ouraBalMa7[hi] != null && (
                <circle cx={toX(hi)} cy={toBalY(ouraBalMa7[hi]!)} r={3.3} fill={OURA_COLOR} strokeWidth={1.5} className={HALO} />
              )}
              {hi != null && balMa7[hi] != null && (
                <circle cx={toX(hi)} cy={toBalY(balMa7[hi]!)} r={3.6} strokeWidth={1.5} className={`${INK_FILL} ${HALO}`} />
              )}
              {calHasAxis && <XAxis dates={dates} padL={padL} padR={padR} width={width} toX={toX} y={calH - 4} />}
            </svg>
          </div>
        )}

        {/* ── BAND 3: PROTEIN (7-day trailing average line) ── */}
        {hasProt && (
          <div className={`px-3 sm:px-4 pt-3 ${protHasAxis ? 'pb-3' : 'pb-2'}`}>
            <BandHeader
              title="Protein"
              dotColor={PROTEIN_COLOR}
              meta={
                hi != null ? (
                  <>
                    {protMa7[hi] != null ? (
                      <span>
                        7d avg{' '}
                        <strong className="font-semibold" style={{ color: PROTEIN_COLOR }}>
                          {Math.round(protMa7[hi]!)} g/d
                        </strong>
                      </span>
                    ) : (
                      <span>—</span>
                    )}
                    {proteinInput?.byDate.get(dates[hi]) != null && (
                      <span>day {Math.round(proteinInput.byDate.get(dates[hi])!)} g</span>
                    )}
                  </>
                ) : (
                  <>
                    {protStats.med != null && (
                      <span>
                        median{' '}
                        <strong className="font-semibold text-neutral-900 dark:text-white">
                          {Math.round(protStats.med)} g
                        </strong>
                      </span>
                    )}
                    <span className="inline-flex items-center whitespace-nowrap">
                      <SwatchDash color={PROTEIN_COLOR} />
                      7d avg{' '}
                      <strong className="ml-1 font-semibold text-neutral-900 dark:text-white">
                        {protStats.latest != null ? `${Math.round(protStats.latest)} g/d` : '—'}
                      </strong>
                    </span>
                    {protStats.isGoal && protStats.ref != null && protStats.days > 0 && (
                      <span>
                        {protStats.hits}/{protStats.days}d ≥ {Math.round(protStats.ref)}g
                      </span>
                    )}
                  </>
                )
              }
            />
            <svg
              width="100%"
              height={protH}
              viewBox={`0 0 ${width} ${protH}`}
              role="img"
              aria-label="7-day trailing average daily protein"
              className="block select-none touch-pan-y cursor-crosshair overflow-visible"
              onPointerMove={onPointerMoveBand}
              onPointerDown={onPointerDownBand}
              onClick={handleBandClick}
            >
              <line x1={padL} x2={width - padR} y1={protBot} y2={protBot} strokeWidth={1} className={GRID} />
              {protStats.ref != null && (
                <>
                  <line
                    x1={padL}
                    x2={width - padR}
                    y1={toPY(protStats.ref)}
                    y2={toPY(protStats.ref)}
                    stroke={protStats.isGoal ? GOOD : undefined}
                    strokeOpacity={0.82}
                    strokeWidth={1.2}
                    strokeDasharray="4 3"
                    className={protStats.isGoal ? '' : REF_RULE}
                  />
                  <text
                    x={phone ? padL + 2 : padL - 7}
                    y={phone ? toPY(protStats.ref) - 3 : toPY(protStats.ref) + 3}
                    textAnchor={phone ? 'start' : 'end'}
                    fontSize={9.5}
                    fill={protStats.isGoal ? GOOD : undefined}
                    className={protStats.isGoal ? 'tabular-nums' : AXIS_TEXT}
                  >
                    {Math.round(protStats.ref)}g
                  </text>
                </>
              )}
              {!phone && protStats.lo > 0 && (
                <text x={padL - 7} y={protBot} textAnchor="end" fontSize={9.5} className={AXIS_TEXT}>
                  {protStats.lo}g
                </text>
              )}
              {renderCrosshair(protTop - 2, protBot + 2)}
              {protPath && (
                <>
                  <path
                    d={protPath}
                    fill="none"
                    strokeWidth={3.8}
                    strokeOpacity={0.82}
                    strokeLinecap="round"
                    strokeLinejoin="round"
                    className={HALO}
                  />
                  <path
                    d={protPath}
                    fill="none"
                    stroke={PROTEIN_COLOR}
                    strokeWidth={2.1}
                    strokeLinecap="round"
                    strokeLinejoin="round"
                  />
                </>
              )}
              {hi != null && protMa7[hi] != null && (
                <circle cx={toX(hi)} cy={toPY(protMa7[hi]!)} r={3.6} fill={PROTEIN_COLOR} strokeWidth={1.5} className={HALO} />
              )}
              {protHasAxis && <XAxis dates={dates} padL={padL} padR={padR} width={width} toX={toX} y={protH - 4} />}
            </svg>
          </div>
        )}

        {/* ── BAND 4: ZONE 2+ CARDIO (7-day trailing total line) ── */}
        {hasZ2 && (
          <div className={`px-3 sm:px-4 pt-3 ${z2HasAxis ? 'pb-3' : 'pb-2'}`}>
            <BandHeader
              title="Zone 2+ Cardio"
              dotColor={ZONE2_COLOR}
              meta={
                hi != null ? (
                  <>
                    {z2Trail7[hi] != null ? (
                      <span>
                        7d total{' '}
                        <strong
                          className="font-semibold"
                          style={{ color: z2Trail7[hi]! >= z2Target ? GOOD : ZONE2_COLOR }}
                        >
                          {Math.round(z2Trail7[hi]!)} min
                        </strong>{' '}
                        ({Math.round((z2Trail7[hi]! / z2Target) * 100)}% of {z2Target}m)
                      </span>
                    ) : (
                      <span>—</span>
                    )}
                    {(zone2Input?.byDate.get(dates[hi]) ?? 0) > 0 && (
                      <span>day +{Math.round(zone2Input!.byDate.get(dates[hi])!)}m</span>
                    )}
                  </>
                ) : (
                  <>
                    <span className="inline-flex items-center whitespace-nowrap">
                      <SwatchDash color={ZONE2_COLOR} />
                      7d total{' '}
                      <strong className="ml-1 font-semibold text-neutral-900 dark:text-white">
                        {z2Stats.latest != null ? `${Math.round(z2Stats.latest)} min` : '—'}
                      </strong>
                    </span>
                    {z2Stats.coveredDays > 0 && (
                      <span>
                        {z2Stats.hitDays}/{z2Stats.coveredDays}d ≥ {z2Target}m
                      </span>
                    )}
                  </>
                )
              }
            />
            <svg
              width="100%"
              height={z2H}
              viewBox={`0 0 ${width} ${z2H}`}
              role="img"
              aria-label="7-day trailing Zone 2+ cardio minutes"
              className="block select-none touch-pan-y cursor-crosshair overflow-visible"
              onPointerMove={onPointerMoveBand}
              onPointerDown={onPointerDownBand}
              onClick={handleBandClick}
            >
              <line x1={padL} x2={width - padR} y1={z2Bot} y2={z2Bot} strokeWidth={1} className={GRID} />
              <line
                x1={padL}
                x2={width - padR}
                y1={toZ2Y(z2Target)}
                y2={toZ2Y(z2Target)}
                stroke={GOOD}
                strokeOpacity={0.82}
                strokeWidth={1.2}
                strokeDasharray="4 3"
              />
              <text
                x={phone ? padL + 2 : padL - 7}
                y={phone ? toZ2Y(z2Target) - 3 : toZ2Y(z2Target) + 3}
                textAnchor={phone ? 'start' : 'end'}
                fontSize={9.5}
                fill={GOOD}
                className="tabular-nums"
              >
                {z2Target}m
              </text>
              {renderCrosshair(z2Top - 2, z2Bot + 2)}
              {z2Area && <path d={z2Area} fill={ZONE2_COLOR} fillOpacity={0.1} />}
              {z2Path && (
                <>
                  <path
                    d={z2Path}
                    fill="none"
                    strokeWidth={3.8}
                    strokeOpacity={0.82}
                    strokeLinecap="round"
                    strokeLinejoin="round"
                    className={HALO}
                  />
                  <path
                    d={z2Path}
                    fill="none"
                    stroke={ZONE2_COLOR}
                    strokeWidth={2.1}
                    strokeLinecap="round"
                    strokeLinejoin="round"
                  />
                </>
              )}
              {hi != null && z2Trail7[hi] != null && (
                <circle
                  cx={toX(hi)}
                  cy={toZ2Y(z2Trail7[hi]!)}
                  r={3.6}
                  fill={z2Trail7[hi]! >= z2Target ? GOOD : ZONE2_COLOR}
                  strokeWidth={1.5}
                  className={HALO}
                />
              )}
              {z2HasAxis && <XAxis dates={dates} padL={padL} padR={padR} width={width} toX={toX} y={z2H - 4} />}
            </svg>
          </div>
        )}

        {/* ── BAND 5: STRENGTH · LIFTED (7-day trailing total line) ── */}
        {hasLift && (
          <div className={`px-3 sm:px-4 pt-3 ${liftHasAxis ? 'pb-3' : 'pb-2'}`}>
            <BandHeader
              title="Strength · Lifted"
              dotColor={STRENGTH_COLOR}
              meta={
                hi != null ? (
                  <>
                    {liftTrail7[hi] != null ? (
                      <span>
                        7d total{' '}
                        <strong className="font-semibold" style={{ color: STRENGTH_COLOR }}>
                          {fmtLifted(liftTrail7[hi]!)}
                        </strong>
                      </span>
                    ) : (
                      <span>—</span>
                    )}
                    {(liftedInput?.byDate.get(dates[hi]) ?? 0) > 0 && (
                      <span>day +{fmtLifted(liftedInput!.byDate.get(dates[hi])!)}</span>
                    )}
                  </>
                ) : (
                  <>
                    {liftStats.med != null && (
                      <span>
                        med{' '}
                        <strong className="font-semibold text-neutral-900 dark:text-white">
                          {fmtLifted(liftStats.med)}/7d
                        </strong>
                      </span>
                    )}
                    <span className="inline-flex items-center whitespace-nowrap">
                      <SwatchDash color={STRENGTH_COLOR} />
                      7d total{' '}
                      <strong className="ml-1 font-semibold text-neutral-900 dark:text-white">
                        {liftStats.latest != null ? fmtLifted(liftStats.latest) : '—'}
                      </strong>
                    </span>
                  </>
                )
              }
            />
            <svg
              width="100%"
              height={liftH}
              viewBox={`0 0 ${width} ${liftH}`}
              role="img"
              aria-label="7-day trailing strength volume lifted"
              className="block select-none touch-pan-y cursor-crosshair overflow-visible"
              onPointerMove={onPointerMoveBand}
              onPointerDown={onPointerDownBand}
              onClick={handleBandClick}
            >
              <line x1={padL} x2={width - padR} y1={liftBot} y2={liftBot} strokeWidth={1} className={GRID} />
              {liftStats.med != null && (
                <>
                  <line
                    x1={padL}
                    x2={width - padR}
                    y1={toLY(liftStats.med)}
                    y2={toLY(liftStats.med)}
                    strokeWidth={1.1}
                    strokeDasharray="4 3"
                    className={REF_RULE}
                  />
                  <text
                    x={phone ? padL + 2 : padL - 7}
                    y={phone ? toLY(liftStats.med) - 3 : toLY(liftStats.med) + 3}
                    textAnchor={phone ? 'start' : 'end'}
                    fontSize={9.5}
                    className={AXIS_TEXT}
                  >
                    {fmtLiftedTick(liftStats.med)}
                  </text>
                </>
              )}
              {renderCrosshair(liftTop - 2, liftBot + 2)}
              {liftArea && <path d={liftArea} fill={STRENGTH_COLOR} fillOpacity={0.1} />}
              {liftPath && (
                <>
                  <path
                    d={liftPath}
                    fill="none"
                    strokeWidth={3.8}
                    strokeOpacity={0.82}
                    strokeLinecap="round"
                    strokeLinejoin="round"
                    className={HALO}
                  />
                  <path
                    d={liftPath}
                    fill="none"
                    stroke={STRENGTH_COLOR}
                    strokeWidth={2.1}
                    strokeLinecap="round"
                    strokeLinejoin="round"
                  />
                </>
              )}
              {hi != null && liftTrail7[hi] != null && (
                <circle cx={toX(hi)} cy={toLY(liftTrail7[hi]!)} r={3.6} fill={STRENGTH_COLOR} strokeWidth={1.5} className={HALO} />
              )}
              {liftHasAxis && <XAxis dates={dates} padL={padL} padR={padR} width={width} toX={toX} y={liftH - 4} />}
            </svg>
          </div>
        )}

        {/* ── OPTIONAL BAND 6: STEPS (7-day trailing average line) ── */}
        {showStepsBand && (
          <div className="px-3 sm:px-4 pt-3 pb-3">
            <BandHeader
              title="Steps"
              dotColor={STEPS_COLOR}
              meta={
                hi != null ? (
                  <>
                    {stepsMa7[hi] != null ? (
                      <span>
                        7d avg{' '}
                        <strong className="font-semibold" style={{ color: STEPS_COLOR }}>
                          {Math.round(stepsMa7[hi]!).toLocaleString('en-US')}
                        </strong>
                      </span>
                    ) : (
                      <span>—</span>
                    )}
                    {stepsInput?.byDate.get(dates[hi]) != null && (
                      <span>day {Math.round(stepsInput.byDate.get(dates[hi])!).toLocaleString('en-US')}</span>
                    )}
                  </>
                ) : (
                  <>
                    {stStats.med != null && (
                      <span>
                        median{' '}
                        <strong className="font-semibold text-neutral-900 dark:text-white">
                          {Math.round(stStats.med).toLocaleString('en-US')}
                        </strong>
                      </span>
                    )}
                    <span className="inline-flex items-center whitespace-nowrap">
                      <SwatchDash color={STEPS_COLOR} />
                      7d avg{' '}
                      <strong className="ml-1 font-semibold text-neutral-900 dark:text-white">
                        {stStats.latest != null ? Math.round(stStats.latest).toLocaleString('en-US') : '—'}
                      </strong>
                    </span>
                  </>
                )
              }
            />
            <svg
              width="100%"
              height={stH}
              viewBox={`0 0 ${width} ${stH}`}
              role="img"
              aria-label="7-day trailing average daily steps"
              className="block select-none touch-pan-y cursor-crosshair overflow-visible"
              onPointerMove={onPointerMoveBand}
              onPointerDown={onPointerDownBand}
              onClick={handleBandClick}
            >
              <line x1={padL} x2={width - padR} y1={stBot} y2={stBot} strokeWidth={1} className={GRID} />
              {stStats.med != null && (
                <>
                  <line
                    x1={padL}
                    x2={width - padR}
                    y1={toSY(stStats.med)}
                    y2={toSY(stStats.med)}
                    strokeWidth={1.1}
                    strokeDasharray="4 3"
                    className={REF_RULE}
                  />
                  <text
                    x={phone ? padL + 2 : padL - 7}
                    y={phone ? toSY(stStats.med) - 3 : toSY(stStats.med) + 3}
                    textAnchor={phone ? 'start' : 'end'}
                    fontSize={9.5}
                    className={AXIS_TEXT}
                  >
                    {fmtCompactK(stStats.med)}
                  </text>
                </>
              )}
              {renderCrosshair(stTop - 2, stBot + 2)}
              {stPath && (
                <>
                  <path
                    d={stPath}
                    fill="none"
                    strokeWidth={3.8}
                    strokeOpacity={0.82}
                    strokeLinecap="round"
                    strokeLinejoin="round"
                    className={HALO}
                  />
                  <path
                    d={stPath}
                    fill="none"
                    stroke={STEPS_COLOR}
                    strokeWidth={2.1}
                    strokeLinecap="round"
                    strokeLinejoin="round"
                  />
                </>
              )}
              {hi != null && stepsMa7[hi] != null && (
                <circle cx={toX(hi)} cy={toSY(stepsMa7[hi]!)} r={3.6} fill={STEPS_COLOR} strokeWidth={1.5} className={HALO} />
              )}
              <XAxis dates={dates} padL={padL} padR={padR} width={width} toX={toX} y={stH - 4} />
            </svg>
          </div>
        )}
      </div>
    </div>
  )
}
