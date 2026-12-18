import { useRef, useState, type MouseEvent, type ReactNode, type TouchEvent } from 'react'
import { Link } from 'react-router-dom'
import { fmtDay, weekOf } from '../charts/colors'
import { scrubDayIndex, useMeasuredWidth } from '../charts/calmPanelKit'
import { useUnits } from '../../hooks/useUnits'
import { volumeChart, volumeChartLabel, type LiftingUnit } from '../../lib/units'
import {
  hardSetsAvg,
  hardSetsMax,
  showHardSets,
  showStrength,
  showZone2,
  strengthMax,
  strengthMeta,
  strengthTip,
  type TrendRow,
} from './workoutsCardState'

/**
 * Calm, synced 12-week native SVG workout bands (Zone 2+ and Strength
 * Hard Sets / Tonnage) matching the Biometrics & Nutrition dashboard panels.
 *
 * Both bands measure exact CSS pixel width via ResizeObserver so text and bars
 * stay crisp at 1:1 on phones and desktops, share one vertical hover/touch
 * scrub index, and draw a single shared bottom date axis on the last band.
 */

const AXIS_H = 16
const PAD_T = 12
const PAD_B_NO_AXIS = 6
const PAD_B_AXIS = 20

export interface Zone2Meta {
  goal: number
  minBpm: number | null
  maxBpm: number | null
}

/** The goal's key: a short stretch of the dashed goal line. */
function GoalKey() {
  return (
    <svg width="12" height="6" viewBox="0 0 12 6" className="inline-block align-middle mr-1" aria-hidden="true">
      <line
        x1="0"
        y1="3"
        x2="12"
        y2="3"
        className="stroke-green-600 dark:stroke-green-400"
        strokeWidth="1.2"
        strokeDasharray="4 3"
      />
    </svg>
  )
}

/** Green when the week met the goal: the server's verdict, or the same
 *  comparison when it didn't send one. */
function met(d: TrendRow, goal: number): boolean {
  return d.z2met ?? (d.z2 != null && d.z2 >= goal)
}

function BandHeader({
  title,
  to,
  meta,
}: {
  title: string
  to?: string | null
  meta?: ReactNode
}) {
  return (
    <div className="mb-1 flex items-baseline justify-between gap-x-3 gap-y-0.5 flex-wrap">
      {to ? (
        <Link
          to={to}
          className="text-[10.5px] font-semibold uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400 hover:text-neutral-900 dark:hover:text-neutral-100 hover:underline focus-visible:underline active:opacity-60 py-1 -my-1"
        >
          {title}
        </Link>
      ) : (
        <span className="text-[10.5px] font-semibold uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
          {title}
        </span>
      )}
      {meta && (
        <span className="text-[10.5px] tabular-nums text-neutral-500 dark:text-neutral-400 text-right">
          {meta}
        </span>
      )}
    </div>
  )
}

function tickIndices(count: number, width: number): number[] {
  if (count <= 0) return []
  if (count <= 3) return Array.from({ length: count }, (_, i) => i)
  if (width < 420) return [0, Math.floor((count - 1) / 2), count - 1]
  const idxs = [0, 3, 6, 9, count - 1].filter((i) => i < count)
  return Array.from(new Set(idxs))
}

export interface WorkoutTrendBandsViewProps {
  rows: TrendRow[]
  /** Null when /home sent no zone 2 goal. */
  zone2: Zone2Meta | null
  lastStrengthDaysAgo: number | null | undefined
  liftingUnit: LiftingUnit
  /** Optional vigorous Zone 4–5 minutes keyed by week_start (YYYY-MM-DD). */
  vigorousByWeek?: Record<string, number>
  /** Strength bar metric: 'hard_sets' (when available) or 'tonnage'. */
  strengthMetric?: 'hard_sets' | 'tonnage'
  /** Link destinations for band titles; null renders plain titles. */
  zone2To?: string | null
  strengthTo?: string | null
}

export function WorkoutTrendBands(props: Omit<WorkoutTrendBandsViewProps, 'liftingUnit'>) {
  const lu = useUnits().lifting
  return <WorkoutTrendBandsView {...props} liftingUnit={lu} />
}

export function WorkoutTrendBandsView({
  rows,
  zone2,
  lastStrengthDaysAgo,
  liftingUnit: lu,
  vigorousByWeek,
  strengthMetric = 'tonnage',
  zone2To = '/oura#zone2',
  strengthTo = '/workouts',
}: WorkoutTrendBandsViewProps) {
  const containerRef = useRef<HTMLDivElement>(null)
  const width = useMeasuredWidth(containerRef, 720)
  const [activeIdx, setActiveIdx] = useState<number | null>(null)

  const drawZone2 = zone2 != null && showZone2(rows)
  const drawStrength = showStrength(rows)
  if (!drawZone2 && !drawStrength) return null

  const useHardSets = strengthMetric === 'hard_sets' && showHardSets(rows)
  const count = rows.length
  const compactAxis = width < 480
  const padL = compactAxis ? 2 : 36
  const padR = compactAxis ? 2 : 8
  const plotW = Math.max(1, width - padL - padR)
  const slotW = count > 0 ? plotW / count : plotW
  const barW = Math.max(6, Math.min(24, slotW * 0.46))
  const toX = (i: number) => padL + i * slotW + slotW / 2

  const handleMouse = (e: MouseEvent<SVGSVGElement>) => {
    const idx = scrubDayIndex(e.clientX, e.currentTarget.getBoundingClientRect(), padL, padR, width, count, true)
    if (idx != null) setActiveIdx(idx)
  }
  const handleTouch = (e: TouchEvent<SVGSVGElement>) => {
    const t = e.touches[0]
    if (!t) return
    const idx = scrubDayIndex(t.clientX, e.currentTarget.getBoundingClientRect(), padL, padR, width, count, true)
    if (idx != null) setActiveIdx(idx)
  }

  const hovered = activeIdx != null && activeIdx >= 0 && activeIdx < count ? rows[activeIdx] : null
  const xTicks = tickIndices(count, width)

  // Zone 2+ scale & summary
  const z2Goal = zone2?.goal ?? 150
  const z2Peak = Math.max(z2Goal * 1.18, ...rows.map((r) => r.z2 ?? 0))
  const z2HitCount = zone2 ? rows.filter((r) => met(r, zone2.goal)).length : 0
  const hasVigorous = Boolean(
    vigorousByWeek && rows.some((r) => (vigorousByWeek[r.date] ?? 0) >= 5),
  )

  // Strength scale & summary
  const strPeak = useHardSets ? hardSetsMax(rows) * 1.15 : strengthMax(rows) * 1.12
  const avgSets = useHardSets ? hardSetsAvg(rows) : null

  const renderAxis = (svgH: number) =>
    xTicks.map((idx, n) => (
      <text
        key={rows[idx].date}
        x={toX(idx)}
        y={svgH - 4}
        textAnchor={
          xTicks.length === 1 ? 'middle' : n === 0 ? 'start' : n === xTicks.length - 1 ? 'end' : 'middle'
        }
        fontSize={9.5}
        className="fill-neutral-400 dark:fill-neutral-500"
      >
        {fmtDay(rows[idx].date)}
      </text>
    ))

  const tonnagePeakVal = volumeChart(strengthMax(rows), lu)
  const tonnagePeakSuffix = volumeChartLabel(lu) === 't' ? 't' : 'k'
  const tonnagePeakText = `${tonnagePeakVal >= 10 ? Math.round(tonnagePeakVal) : tonnagePeakVal.toFixed(1)}${tonnagePeakSuffix}`

  const z2H = drawStrength ? 70 : 70 + AXIS_H - 2
  const z2BaseY = z2H - (drawStrength ? PAD_B_NO_AXIS : PAD_B_AXIS)
  const z2ToY = (v: number) => PAD_T + ((z2Peak - Math.max(0, v)) / Math.max(1, z2Peak)) * (z2BaseY - PAD_T)

  const strH = 70 + AXIS_H - 2
  const strBaseY = strH - PAD_B_AXIS
  const strToY = (v: number) => PAD_T + ((strPeak - Math.max(0, v)) / Math.max(1, strPeak)) * (strBaseY - PAD_T)

  const hoveredVig = hovered && vigorousByWeek ? vigorousByWeek[hovered.date] ?? 0 : 0

  return (
    <div
      ref={containerRef}
      onMouseLeave={() => setActiveIdx(null)}
      className="mt-3 divide-y divide-neutral-100 dark:divide-neutral-800 select-none"
    >
      {drawZone2 && zone2 && (
        <div className="pt-2.5 first:pt-0 pb-1">
          <BandHeader
            title="Zone 2+"
            to={zone2To}
            meta={
              hovered ? (
                <>
                  <span className="font-semibold text-neutral-900 dark:text-white">{weekOf(hovered.date)}</span>
                  {hovered.z2 != null ? (
                    <>
                      {' · '}
                      <span className={met(hovered, zone2.goal) ? 'text-green-600 dark:text-green-400 font-medium' : 'text-neutral-700 dark:text-neutral-200'}>
                        {hovered.z2} min in zone 2+
                      </span>
                      {' · '}
                      {Math.round((100 * hovered.z2) / zone2.goal)}% of {zone2.goal} min
                      {zone2.minBpm != null && ` · ${zone2.minBpm}+ bpm`}
                      {hoveredVig >= 5 && (
                        <span className="text-green-600 dark:text-green-400"> · +{hoveredVig}m Z4–5</span>
                      )}
                    </>
                  ) : (
                    ' · No Zone 2+ data'
                  )}
                  {hovered.current && ' · so far'}
                </>
              ) : (
                <>
                  <GoalKey />
                  {zone2.goal} min goal · {z2HitCount}/{count} wks hit
                  {hasVigorous && (
                    <>
                      {' · '}
                      <span className="inline-flex items-center gap-1">
                        <span className="inline-block h-1.5 w-1.5 rounded-full bg-green-600 dark:bg-green-400" />
                        Zone 4–5
                      </span>
                    </>
                  )}
                </>
              )
            }
          />
          <svg
            width={width}
            height={z2H}
            viewBox={`0 0 ${width} ${z2H}`}
            role="img"
            aria-label={`Weekly Zone 2+ minutes across ${count} weeks against ${zone2.goal} minute goal`}
            onMouseMove={handleMouse}
            onTouchStart={handleTouch}
            onTouchMove={handleTouch}
            className="block w-full cursor-crosshair touch-pan-y overflow-visible"
          >
            <line
              x1={padL}
              x2={width - padR}
              y1={z2BaseY}
              y2={z2BaseY}
              className="stroke-neutral-100 dark:stroke-neutral-800"
              strokeWidth={1}
            />
            <line
              x1={padL}
              x2={width - padR}
              y1={z2ToY(zone2.goal)}
              y2={z2ToY(zone2.goal)}
              className="stroke-green-600/80 dark:stroke-green-400/80"
              strokeWidth={1.1}
              strokeDasharray="4 3"
            />
            <text
              x={compactAxis ? padL + 2 : padL - 6}
              y={compactAxis ? Math.max(PAD_T + 8, z2ToY(zone2.goal) - 3) : z2ToY(zone2.goal) + 3}
              textAnchor={compactAxis ? 'start' : 'end'}
              fontSize={compactAxis ? 9 : 9.5}
              className="fill-neutral-400 dark:fill-neutral-500"
            >
              {zone2.goal}m
            </text>
            {activeIdx != null && (
              <line
                x1={toX(activeIdx)}
                x2={toX(activeIdx)}
                y1={PAD_T - 4}
                y2={z2BaseY + 2}
                className="stroke-neutral-300 dark:stroke-neutral-700"
                strokeWidth={1}
                strokeDasharray="2 2"
              />
            )}
            {rows.map((d, i) => {
              const cx = toX(i)
              const val = d.z2 ?? 0
              const top = z2ToY(val)
              const bh = val > 0 ? Math.max(3, z2BaseY - top) : 2
              const y = z2BaseY - bh
              const hit = d.z2 != null && met(d, zone2.goal)
              const op = activeIdx == null ? (val > 0 ? (hit ? 0.9 : 0.82) : 0.35) : activeIdx === i ? 1 : 0.35
              const fillCls =
                val === 0
                  ? 'fill-neutral-300 dark:fill-neutral-700'
                  : hit
                    ? 'fill-green-600 dark:fill-green-400'
                    : d.current
                      ? 'fill-neutral-600 dark:fill-neutral-400'
                      : 'fill-neutral-900 dark:fill-neutral-100'
              const vig = vigorousByWeek?.[d.date] ?? 0
              return (
                <g key={d.date}>
                  <rect
                    x={cx - barW / 2}
                    y={y}
                    width={barW}
                    height={bh}
                    rx={val > 0 ? 3 : 1}
                    fillOpacity={op}
                    className={fillCls}
                  />
                  {vig >= 5 && (
                    <circle
                      cx={cx}
                      cy={Math.max(4, y - 5)}
                      r={2.5}
                      fillOpacity={activeIdx == null || activeIdx === i ? 1 : 0.35}
                      className="fill-green-600 dark:fill-green-400"
                    />
                  )}
                </g>
              )
            })}
            {!drawStrength && renderAxis(z2H)}
          </svg>
        </div>
      )}

      {drawStrength && (
        <div className="pt-2.5 first:pt-0">
          <BandHeader
            title={useHardSets ? 'Hard Sets' : 'Strength'}
            to={strengthTo}
            meta={
              hovered ? (
                <>
                  <span className="font-semibold text-neutral-900 dark:text-white">{weekOf(hovered.date)}</span>
                  {' · '}
                  <span className="text-neutral-700 dark:text-neutral-200">{strengthTip(hovered, lu)}</span>
                </>
              ) : useHardSets && avgSets != null ? (
                <>
                  avg {avgSets} hard sets / wk
                  {lastStrengthDaysAgo != null && lastStrengthDaysAgo >= 0
                    ? ` · last ${lastStrengthDaysAgo === 0 ? 'today' : lastStrengthDaysAgo === 1 ? 'yesterday' : `${lastStrengthDaysAgo}d ago`}`
                    : ''}
                </>
              ) : (
                strengthMeta(lastStrengthDaysAgo, lu)
              )
            }
          />
          <svg
            width={width}
            height={strH}
            viewBox={`0 0 ${width} ${strH}`}
            role="img"
            aria-label={useHardSets ? `Weekly hard sets across ${count} weeks` : `Weekly strength volume across ${count} weeks`}
            onMouseMove={handleMouse}
            onTouchStart={handleTouch}
            onTouchMove={handleTouch}
            className="block w-full cursor-crosshair touch-pan-y overflow-visible"
          >
            <line
              x1={padL}
              x2={width - padR}
              y1={strBaseY}
              y2={strBaseY}
              className="stroke-neutral-100 dark:stroke-neutral-800"
              strokeWidth={1}
            />
            <text
              x={compactAxis ? padL + 2 : padL - 6}
              y={compactAxis ? PAD_T + 8 : PAD_T + 4}
              textAnchor={compactAxis ? 'start' : 'end'}
              fontSize={compactAxis ? 9 : 9.5}
              className="fill-neutral-400 dark:fill-neutral-500"
            >
              {useHardSets ? Math.round(hardSetsMax(rows)) : tonnagePeakText}
            </text>
            {activeIdx != null && (
              <line
                x1={toX(activeIdx)}
                x2={toX(activeIdx)}
                y1={PAD_T - 4}
                y2={strBaseY + 2}
                className="stroke-neutral-300 dark:stroke-neutral-700"
                strokeWidth={1}
                strokeDasharray="2 2"
              />
            )}
            {rows.map((d, i) => {
              const cx = toX(i)
              const val = useHardSets ? d.hardSets : d.tonnage
              const hasValue = val != null && val > 0
              const isStub = !hasValue && d.sessions > 0
              if (!hasValue && !isStub) return null
              const bh = hasValue ? Math.max(3, strBaseY - strToY(val)) : 2.5
              const y = strBaseY - bh
              const op = activeIdx == null ? (isStub ? 0.5 : 0.85) : activeIdx === i ? 1 : 0.35
              const fillCls = isStub
                ? 'fill-neutral-400 dark:fill-neutral-600'
                : d.current
                  ? 'fill-neutral-600 dark:fill-neutral-400'
                  : 'fill-neutral-900 dark:fill-neutral-100'
              return (
                <rect
                  key={d.date}
                  x={cx - barW / 2}
                  y={y}
                  width={barW}
                  height={bh}
                  rx={isStub ? 1 : 3}
                  fillOpacity={op}
                  className={fillCls}
                />
              )
            })}
            {renderAxis(strH)}
          </svg>
        </div>
      )}
    </div>
  )
}
