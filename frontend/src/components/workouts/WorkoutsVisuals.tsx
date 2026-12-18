import { useRef, useState } from 'react'
import { formatDay } from '../../lib/datetime'
import { formatLift, roundHalf, toLift, type LiftingUnit } from '../../lib/units'
import type { BriefLift } from '../../hooks/useFitnessBrief'
import type { Vo2MaxReading } from '../../hooks/useOura'
import type { AgingProjection, BriefTone, Zone2WeekBar } from '../../lib/workoutsBrief'
import { buildLinePath, useMeasuredWidth } from '../charts/calmPanelKit'
import { GOOD, REFERENCE } from '../charts/colors'
import {
  formatVo2AxisDay,
  nearestPointIndex,
  normalizeBioSex,
  referenceVo2Median,
  vo2DayEpoch,
  vo2SeriesNeedsYear,
} from '../../lib/vo2Max'

/**
 * Feather-light monochrome inline sparkline (88×22) matching LabsVisuals.tsx.
 * Borderless, 1.15px neutral stroke, 2.2px endpoint dot colored only when a
 * semantic progression/decline tone is earned.
 */
export function InlineFitnessSpark({
  points,
  tone = 'neutral',
  width = 88,
  height = 22,
}: {
  points: number[]
  tone?: BriefTone
  width?: number
  height?: number
}) {
  const vals = points.filter((v) => Number.isFinite(v))
  if (vals.length < 2) return null

  const lo = Math.min(...vals)
  const hi = Math.max(...vals)
  const span = hi - lo || Math.abs(hi) * 0.15 || 1
  const yMin = lo - span * 0.2
  const yMax = hi + span * 0.2
  const padX = 4
  const padY = 3.5

  const toX = (i: number) => padX + (i / (vals.length - 1)) * (width - padX * 2)
  const toY = (v: number) => padY + ((yMax - v) / (yMax - yMin || 1)) * (height - padY * 2)
  const coords = vals.map((v, i) => ({ x: toX(i), y: toY(v) }))
  const pathD = coords.map((c, i) => `${i === 0 ? 'M' : 'L'}${c.x.toFixed(1)},${c.y.toFixed(1)}`).join(' ')
  const last = coords[coords.length - 1]
  const dotCls =
    tone === 'good'
      ? 'fill-green-600 dark:fill-green-400'
      : tone === 'bad'
        ? 'fill-red-600 dark:fill-red-400'
        : 'fill-neutral-700 dark:fill-neutral-300'

  return (
    <svg
      width={width}
      height={height}
      viewBox={`0 0 ${width} ${height}`}
      aria-hidden="true"
      className="block shrink-0"
    >
      <rect
        x={2}
        y={padY}
        width={width - 4}
        height={height - padY * 2}
        rx={2}
        className="fill-neutral-900/[0.04] dark:fill-neutral-50/[0.05]"
      />
      <path
        d={pathD}
        fill="none"
        className="stroke-neutral-500 dark:stroke-neutral-400"
        strokeWidth={1.15}
        strokeLinecap="round"
        strokeLinejoin="round"
      />
      <circle cx={last.x} cy={last.y} r={2.2} className={dotCls} />
    </svg>
  )
}

/**
 * Calm monochrome SVG trend chart for key lifts (Strength Charts grid & Lift drawer).
 */
export function CalmLiftChart({
  lift,
  lu,
  compact = false,
}: {
  lift: BriefLift
  lu: LiftingUnit
  compact?: boolean
}) {
  const pts = lift.points.filter((p) => Number.isFinite(p.e1rm_kg))
  if (pts.length < 2) {
    const only = pts[0]
    return (
      <div
        className={`rounded-xl border border-neutral-200/70 dark:border-neutral-800/80 bg-neutral-100/50 dark:bg-neutral-950 ${
          compact ? 'px-3 py-2.5' : 'px-4 py-3.5 mt-5'
        }`}
      >
        <div className="flex items-center justify-between gap-3 text-[11px] text-neutral-500 dark:text-neutral-400">
          <span>
            {only
              ? `Single logged session · ${formatDay(only.date, { month: 'short', day: 'numeric', year: 'numeric' })}`
              : 'No weighted sets logged'}
          </span>
          {only && <span className="tabular-nums">{formatLift(only.e1rm_kg, lu)}</span>}
        </div>
      </div>
    )
  }

  const W = compact ? 360 : 520
  const H = compact ? 116 : 164
  const mL = compact ? 28 : 38
  const mR = 8
  const mT = 20
  const mB = 24
  const plotW = W - mL - mR
  const plotH = H - mT - mB
  const padX = compact ? 10 : 16

  const vals = pts.map((p) => roundHalf(toLift(p.e1rm_kg, lu), 1))
  const lo = Math.min(...vals)
  const hi = Math.max(...vals)
  const pad = (hi - lo) * 0.28 || Math.abs(hi) * 0.1 || 2
  const yMin = lo >= 0 ? Math.max(0, lo - pad) : lo - pad
  const yMax = hi + pad

  const toX = (i: number) => mL + padX + (i / (pts.length - 1)) * (plotW - padX * 2)
  const toY = (v: number) => mT + ((yMax - v) / (yMax - yMin || 1)) * plotH

  const coords = pts.map((p, i) => ({
    ...p,
    val: vals[i],
    x: toX(i),
    y: toY(vals[i]),
  }))
  const pathD = coords.map((c, i) => `${i === 0 ? 'M' : 'L'}${c.x.toFixed(1)},${c.y.toFixed(1)}`).join(' ')
  const delta = lift.delta_90d_pct
  const lastToneCls =
    delta != null && delta >= 3.0
      ? 'fill-green-600 dark:fill-green-400'
      : delta != null && delta <= -3.0
        ? 'fill-red-600 dark:fill-red-400'
        : 'fill-neutral-900 dark:fill-neutral-100'

  return (
    <div
      className={`rounded-xl border border-neutral-200/70 dark:border-neutral-800/80 bg-neutral-100/50 dark:bg-neutral-950 ${
        compact ? 'px-2 pt-2.5 pb-1.5' : 'px-2.5 sm:px-4 pt-3.5 sm:pt-4 pb-2.5 mt-5'
      }`}
    >
      <svg
        viewBox={`0 0 ${W} ${H}`}
        role="img"
        aria-label={`${lift.display_name} estimated 1RM trend across ${pts.length} sessions`}
        className="w-full h-auto block overflow-visible"
      >
        {(Math.round(lo) === Math.round(hi) ? [lo] : [lo, hi]).map((tv, i) => (
          <g key={i}>
            <line
              x1={mL}
              x2={W - mR}
              y1={toY(tv)}
              y2={toY(tv)}
              strokeDasharray="3 3"
              className="stroke-neutral-200 dark:stroke-neutral-800"
            />
            <text
              x={mL - 7}
              y={toY(tv) + 3.5}
              textAnchor="end"
              fontSize={9.5}
              className="fill-neutral-400 dark:fill-neutral-500"
            >
              {Math.round(tv)}
            </text>
          </g>
        ))}

        <path
          d={pathD}
          fill="none"
          strokeWidth={compact ? 1.6 : 1.9}
          strokeLinecap="round"
          strokeLinejoin="round"
          className="stroke-neutral-900 dark:stroke-neutral-100"
        />

        {coords.map((c, idx) => {
          const isLast = idx === coords.length - 1
          const showVal = !compact || isLast || idx === 0
          const showDate = !compact
            ? idx === 0 || isLast || (coords.length <= 5 && idx % 2 === 0)
            : idx === 0 || isLast
          const labelY = c.y < mT + 14 ? c.y + 15 : c.y - 9
          return (
            <g key={`${c.date}-${idx}`}>
              <circle
                cx={c.x}
                cy={c.y}
                r={isLast ? (compact ? 3.5 : 4.2) : compact ? 2.2 : 2.6}
                strokeWidth={1.3}
                className={`${isLast ? lastToneCls : 'fill-neutral-900 dark:fill-neutral-100'} stroke-neutral-100 dark:stroke-neutral-950`}
              >
                <title>
                  {formatDay(c.date, { month: 'short', day: 'numeric', year: 'numeric' })}: {formatLift(c.e1rm_kg, lu)}
                </title>
              </circle>
              {showVal && (
                <text
                  x={c.x}
                  y={labelY}
                  textAnchor="middle"
                  fontSize={isLast ? 10.5 : 9.5}
                  fontWeight={isLast ? 600 : 400}
                  className={isLast ? lastToneCls : 'fill-neutral-700 dark:fill-neutral-300'}
                >
                  {Math.round(c.val)}
                </text>
              )}
              {showDate && (
                <text
                  x={c.x}
                  y={H - 5}
                  textAnchor="middle"
                  fontSize={9.5}
                  className="fill-neutral-500 dark:fill-neutral-400"
                >
                  {formatDay(c.date, { month: 'short', day: isLast ? 'numeric' : undefined })}
                </text>
              )}
            </g>
          )
        })}
      </svg>
    </div>
  )
}

/**
 * Calm aerobic capacity aging projection (current age → 90) comparing
 * maintained training vs. sedentary decline and the ~18 mL/kg/min independence floor.
 */
export function AgingProjectionChart({ projection }: { projection: AgingProjection }) {
  const W = 680
  const H = 205
  const mL = 44
  const mR = 122
  const mT = 18
  const mB = 28
  const plotW = W - mL - mR
  const plotH = H - mT - mB

  const minAge = projection.ages[0]
  const maxAge = projection.ages[projection.ages.length - 1]
  const allVals = [
    ...projection.yourPath,
    ...projection.untrainedPath,
    ...(projection.averagePeerPath ?? []),
    projection.independenceThreshold,
  ]
  const yMin = Math.min(12, Math.floor(Math.min(...allVals) - 4))
  const yMax = Math.max(52, Math.ceil(Math.max(...allVals) + 5))

  const toX = (age: number) => mL + ((age - minAge) / Math.max(1, maxAge - minAge)) * plotW
  const toY = (v: number) => mT + ((yMax - v) / Math.max(1, yMax - yMin)) * plotH
  const pathFor = (arr: number[]) =>
    arr.map((v, i) => `${i === 0 ? 'M' : 'L'}${toX(projection.ages[i]).toFixed(1)},${toY(v).toFixed(1)}`).join(' ')

  const threshY = toY(projection.independenceThreshold)
  const yourLast = projection.yourPath[projection.yourPath.length - 1]
  const untLast = projection.untrainedPath[projection.untrainedPath.length - 1]
  const peerLast = projection.averagePeerPath ? projection.averagePeerPath[projection.averagePeerPath.length - 1] : null

  // Collision-separate right-side endpoint labels so none overlap even at advanced ages.
  const endpointLabels: { key: 'your' | 'unt' | 'peer'; y: number }[] = [
    { key: 'your', y: toY(yourLast) },
    { key: 'unt', y: toY(untLast) },
  ]
  if (peerLast != null) endpointLabels.push({ key: 'peer', y: toY(peerLast) })
  endpointLabels.sort((a, b) => a.y - b.y)
  for (let i = 1; i < endpointLabels.length; i++) {
    if (endpointLabels[i].y - endpointLabels[i - 1].y < 13) {
      endpointLabels[i].y = endpointLabels[i - 1].y + 13
    }
  }
  const labelYMap = new Map(endpointLabels.map((e) => [e.key, e.y]))
  const yourLastY = labelYMap.get('your') ?? toY(yourLast)
  const untLastY = labelYMap.get('unt') ?? toY(untLast)
  const peerLastY = peerLast != null ? (labelYMap.get('peer') ?? toY(peerLast)) : null

  const ticks = [20, 30, 40, 50, 60].filter((t) => t > yMin && t < yMax)

  // Compact mobile SVG (340px wide, edge-to-edge plot with inset axis)
  const mW = 340
  const mH = 160
  const mmL = 20
  const mmR = 4
  const mmT = 16
  const mmB = 20
  const mPlotW = mW - mmL - mmR
  const mPlotH = mH - mmT - mmB
  const mToX = (age: number) => mmL + ((age - minAge) / Math.max(1, maxAge - minAge)) * mPlotW
  const mToY = (v: number) => mmT + ((yMax - v) / Math.max(1, yMax - yMin)) * mPlotH
  const mPathFor = (arr: number[]) =>
    arr.map((v, i) => `${i === 0 ? 'M' : 'L'}${mToX(projection.ages[i]).toFixed(1)},${mToY(v).toFixed(1)}`).join(' ')
  const mThreshY = mToY(projection.independenceThreshold)
  const mobileAges =
    projection.ages.length <= 4
      ? projection.ages
      : [projection.ages[0], projection.ages[Math.floor(projection.ages.length / 2)], projection.ages[projection.ages.length - 1]]

  return (
    <div className="rounded-xl border border-neutral-200/70 dark:border-neutral-800/80 bg-neutral-100/50 dark:bg-neutral-950 px-2 sm:px-4 pt-2.5 sm:pt-3.5 pb-2.5 sm:pb-2">
      {/* Mobile full-width chart + crisp legend strip */}
      <div className="sm:hidden space-y-2.5">
        <svg
          viewBox={`0 0 ${mW} ${mH}`}
          role="img"
          aria-label={`Projected VO2 max trajectory from age ${minAge} to ${maxAge}`}
          className="w-full h-auto block overflow-visible"
        >
          <rect
            x={mmL}
            y={mThreshY}
            width={mPlotW}
            height={Math.max(0, mH - mmB - mThreshY)}
            className="fill-neutral-900/[0.045] dark:fill-neutral-50/[0.06]"
          />
          <line
            x1={mmL}
            x2={mmL + mPlotW}
            y1={mThreshY}
            y2={mThreshY}
            strokeWidth={1}
            strokeDasharray="3 3"
            className="stroke-red-600/70 dark:stroke-red-400/70"
          />
          <text x={mmL + 5} y={mThreshY + 12} fontSize={9.5} className="fill-red-600 dark:fill-red-400">
            Independence floor (~18)
          </text>

          {ticks.map((v) => (
            <g key={v}>
              <line
                x1={mmL}
                x2={mmL + mPlotW}
                y1={mToY(v)}
                y2={mToY(v)}
                className="stroke-neutral-200/80 dark:stroke-neutral-800"
              />
              <text
                x={mmL - 5}
                y={mToY(v) + 3.5}
                textAnchor="end"
                fontSize={10}
                className="fill-neutral-400 dark:fill-neutral-500"
              >
                {v}
              </text>
            </g>
          ))}

          {mobileAges.map((age, idx) => (
            <text
              key={age}
              x={mToX(age)}
              y={mH - 5}
              textAnchor={idx === 0 ? 'start' : idx === mobileAges.length - 1 ? 'end' : 'middle'}
              fontSize={10}
              className="fill-neutral-500 dark:fill-neutral-400"
            >
              Age {age}
            </text>
          ))}

          {projection.averagePeerPath && (
            <path
              d={mPathFor(projection.averagePeerPath)}
              fill="none"
              strokeWidth={1.2}
              strokeDasharray="2 3"
              className="stroke-neutral-400/75 dark:stroke-neutral-600"
            />
          )}
          <path
            d={mPathFor(projection.untrainedPath)}
            fill="none"
            strokeWidth={1.3}
            strokeDasharray="4 3"
            className="stroke-neutral-500 dark:stroke-neutral-400"
          />
          <path
            d={mPathFor(projection.yourPath)}
            fill="none"
            strokeWidth={2.2}
            strokeLinecap="round"
            className="stroke-green-600 dark:stroke-green-400"
          />
          <circle
            cx={mToX(projection.currentAge)}
            cy={mToY(projection.currentVo2)}
            r={4}
            strokeWidth={1.4}
            className="fill-green-600 dark:fill-green-400 stroke-white dark:stroke-black"
          />
          <text
            x={mToX(projection.currentAge) + 7}
            y={Math.max(12, mToY(projection.currentVo2) - 7)}
            textAnchor="start"
            fontSize={11}
            fontWeight={600}
            className="fill-green-600 dark:fill-green-400"
          >
            {projection.vo2OutOfDate ? `${projection.currentVo2} (out of date)` : `Today ${projection.currentVo2}`}
          </text>
        </svg>
        <div className="flex items-center justify-between gap-2 flex-wrap pt-1 border-t border-neutral-200/70 dark:border-neutral-800/80 text-[10.5px] tabular-nums">
          <span className="font-semibold text-green-600 dark:text-green-400">
            Your pace {yourLast}
          </span>
          <span className="text-neutral-600 dark:text-neutral-400">
            Untrained {untLast}
          </span>
          {peerLast != null && (
            <span className="text-neutral-500 dark:text-neutral-500">
              Avg peer {peerLast}
            </span>
          )}
        </div>
      </div>

      {/* Desktop chart with inline right-side endpoint labels */}
      <svg
        viewBox={`0 0 ${W} ${H}`}
        role="img"
        aria-label={`Projected VO2 max trajectory from age ${minAge} to ${maxAge}`}
        className="hidden sm:block w-full h-auto overflow-visible"
      >
        <rect
          x={mL}
          y={threshY}
          width={plotW}
          height={Math.max(0, H - mB - threshY)}
          className="fill-neutral-900/[0.045] dark:fill-neutral-50/[0.06]"
        />
        <line
          x1={mL}
          x2={mL + plotW}
          y1={threshY}
          y2={threshY}
          strokeWidth={1}
          strokeDasharray="3 3"
          className="stroke-red-600/70 dark:stroke-red-400/70"
        />
        <text
          x={mL + 6}
          y={threshY + 13}
          fontSize={9.5}
          className="fill-red-600 dark:fill-red-400"
        >
          Independence floor (~18 mL/kg/min · stairs &amp; groceries)
        </text>

        {ticks.map((v) => (
          <g key={v}>
            <line
              x1={mL}
              x2={mL + plotW}
              y1={toY(v)}
              y2={toY(v)}
              className="stroke-neutral-200/80 dark:stroke-neutral-800"
            />
            <text
              x={mL - 8}
              y={toY(v) + 3.5}
              textAnchor="end"
              fontSize={9.5}
              className="fill-neutral-400 dark:fill-neutral-500"
            >
              {v}
            </text>
          </g>
        ))}

        {projection.ages.map((age) => (
          <text
            key={age}
            x={toX(age)}
            y={H - 7}
            textAnchor="middle"
            fontSize={10}
            className="fill-neutral-500 dark:fill-neutral-400"
          >
            Age {age}
          </text>
        ))}

        {projection.averagePeerPath && peerLast != null && peerLastY != null && (
          <>
            <path
              d={pathFor(projection.averagePeerPath)}
              fill="none"
              strokeWidth={1.2}
              strokeDasharray="2 3"
              className="stroke-neutral-400/70 dark:stroke-neutral-600"
            />
            <text x={mL + plotW + 8} y={peerLastY + 3} fontSize={9.5} className="fill-neutral-500 dark:fill-neutral-400">
              Avg peer ({peerLast})
            </text>
          </>
        )}

        <path
          d={pathFor(projection.untrainedPath)}
          fill="none"
          strokeWidth={1.3}
          strokeDasharray="4 3"
          className="stroke-neutral-500 dark:stroke-neutral-400"
        />
        <text x={mL + plotW + 8} y={untLastY + 3} fontSize={9.5} className="fill-neutral-500 dark:fill-neutral-400">
          If untrained ({untLast})
        </text>

        <path
          d={pathFor(projection.yourPath)}
          fill="none"
          strokeWidth={2.2}
          strokeLinecap="round"
          className="stroke-green-600 dark:stroke-green-400"
        />
        <circle
          cx={toX(projection.currentAge)}
          cy={toY(projection.currentVo2)}
          r={4.2}
          strokeWidth={1.5}
          className="fill-green-600 dark:fill-green-400 stroke-white dark:stroke-black"
        />
        <text
          x={toX(projection.currentAge) + 8}
          y={toY(projection.currentVo2) - 8}
          textAnchor="start"
          fontSize={10.5}
          fontWeight={600}
          className="fill-green-600 dark:fill-green-400"
        >
          {projection.vo2OutOfDate
            ? `${projection.vo2AsOf ? formatVo2AxisDay(projection.vo2AsOf, true) : 'Last'} · ${projection.currentVo2}`
            : `Today ${projection.currentVo2}`}
        </text>
        <text
          x={mL + plotW + 8}
          y={yourLastY + 3}
          fontSize={10}
          fontWeight={600}
          className="fill-green-600 dark:fill-green-400"
        >
          Your pace ({yourLast})
        </text>
      </svg>
    </div>
  )
}

/**
 * 12-week Zone 2 consistency bar chart with subtle green dot above weeks
 * containing vigorous Zone 4–5 minutes.
 */
export function Zone2WeeklyChart({
  weeks,
  goalMinutes,
}: {
  weeks: Zone2WeekBar[]
  goalMinutes: number
}) {
  if (!weeks.length) return null

  const W = 680
  const H = 138
  const mL = 36
  const mR = 12
  const mT = 18
  const mB = 24
  const plotW = W - mL - mR
  const plotH = H - mT - mB
  const safeGoal = Number.isFinite(goalMinutes) && goalMinutes > 0 ? goalMinutes : 150
  const maxVal = Math.max(
    safeGoal * 1.25,
    ...weeks.map((w) => (Number.isFinite(w.zone2Minutes) ? Math.max(0, w.zone2Minutes) : 0)),
    60,
  )
  const toY = (v: number) => mT + ((maxVal - v) / maxVal) * plotH
  const slotW = plotW / weeks.length
  const barW = Math.min(26, slotW * 0.56)

  const mW = 340
  const mH = 114
  const mmL = 22
  const mmR = 2
  const mmT = 14
  const mmB = 20
  const mPlotW = mW - mmL - mmR
  const mPlotH = mH - mmT - mmB
  const mToY = (v: number) => mmT + ((maxVal - v) / maxVal) * mPlotH
  const mSlotW = mPlotW / weeks.length
  const mBarW = Math.min(18, mSlotW * 0.62)
  const mobileTickIdx = new Set([0, Math.floor(weeks.length / 2), weeks.length - 1])

  return (
    <>
      <svg
        viewBox={`0 0 ${mW} ${mH}`}
        role="img"
        aria-label={`Weekly Zone 2 minutes across ${weeks.length} weeks against ${safeGoal} minute goal`}
        className="sm:hidden w-full h-auto block overflow-visible"
      >
        <line
          x1={mmL}
          x2={mW - mmR}
          y1={mToY(safeGoal)}
          y2={mToY(safeGoal)}
          strokeDasharray="3 3"
          strokeWidth={1}
          className="stroke-neutral-400 dark:stroke-neutral-600"
        />
        <text
          x={mmL - 5}
          y={mToY(safeGoal) + 3.5}
          textAnchor="end"
          fontSize={9.5}
          className="fill-neutral-500 dark:fill-neutral-400"
        >
          {safeGoal}
        </text>
        {weeks.map((wk, i) => {
          const cx = mmL + mSlotW * i + mSlotW / 2
          const mins = Number.isFinite(wk.zone2Minutes) ? Math.max(0, wk.zone2Minutes) : 0
          const top = mToY(mins)
          const h = Math.max(2, mH - mmB - top)
          const barY = Math.min(top, mH - mmB - h)
          return (
            <g key={`m-${wk.weekStart}`}>
              <rect
                x={cx - mBarW / 2}
                y={barY}
                width={mBarW}
                height={h}
                rx={2.5}
                className={
                  wk.goalMet
                    ? 'fill-neutral-900 dark:fill-neutral-100'
                    : 'fill-neutral-300 dark:fill-neutral-700'
                }
              />
              {wk.vigorousMinutes >= 5 && (
                <circle
                  cx={cx}
                  cy={Math.max(5, top - 5)}
                  r={2.2}
                  className="fill-green-600 dark:fill-green-400"
                />
              )}
              {mobileTickIdx.has(i) && (
                <text
                  x={cx}
                  y={mH - 5}
                  textAnchor={i === 0 ? 'start' : i === weeks.length - 1 ? 'end' : 'middle'}
                  fontSize={9.5}
                  className="fill-neutral-500 dark:fill-neutral-400"
                >
                  {formatDay(wk.weekStart, { month: 'short', day: 'numeric' })}
                </text>
              )}
            </g>
          )
        })}
      </svg>

      <svg
        viewBox={`0 0 ${W} ${H}`}
        role="img"
        aria-label={`Weekly Zone 2 minutes across ${weeks.length} weeks against ${safeGoal} minute goal`}
        className="hidden sm:block w-full h-auto overflow-visible"
      >
      <line
        x1={mL}
        x2={W - mR}
        y1={toY(safeGoal)}
        y2={toY(safeGoal)}
        strokeDasharray="3 3"
        strokeWidth={1}
        className="stroke-neutral-400 dark:stroke-neutral-600"
      />
      <text
        x={mL - 6}
        y={toY(safeGoal) + 3.5}
        textAnchor="end"
        fontSize={9.5}
        className="fill-neutral-500 dark:fill-neutral-400"
      >
        {safeGoal}
      </text>

      {weeks.map((wk, i) => {
        const cx = mL + slotW * i + slotW / 2
        const mins = Number.isFinite(wk.zone2Minutes) ? Math.max(0, wk.zone2Minutes) : 0
        const top = toY(mins)
        const h = Math.max(2, H - mB - top)
        const barY = Math.min(top, H - mB - h)
        const showLabel = i % 2 === 0 || i === weeks.length - 1
        return (
          <g key={wk.weekStart}>
            <rect
              x={cx - barW / 2}
              y={barY}
              width={barW}
              height={h}
              rx={3}
              className={
                wk.goalMet
                  ? 'fill-neutral-900 dark:fill-neutral-100'
                  : 'fill-neutral-300 dark:fill-neutral-700'
              }
            >
              <title>
                Week of {formatDay(wk.weekStart, { month: 'short', day: 'numeric' })}: {wk.zone2Minutes} min Zone 2+
                {wk.vigorousMinutes > 0 ? ` · ${wk.vigorousMinutes} min Zone 4–5` : ''}
              </title>
            </rect>
            {wk.vigorousMinutes >= 5 && (
              <circle
                cx={cx}
                cy={Math.max(6, top - 6)}
                r={2.4}
                className="fill-green-600 dark:fill-green-400"
              >
                <title>{wk.vigorousMinutes} min in Zone 4–5</title>
              </circle>
            )}
            {showLabel && (
              <text
                x={cx}
                y={H - 6}
                textAnchor="middle"
                fontSize={9}
                className="fill-neutral-500 dark:fill-neutral-400"
              >
                {formatDay(wk.weekStart, { month: 'short', day: 'numeric' })}
              </text>
            )}
          </g>
        )
      })}
      </svg>
    </>
  )
}

/**
 * Edge-to-edge longitudinal VO2 max trend chart shared by Biometrics (/oura)
 * and Workouts (Cardio & Aging). Plots strictly same-method readings (HUD-489)
 * against the age/sex FRIEND/ACSM peer median when available.
 */
export function Vo2MaxTrendChart({
  readings,
  ageYears,
  sex,
  height = 136,
}: {
  readings: Vo2MaxReading[]
  ageYears?: number | null
  sex?: string | null
  height?: number
}) {
  const containerRef = useRef<HTMLDivElement>(null)
  const width = useMeasuredWidth(containerRef, 640)
  const [hoverIdx, setHoverIdx] = useState<number | null>(null)

  const latest = readings.length ? readings[readings.length - 1] : null
  if (!latest) return null

  const sameMethod = readings.filter((r) => r.method === latest.method)
  const series = sameMethod.length ? sameMethod : [latest]
  const count = series.length
  const safeIdx = hoverIdx != null && hoverIdx >= 0 && hoverIdx < count ? hoverIdx : null
  const hovered = safeIdx != null ? series[safeIdx] : null
  const includeYear = vo2SeriesNeedsYear(series.map((p) => p.day))

  const knownSex = normalizeBioSex(sex)
  const peerMedian =
    ageYears != null && Number.isFinite(ageYears) && knownSex
      ? Math.round(referenceVo2Median(ageYears, knownSex) * 10) / 10
      : null

  const vals = [...series.map((p) => p.value), ...(peerMedian != null ? [peerMedian] : [])]
  const lo = Math.min(...vals)
  const hi = Math.max(...vals)
  const pad = Math.max(2, (hi - lo) * 0.2)
  const yMin = Math.floor(lo - pad)
  const yMax = Math.ceil(hi + pad)

  const compactAxis = width < 480
  const padL = compactAxis ? 2 : 34
  const padR = compactAxis ? 2 : 10
  const padT = 14
  const padB = 22
  const plotW = width - padL - padR
  const epochs = series.map((p) => vo2DayEpoch(p.day))
  const validEpochs = epochs.filter((e): e is number => e != null)
  const minEpoch = validEpochs.length ? Math.min(...validEpochs) : null
  const maxEpoch = validEpochs.length ? Math.max(...validEpochs) : null
  const epochSpan = minEpoch != null && maxEpoch != null ? maxEpoch - minEpoch : 0
  const toX = (i: number) => {
    if (count <= 1) return padL + plotW / 2
    const ep = epochs[i]
    if (ep != null && minEpoch != null && epochSpan > 0) {
      return padL + ((ep - minEpoch) / epochSpan) * plotW
    }
    return padL + (i / (count - 1)) * plotW
  }
  const pointXs = series.map((_, i) => toX(i))
  const toY = (v: number) => padT + ((yMax - v) / (yMax - yMin || 1)) * (height - padT - padB)
  const pathD = count >= 2 ? buildLinePath(series.map((p) => p.value), toX, toY) : ''
  const abovePeer = peerMedian != null && latest.value >= peerMedian * 1.12
  const strokeColor = abovePeer ? GOOD : undefined
  const strokeCls = abovePeer ? '' : 'stroke-neutral-900 dark:stroke-neutral-100'
  const fillCls = abovePeer ? '' : 'fill-neutral-900 dark:fill-neutral-100'

  const handlePointer = (e: React.PointerEvent<SVGSVGElement>) => {
    const idx = nearestPointIndex(e.clientX, e.currentTarget.getBoundingClientRect(), width, pointXs)
    if (idx != null) setHoverIdx(idx)
  }

  // Pick a midpoint tick near the visual center only when far enough from the edges.
  const midIdx = (() => {
    if (count < 3) return null
    const targetX = padL + plotW / 2
    let best = 1
    let bestDist = Math.abs(pointXs[1] - targetX)
    for (let i = 2; i < count - 1; i++) {
      const d = Math.abs(pointXs[i] - targetX)
      if (d < bestDist) {
        bestDist = d
        best = i
      }
    }
    const minGap = includeYear ? 112 : 56
    return pointXs[best] - padL >= minGap && width - padR - pointXs[best] >= minGap ? best : null
  })()

  return (
    <div ref={containerRef} className="w-full select-none">
      <div className="mb-1 flex items-baseline justify-between gap-2 text-[11px] tabular-nums text-neutral-500 dark:text-neutral-400">
        {hovered ? (
          <span>
            <strong className="font-semibold text-neutral-900 dark:text-white">
              {formatVo2AxisDay(hovered.day, includeYear)}
            </strong>
            {' · '}
            <strong className="font-semibold text-neutral-900 dark:text-white">{hovered.value.toFixed(1)}</strong> mL/kg/min
          </span>
        ) : (
          <span>
            {series.length} {series.length === 1 ? 'reading' : 'readings'} · {latest.method}
          </span>
        )}
        {peerMedian != null && (
          <span className="shrink-0">peer avg ~{peerMedian.toFixed(0)}</span>
        )}
      </div>
      <svg
        width="100%"
        height={height}
        viewBox={`0 0 ${width} ${height}`}
        role="img"
        aria-label="VO2 max trend over time"
        className="block touch-pan-y cursor-crosshair"
        onPointerMove={handlePointer}
        onPointerLeave={() => setHoverIdx(null)}
      >
        <text
          x={compactAxis ? padL + 2 : padL - 6}
          y={compactAxis ? padT + 9 : padT + 4}
          textAnchor={compactAxis ? 'start' : 'end'}
          fontSize={compactAxis ? 9 : 9.5}
          className="fill-neutral-400 dark:fill-neutral-500 tabular-nums"
        >
          {yMax}
        </text>
        <text
          x={compactAxis ? padL + 2 : padL - 6}
          y={compactAxis ? height - padB - 3 : height - padB}
          textAnchor={compactAxis ? 'start' : 'end'}
          fontSize={compactAxis ? 9 : 9.5}
          className="fill-neutral-400 dark:fill-neutral-500 tabular-nums"
        >
          {yMin}
        </text>
        <line
          x1={padL}
          x2={width - padR}
          y1={padT}
          y2={padT}
          strokeWidth={1}
          className="stroke-neutral-900/[0.08] dark:stroke-neutral-100/[0.10]"
        />
        <line
          x1={padL}
          x2={width - padR}
          y1={height - padB}
          y2={height - padB}
          strokeWidth={1}
          className="stroke-neutral-900/[0.08] dark:stroke-neutral-100/[0.10]"
        />

        {peerMedian != null && (
          <line
            x1={padL}
            x2={width - padR}
            y1={toY(peerMedian)}
            y2={toY(peerMedian)}
            stroke={REFERENCE}
            strokeOpacity={0.6}
            strokeWidth={1}
            strokeDasharray="4 3"
          />
        )}

        {safeIdx != null && (
          <line
            x1={toX(safeIdx)}
            x2={toX(safeIdx)}
            y1={padT - 2}
            y2={height - padB + 2}
            strokeWidth={1}
            strokeDasharray="2 2"
            className="stroke-neutral-900/30 dark:stroke-neutral-100/35"
          />
        )}

        {pathD && (
          <path
            d={pathD}
            fill="none"
            stroke={strokeColor}
            strokeWidth={2}
            strokeLinecap="round"
            strokeLinejoin="round"
            className={strokeCls}
          />
        )}

        {series.map((p, i) => {
          const isHi = i === safeIdx
          const isLast = i === count - 1
          return (
            <circle
              key={`${p.day}-${i}`}
              cx={toX(i)}
              cy={toY(p.value)}
              r={isHi ? 4.2 : isLast ? 3.5 : 2.3}
              fill={strokeColor}
              fillOpacity={isHi || isLast ? 1 : 0.5}
              strokeWidth={isHi || isLast ? 1.5 : 0}
              className={`${fillCls}${isHi || isLast ? ' stroke-white dark:stroke-black' : ''}`}
            />
          )
        })}

        <text
          x={count === 1 ? toX(0) : padL}
          y={height - 4}
          textAnchor={count === 1 ? 'middle' : 'start'}
          fontSize={9.5}
          className="fill-neutral-400 dark:fill-neutral-500 tabular-nums"
        >
          {formatVo2AxisDay(series[0].day, includeYear)}
        </text>
        {midIdx != null && (
          <text
            x={pointXs[midIdx]}
            y={height - 4}
            textAnchor="middle"
            fontSize={9.5}
            className="fill-neutral-400 dark:fill-neutral-500 tabular-nums"
          >
            {formatVo2AxisDay(series[midIdx].day, includeYear)}
          </text>
        )}
        {count >= 2 && (
          <text x={width - padR} y={height - 4} textAnchor="end" fontSize={9.5} className="fill-neutral-400 dark:fill-neutral-500 tabular-nums">
            {formatVo2AxisDay(series[count - 1].day, includeYear)}
          </text>
        )}
      </svg>
    </div>
  )
}
