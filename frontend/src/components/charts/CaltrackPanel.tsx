import { useMemo, useRef, useState } from 'react'
import { Band, Swatch } from './panelPrimitives'
import {
  median,
  fmtDay,
  GOOD,
  BAD,
  MACRO_COLORS,
} from './colors'
import { dateTickIndices, scrubDayIndex, useMeasuredWidth } from './calmPanelKit'
import type { CalorieBalanceDay } from '../../hooks/useFood'
import { balanceToday } from '../../lib/balanceMath'
import {
  buildSegmentedLinePath,
  computeNutritionMovingAverage,
  latestMovingAverage,
} from '../../lib/nutritionMovingAvg'

const KCAL_PER_G = { protein: 4, carbs: 4, fat: 9 }

// ±100 kcal around maintenance/target reads as neutral maintenance rather than
// lighting up bright red or green for normal day-to-day noise.
const BALANCE_DEADBAND_KCAL = 100

function fmtSignedKcal(v: number): string {
  const n = Math.round(v)
  if (n === 0) return '±0 kcal'
  return `${n > 0 ? '+' : '−'}${Math.abs(n).toLocaleString()} kcal`
}

function TrendKey() {
  return (
    <span
      aria-hidden="true"
      className="inline-block h-[2px] w-2.5 rounded-full align-middle bg-neutral-900 dark:bg-neutral-100 mr-1 -mt-px"
    />
  )
}

export function CaltrackPanel({
  days,
  historyDays,
  proteinGoal,
  fiberGoal,
  bandTo = '/food',
  onSelectDay,
}: {
  days: CalorieBalanceDay[]
  /** Optional extended lookback history (e.g. displayDays + 13) so the 14-day
   *  trailing moving average has a full window starting on Day 1. */
  historyDays?: CalorieBalanceDay[]
  proteinGoal: number
  fiberGoal: number
  /** Link destination for band titles; null renders plain titles. */
  bandTo?: string | null
  onSelectDay?: (date: string) => void
}) {
  const containerRef = useRef<HTMLDivElement>(null)
  const width = useMeasuredWidth(containerRef, 720)
  const [hoverIdx, setHoverIdx] = useState<number | null>(null)

  const PROTEIN_C = MACRO_COLORS.protein
  const CARBS_C = MACRO_COLORS.carbs
  const FAT_C = MACRO_COLORS.fat
  const AXIS_TEXT_CLS = 'fill-neutral-400 dark:fill-neutral-500 tabular-nums'
  const GRID_STROKE_CLS = 'stroke-neutral-900/[0.10] dark:stroke-neutral-100/[0.12]'
  const ZERO_STROKE_CLS = 'stroke-neutral-900/25 dark:stroke-neutral-100/30'
  const CROSSHAIR_CLS = 'stroke-neutral-900/30 dark:stroke-neutral-100/35'
  const TRACK_FILL_CLS = 'fill-neutral-900/[0.08] dark:fill-neutral-100/[0.12]'
  const INK_FILL_CLS = 'fill-neutral-900 dark:fill-neutral-100'
  const INK_STROKE_CLS = 'stroke-neutral-900 dark:stroke-neutral-100'
  const HALO_STROKE_CLS = 'stroke-white dark:stroke-black'
  const MID_FILL_CLS = 'fill-neutral-400 dark:fill-neutral-600'

  const count = days.length
  const safeHoverIdx = hoverIdx != null && hoverIdx >= 0 && hoverIdx < count ? hoverIdx : null
  const hovered = safeHoverIdx != null ? days[safeHoverIdx] : null

  const useBurn = useMemo(() => days.some((d) => d.net_burn != null), [days])
  const balanceSeries = useMemo(
    () => days.map((d) => (useBurn ? d.net_burn : d.net_goal)),
    [days, useBurn],
  )

  const stats = useMemo(() => {
    // The captions count finished days only (HUD-498): today's half-logged
    // intake read as a deficit day and a missed protein day until dinner, and
    // the header average beside them already leaves today out.
    const today = balanceToday()
    const past = days.filter((d) => d.date !== today)
    const trackedCals = past.map((d) => d.consumed).filter((v) => v > 0)
    const medCals = median(trackedCals)

    const balTracked = past
      .map((d) => (useBurn ? d.net_burn : d.net_goal))
      .filter((v): v is number => v != null && Number.isFinite(v))
    const deficitDays = balTracked.filter((v) => v < 0).length

    const protVals = past.map((d) => d.protein).filter((v): v is number => v != null)
    const medProt = median(protVals)
    const protHits = protVals.filter((v) => Math.round(v) >= proteinGoal).length

    const fibVals = past.map((d) => d.fiber).filter((v): v is number => v != null)
    const medFib = median(fibVals)
    const fibHits = fibVals.filter((v) => Math.round(v) >= fiberGoal).length

    // 30-day average macros across days with food tracked
    const macroDays = past.filter((d) => d.protein != null || d.carbs != null || d.fat != null)
    const avgP = macroDays.length ? macroDays.reduce((s, d) => s + (d.protein ?? 0), 0) / macroDays.length : 0
    const avgC = macroDays.length ? macroDays.reduce((s, d) => s + (d.carbs ?? 0), 0) / macroDays.length : 0
    const avgF = macroDays.length ? macroDays.reduce((s, d) => s + (d.fat ?? 0), 0) / macroDays.length : 0

    return {
      medCals,
      balCount: balTracked.length,
      deficitDays,
      medProt,
      protCount: protVals.length,
      protHits,
      medFib,
      fibCount: fibVals.length,
      fibHits,
      hasMacros: macroDays.length > 0 && avgP + avgC + avgF > 0,
      avgP,
      avgC,
      avgF,
    }
  }, [days, useBurn, proteinGoal, fiberGoal])

  // 14-day trailing moving averages over finished days only (HUD-530), warmed
  // by `historyDays` so Day 1 of the visible window is not left-truncated.
  const movingAvgs = useMemo(() => {
    const source = historyDays && historyDays.length > 0 ? historyDays : days
    const today = balanceToday()
    const opts = { excludeDate: today }
    const balance = computeNutritionMovingAverage(
      source,
      days,
      (d) => (useBurn ? d.net_burn : d.net_goal),
      opts,
    )
    const protein = computeNutritionMovingAverage(source, days, (d) => d.protein, opts)
    const fiber = computeNutritionMovingAverage(source, days, (d) => d.fiber, opts)
    return {
      balance,
      protein,
      fiber,
      latestBalance: latestMovingAverage(balance),
      latestProtein: latestMovingAverage(protein),
      latestFiber: latestMovingAverage(fiber),
    }
  }, [days, historyDays, useBurn])

  // On phones (< 480px), tuck Y-axis bounds inset so bars stretch edge-to-edge.
  const compactAxis = width < 480
  const padL = compactAxis ? 2 : 42
  const padR = compactAxis ? 2 : 8
  const plotW = Math.max(1, width - padL - padR)
  const slotW = count > 0 ? plotW / count : plotW
  const barW = Math.max(3, Math.min(13, slotW * 0.6))
  const toCenterX = (i: number) => padL + i * slotW + slotW / 2
  const tickIdxs = useMemo(() => dateTickIndices(count, width), [count, width])

  const handlePointer = (e: React.PointerEvent<SVGSVGElement>) => {
    const rect = e.currentTarget.getBoundingClientRect()
    const idx = scrubDayIndex(e.clientX, rect, padL, padR, width, count, true)
    if (idx != null) setHoverIdx(idx)
  }

  const handleClick = (e: React.MouseEvent<SVGSVGElement>) => {
    if (!onSelectDay) return
    const rect = e.currentTarget.getBoundingClientRect()
    const idx = scrubDayIndex(e.clientX, rect, padL, padR, width, count, true)
    if (idx != null && days[idx]) onSelectDay(days[idx].date)
  }

  const renderCrosshair = (top: number, bottom: number) =>
    safeHoverIdx != null ? (
      <line
        x1={toCenterX(safeHoverIdx)}
        x2={toCenterX(safeHoverIdx)}
        y1={top}
        y2={bottom}
        strokeWidth={1}
        strokeDasharray="2 2"
        className={CROSSHAIR_CLS}
      />
    ) : null

  const renderXAxis = (h: number) => (
    <>
      {tickIdxs.map((idx, n) => {
        const anchor = tickIdxs.length === 1 ? 'middle' : n === 0 ? 'start' : n === tickIdxs.length - 1 ? 'end' : 'middle'
        return (
          <text
            key={idx}
            x={toCenterX(idx)}
            y={h - 4}
            textAnchor={anchor}
            fontSize={10}
            className={AXIS_TEXT_CLS}
          >
            {fmtDay(days[idx].date)}
          </text>
        )
      })}
    </>
  )

  // ── 1. CALORIES (Zero-centered daily balance vs maintenance or target) ───
  const maxAbsBal = useMemo(() => {
    const abs = [...balanceSeries, ...movingAvgs.balance]
      .filter((v): v is number => v != null && Number.isFinite(v))
      .map(Math.abs)
    const raw = Math.max(300, ...abs)
    return Math.ceil(raw / 100) * 100
  }, [balanceSeries, movingAvgs.balance])

  const calH = 96
  const calPadT = 14
  const calPadB = 14
  const zeroY = calPadT + (calH - calPadT - calPadB) * 0.5
  const halfSpan = (calH - calPadT - calPadB) * 0.5
  const toBalY = (v: number) => zeroY - (v / maxAbsBal) * halfSpan
  const calMaPath = buildSegmentedLinePath(movingAvgs.balance, toCenterX, toBalY)
  const hasCalMa = calMaPath.length > 0

  const hoveredBal = safeHoverIdx != null ? balanceSeries[safeHoverIdx] : null
  const hoveredBalMa = safeHoverIdx != null ? movingAvgs.balance[safeHoverIdx] : null

  // ── 2 & 3. PROTEIN & FIBER (Slim calm bars against dashed goal floor) ────
  const floorBand = (
    title: string,
    key: 'protein' | 'fiber',
    goal: number,
    med: number | null,
    hits: number,
    trackedCount: number,
    maVals: (number | null)[],
    latestMa: number | null,
    showAxis: boolean,
  ) => {
    const vals = days.map((d) => d[key])
    const maxV = Math.max(
      goal * 1.18,
      ...vals.filter((v): v is number => v != null),
      ...maVals.filter((v): v is number => v != null),
      1,
    )
    const h = showAxis ? (compactAxis ? 96 : 90) : (compactAxis ? 80 : 74)
    const padT = compactAxis ? 14 : 8
    const padB = showAxis ? 22 : 8
    const baseY = h - padB
    const toY = (v: number) => padT + ((maxV - v) / maxV) * (h - padT - padB)
    const goalY = toY(goal)
    const maPath = buildSegmentedLinePath(maVals, toCenterX, toY)
    const hasMa = maPath.length > 0
    const hVal = hovered ? hovered[key] : null
    const hMa = safeHoverIdx != null ? maVals[safeHoverIdx] : null

    return (
      <Band
        title={title}
        to={bandTo ?? undefined}
        height={showAxis ? (compactAxis ? 'h-[96px]' : 'h-[90px]') : (compactAxis ? 'h-[80px]' : 'h-[74px]')}
        meta={
          hovered ? (
            <span className="tabular-nums">
              <span className="font-medium text-neutral-900 dark:text-white">{fmtDay(hovered.date)}</span>
              {' · '}
              {hVal != null ? (
                <>
                  <strong className="font-semibold text-neutral-900 dark:text-white">{Math.round(hVal)} g</strong>
                  {' '}
                  ({Math.round(hVal) >= goal ? '+' : '−'}
                  {Math.abs(Math.round(hVal) - goal)} vs {goal} g)
                </>
              ) : (
                'not tracked'
              )}
              {hMa != null && (
                <>
                  {' · 14d avg '}
                  <strong className="font-semibold text-neutral-900 dark:text-white">{Math.round(hMa)} g</strong>
                </>
              )}
            </span>
          ) : (
            <span className="tabular-nums">
              {med != null && (
                <>
                  <span className="whitespace-nowrap">
                    median <strong className="font-semibold text-neutral-900 dark:text-white">{Math.round(med)} g</strong>
                  </span>
                  {' · '}
                </>
              )}
              {trackedCount > 0 && latestMa != null && (
                <>
                  <span className="whitespace-nowrap">
                    {hasMa && <TrendKey />}
                    14d avg <strong className="font-semibold text-neutral-900 dark:text-white">{Math.round(latestMa)} g</strong>
                  </span>
                  {' · '}
                </>
              )}
              {trackedCount > 0 && (
                <span className={`whitespace-nowrap ${hits / trackedCount >= 0.75 ? 'text-green-600 dark:text-green-400' : ''}`}>
                  {hits} of {trackedCount} days ≥ {goal} g
                </span>
              )}
              {trackedCount === 0 && `-- ${goal} g`}
            </span>
          )
        }
      >
        <svg
          width="100%"
          height={h}
          viewBox={`0 0 ${width} ${h}`}
          role="img"
          aria-label={`Daily ${title.toLowerCase()} and 14-day moving average versus ${goal} g floor`}
          className="block select-none touch-pan-y cursor-crosshair"
          onPointerMove={handlePointer}
          onPointerLeave={() => setHoverIdx(null)}
          onClick={handleClick}
        >
          {!compactAxis && (
            <text
              x={padL - 6}
              y={goalY + 3}
              textAnchor="end"
              fontSize={9.5}
              className={AXIS_TEXT_CLS}
            >
              {goal}g
            </text>
          )}
          <line x1={padL} x2={width - padR} y1={baseY} y2={baseY} strokeWidth={1} className={GRID_STROKE_CLS} />
          {renderCrosshair(padT - 2, baseY + 2)}

          {days.map((d, i) => {
            const v = d[key]
            const cx = toCenterX(i)
            const x = cx - barW / 2
            const isHi = i === safeHoverIdx
            if (v == null) {
              return (
                <rect
                  key={d.date}
                  x={x}
                  y={baseY - 2}
                  width={barW}
                  height={2}
                  rx={1}
                  className={TRACK_FILL_CLS}
                />
              )
            }
            const y = toY(v)
            const bh = Math.max(2, baseY - y)
            const hit = Math.round(v) >= goal
            const missBig = v < goal * 0.85
            return (
              <rect
                key={d.date}
                x={x}
                y={baseY - bh}
                width={barW}
                height={bh}
                rx={2}
                fill={missBig ? BAD : undefined}
                fillOpacity={
                  isHi
                    ? 0.95
                    : hasMa
                      ? hit
                        ? 0.28
                        : missBig
                          ? 0.54
                          : 0.42
                      : hit
                        ? 0.86
                        : 0.78
                }
                className={missBig ? '' : hit ? INK_FILL_CLS : MID_FILL_CLS}
              />
            )
          })}

          <line
            x1={padL}
            x2={width - padR}
            y1={goalY}
            y2={goalY}
            stroke={GOOD}
            strokeOpacity={0.85}
            strokeWidth={1.25}
            strokeDasharray="4 3"
          />

          {hasMa && (
            <>
              <path
                d={maPath}
                fill="none"
                strokeWidth={3.6}
                strokeOpacity={0.78}
                strokeLinecap="round"
                strokeLinejoin="round"
                className={HALO_STROKE_CLS}
              />
              <path
                d={maPath}
                fill="none"
                strokeWidth={2}
                strokeLinecap="round"
                strokeLinejoin="round"
                data-ma-series="14d"
                className={INK_STROKE_CLS}
              />
            </>
          )}

          {safeHoverIdx != null && hMa != null && (
            <circle
              cx={toCenterX(safeHoverIdx)}
              cy={toY(hMa)}
              r={3.5}
              strokeWidth={1.5}
              className={`${INK_FILL_CLS} ${HALO_STROKE_CLS}`}
            />
          )}

          {compactAxis && (
            <text
              x={padL + 2}
              y={9.5}
              textAnchor="start"
              fontSize={9}
              fill={GOOD}
              className="tabular-nums font-medium"
            >
              goal {goal}g
            </text>
          )}
          {showAxis && renderXAxis(h)}
        </svg>
      </Band>
    )
  }

  // ── 4. MACROS (Compact composition bar — live-updates for hovered day!) ──
  const hoveredHasMacros = Boolean(
    hovered && (hovered.protein != null || hovered.carbs != null || hovered.fat != null),
  )
  const activeP = hoveredHasMacros ? (hovered!.protein ?? 0) : stats.avgP
  const activeC = hoveredHasMacros ? (hovered!.carbs ?? 0) : stats.avgC
  const activeF = hoveredHasMacros ? (hovered!.fat ?? 0) : stats.avgF
  const pKcal = activeP * KCAL_PER_G.protein
  const cKcal = activeC * KCAL_PER_G.carbs
  const fKcal = activeF * KCAL_PER_G.fat
  const totalMacroKcal = pKcal + cKcal + fKcal
  const pPct = totalMacroKcal > 0 ? Math.round((pKcal / totalMacroKcal) * 100) : 0
  const cPct = totalMacroKcal > 0 ? Math.round((cKcal / totalMacroKcal) * 100) : 0
  const fPct = totalMacroKcal > 0 ? Math.max(0, 100 - pPct - cPct) : 0

  return (
    <div ref={containerRef} className="divide-y divide-neutral-100 dark:divide-neutral-800" data-calm-panel="nutrition">
      {/* ── CALORIES ─────────────────────────────────────────────── */}
      <Band
        title="Calories"
        to={bandTo ?? undefined}
        height="h-[96px]"
        meta={
          hovered ? (
            <span className="tabular-nums">
              <span className="font-medium text-neutral-900 dark:text-white">{fmtDay(hovered.date)}</span>
              {' · '}
              {hovered.consumed > 0 ? (
                <>
                  <strong className="font-semibold text-neutral-900 dark:text-white">
                    {hovered.consumed.toLocaleString()}
                  </strong>{' '}
                  kcal
                  {hoveredBal != null && (
                    <span
                      className="ml-1.5 font-semibold"
                      style={{
                        color:
                          hoveredBal < -BALANCE_DEADBAND_KCAL
                            ? GOOD
                            : hoveredBal > BALANCE_DEADBAND_KCAL
                              ? BAD
                              : undefined,
                      }}
                    >
                      ({hoveredBal >= 0 ? '+' : '−'}
                      {Math.abs(Math.round(hoveredBal)).toLocaleString()} vs {useBurn ? 'maint' : 'target'})
                    </span>
                  )}
                </>
              ) : (
                'not tracked'
              )}
              {hoveredBalMa != null && (
                <>
                  {' · 14d avg '}
                  <strong className="font-semibold text-neutral-900 dark:text-white">
                    {fmtSignedKcal(hoveredBalMa)}
                  </strong>
                </>
              )}
            </span>
          ) : (
            <span className="tabular-nums">
              {stats.medCals != null && (
                <span className="whitespace-nowrap">
                  median <strong className="font-semibold text-neutral-900 dark:text-white">{Math.round(stats.medCals).toLocaleString()}</strong> kcal
                </span>
              )}
              {stats.balCount > 0 && movingAvgs.latestBalance != null && (
                <>
                  {stats.medCals != null && ' · '}
                  <span className="whitespace-nowrap">
                    {hasCalMa && <TrendKey />}
                    14d avg{' '}
                    <strong className="font-semibold text-neutral-900 dark:text-white">
                      {fmtSignedKcal(movingAvgs.latestBalance)}
                    </strong>
                  </span>
                </>
              )}
              {stats.balCount > 0 && (
                <>
                  {(stats.medCals != null || movingAvgs.latestBalance != null) && ' · '}
                  <span className="whitespace-nowrap">
                    {`${stats.deficitDays} of ${stats.balCount} days ${useBurn ? 'in deficit' : 'under goal'}`}
                  </span>
                </>
              )}
            </span>
          )
        }
      >
        <svg
          width="100%"
          height={calH}
          viewBox={`0 0 ${width} ${calH}`}
          role="img"
          aria-label={`Daily calorie balance and 14-day moving average versus ${useBurn ? 'maintenance' : 'target'}`}
          className="block select-none touch-pan-y cursor-crosshair"
          onPointerMove={handlePointer}
          onPointerLeave={() => setHoverIdx(null)}
          onClick={handleClick}
        >
          <text
            x={compactAxis ? padL + 2 : padL - 6}
            y={compactAxis ? 9 : calPadT + 4}
            textAnchor={compactAxis ? 'start' : 'end'}
            fontSize={compactAxis ? 9 : 9.5}
            className={AXIS_TEXT_CLS}
          >
            +{maxAbsBal}
          </text>
          {!compactAxis && (
            <text x={padL - 6} y={zeroY + 3} textAnchor="end" fontSize={9.5} className={AXIS_TEXT_CLS}>
              0
            </text>
          )}
          <text
            x={compactAxis ? padL + 2 : padL - 6}
            y={compactAxis ? calH - 2 : calH - calPadB}
            textAnchor={compactAxis ? 'start' : 'end'}
            fontSize={compactAxis ? 9 : 9.5}
            className={AXIS_TEXT_CLS}
          >
            −{maxAbsBal}
          </text>

          <line x1={padL} x2={width - padR} y1={zeroY} y2={zeroY} strokeWidth={1} className={ZERO_STROKE_CLS} />
          {renderCrosshair(calPadT - 2, calH - calPadB + 2)}

          {days.map((d, i) => {
            const bal = balanceSeries[i]
            const cx = toCenterX(i)
            const x = cx - barW / 2
            const isHi = i === safeHoverIdx
            if (bal == null || !Number.isFinite(bal)) {
              return (
                <rect
                  key={d.date}
                  x={x}
                  y={zeroY - 1}
                  width={barW}
                  height={2}
                  rx={1}
                  className={TRACK_FILL_CLS}
                />
              )
            }
            const mag = Math.min(1, Math.abs(bal) / maxAbsBal)
            const bh = Math.max(2.5, mag * halfSpan)
            const y = bal >= 0 ? zeroY - bh : zeroY
            const isSurplus = bal > BALANCE_DEADBAND_KCAL
            const isDeficit = bal < -BALANCE_DEADBAND_KCAL
            return (
              <rect
                key={d.date}
                x={x}
                y={y}
                width={barW}
                height={bh}
                rx={2.5}
                fill={isSurplus ? BAD : isDeficit ? GOOD : undefined}
                fillOpacity={isHi ? 0.95 : hasCalMa ? 0.48 : 0.86}
                className={!isSurplus && !isDeficit ? MID_FILL_CLS : ''}
              />
            )
          })}

          {hasCalMa && (
            <>
              <path
                d={calMaPath}
                fill="none"
                strokeWidth={3.6}
                strokeOpacity={0.78}
                strokeLinecap="round"
                strokeLinejoin="round"
                className={HALO_STROKE_CLS}
              />
              <path
                d={calMaPath}
                fill="none"
                strokeWidth={2}
                strokeLinecap="round"
                strokeLinejoin="round"
                data-ma-series="14d"
                className={INK_STROKE_CLS}
              />
            </>
          )}

          {safeHoverIdx != null && hoveredBalMa != null && (
            <circle
              cx={toCenterX(safeHoverIdx)}
              cy={toBalY(hoveredBalMa)}
              r={3.5}
              strokeWidth={1.5}
              className={`${INK_FILL_CLS} ${HALO_STROKE_CLS}`}
            />
          )}
        </svg>
      </Band>

      {/* ── PROTEIN ──────────────────────────────────────────────── */}
      {floorBand(
        'Protein',
        'protein',
        proteinGoal,
        stats.medProt,
        stats.protHits,
        stats.protCount,
        movingAvgs.protein,
        movingAvgs.latestProtein,
        false,
      )}

      {/* ── FIBER (carries the shared bottom date axis) ──────────── */}
      {floorBand(
        'Fiber',
        'fiber',
        fiberGoal,
        stats.medFib,
        stats.fibHits,
        stats.fibCount,
        movingAvgs.fiber,
        movingAvgs.latestFiber,
        true,
      )}

      {/* ── MACROS (Compact 30-day composition bar; updates on hover) ─ */}
      {stats.hasMacros && (
        <Band
          title="Macros"
          to={bandTo ?? undefined}
          height="h-auto"
          meta={
            <span className="tabular-nums">
              {hoveredHasMacros
                ? `${fmtDay(hovered!.date)} · ${Math.round(totalMacroKcal).toLocaleString()} kcal`
                : '30d daily average'}
            </span>
          }
        >
          <div className="pt-1 pb-0.5 space-y-2">
            <div className="flex h-2.5 w-full rounded-full overflow-hidden gap-[2px]">
              {pPct > 0 && <div style={{ width: `${pPct}%`, backgroundColor: PROTEIN_C }} />}
              {cPct > 0 && <div style={{ width: `${cPct}%`, backgroundColor: CARBS_C }} />}
              {fPct > 0 && <div style={{ width: `${fPct}%`, backgroundColor: FAT_C }} />}
            </div>
            <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-1 text-[11px] tabular-nums text-neutral-600 dark:text-neutral-300">
              <Swatch color={PROTEIN_C} label={`Protein ${pPct}% (${Math.round(activeP)} g)`} />
              <Swatch color={CARBS_C} label={`Carbs ${cPct}% (${Math.round(activeC)} g)`} />
              <Swatch color={FAT_C} label={`Fat ${fPct}% (${Math.round(activeF)} g)`} />
            </div>
          </div>
        </Band>
      )}
    </div>
  )
}
