import { useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import {
  type BiomarkerImpact,
  type SupplementPeriod,
} from '../../hooks/useSupplements'
import { formatResultValue } from '../../hooks/useBloodTests'
import { formatRange } from '../charts/labRange'
import { CONTROL_CLS } from '../common/controls'
import { formatDay } from '../../lib/datetime'

function parseIsoMs(d: string): number {
  return new Date(`${d}T00:00:00`).getTime()
}

function fmtSigned(v: number): string {
  const s = formatResultValue(Math.abs(v))
  if (v > 0) return `+${s}`
  if (v < 0) return `−${s}`
  return '0'
}

interface PeriodMarker {
  date: string
  kind: 'start' | 'change' | 'stop'
  label: string
}

function buildPeriodMarkers(periods: SupplementPeriod[]): PeriodMarker[] {
  const ordered = [...periods]
    .filter((p) => p.start_date || p.end_date)
    .sort((a, b) => (a.start_date ?? '').localeCompare(b.start_date ?? ''))

  const markers: PeriodMarker[] = []
  let prevEnd: string | null = null
  for (const p of ordered) {
    if (p.start_date) {
      const isBackToBack =
        prevEnd != null &&
        Math.abs(parseIsoMs(p.start_date) - parseIsoMs(prevEnd)) <= 2 * 86400_000
      const dose = [p.morning_dose && `AM ${p.morning_dose}`, p.evening_dose && `PM ${p.evening_dose}`]
        .filter(Boolean)
        .join(' · ')
      markers.push({
        date: p.start_date,
        kind: isBackToBack ? 'change' : 'start',
        label: `${isBackToBack ? 'Dose change' : 'Started'} ${formatDay(p.start_date)}${dose ? ` (${dose})` : ''}`,
      })
    }
    if (p.end_date && p.end_reason !== 'dose_change') {
      markers.push({
        date: p.end_date,
        kind: 'stop',
        label: `${p.end_reason === 'paused' ? 'Paused' : 'Stopped'} ${formatDay(p.end_date)}`,
      })
    }
    prevEnd = p.end_date
  }
  return markers
}

/**
 * Calm monochrome SVG trend chart overlaid with vertical period markers
 * (Started / Dose change / Stopped) aligned by actual date.
 */
function ImpactTrendChart({
  impact,
  markers,
}: {
  impact: BiomarkerImpact
  markers: PeriodMarker[]
}) {
  const pts = impact.data_points
  const latest = pts[pts.length - 1]
  const refLow = latest?.range_low ?? null
  const refHigh = latest?.range_high ?? null
  const refComp = latest?.range_comparator ?? null

  if (pts.length < 2) {
    return (
      <div className="rounded-xl border border-neutral-200/70 dark:border-neutral-800/80 bg-neutral-50/50 dark:bg-neutral-950 px-3 py-2 text-xs text-neutral-500 dark:text-neutral-400 flex items-center justify-between gap-2">
        <span>
          Single reading · {formatDay(latest.date, { month: 'short', day: 'numeric', year: 'numeric' })}
        </span>
        {(refLow != null || refHigh != null) && (
          <span className="tabular-nums">
            Ref {formatRange(refLow, refHigh, refComp)}
            {impact.unit ? ` ${impact.unit}` : ''}
          </span>
        )}
      </div>
    )
  }

  const W = 440
  const H = 132
  const mL = 40
  const mR = 14
  const mT = 18
  const mB = 24
  const plotW = W - mL - mR
  const plotH = H - mT - mB
  const padX = 14

  const times = pts.map((p) => parseIsoMs(p.date))
  const minT = Math.min(...times)
  const maxT = Math.max(...times)
  const spanT = Math.max(maxT - minT, 86400_000)

  const vals = pts.map((p) => p.value)
  const bounds = [...vals]
  if (refLow != null && Number.isFinite(refLow)) bounds.push(refLow)
  if (refHigh != null && Number.isFinite(refHigh)) bounds.push(refHigh)
  const rawMin = Math.min(...bounds)
  const rawMax = Math.max(...bounds)
  const pad = (rawMax - rawMin) * 0.22 || Math.abs(rawMax) * 0.15 || 1
  const yMin = rawMin >= 0 ? Math.max(0, rawMin - pad) : rawMin - pad
  const yMax = rawMax + pad

  const toX = (ms: number) => mL + padX + ((ms - minT) / spanT) * (plotW - padX * 2)
  const toY = (v: number) => mT + ((yMax - v) / (yMax - yMin || 1)) * plotH

  const corrTop = toY(refHigh != null ? Math.min(yMax, refHigh) : yMax)
  const corrBot = toY(refLow != null ? Math.max(yMin, refLow) : yMin)
  const corrH = Math.max(0, corrBot - corrTop)
  const hasRange = refLow != null || refHigh != null

  const coords = pts.map((p) => ({
    ...p,
    x: toX(parseIsoMs(p.date)),
    y: toY(p.value),
  }))
  const pathD = coords.map((c, i) => `${i === 0 ? 'M' : 'L'}${c.x.toFixed(1)},${c.y.toFixed(1)}`).join(' ')

  // Only draw period markers that fall inside or just beside the plotted window
  const visibleMarkers = markers.filter((m) => {
    const t = parseIsoMs(m.date)
    return t >= minT - spanT * 0.04 && t <= maxT + spanT * 0.04
  })

  return (
    <div className="rounded-xl border border-neutral-200/70 dark:border-neutral-800/80 bg-neutral-50/50 dark:bg-neutral-950 px-3 pt-2.5 pb-1.5">
      <svg
        viewBox={`0 0 ${W} ${H}`}
        role="img"
        aria-label={`${impact.biomarker_name} across ${pts.length} draws`}
        className="w-full h-auto block overflow-visible"
      >
        {hasRange && (
          <rect
            x={mL}
            y={corrTop}
            width={plotW}
            height={corrH}
            rx={3}
            className="fill-neutral-900/[0.045] dark:fill-neutral-50/[0.06]"
          />
        )}

        {[yMin, yMax].map((tv, i) => (
          <text
            key={i}
            x={mL - 6}
            y={toY(tv) + 3}
            textAnchor="end"
            fontSize={9}
            className="fill-neutral-400 dark:fill-neutral-500 tabular-nums"
          >
            {yMax - yMin >= 10 ? Math.round(tv) : Number(tv.toFixed(1))}
          </text>
        ))}

        {/* Vertical supplement period markers */}
        {visibleMarkers.map((m, idx) => {
          const x = Math.max(mL + 4, Math.min(W - mR - 4, toX(parseIsoMs(m.date))))
          const strokeCls =
            m.kind === 'start'
              ? 'stroke-emerald-600/80 dark:stroke-emerald-400/80'
              : m.kind === 'change'
                ? 'stroke-neutral-500/80 dark:stroke-neutral-400/80'
                : 'stroke-neutral-400/70 dark:stroke-neutral-600'
          const tag = m.kind === 'start' ? 'Start' : m.kind === 'change' ? 'Dose' : 'Stop'
          return (
            <g key={`${m.date}-${m.kind}-${idx}`}>
              <title>{m.label}</title>
              <line
                x1={x}
                x2={x}
                y1={mT}
                y2={H - mB}
                strokeWidth={1.1}
                strokeDasharray={m.kind === 'start' ? '3 2' : '2 2'}
                className={strokeCls}
              />
              <text
                x={x}
                y={mT - 4}
                textAnchor="middle"
                fontSize={8}
                className={
                  m.kind === 'start'
                    ? 'fill-emerald-700 dark:fill-emerald-400 uppercase tracking-wider'
                    : 'fill-neutral-500 dark:fill-neutral-400 uppercase tracking-wider'
                }
              >
                {tag}
              </text>
            </g>
          )
        })}

        <path
          d={pathD}
          fill="none"
          strokeWidth={1.5}
          strokeLinecap="round"
          strokeLinejoin="round"
          className="stroke-neutral-800 dark:stroke-neutral-200"
        />

        {coords.map((c, i) => {
          const flagged = c.flag === 'H' || c.flag === 'L' || c.flag === 'A'
          return (
            <g key={i}>
              <title>{`${formatDay(c.date)}: ${formatResultValue(c.value)}${impact.unit ? ` ${impact.unit}` : ''}`}</title>
              <circle
                cx={c.x}
                cy={c.y}
                r={i === coords.length - 1 ? 3.2 : 2.4}
                className={
                  flagged
                    ? 'fill-red-600 dark:fill-red-400'
                    : 'fill-neutral-900 dark:fill-white'
                }
              />
            </g>
          )
        })}

        {/* First and last draw dates on X-axis */}
        <text
          x={coords[0].x}
          y={H - 6}
          textAnchor="start"
          fontSize={9}
          className="fill-neutral-400 dark:fill-neutral-500 tabular-nums"
        >
          {formatDay(coords[0].date, { month: 'short', year: '2-digit' })}
        </text>
        <text
          x={coords[coords.length - 1].x}
          y={H - 6}
          textAnchor="end"
          fontSize={9}
          className="fill-neutral-400 dark:fill-neutral-500 tabular-nums"
        >
          {formatDay(coords[coords.length - 1].date, { month: 'short', year: '2-digit' })}
        </text>
      </svg>
    </div>
  )
}

export function SupplementImpactCard({
  biomarkers,
  availableBiomarkers,
  pinnedTargets,
  periods,
  onUpdateTargets,
  savingTargets,
}: {
  biomarkers: BiomarkerImpact[]
  availableBiomarkers: string[]
  pinnedTargets: string[]
  periods: SupplementPeriod[]
  onUpdateTargets: (next: string[]) => void
  savingTargets: boolean
}) {
  const [selectedAdd, setSelectedAdd] = useState('')
  const markers = useMemo(() => buildPeriodMarkers(periods), [periods])

  const shownLower = useMemo(
    () => new Set(biomarkers.map((b) => b.biomarker_name.toLowerCase())),
    [biomarkers],
  )
  const addOptions = useMemo(
    () => availableBiomarkers.filter((name) => !shownLower.has(name.toLowerCase())),
    [availableBiomarkers, shownLower],
  )

  const atPinLimit = pinnedTargets.length >= 10

  const handlePin = (name: string) => {
    if (!name || atPinLimit) return
    const next = Array.from(new Set([...pinnedTargets, name]))
    onUpdateTargets(next)
    setSelectedAdd('')
  }

  const handleUnpin = (name: string) => {
    const next = pinnedTargets.filter((t) => t.toLowerCase() !== name.toLowerCase())
    onUpdateTargets(next)
  }

  return (
    <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-5 sm:p-6">
      <div className="flex items-center justify-between gap-3 flex-wrap mb-3">
        <div>
          <h2 className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white">
            Lab impact
          </h2>
          <p className="text-xs text-neutral-500 dark:text-neutral-400 mt-0.5">
            Relevant biomarkers with start, dose-change, and stop markers overlaid.
          </p>
        </div>
        {addOptions.length > 0 && (
          <select
            aria-label="Track a biomarker"
            value={selectedAdd}
            disabled={savingTargets || atPinLimit}
            title={atPinLimit ? 'Maximum 10 pinned biomarkers per supplement' : undefined}
            onChange={(e) => handlePin(e.target.value)}
            className={`${CONTROL_CLS} max-w-[200px] disabled:opacity-50`}
          >
            <option value="">{atPinLimit ? '10 markers pinned' : '+ Track biomarker'}</option>
            {addOptions.map((name) => (
              <option key={name} value={name}>
                {name}
              </option>
            ))}
          </select>
        )}
      </div>

      {biomarkers.length === 0 ? (
        <p className="text-xs text-neutral-400 dark:text-neutral-500">
          {availableBiomarkers.length > 0
            ? 'No automatic biomarker match for this item. Pick a marker above to track before-and-after lab changes.'
            : 'Upload blood work on Labs to see before-and-after trends overlaid with this supplement.'}
        </p>
      ) : (
        <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
          {biomarkers.map((b) => {
            const unitSuffix = b.unit ? ` ${b.unit}` : ''
            const hasComparison = b.before != null && b.on_supplement != null && b.delta != null
            const latestFlagged = b.latest.flag === 'H' || b.latest.flag === 'L' || b.latest.flag === 'A'
            return (
              <div
                key={b.biomarker_name}
                className="rounded-xl border border-neutral-200 dark:border-neutral-800 p-3.5 space-y-2.5"
              >
                <div className="flex items-start justify-between gap-2">
                  <div className="min-w-0">
                    <Link
                      to={`/blood?q=${encodeURIComponent(b.biomarker_name)}`}
                      className="font-body text-[15px] font-medium text-neutral-900 dark:text-white hover:underline decoration-dotted underline-offset-2"
                    >
                      {b.biomarker_name}
                    </Link>
                    {b.category && (
                      <div className="text-[10px] uppercase tracking-[0.12em] text-neutral-400 dark:text-neutral-500">
                        {b.category}
                      </div>
                    )}
                  </div>
                  <div className="flex items-center gap-2 shrink-0">
                    <span
                      className={`text-sm tabular-nums font-medium ${
                        latestFlagged
                          ? 'text-red-600 dark:text-red-400'
                          : 'text-neutral-900 dark:text-white'
                      }`}
                    >
                      {formatResultValue(b.latest.value)}
                      {b.unit && (
                        <span className="text-[11px] font-normal text-neutral-500 dark:text-neutral-400">
                          {unitSuffix}
                        </span>
                      )}
                    </span>
                    {b.pinned && (
                      <button
                        type="button"
                        onClick={() => handleUnpin(b.biomarker_name)}
                        disabled={savingTargets}
                        title="Stop tracking this biomarker"
                        className="text-xs text-neutral-400 hover:text-neutral-900 dark:hover:text-white px-1"
                      >
                        ×
                      </button>
                    )}
                  </div>
                </div>

                {/* Before -> On-supplement comparison strip */}
                {hasComparison && b.before && b.on_supplement ? (
                  <div className="flex flex-wrap items-baseline justify-between gap-2 text-xs border-t border-neutral-100 dark:border-neutral-800/80 pt-2">
                    <span className="text-neutral-500 dark:text-neutral-400 tabular-nums">
                      Before ({formatDay(b.before.date, { month: 'short', year: '2-digit' })}){' '}
                      <strong className="font-medium text-neutral-800 dark:text-neutral-200">
                        {formatResultValue(b.before.value)}
                      </strong>
                      {' → '}
                      On ({formatDay(b.on_supplement.date, { month: 'short', year: '2-digit' })}){' '}
                      <strong className="font-medium text-neutral-900 dark:text-white">
                        {formatResultValue(b.on_supplement.value)}
                      </strong>
                    </span>
                    <span className="tabular-nums font-medium text-neutral-900 dark:text-white">
                      {fmtSigned(b.delta!)}
                      {unitSuffix}
                      {b.pct_change != null && (
                        <span className="text-neutral-500 dark:text-neutral-400 font-normal">
                          {' '}({b.pct_change > 0 ? '+' : ''}{b.pct_change}%)
                        </span>
                      )}
                    </span>
                  </div>
                ) : (
                  <div className="text-[11px] text-neutral-400 dark:text-neutral-500 border-t border-neutral-100 dark:border-neutral-800/80 pt-2">
                    {!b.stint_start
                      ? 'Add a start date to compare before vs. on-supplement draws.'
                      : !b.before
                        ? `No draw recorded before ${formatDay(b.stint_start)}.`
                        : b.stint_end
                          ? `No draw recorded between ${formatDay(b.stint_start)} and ${formatDay(b.stint_end)}.`
                          : `No draw recorded since starting ${formatDay(b.stint_start)}.`}
                  </div>
                )}

                <ImpactTrendChart impact={b} markers={markers} />
              </div>
            )
          })}
        </div>
      )}
    </div>
  )
}
