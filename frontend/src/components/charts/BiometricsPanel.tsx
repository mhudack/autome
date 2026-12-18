import { useMemo, useRef, useState, type ReactNode } from 'react'
import { Band, Swatch } from './panelPrimitives'
import {
  median,
  movingAverage,
  fmtDay,
  GOOD,
  MUTED,
  REFERENCE,
  SCORE_COLORS,
  PALETTE,
  fitScoreDomain,
} from './colors'
import {
  buildLinePath,
  dateTickIndices,
  ewmaSeries,
  scrubDayIndex,
  useMeasuredWidth,
} from './calmPanelKit'
import type { WeightFatPoint } from './WeightBodyFatChart'
import type { DailySpo2Point, OuraVo2Max } from '../../hooks/useOura'
import { useUnits } from '../../hooks/useUnits'
import { bodyWeightTick, chartBodyWeight, formatBodyWeight, type BodyWeightUnit } from '../../lib/units'
import { daysSince } from '../../lib/freshness'
import {
  formatVo2AxisDay,
  isVo2OutOfDate,
  nearestPointIndex,
  normalizeBioSex,
  referenceVo2Median,
  shortVo2Tier,
  vo2DayEpoch,
  vo2SeriesNeedsYear,
  vo2SourceName,
} from '../../lib/vo2Max'

// Three separate lines need hue to tell them apart — desaturated so they sit
// inside the monochrome chrome rather than fighting it.
const SCORES = [
  { key: 'sleep' as const, label: 'Sleep', color: SCORE_COLORS.sleep },
  { key: 'readiness' as const, label: 'Readiness', color: SCORE_COLORS.readiness },
  { key: 'activity' as const, label: 'Activity', color: SCORE_COLORS.activity },
]

// Oura's own "optimal" threshold, drawn as the Scores band's dashed reference.
const OPTIMAL = 85

// Body fat % line uses the secondary desaturated teal from PALETTE so weight
// (solid ink) and body fat % (dashed teal) separate cleanly on one band
// without inline point labels colliding.
const BODYFAT_COLOR = PALETTE[1]

export interface BiometricDay {
  date: string
  sleep: number | null
  readiness: number | null
  activity: number | null
  rhr: number | null
  hrv: number | null
  spo2?: number | null
  bdi?: number | null
}

/** Build one row per day across the window, merging the Oura score rows with
 * the two sleep-session trends and optional overnight SpO2 / BDI readings.
 * Days Oura never scored stay null so a band shows an empty slot rather than
 * a fabricated zero. */
export function mergeBiometrics(
  scores: Array<{ day: string; sleep_score: number | null; activity_score: number | null; readiness_score: number | null }> | undefined,
  rhr: Array<{ day: string; value: number | null }> | undefined,
  hrv: Array<{ day: string; value: number | null }> | undefined,
  days: number,
  spo2?: DailySpo2Point[] | undefined,
): BiometricDay[] {
  const byDate = new Map<string, Partial<BiometricDay>>()
  const at = (date: string) => {
    let r = byDate.get(date)
    if (!r) {
      r = {}
      byDate.set(date, r)
    }
    return r
  }
  for (const s of scores ?? []) {
    const r = at(s.day)
    r.sleep = s.sleep_score
    r.readiness = s.readiness_score
    r.activity = s.activity_score
  }
  for (const p of rhr ?? []) {
    if (p.value != null) at(p.day).rhr = p.value
  }
  for (const p of hrv ?? []) {
    if (p.value != null) at(p.day).hrv = p.value
  }
  for (const p of spo2 ?? []) {
    if (p.spo2_average != null) at(p.day).spo2 = p.spo2_average
    if (p.breathing_disturbance_index != null) at(p.day).bdi = p.breathing_disturbance_index
  }
  if (byDate.size === 0) return []

  const out: BiometricDay[] = []
  const cursor = new Date()
  cursor.setHours(12, 0, 0, 0) // midday, so a DST shift can't skip a day
  cursor.setDate(cursor.getDate() - days)
  for (let i = 0; i <= days; i++) {
    const y = cursor.getFullYear()
    const m = String(cursor.getMonth() + 1).padStart(2, '0')
    const d = String(cursor.getDate()).padStart(2, '0')
    const date = `${y}-${m}-${d}`
    const r = byDate.get(date) ?? {}
    out.push({
      date,
      sleep: r.sleep ?? null,
      readiness: r.readiness ?? null,
      activity: r.activity ?? null,
      rhr: r.rhr ?? null,
      hrv: r.hrv ?? null,
      spo2: r.spo2 ?? null,
      bdi: r.bdi ?? null,
    })
    cursor.setDate(cursor.getDate() + 1)
  }
  return out
}

export interface BiometricsPanelViewProps {
  data: BiometricDay[]
  body?: WeightFatPoint[]
  /** Unified VO2 max series (Oura > Apple Health + Lab overrides). */
  vo2?: OuraVo2Max | null
  /** The body-fat figure the dashboard's Body Fat tile and Body comp page show
   *  (5-day half-life EWMA trend); the latest reading in `body` when not given. */
  fatNow?: number | null
  weightUnit: BodyWeightUnit
  /** Link destinations for band titles; null renders a plain title. */
  scoresTo?: string | null
  rhrTo?: string | null
  hrvTo?: string | null
  spo2To?: string | null
  vo2To?: string | null
  /** Link destination for the Body Composition band title; null renders a plain title. */
  bodyCompositionTo?: string | null
  onSelectDay?: (date: string) => void
  /** Extra `Band`s appended to the stack — they have to be *inside* it to be
   *  spaced and divided like the rest. */
  children?: ReactNode
}

export function BiometricsPanel(props: Omit<BiometricsPanelViewProps, 'weightUnit'>) {
  const wu = useUnits().body_weight
  return <BiometricsPanelView {...props} weightUnit={wu} />
}

function bandDomain(values: (number | null | undefined)[], minPad = 2): [number, number] {
  const nums = values.filter((v): v is number => v != null && Number.isFinite(v))
  if (!nums.length) return [0, 10]
  const lo = Math.min(...nums)
  const hi = Math.max(...nums)
  const span = hi - lo
  const pad = Math.max(minPad, span * 0.16)
  return [lo - pad, hi + pad]
}

export function BiometricsPanelView({
  data,
  body,
  vo2,
  fatNow,
  weightUnit: wu,
  scoresTo = '/oura#scores',
  rhrTo = '/oura#resting-hr',
  hrvTo = '/oura#hrv',
  spo2To = '/oura#blood-oxygen',
  vo2To = '/oura#vo2-max',
  bodyCompositionTo = '/scales',
  onSelectDay,
  children,
}: BiometricsPanelViewProps) {
  const containerRef = useRef<HTMLDivElement>(null)
  const width = useMeasuredWidth(containerRef, 720)
  const [hoverIdx, setHoverIdx] = useState<number | null>(null)
  const [vo2HoverIdx, setVo2HoverIdx] = useState<number | null>(null)

  // Pure CSS dark-aware classes so ink/axis/rules stay crisp across themes
  // without depending on JS theme re-renders.
  const INK_STROKE_CLS = 'stroke-neutral-900 dark:stroke-neutral-100'
  const INK_FILL_CLS = 'fill-neutral-900 dark:fill-neutral-100'
  const AXIS_TEXT_CLS = 'fill-neutral-400 dark:fill-neutral-500 tabular-nums'
  const GRID_STROKE_CLS = 'stroke-neutral-900/[0.08] dark:stroke-neutral-100/[0.10]'
  const CROSSHAIR_CLS = 'stroke-neutral-900/30 dark:stroke-neutral-100/35'

  const hasCoreOura = data.some(
    (r) =>
      r.sleep != null ||
      r.readiness != null ||
      r.activity != null ||
      r.rhr != null ||
      r.hrv != null,
  )
  const hasOura =
    hasCoreOura || data.some((r) => r.spo2 != null || r.bdi != null)
  const bodyRows = body ?? []
  const hasWeight = bodyRows.some((p) => p.weight != null)
  const hasFat = bodyRows.some((p) => p.fat != null)
  const hasBody = hasWeight || hasFat

  // Unify all bands onto one shared calendar spine so the vertical crosshair
  // and single bottom X-axis line up across Scores, RHR, HRV, Blood Oxygen, and Body Comp.
  const timeline = useMemo(() => {
    const bodyByDate = new Map<string, WeightFatPoint>()
    for (const b of bodyRows) bodyByDate.set(b.date, b)

    const dates: string[] = hasOura
      ? data.map((d) => d.date)
      : bodyRows.map((b) => b.date)

    const ouraByDate = new Map<string, BiometricDay>()
    for (const d of data) ouraByDate.set(d.date, d)

    const merged = dates.map((date) => {
      const o = ouraByDate.get(date)
      const b = bodyByDate.get(date)
      const weightKg = b?.weight ?? null
      const weightPlot = weightKg != null ? chartBodyWeight(weightKg, wu) : null
      return {
        date,
        sleep: o?.sleep ?? null,
        readiness: o?.readiness ?? null,
        activity: o?.activity ?? null,
        rhr: o?.rhr ?? null,
        hrv: o?.hrv ?? null,
        spo2: o?.spo2 ?? null,
        bdi: o?.bdi ?? null,
        weightKg,
        weightPlot,
        fat: b?.fat ?? null,
      }
    })

    const rhrMa = movingAverage(merged, (r) => r.rhr, 7)
    const hrvMa = movingAverage(merged, (r) => r.hrv, 7)
    const spo2Ma = movingAverage(merged, (r) => r.spo2, 7)
    const weightMa = ewmaSeries(merged.map((r) => r.weightPlot), 5)
    const fatMa = ewmaSeries(merged.map((r) => r.fat), 5)

    return merged.map((r, i) => ({
      ...r,
      rhrMa: rhrMa[i],
      hrvMa: hrvMa[i],
      spo2Ma: spo2Ma[i],
      weightMa: weightMa[i],
      fatMa: fatMa[i],
    }))
  }, [data, bodyRows, hasOura, wu])

  const hasSpo2Val = timeline.some((d) => d.spo2 != null)
  const hasBdiVal = timeline.some((d) => d.bdi != null)
  const hasSpo2 = hasSpo2Val || hasBdiVal

  const count = timeline.length
  const safeHoverIdx = hoverIdx != null && hoverIdx >= 0 && hoverIdx < count ? hoverIdx : null
  const hovered = safeHoverIdx != null ? timeline[safeHoverIdx] : null

  const activeScores = useMemo(() => {
    const present = SCORES.filter((sc) => timeline.some((d) => d[sc.key] != null))
    return present.length ? present : SCORES
  }, [timeline])

  const scoreDomain = useMemo(
    () => fitScoreDomain(timeline, activeScores.map((sc) => sc.key), { include: [OPTIMAL], minSpan: 20 }),
    [timeline, activeScores],
  )

  const latestWeightKg = timeline.findLast((d) => d.weightKg != null)?.weightKg ?? null
  const latestFat = fatNow ?? timeline.findLast((d) => d.fat != null)?.fat ?? null
  const latestRhr = timeline.findLast((d) => d.rhr != null)?.rhr ?? null
  const latestHrv = timeline.findLast((d) => d.hrv != null)?.hrv ?? null
  const latestRhrMa = timeline.findLast((d) => d.rhrMa != null)?.rhrMa ?? null
  const latestHrvMa = timeline.findLast((d) => d.hrvMa != null)?.hrvMa ?? null

  // Shared plot margins across every band so the vertical crosshair aligns to
  // the exact pixel. On phones (< 480px) Y-axis bounds sit inset inside the
  // plot corners so every graph stretches edge-to-edge instead of losing 84px
  // to dual side gutters.
  const compactAxis = width < 480
  const padL = compactAxis ? 2 : hasBody && hasWeight && wu === 'st' ? 50 : hasBody && hasWeight ? 42 : 34
  const padR = compactAxis ? 2 : (hasBody && hasFat) || hasBdiVal ? 42 : 8
  const toX = (i: number) =>
    count <= 1 ? padL + (width - padL - padR) / 2 : padL + (i / (count - 1)) * (width - padL - padR)
  const tickIdxs = useMemo(() => dateTickIndices(count, width), [count, width])

  const handlePointer = (e: React.PointerEvent<SVGSVGElement>) => {
    const rect = e.currentTarget.getBoundingClientRect()
    const idx = scrubDayIndex(e.clientX, rect, padL, padR, width, count, false)
    if (idx != null) setHoverIdx(idx)
  }

  const handleClick = (e: React.MouseEvent<SVGSVGElement>) => {
    if (!onSelectDay) return
    const rect = e.currentTarget.getBoundingClientRect()
    const idx = scrubDayIndex(e.clientX, rect, padL, padR, width, count, false)
    if (idx != null && timeline[idx]) onSelectDay(timeline[idx].date)
  }

  // Only the last rendered built-in daily band draws the shared X-axis date ticks.
  const lastBand = hasBody ? 'body' : hasSpo2 ? 'spo2' : 'hrv'

  const renderXAxis = (h: number) => (
    <>
      {tickIdxs.map((idx, n) => {
        const anchor = tickIdxs.length === 1 ? 'middle' : n === 0 ? 'start' : n === tickIdxs.length - 1 ? 'end' : 'middle'
        return (
          <text
            key={idx}
            x={toX(idx)}
            y={h - 4}
            textAnchor={anchor}
            fontSize={10}
            className={AXIS_TEXT_CLS}
          >
            {fmtDay(timeline[idx].date)}
          </text>
        )
      })}
    </>
  )

  const renderCrosshair = (top: number, bottom: number) =>
    safeHoverIdx != null ? (
      <line
        x1={toX(safeHoverIdx)}
        x2={toX(safeHoverIdx)}
        y1={top}
        y2={bottom}
        strokeWidth={1}
        strokeDasharray="2 2"
        className={CROSSHAIR_CLS}
      />
    ) : null

  // ── 1. SCORES (Sleep, Readiness, Activity charted separately) ────────────
  const scoresBand = () => {
    const meds = activeScores.map((sc) => ({
      ...sc,
      med: median(timeline.map((d) => d[sc.key]).filter((v): v is number => v != null)),
    }))
    const [yMin, yMax] = scoreDomain
    const h = 112
    const padT = 8
    const padB = 8
    const toY = (v: number) => padT + ((yMax - v) / (yMax - yMin || 1)) * (h - padT - padB)
    const optY = toY(OPTIMAL)

    return (
      <Band
        title="Scores"
        to={scoresTo ?? undefined}
        height="h-[112px]"
        meta={
          hovered ? (
            <span className="inline-flex items-center gap-2 flex-wrap justify-end tabular-nums">
              <span className="font-medium text-neutral-900 dark:text-white">{fmtDay(hovered.date)}</span>
              {activeScores.map((sc) => (
                <Swatch
                  key={sc.key}
                  color={sc.color}
                  label={`${sc.label} ${hovered[sc.key] != null ? Math.round(hovered[sc.key] as number) : '—'}`}
                />
              ))}
            </span>
          ) : (
            <span className="inline-flex items-center gap-2 flex-wrap justify-end tabular-nums">
              {meds.map((sc) => (
                <Swatch
                  key={sc.key}
                  color={sc.color}
                  label={sc.med != null ? `${sc.label} ${Math.round(sc.med)}` : sc.label}
                />
              ))}
              <span className="text-neutral-400 dark:text-neutral-500">· -- {OPTIMAL} optimal</span>
            </span>
          )
        }
      >
        <svg
          width="100%"
          height={h}
          viewBox={`0 0 ${width} ${h}`}
          role="img"
          aria-label="Daily Sleep, Readiness, and Activity scores"
          className="block select-none touch-pan-y cursor-crosshair"
          onPointerMove={handlePointer}
          onPointerLeave={() => setHoverIdx(null)}
          onClick={handleClick}
        >
          <text
            x={compactAxis ? padL + 2 : padL - 6}
            y={compactAxis ? padT + 9 : padT + 4}
            textAnchor={compactAxis ? 'start' : 'end'}
            fontSize={compactAxis ? 9 : 9.5}
            className={AXIS_TEXT_CLS}
          >
            {yMax}
          </text>
          <text
            x={compactAxis ? padL + 2 : padL - 6}
            y={compactAxis ? h - padB - 3 : h - padB}
            textAnchor={compactAxis ? 'start' : 'end'}
            fontSize={compactAxis ? 9 : 9.5}
            className={AXIS_TEXT_CLS}
          >
            {yMin}
          </text>
          <line x1={padL} x2={width - padR} y1={padT} y2={padT} strokeWidth={1} className={GRID_STROKE_CLS} />
          <line x1={padL} x2={width - padR} y1={h - padB} y2={h - padB} strokeWidth={1} className={GRID_STROKE_CLS} />
          <line
            x1={padL}
            x2={width - padR}
            y1={optY}
            y2={optY}
            stroke={REFERENCE}
            strokeOpacity={0.65}
            strokeWidth={1}
            strokeDasharray="4 3"
          />
          {renderCrosshair(padT - 2, h - padB + 2)}
          {activeScores.map((sc) => {
            const vals = timeline.map((d) => d[sc.key])
            const nonNullIdxs = vals.flatMap((v, i) => (v != null ? [i] : []))
            const pathD = nonNullIdxs.length >= 2 ? buildLinePath(vals, toX, toY) : ''
            const singleIdx = nonNullIdxs.length === 1 ? nonNullIdxs[0] : null
            const hVal = hovered ? hovered[sc.key] : null
            return (
              <g key={sc.key}>
                {pathD && (
                  <path
                    d={pathD}
                    fill="none"
                    stroke={sc.color}
                    strokeWidth={1.85}
                    strokeLinecap="round"
                    strokeLinejoin="round"
                  />
                )}
                {singleIdx != null && (
                  <circle
                    cx={toX(singleIdx)}
                    cy={toY(vals[singleIdx] as number)}
                    r={2.8}
                    fill={sc.color}
                  />
                )}
                {safeHoverIdx != null && hVal != null && (
                  <circle
                    cx={toX(safeHoverIdx)}
                    cy={toY(hVal)}
                    r={3.5}
                    fill={sc.color}
                    strokeWidth={1.5} className="stroke-white dark:stroke-black"
                  />
                )}
              </g>
            )
          })}
        </svg>
      </Band>
    )
  }

  // ── 2 & 3. RESTING HR & HRV (Bold 7d rolling trend over faint daily dots) ─
  const trendBand = (
    title: string,
    key: 'rhr' | 'hrv',
    maKey: 'rhrMa' | 'hrvMa',
    unit: string,
    to?: string | null,
    showAxis = false,
  ) => {
    const rawVals = timeline.map((d) => d[key])
    const maVals = timeline.map((d) => d[maKey])
    const nonNull = rawVals.filter((v): v is number => v != null)
    const med = median(nonNull)
    const now = key === 'rhr' ? latestRhr : latestHrv
    const nowMa = key === 'rhr' ? latestRhrMa : latestHrvMa
    const [yMin, yMax] = bandDomain([...rawVals, ...maVals], 2)

    const h = showAxis ? 96 : 82
    const padT = 8
    const padB = showAxis ? 22 : 8
    const toY = (v: number) => padT + ((yMax - v) / (yMax - yMin || 1)) * (h - padT - padB)
    const maPath = buildLinePath(maVals, toX, toY)
    const rawFallbackPath = !maPath ? buildLinePath(rawVals, toX, toY) : ''
    const hRaw = hovered ? hovered[key] : null
    const hMa = hovered ? hovered[maKey] : null

    // Subtle green accent when 7d trend is moving favorably vs 30d median
    const isPositiveTrend =
      (key === 'hrv' && nowMa != null && med != null && nowMa >= med * 1.04) ||
      (key === 'rhr' && nowMa != null && med != null && nowMa <= med - 1.5)
    const trendStroke = isPositiveTrend ? GOOD : undefined
    const trendStrokeCls = isPositiveTrend ? '' : INK_STROKE_CLS
    const trendFill = isPositiveTrend ? GOOD : undefined
    const trendFillCls = isPositiveTrend ? '' : INK_FILL_CLS

    return (
      <Band
        key={key}
        title={title}
        to={to ?? undefined}
        height={showAxis ? 'h-[96px]' : 'h-[82px]'}
        meta={
          hovered ? (
            <span className="tabular-nums">
              <span className="font-medium text-neutral-900 dark:text-white">{fmtDay(hovered.date)}</span>
              {' · '}
              {hRaw != null ? (
                <>
                  <strong className="font-semibold text-neutral-900 dark:text-white">{Math.round(hRaw)} {unit}</strong>
                  {hMa != null && ` · 7d avg ${hMa.toFixed(1)}`}
                </>
              ) : (
                'no reading'
              )}
            </span>
          ) : (
            <span className="tabular-nums">
              {now != null && (
                <>
                  now <strong className="font-semibold text-neutral-900 dark:text-white">{Math.round(now)} {unit}</strong>
                </>
              )}
              {nowMa != null && ` · 7d avg ${Math.round(nowMa)}`}
              {med != null && ` · median ${Math.round(med)}`}
            </span>
          )
        }
      >
        <svg
          width="100%"
          height={h}
          viewBox={`0 0 ${width} ${h}`}
          role="img"
          aria-label={`${title} 7-day trend over daily readings`}
          className="block select-none touch-pan-y cursor-crosshair"
          onPointerMove={handlePointer}
          onPointerLeave={() => setHoverIdx(null)}
          onClick={handleClick}
        >
          {nonNull.length > 0 && (
            <>
              <text
                x={compactAxis ? padL + 2 : padL - 6}
                y={compactAxis ? padT + 9 : padT + 4}
                textAnchor={compactAxis ? 'start' : 'end'}
                fontSize={compactAxis ? 9 : 9.5}
                className={AXIS_TEXT_CLS}
              >
                {Math.round(yMax)}
              </text>
              <text
                x={compactAxis ? padL + 2 : padL - 6}
                y={compactAxis ? h - padB - 3 : h - padB}
                textAnchor={compactAxis ? 'start' : 'end'}
                fontSize={compactAxis ? 9 : 9.5}
                className={AXIS_TEXT_CLS}
              >
                {Math.round(yMin)}
              </text>
            </>
          )}
          <line x1={padL} x2={width - padR} y1={padT} y2={padT} strokeWidth={1} className={GRID_STROKE_CLS} />
          <line x1={padL} x2={width - padR} y1={h - padB} y2={h - padB} strokeWidth={1} className={GRID_STROKE_CLS} />
          {renderCrosshair(padT - 2, h - padB + 2)}

          {/* Faint daily readings behind the bold 7-day trend (solid when single point) */}
          {timeline.map((d, i) => {
            const v = d[key]
            if (v == null) return null
            const isHi = i === safeHoverIdx
            const isSingle = nonNull.length === 1
            return (
              <circle
                key={d.date}
                cx={toX(i)}
                cy={toY(v)}
                r={isHi ? 3.5 : isSingle ? 2.8 : 2.1}
                fill={isHi || isSingle ? trendFill : undefined}
                fillOpacity={isHi || isSingle ? 1 : 0.26}
                className={isHi || isSingle ? trendFillCls : INK_FILL_CLS}
              />
            )
          })}

          {nonNull.length >= 2 && (maPath || rawFallbackPath) && (
            <path
              d={maPath || rawFallbackPath}
              fill="none"
              stroke={trendStroke}
              strokeWidth={2}
              strokeLinecap="round"
              strokeLinejoin="round"
              className={trendStrokeCls}
            />
          )}

          {safeHoverIdx != null && hMa != null && (
            <circle
              cx={toX(safeHoverIdx)}
              cy={toY(hMa)}
              r={3.5}
              fill={trendFill}
              strokeWidth={1.6}
              className={`${trendFillCls} stroke-white dark:stroke-black`}
            />
          )}
          {showAxis && renderXAxis(h)}
        </svg>
      </Band>
    )
  }

  // ── 4. BODY COMPOSITION (Weight solid ink + Body Fat % dashed teal, dual clean axes) ─
  const bodyCompositionBand = () => {
    const wRaw = timeline.map((d) => d.weightPlot)
    const wMa = timeline.map((d) => d.weightMa)
    const fRaw = timeline.map((d) => d.fat)
    const fMa = timeline.map((d) => d.fatMa)

    const [wMin, wMax] = bandDomain([...wRaw, ...wMa], chartBodyWeight(0.5, wu))
    const [fMin, fMax] = bandDomain([...fRaw, ...fMa], 0.4)

    const showAxis = lastBand === 'body'
    const h = showAxis ? 106 : 92
    const padT = 8
    const padB = showAxis ? 22 : 8
    const toWY = (v: number) => padT + ((wMax - v) / (wMax - wMin || 1)) * (h - padT - padB)
    const toFY = (v: number) => padT + ((fMax - v) / (fMax - fMin || 1)) * (h - padT - padB)

    const wCount = wRaw.filter((v) => v != null).length
    const fCount = fRaw.filter((v) => v != null).length
    const wPath = hasWeight && wCount >= 2 ? buildLinePath(wMa, toX, toWY) : ''
    const fPath = hasFat && fCount >= 2 ? buildLinePath(fMa, toX, toFY) : ''

    const fmtAxisWeight = (v: number) => bodyWeightTick(v, wu, 1)
    const weightSwatch = (label: string) => (
      <span className="inline-flex items-center gap-1">
        <span className="inline-block h-2 w-2 rounded-full bg-neutral-900 dark:bg-neutral-100" />
        {label}
      </span>
    )

    return (
      <Band
        title="Body Composition"
        to={bodyCompositionTo ?? undefined}
        height={showAxis ? 'h-[106px]' : 'h-[92px]'}
        meta={
          hovered ? (
            <span className="inline-flex items-center gap-2 flex-wrap justify-end tabular-nums">
              <span className="font-medium text-neutral-900 dark:text-white">{fmtDay(hovered.date)}</span>
              {hovered.weightKg != null || hovered.fat != null ? (
                <>
                  {hovered.weightKg != null && weightSwatch(formatBodyWeight(hovered.weightKg, wu, 1))}
                  {hovered.fat != null && (
                    <Swatch color={BODYFAT_COLOR} label={`${hovered.fat.toFixed(1)}% bf`} />
                  )}
                </>
              ) : (
                <span>no weigh-in</span>
              )}
            </span>
          ) : (
            <span className="inline-flex items-center gap-2 flex-wrap justify-end tabular-nums">
              {hasWeight &&
                weightSwatch(latestWeightKg != null ? formatBodyWeight(latestWeightKg, wu, 1) : wu)}
              {hasFat && (
                <Swatch
                  color={BODYFAT_COLOR}
                  label={latestFat != null ? `${latestFat.toFixed(1)}% bf` : '% bf'}
                />
              )}
              <span className="text-neutral-400 dark:text-neutral-500">· 5d trend</span>
            </span>
          )
        }
      >
        <svg
          width="100%"
          height={h}
          viewBox={`0 0 ${width} ${h}`}
          role="img"
          aria-label="Weight and body fat percentage trends"
          className="block select-none touch-pan-y cursor-crosshair"
          onPointerMove={handlePointer}
          onPointerLeave={() => setHoverIdx(null)}
          onClick={handleClick}
        >
          {/* Left Y-axis: weight */}
          {hasWeight && (
            <>
              <text
                x={compactAxis ? padL + 2 : padL - 6}
                y={compactAxis ? padT + 9 : padT + 4}
                textAnchor={compactAxis ? 'start' : 'end'}
                fontSize={compactAxis ? 9 : 9.5}
                className={AXIS_TEXT_CLS}
              >
                {fmtAxisWeight(wMax)}
              </text>
              <text
                x={compactAxis ? padL + 2 : padL - 6}
                y={compactAxis ? h - padB - 3 : h - padB}
                textAnchor={compactAxis ? 'start' : 'end'}
                fontSize={compactAxis ? 9 : 9.5}
                className={AXIS_TEXT_CLS}
              >
                {fmtAxisWeight(wMin)}
              </text>
            </>
          )}

          {/* Right Y-axis: body fat % */}
          {hasFat && (
            <>
              <text
                x={compactAxis ? width - padR - 2 : width - padR + 6}
                y={compactAxis ? padT + 9 : padT + 4}
                textAnchor={compactAxis ? 'end' : 'start'}
                fontSize={compactAxis ? 9 : 9.5}
                fill={BODYFAT_COLOR}
                className="tabular-nums"
              >
                {fMax.toFixed(1)}%
              </text>
              <text
                x={compactAxis ? width - padR - 2 : width - padR + 6}
                y={compactAxis ? h - padB - 3 : h - padB}
                textAnchor={compactAxis ? 'end' : 'start'}
                fontSize={compactAxis ? 9 : 9.5}
                fill={BODYFAT_COLOR}
                className="tabular-nums"
              >
                {fMin.toFixed(1)}%
              </text>
            </>
          )}

          <line x1={padL} x2={width - padR} y1={padT} y2={padT} strokeWidth={1} className={GRID_STROKE_CLS} />
          <line x1={padL} x2={width - padR} y1={h - padB} y2={h - padB} strokeWidth={1} className={GRID_STROKE_CLS} />
          {renderCrosshair(padT - 2, h - padB + 2)}

          {/* Faint daily body-fat dots + dashed 5d trend */}
          {hasFat &&
            timeline.map((d, i) => {
              if (d.fat == null) return null
              const isHi = i === safeHoverIdx
              const isSingle = fCount === 1
              return (
                <circle
                  key={`f-${d.date}`}
                  cx={toX(i)}
                  cy={toFY(d.fat)}
                  r={isHi ? 3.2 : isSingle ? 2.8 : 2}
                  fill={BODYFAT_COLOR}
                  fillOpacity={isHi || isSingle ? 1 : 0.34}
                />
              )
            })}
          {fPath && (
            <path
              d={fPath}
              fill="none"
              stroke={BODYFAT_COLOR}
              strokeWidth={1.75}
              strokeDasharray="4 3"
              strokeLinecap="round"
              strokeLinejoin="round"
            />
          )}

          {/* Faint daily weight dots + solid 5d trend */}
          {hasWeight &&
            timeline.map((d, i) => {
              if (d.weightPlot == null) return null
              const isHi = i === safeHoverIdx
              const isSingle = wCount === 1
              return (
                <circle
                  key={`w-${d.date}`}
                  cx={toX(i)}
                  cy={toWY(d.weightPlot)}
                  r={isHi ? 3.5 : isSingle ? 2.8 : 2.2}
                  fillOpacity={isHi || isSingle ? 1 : 0.28}
                  className={INK_FILL_CLS}
                />
              )
            })}
          {wPath && (
            <path
              d={wPath}
              fill="none"
              strokeWidth={2}
              strokeLinecap="round"
              strokeLinejoin="round"
              className={INK_STROKE_CLS}
            />
          )}

          {/* Active hover indicators on smoothed lines */}
          {safeHoverIdx != null && hovered?.fatMa != null && hasFat && (
            <circle cx={toX(safeHoverIdx)} cy={toFY(hovered.fatMa)} r={3.2} fill={BODYFAT_COLOR} strokeWidth={1.5} className="stroke-white dark:stroke-black" />
          )}
          {safeHoverIdx != null && hovered?.weightMa != null && hasWeight && (
            <circle cx={toX(safeHoverIdx)} cy={toWY(hovered.weightMa)} r={3.5} strokeWidth={1.5} className={`${INK_FILL_CLS} stroke-white dark:stroke-black`} />
          )}

          {showAxis && renderXAxis(h)}
        </svg>
      </Band>
    )
  }

  // ── 3a. BLOOD OXYGEN & BREATHING (Overnight SpO2 % + unitless BDI bars) ──
  const spo2Band = (showAxis = false) => {
    const spo2Raw = timeline.map((d) => d.spo2)
    const spo2MaVals = timeline.map((d) => d.spo2Ma)
    const bdiRaw = timeline.map((d) => d.bdi)
    const nonNullSpo2 = spo2Raw.filter((v): v is number => v != null)
    const nonNullBdi = bdiRaw.filter((v): v is number => v != null)

    const latestSpo2 = timeline.findLast((d) => d.spo2 != null)?.spo2 ?? null
    const latestBdi = timeline.findLast((d) => d.bdi != null)?.bdi ?? null
    const avgSpo2 =
      nonNullSpo2.length > 0
        ? Math.round((nonNullSpo2.reduce((a, b) => a + b, 0) / nonNullSpo2.length) * 10) / 10
        : null

    const minSpo2 = nonNullSpo2.length ? Math.min(...nonNullSpo2) : 95
    const yMin = Math.max(70, Math.min(94, Math.floor(minSpo2 - 1)))
    const yMax = 100
    const bdiMax = Math.max(10, ...(nonNullBdi.length ? nonNullBdi : [0]))

    const h = showAxis ? 104 : 90
    const padT = 8
    const padB = showAxis ? 22 : 8
    const plotH = h - padT - padB
    const toSpo2Y = (v: number) => padT + ((yMax - v) / (yMax - yMin || 1)) * plotH
    const toBdiH = (v: number) => Math.max(v > 0 ? 2 : 0, (v / (bdiMax || 1)) * (plotH * 0.45))

    const spo2Path = buildLinePath(spo2MaVals, toX, toSpo2Y)
    const spo2FallbackPath = !spo2Path ? buildLinePath(spo2Raw, toX, toSpo2Y) : ''
    const ref95Y = toSpo2Y(95)

    // Oura's BDI is a unitless 0–100 proprietary wellness index (not clinical AHI);
    // render in neutral monochrome ink without diagnostic traffic-lighting.
    const fmtIndex = (v: number) => (Number.isInteger(v) ? String(v) : v.toFixed(1))
    const spo2ToneCls = (v: number | null) =>
      v == null
        ? ''
        : v < 90
          ? 'text-red-600 dark:text-red-400'
          : v < 93
            ? 'text-amber-600 dark:text-amber-400'
            : 'text-neutral-900 dark:text-white'

    const plotW = Math.max(1, width - padL - padR)
    const barW = Math.max(2, Math.min(8, (plotW / Math.max(1, count)) * 0.55))
    const hSpo2 = hovered?.spo2 ?? null
    const hBdi = hovered?.bdi ?? null
    const hasSpo2Meta = latestSpo2 != null || avgSpo2 != null

    return (
      <Band
        title="Blood Oxygen & Breathing"
        to={spo2To ?? undefined}
        height={showAxis ? 'h-[104px]' : 'h-[90px]'}
        meta={
          hovered ? (
            <span className="tabular-nums">
              <span className="font-medium text-neutral-900 dark:text-white">{fmtDay(hovered.date)}</span>
              {' · '}
              {hSpo2 != null || hBdi != null ? (
                <>
                  {hSpo2 != null && (
                    <strong className={`font-semibold ${spo2ToneCls(hSpo2)}`}>{hSpo2.toFixed(1)}%</strong>
                  )}
                  {hSpo2 != null && hBdi != null && ' · '}
                  {hBdi != null && (
                    <span className="text-neutral-900 dark:text-white">BDI {fmtIndex(hBdi)}</span>
                  )}
                </>
              ) : (
                'no reading'
              )}
            </span>
          ) : (
            <span className="tabular-nums">
              {latestSpo2 != null && (
                <>
                  now <strong className={`font-semibold ${spo2ToneCls(latestSpo2)}`}>{latestSpo2.toFixed(1)}%</strong>
                </>
              )}
              {avgSpo2 != null && `${latestSpo2 != null ? ' · ' : ''}avg ${avgSpo2.toFixed(1)}%`}
              {latestBdi != null && (
                <>
                  {hasSpo2Meta && ' · '}
                  <span className="text-neutral-900 dark:text-white">BDI {fmtIndex(latestBdi)}</span>
                </>
              )}
            </span>
          )
        }
      >
        <svg
          width="100%"
          height={h}
          viewBox={`0 0 ${width} ${h}`}
          role="img"
          aria-label="Overnight blood oxygen saturation and breathing disturbance index"
          className="block select-none touch-pan-y cursor-crosshair"
          onPointerMove={handlePointer}
          onPointerLeave={() => setHoverIdx(null)}
          onClick={handleClick}
        >
          {hasSpo2Val && (
            <>
              <text
                x={compactAxis ? padL + 2 : padL - 6}
                y={compactAxis ? padT + 9 : padT + 4}
                textAnchor={compactAxis ? 'start' : 'end'}
                fontSize={compactAxis ? 9 : 9.5}
                className={AXIS_TEXT_CLS}
              >
                {yMax}%
              </text>
              <text
                x={compactAxis ? padL + 2 : padL - 6}
                y={compactAxis ? h - padB - 3 : h - padB}
                textAnchor={compactAxis ? 'start' : 'end'}
                fontSize={compactAxis ? 9 : 9.5}
                className={AXIS_TEXT_CLS}
              >
                {yMin}%
              </text>
            </>
          )}
          {!hasSpo2Val && hasBdiVal && compactAxis && (
            <>
              <text
                x={padL + 2}
                y={h - padB - plotH * 0.45 + 3}
                textAnchor="start"
                fontSize={9}
                className={AXIS_TEXT_CLS}
              >
                {Math.round(bdiMax)}
              </text>
              <text
                x={padL + 2}
                y={h - padB - 3}
                textAnchor="start"
                fontSize={9}
                className={AXIS_TEXT_CLS}
              >
                0
              </text>
            </>
          )}
          {hasBdiVal && !compactAxis && (
            <>
              <text
                x={width - padR + 6}
                y={h - padB - plotH * 0.45 + 3}
                textAnchor="start"
                fontSize={9}
                className={AXIS_TEXT_CLS}
              >
                {Math.round(bdiMax)}
              </text>
              <text
                x={width - padR + 6}
                y={h - padB}
                textAnchor="start"
                fontSize={9}
                className={AXIS_TEXT_CLS}
              >
                0
              </text>
            </>
          )}
          <line x1={padL} x2={width - padR} y1={padT} y2={padT} strokeWidth={1} className={GRID_STROKE_CLS} />
          <line x1={padL} x2={width - padR} y1={h - padB} y2={h - padB} strokeWidth={1} className={GRID_STROKE_CLS} />
          {hasSpo2Val && ref95Y >= padT && ref95Y <= h - padB && (
            <line
              x1={padL}
              x2={width - padR}
              y1={ref95Y}
              y2={ref95Y}
              stroke={REFERENCE}
              strokeOpacity={0.55}
              strokeWidth={1}
              strokeDasharray="4 3"
            />
          )}
          {renderCrosshair(padT - 2, h - padB + 2)}

          {/* Subtle bottom bars for nightly breathing disturbance index (unitless 0–100) */}
          {hasBdiVal &&
            timeline.map((d, i) => {
              if (d.bdi == null || d.bdi <= 0) return null
              const bh = toBdiH(d.bdi)
              const isHi = i === safeHoverIdx
              const barX = Math.max(padL, Math.min(width - padR - barW, toX(i) - barW / 2))
              return (
                <rect
                  key={`bdi-${d.date}`}
                  x={barX}
                  y={h - padB - bh}
                  width={barW}
                  height={bh}
                  rx={1.5}
                  fill={MUTED}
                  fillOpacity={isHi ? 0.9 : 0.42}
                />
              )
            })}

          {/* Daily SpO2 dots + 7-day rolling mean */}
          {hasSpo2Val &&
            timeline.map((d, i) => {
              if (d.spo2 == null) return null
              const isHi = i === safeHoverIdx
              const isSingle = nonNullSpo2.length === 1
              return (
                <circle
                  key={`spo2-${d.date}`}
                  cx={toX(i)}
                  cy={toSpo2Y(d.spo2)}
                  r={isHi ? 3.5 : isSingle ? 2.8 : 2}
                  fill={PALETTE[1]}
                  fillOpacity={isHi || isSingle ? 1 : 0.34}
                />
              )
            })}
          {nonNullSpo2.length >= 2 && (spo2Path || spo2FallbackPath) && (
            <path
              d={spo2Path || spo2FallbackPath}
              fill="none"
              stroke={PALETTE[1]}
              strokeWidth={2}
              strokeLinecap="round"
              strokeLinejoin="round"
            />
          )}
          {safeHoverIdx != null && nonNullSpo2.length >= 2 && hovered?.spo2Ma != null && (
            <circle
              cx={toX(safeHoverIdx)}
              cy={toSpo2Y(hovered.spo2Ma)}
              r={3.5}
              fill={PALETTE[1]}
              strokeWidth={1.6}
              className="stroke-white dark:stroke-black"
            />
          )}
          {showAxis && renderXAxis(h)}
        </svg>
      </Band>
    )
  }

  // ── 3b. VO2 MAX (Longitudinal cardio fitness trajectory, same-method only) ─
  const vo2MaxBand = () => {
    const latest = vo2?.latest ?? null
    if (!latest || isVo2OutOfDate(vo2)) return null
    // Never pull stale all-time readings (>365d) onto the live biometrics card.
    // Keep strictly same-method points before deciding whether the window holds
    // enough points (HUD-489 + HUD-503: never mix Oura & Watch models).
    const sameWindow = (vo2?.data ?? []).filter((p) => p.method === latest.method)
    const sameRecent = (vo2?.all_time_data ?? []).filter(
      (p) => p.method === latest.method && (daysSince(p.day) ?? Infinity) <= 365,
    )
    const pts = sameWindow.length >= 2 ? sameWindow : sameRecent.length ? sameRecent : sameWindow
    const series = pts.length ? pts : [latest]
    const nPts = series.length
    const safeVIdx = vo2HoverIdx != null && vo2HoverIdx >= 0 && vo2HoverIdx < nPts ? vo2HoverIdx : null
    const vHovered = safeVIdx != null ? series[safeVIdx] : null
    const includeYear = vo2SeriesNeedsYear(series.map((p) => p.day))

    const knownSex = normalizeBioSex(vo2?.sex)
    const peerMedian =
      vo2?.age_years != null && knownSex ? Math.round(referenceVo2Median(vo2.age_years, knownSex) * 10) / 10 : null
    const tier = shortVo2Tier(latest.value, vo2?.age_years, vo2?.sex)
    const vDelta =
      nPts >= 2 ? Math.round((series[nPts - 1].value - series[0].value) * 10) / 10 : (vo2?.delta ?? null)
    const sourceLabel = vo2SourceName(latest.source, latest.method)

    const [yMin, yMax] = bandDomain(
      [...series.map((p) => p.value), ...(peerMedian != null ? [peerMedian] : [])],
      2,
    )
    const h = 88
    const padT = 8
    const padB = 20
    const plotW = width - padL - padR
    const epochs = series.map((p) => vo2DayEpoch(p.day))
    const validEpochs = epochs.filter((e): e is number => e != null)
    const minEpoch = validEpochs.length ? Math.min(...validEpochs) : null
    const maxEpoch = validEpochs.length ? Math.max(...validEpochs) : null
    const epochSpan = minEpoch != null && maxEpoch != null ? maxEpoch - minEpoch : 0
    const vToX = (i: number) => {
      if (nPts <= 1) return padL + plotW / 2
      const ep = epochs[i]
      if (ep != null && minEpoch != null && epochSpan > 0) {
        return padL + ((ep - minEpoch) / epochSpan) * plotW
      }
      return padL + (i / (nPts - 1)) * plotW
    }
    const pointXs = series.map((_, i) => vToX(i))
    const vToY = (v: number) => padT + ((yMax - v) / (yMax - yMin || 1)) * (h - padT - padB)
    const linePath = nPts >= 2 ? buildLinePath(series.map((p) => p.value), vToX, vToY) : ''
    const isGood = tier?.tone === 'good' || (vDelta != null && vDelta >= 0.5)
    const lineStroke = isGood ? GOOD : undefined
    const lineStrokeCls = isGood ? '' : INK_STROKE_CLS
    const dotFill = isGood ? GOOD : undefined
    const dotFillCls = isGood ? '' : INK_FILL_CLS

    const handleVo2Pointer = (e: React.PointerEvent<SVGSVGElement>) => {
      const idx = nearestPointIndex(e.clientX, e.currentTarget.getBoundingClientRect(), width, pointXs)
      if (idx != null) setVo2HoverIdx(idx)
    }

    return (
      <Band
        title="VO2 Max"
        to={vo2To ?? undefined}
        height="h-[88px]"
        meta={
          vHovered ? (
            <span className="tabular-nums">
              <span className="font-medium text-neutral-900 dark:text-white">
                {formatVo2AxisDay(vHovered.day, includeYear)}
              </span>
              {' · '}
              <strong className="font-semibold text-neutral-900 dark:text-white">{vHovered.value.toFixed(1)}</strong> mL/kg/min
            </span>
          ) : (
            <span className="tabular-nums">
              <strong className="font-semibold text-neutral-900 dark:text-white">{latest.value.toFixed(1)}</strong> mL/kg/min
              {vDelta != null && Math.abs(vDelta) >= 0.1 && (
                <span className={vDelta > 0 ? ' text-green-600 dark:text-green-400' : ' text-red-600 dark:text-red-400'}>
                  {' · '}{vDelta > 0 ? '+' : '−'}{Math.abs(vDelta).toFixed(1)}
                </span>
              )}
              {tier && ` · ${tier.label}`}
              {` · ${sourceLabel} · ${formatVo2AxisDay(latest.day, includeYear)}`}
            </span>
          )
        }
      >
        <svg
          width="100%"
          height={h}
          viewBox={`0 0 ${width} ${h}`}
          role="img"
          aria-label="VO2 max longitudinal trend"
          className="block select-none touch-pan-y cursor-crosshair"
          onPointerMove={handleVo2Pointer}
          onPointerLeave={() => setVo2HoverIdx(null)}
        >
          <text
            x={compactAxis ? padL + 2 : padL - 6}
            y={compactAxis ? padT + 9 : padT + 4}
            textAnchor={compactAxis ? 'start' : 'end'}
            fontSize={compactAxis ? 9 : 9.5}
            className={AXIS_TEXT_CLS}
          >
            {Math.round(yMax)}
          </text>
          <text
            x={compactAxis ? padL + 2 : padL - 6}
            y={compactAxis ? h - padB - 3 : h - padB}
            textAnchor={compactAxis ? 'start' : 'end'}
            fontSize={compactAxis ? 9 : 9.5}
            className={AXIS_TEXT_CLS}
          >
            {Math.round(yMin)}
          </text>
          <line x1={padL} x2={width - padR} y1={padT} y2={padT} strokeWidth={1} className={GRID_STROKE_CLS} />
          <line x1={padL} x2={width - padR} y1={h - padB} y2={h - padB} strokeWidth={1} className={GRID_STROKE_CLS} />

          {peerMedian != null && (
            <>
              <line
                x1={padL}
                x2={width - padR}
                y1={vToY(peerMedian)}
                y2={vToY(peerMedian)}
                stroke={REFERENCE}
                strokeOpacity={0.55}
                strokeWidth={1}
                strokeDasharray="4 3"
              />
              <text
                x={width - padR - 2}
                y={Math.max(padT + 9, vToY(peerMedian) - 3)}
                textAnchor="end"
                fontSize={8.5}
                className={AXIS_TEXT_CLS}
              >
                avg {Math.round(peerMedian)}
              </text>
            </>
          )}

          {safeVIdx != null && (
            <line
              x1={vToX(safeVIdx)}
              x2={vToX(safeVIdx)}
              y1={padT - 2}
              y2={h - padB + 2}
              strokeWidth={1}
              strokeDasharray="2 2"
              className={CROSSHAIR_CLS}
            />
          )}

          {linePath && (
            <path
              d={linePath}
              fill="none"
              stroke={lineStroke}
              strokeWidth={2}
              strokeLinecap="round"
              strokeLinejoin="round"
              className={lineStrokeCls}
            />
          )}

          {series.map((p, i) => {
            const isHi = i === safeVIdx
            const isLast = i === nPts - 1
            return (
              <circle
                key={`${p.day}-${i}`}
                cx={vToX(i)}
                cy={vToY(p.value)}
                r={isHi ? 3.8 : isLast ? 3.2 : 2}
                fill={dotFill}
                fillOpacity={isHi || isLast ? 1 : 0.45}
                strokeWidth={isHi || isLast ? 1.5 : 0}
                className={`${dotFillCls}${isHi || isLast ? ' stroke-white dark:stroke-black' : ''}`}
              />
            )
          })}

          {/* Span date labels (VO2 max updates over weeks/months, not daily) */}
          <text
            x={nPts === 1 ? vToX(0) : padL}
            y={h - 4}
            textAnchor={nPts === 1 ? 'middle' : 'start'}
            fontSize={9.5}
            className={AXIS_TEXT_CLS}
          >
            {formatVo2AxisDay(series[0].day, includeYear)}
          </text>
          {nPts >= 2 && (
            <text x={width - padR} y={h - 4} textAnchor="end" fontSize={9.5} className={AXIS_TEXT_CLS}>
              {formatVo2AxisDay(series[nPts - 1].day, includeYear)}
            </text>
          )}
        </svg>
      </Band>
    )
  }

  return (
    <div ref={containerRef} className="divide-y divide-neutral-100 dark:divide-neutral-800" data-calm-panel="biometrics">
      {hasCoreOura && scoresBand()}
      {hasCoreOura && trendBand('Resting HR', 'rhr', 'rhrMa', 'bpm', rhrTo, false)}
      {hasCoreOura && trendBand('HRV', 'hrv', 'hrvMa', 'ms', hrvTo, lastBand === 'hrv')}
      {hasSpo2 && spo2Band(lastBand === 'spo2')}
      {vo2?.latest && !isVo2OutOfDate(vo2) && vo2MaxBand()}
      {hasBody && bodyCompositionBand()}
      {children}
    </div>
  )
}
