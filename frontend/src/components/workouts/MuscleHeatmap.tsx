import { useEffect, useMemo, useState, type KeyboardEvent } from 'react'
import { Link } from 'react-router-dom'
import { useTheme } from '../../contexts/ThemeContext'
import { useUnits } from '../../hooks/useUnits'
import {
  useMuscleHeatmap,
  type AnatomyFigure,
  type MuscleId,
  type MuscleIntensityLevel,
  type MuscleRegionStats,
  type MuscleSide,
} from '../../hooks/useWorkouts'
import { formatDay } from '../../lib/datetime'
import { formatVolume } from '../../lib/units'
import { ModuleSkeleton } from '../common/ModuleSkeleton'
import { togglePillCls } from '../common/controls'
import {
  ANATOMY_FIGURES,
  ANATOMY_VIEWBOX,
  CANONICAL_MUSCLE_IDS,
  MUSCLE_HEATMAP_PALETTE,
  MUSCLE_INTENSITY_LABELS,
  MUSCLE_INTENSITY_ORDER,
  type HeatmapThemeTokens,
} from './muscleAnatomyPaths'

type WindowKey = '7' | '14'

function formatSetCount(n: number): string {
  if (!Number.isFinite(n) || n <= 0) return '0'
  return Number.isInteger(n) ? String(n) : n.toFixed(1)
}

function formatDateRange(start: string, end: string): string {
  const s = formatDay(start, { month: 'short', day: 'numeric' })
  const e = formatDay(end, { month: 'short', day: 'numeric' })
  return `${s} – ${e}`
}

function formatSideLabel(side: MuscleSide): string {
  if (side === 'front') return 'Front'
  if (side === 'back') return 'Back'
  return 'Front & back'
}

function formatRecency(lastWorked: string | null, daysSince: number | null): string {
  if (!lastWorked) return 'Not worked'
  const dateText = formatDay(lastWorked, { month: 'short', day: 'numeric' })
  if (daysSince === 0) return `${dateText} · Today`
  if (daysSince === 1) return `${dateText} · 1d ago`
  if (daysSince != null && daysSince > 1) return `${dateText} · ${daysSince}d ago`
  return dateText
}

function defaultSelectedMuscle(muscles: MuscleRegionStats[]): MuscleId {
  let best: MuscleRegionStats | null = null
  for (const m of muscles) {
    if (m.level === 'none') continue
    if (
      !best ||
      m.intensity > best.intensity ||
      (m.intensity === best.intensity && m.effective_sets > best.effective_sets)
    ) {
      best = m
    }
  }
  return best?.id ?? muscles[0]?.id ?? 'chest'
}

function muscleAriaLabel(m: MuscleRegionStats): string {
  const level = MUSCLE_INTENSITY_LABELS[m.level]
  if (m.effective_sets > 0) {
    return `${m.label}: ${level}, ${formatSetCount(m.effective_sets)} effective ${m.effective_sets === 1 ? 'set' : 'sets'}`
  }
  if (m.cardio_minutes > 0) {
    return `${m.label}: ${level}, ${m.cardio_minutes} min cardio`
  }
  return `${m.label}: ${level}`
}

interface AnatomyFigureSvgProps {
  figure: AnatomyFigure
  view: 'front' | 'back'
  palette: HeatmapThemeTokens
  muscleById: Map<MuscleId, MuscleRegionStats>
  selectedId: MuscleId
  hoveredId: MuscleId | null
  onSelect: (id: MuscleId) => void
  onHover: (id: MuscleId | null) => void
}

function AnatomyFigureSvg({
  figure,
  view,
  palette,
  muscleById,
  selectedId,
  hoveredId,
  onSelect,
  onHover,
}: AnatomyFigureSvgProps) {
  const geom = ANATOMY_FIGURES[figure]
  const regions = view === 'front' ? geom.front : geom.back
  const orderedIds = CANONICAL_MUSCLE_IDS.filter((id) => Boolean(regions[id]?.length))

  const handleKeyDown = (id: MuscleId) => (e: KeyboardEvent<SVGGElement>) => {
    if (e.key === 'Enter') {
      e.preventDefault()
      onSelect(id)
    } else if (e.key === ' ') {
      e.preventDefault()
    }
  }

  const handleKeyUp = (id: MuscleId) => (e: KeyboardEvent<SVGGElement>) => {
    if (e.key === ' ') {
      e.preventDefault()
      onSelect(id)
    }
  }

  return (
    <div className="flex flex-col items-center min-w-0">
      <div className="text-[10px] font-semibold uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400 mb-1.5">
        {view === 'front' ? 'Front' : 'Back'}
      </div>
      <svg
        viewBox={ANATOMY_VIEWBOX}
        role="group"
        aria-label={`${figure === 'female' ? 'Female' : 'Male'} ${view} musculature`}
        className="w-full max-w-[185px] sm:max-w-[215px] h-auto select-none overflow-visible"
        data-anatomy-figure={figure}
        data-anatomy-view={view}
      >
        <path
          d={geom.body}
          fill={palette.bodyFill}
          stroke={palette.bodyStroke}
          strokeWidth={1.2}
          strokeLinejoin="round"
        />
        <path
          d={geom.head}
          fill={palette.bodyFill}
          stroke={palette.bodyStroke}
          strokeWidth={1.2}
          strokeLinejoin="round"
        />

        {view === 'front' ? (
          <g aria-hidden="true">
            <path
              d={geom.frontDetails.clavicle}
              fill="none"
              stroke={palette.detailStroke}
              strokeWidth={0.95}
              opacity={0.85}
            />
            <ellipse
              cx={geom.frontDetails.kneeCx[0]}
              cy={geom.frontDetails.kneeCy}
              rx={4}
              ry={5}
              fill="none"
              stroke={palette.detailStroke}
              strokeWidth={0.85}
              opacity={0.65}
            />
            <ellipse
              cx={geom.frontDetails.kneeCx[1]}
              cy={geom.frontDetails.kneeCy}
              rx={4}
              ry={5}
              fill="none"
              stroke={palette.detailStroke}
              strokeWidth={0.85}
              opacity={0.65}
            />
          </g>
        ) : (
          <line
            aria-hidden="true"
            x1={100}
            y1={geom.backDetails.spineY1}
            x2={100}
            y2={geom.backDetails.spineY2}
            stroke={palette.detailStroke}
            strokeWidth={0.85}
            strokeDasharray="2 3"
            opacity={0.65}
          />
        )}

        {orderedIds.map((id) => {
          const paths = regions[id]
          if (!paths?.length) return null
          const stats = muscleById.get(id)
          const level: MuscleIntensityLevel = stats?.level ?? 'none'
          const fill = palette.levels[level]
          const isSelected = selectedId === id
          const isHovered = hoveredId === id
          const stroke = isSelected
            ? palette.activeStroke
            : isHovered
              ? palette.hoverStroke
              : palette.muscleStroke
          const strokeWidth = isSelected ? 1.85 : isHovered ? 1.4 : 0.9
          const label = stats
            ? muscleAriaLabel(stats)
            : `${id}: ${MUSCLE_INTENSITY_LABELS[level]}`

          return (
            <g
              key={id}
              role="button"
              tabIndex={0}
              aria-label={label}
              aria-pressed={isSelected}
              data-muscle-id={id}
              data-muscle-level={level}
              onClick={() => onSelect(id)}
              onMouseEnter={() => onHover(id)}
              onMouseLeave={() => onHover(null)}
              onKeyDown={handleKeyDown(id)}
              onKeyUp={handleKeyUp(id)}
              className="cursor-pointer focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-neutral-900 dark:focus-visible:outline-white"
            >
              <title>{label}</title>
              {paths.map((d, idx) => (
                <path
                  key={idx}
                  d={d}
                  fill={fill}
                  stroke={stroke}
                  strokeWidth={strokeWidth}
                  strokeLinejoin="round"
                  className="transition-[fill,stroke] duration-150"
                />
              ))}
            </g>
          )
        })}
      </svg>
    </div>
  )
}

export function MuscleHeatmap() {
  const { theme } = useTheme()
  const units = useUnits()
  const lu = units.lifting
  const { data, isLoading, isError, refetch } = useMuscleHeatmap()

  const [windowKey, setWindowKey] = useState<WindowKey>('7')
  const [selectedId, setSelectedId] = useState<MuscleId | null>(null)
  const [hoveredId, setHoveredId] = useState<MuscleId | null>(null)

  const activeWindow = data?.windows[windowKey] ?? null
  const anatomy: AnatomyFigure = data?.anatomy ?? 'male'
  const palette = theme === 'dark' ? MUSCLE_HEATMAP_PALETTE.dark : MUSCLE_HEATMAP_PALETTE.light

  const muscleById = useMemo(() => {
    const map = new Map<MuscleId, MuscleRegionStats>()
    for (const m of activeWindow?.muscles ?? []) {
      map.set(m.id, m)
    }
    return map
  }, [activeWindow])

  // Pick a sensible initial selection once data arrives, and keep user's
  // explicit selection intact when switching between 7d and 14d windows.
  useEffect(() => {
    if (!activeWindow?.muscles.length) return
    setSelectedId((prev) => {
      if (prev && muscleById.has(prev)) return prev
      return defaultSelectedMuscle(activeWindow.muscles)
    })
  }, [activeWindow, muscleById])

  const effectiveSelectedId: MuscleId =
    selectedId && muscleById.has(selectedId)
      ? selectedId
      : defaultSelectedMuscle(activeWindow?.muscles ?? [])

  const selectedMuscle = muscleById.get(effectiveSelectedId) ?? null

  const rankedMuscles = useMemo(() => {
    const list = [...(activeWindow?.muscles ?? [])]
    const orderIdx = new Map<MuscleId, number>(
      CANONICAL_MUSCLE_IDS.map((id, idx) => [id, idx]),
    )
    list.sort((a, b) => {
      const aWorked = a.level !== 'none' ? 1 : 0
      const bWorked = b.level !== 'none' ? 1 : 0
      if (bWorked !== aWorked) return bWorked - aWorked
      if (b.effective_sets !== a.effective_sets) return b.effective_sets - a.effective_sets
      if (b.intensity !== a.intensity) return b.intensity - a.intensity
      if (b.cardio_minutes !== a.cardio_minutes) return b.cardio_minutes - a.cardio_minutes
      return (orderIdx.get(a.id) ?? 0) - (orderIdx.get(b.id) ?? 0)
    })
    return list
  }, [activeWindow])

  const workedMuscles = useMemo(
    () => rankedMuscles.filter((m) => m.level !== 'none'),
    [rankedMuscles],
  )
  const unworkedMuscles = useMemo(
    () => rankedMuscles.filter((m) => m.level === 'none'),
    [rankedMuscles],
  )

  if (isLoading && !data) {
    return <ModuleSkeleton title="Muscles" minHeightClass="min-h-[420px]" lines={5} />
  }

  if (isError && !data) {
    return (
      <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 px-5 py-8 text-center space-y-3">
        <p className="text-xs text-neutral-500 dark:text-neutral-400">
          Couldn&apos;t load muscle heatmap data.
        </p>
        <button
          type="button"
          onClick={() => void refetch()}
          className={`${togglePillCls(false)} min-h-[44px] sm:min-h-0`}
        >
          Try again
        </button>
      </div>
    )
  }

  if (!data || !activeWindow) return null

  const otherWindowKey: WindowKey = windowKey === '7' ? '14' : '7'
  const otherWindowHasWork = (data.windows[otherWindowKey]?.workout_count ?? 0) > 0

  return (
    <div className="space-y-4 sm:space-y-6" data-workouts-section="muscle-heatmap">
      {/* Controls & Provenance Row */}
      <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2.5 sm:gap-4">
        <div className="flex items-center justify-between sm:justify-start gap-2 flex-wrap">
          <div
            role="radiogroup"
            aria-label="Rolling window"
            className="inline-flex items-center gap-1.5"
          >
            {(['7', '14'] as const).map((key) => {
              const active = windowKey === key
              return (
                <button
                  key={key}
                  type="button"
                  role="radio"
                  aria-checked={active}
                  onClick={() => setWindowKey(key)}
                  className={`${togglePillCls(active)} ${active ? 'border border-neutral-900 dark:border-white ' : ''}min-h-[44px] sm:min-h-0 px-3.5 sm:px-3`}
                >
                  {key} days
                </button>
              )
            })}
          </div>
        </div>

        <div className="flex flex-col sm:items-end gap-0.5 text-[11px] tabular-nums text-neutral-500 dark:text-neutral-400">
          <div>
            {formatDateRange(activeWindow.start_date, activeWindow.end_date)} ·{' '}
            {activeWindow.workout_count}{' '}
            {activeWindow.workout_count === 1 ? 'workout' : 'workouts'} ·{' '}
            {activeWindow.total_sets}{' '}
            {activeWindow.total_sets === 1 ? 'set' : 'sets'} ·{' '}
            {activeWindow.muscles_worked}/{activeWindow.muscles_total} muscles
          </div>
          {data.anatomy_source === 'default' && (
            <div className="text-[10.5px]">
              Sex not set ·{' '}
              <Link
                to="/health-history"
                className="text-neutral-700 dark:text-neutral-300 underline decoration-dotted underline-offset-2 hover:text-neutral-900 dark:hover:text-white hover:decoration-solid"
              >
                Set in Health History
              </Link>
            </div>
          )}
        </div>
      </div>

      {/* Main 2-column Desktop / Stacked Mobile Workspace */}
      <div className="grid grid-cols-1 lg:grid-cols-[minmax(0,1.1fr)_minmax(0,1fr)] gap-4 sm:gap-6 items-start">
        {/* Left: Front & Back Anatomical Figures + 5-step Intensity Legend */}
        <section className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 px-3 py-4 sm:p-5 space-y-4">
          <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2 pb-3 border-b border-neutral-100 dark:border-neutral-800/80">
            <h2 className="text-[11px] font-semibold uppercase tracking-[0.16em] text-neutral-900 dark:text-white">
              Front &amp; back
            </h2>
            <div
              className="flex items-center gap-2.5 sm:gap-3 flex-wrap"
              aria-label="Intensity scale"
            >
              {MUSCLE_INTENSITY_ORDER.map((lvl) => (
                <span
                  key={lvl}
                  className="inline-flex items-center gap-1.5 text-[10px] uppercase tracking-[0.1em] text-neutral-500 dark:text-neutral-400"
                >
                  <span
                    className="inline-block w-2.5 h-2.5 rounded-[3px] border border-neutral-200/80 dark:border-neutral-800"
                    style={{ backgroundColor: palette.levels[lvl] }}
                    aria-hidden="true"
                  />
                  {MUSCLE_INTENSITY_LABELS[lvl]}
                </span>
              ))}
            </div>
          </div>

          <div className="grid grid-cols-2 gap-2 sm:gap-4 items-start pt-1">
            <AnatomyFigureSvg
              figure={anatomy}
              view="front"
              palette={palette}
              muscleById={muscleById}
              selectedId={effectiveSelectedId}
              hoveredId={hoveredId}
              onSelect={setSelectedId}
              onHover={setHoveredId}
            />
            <AnatomyFigureSvg
              figure={anatomy}
              view="back"
              palette={palette}
              muscleById={muscleById}
              selectedId={effectiveSelectedId}
              hoveredId={hoveredId}
              onSelect={setSelectedId}
              onHover={setHoveredId}
            />
          </div>

          {activeWindow.workout_count === 0 && (
            <div className="border-t border-neutral-100 dark:border-neutral-800/80 pt-3 flex items-center justify-between gap-3 flex-wrap text-xs text-neutral-500 dark:text-neutral-400">
              <span>No completed workouts in the last {activeWindow.days} days.</span>
              {otherWindowHasWork && (
                <button
                  type="button"
                  onClick={() => setWindowKey(otherWindowKey)}
                  className="text-neutral-900 dark:text-white underline decoration-dotted underline-offset-2 hover:decoration-solid min-h-[44px] sm:min-h-0 inline-flex items-center"
                >
                  View {otherWindowKey}-day window
                </button>
              )}
            </div>
          )}
        </section>

        {/* Right: Selected Muscle Inspector + Ranked Breakdown */}
        <div className="space-y-4 sm:space-y-5 min-w-0">
          {selectedMuscle && (
            <section
              className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 overflow-hidden"
              data-muscle-inspector={selectedMuscle.id}
            >
              <div className="px-4 sm:px-5 py-3.5 sm:py-4 border-b border-neutral-100 dark:border-neutral-800/80 flex items-baseline justify-between gap-3">
                <div className="min-w-0">
                  <h2 className="font-body text-[17px] font-semibold text-neutral-900 dark:text-white truncate">
                    {selectedMuscle.label}
                  </h2>
                  <div className="text-[10.5px] uppercase tracking-[0.13em] text-neutral-500 dark:text-neutral-400 mt-0.5">
                    {formatSideLabel(selectedMuscle.side)} · {activeWindow.days}-day window
                  </div>
                </div>
                <span
                  className="inline-flex items-center gap-1.5 shrink-0 text-[11px] font-semibold uppercase tracking-[0.12em]"
                  style={{ color: palette.levelText[selectedMuscle.level] }}
                >
                  <span
                    className="inline-block w-2.5 h-2.5 rounded-[3px] border border-neutral-200/60 dark:border-neutral-800"
                    style={{ backgroundColor: palette.levels[selectedMuscle.level] }}
                    aria-hidden="true"
                  />
                  {MUSCLE_INTENSITY_LABELS[selectedMuscle.level]}
                </span>
              </div>

              {/* 2-up on mobile, 4-up on sm+ hairline-divided stats */}
              <div className="grid grid-cols-2 sm:grid-cols-4 border-b border-neutral-100 dark:border-neutral-800/80">
                <div className="px-4 py-3 border-r border-b sm:border-b-0 border-neutral-100 dark:border-neutral-800/80">
                  <div className="text-[9.5px] uppercase tracking-[0.13em] text-neutral-500 dark:text-neutral-400">
                    Effective sets
                  </div>
                  <div className="text-base font-semibold tabular-nums text-neutral-900 dark:text-white mt-0.5">
                    {formatSetCount(selectedMuscle.effective_sets)}
                  </div>
                </div>
                <div className="px-4 py-3 border-b sm:border-b-0 sm:border-r border-neutral-100 dark:border-neutral-800/80">
                  <div className="text-[9.5px] uppercase tracking-[0.13em] text-neutral-500 dark:text-neutral-400">
                    Direct / Sec
                  </div>
                  <div className="text-base font-semibold tabular-nums text-neutral-900 dark:text-white mt-0.5">
                    {selectedMuscle.direct_sets}
                    <span className="text-neutral-400 dark:text-neutral-500 font-normal">
                      {' / '}
                      {formatSetCount(selectedMuscle.secondary_sets)}
                    </span>
                  </div>
                </div>
                <div className="px-4 py-3 border-r border-neutral-100 dark:border-neutral-800/80">
                  <div className="text-[9.5px] uppercase tracking-[0.13em] text-neutral-500 dark:text-neutral-400">
                    Volume
                  </div>
                  <div className="text-base font-semibold tabular-nums text-neutral-900 dark:text-white mt-0.5 whitespace-nowrap">
                    {selectedMuscle.volume_kg > 0
                      ? formatVolume(selectedMuscle.volume_kg, lu)
                      : '—'}
                  </div>
                </div>
                <div className="px-4 py-3">
                  <div className="text-[9.5px] uppercase tracking-[0.13em] text-neutral-500 dark:text-neutral-400">
                    Last worked
                  </div>
                  <div className="text-xs font-medium tabular-nums text-neutral-900 dark:text-white mt-1 leading-snug">
                    {formatRecency(selectedMuscle.last_worked, selectedMuscle.days_since)}
                  </div>
                </div>
              </div>

              {selectedMuscle.cardio_minutes > 0 && (
                <div className="px-4 sm:px-5 py-2.5 border-b border-neutral-100 dark:border-neutral-800/80 text-[11px] tabular-nums text-neutral-500 dark:text-neutral-400">
                  Cardio stimulus · {selectedMuscle.cardio_minutes} min across{' '}
                  {selectedMuscle.cardio_sessions}{' '}
                  {selectedMuscle.cardio_sessions === 1 ? 'session' : 'sessions'}
                </div>
              )}

              <div className="px-4 sm:px-5 py-3">
                <div className="text-[10px] font-semibold uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400 mb-1.5">
                  Contributing exercises
                </div>
                {selectedMuscle.exercises.length === 0 ? (
                  <p className="text-xs text-neutral-500 dark:text-neutral-400 py-1.5">
                    No sets logged in the last {activeWindow.days} days.
                  </p>
                ) : (
                  <ul className="divide-y divide-neutral-100 dark:divide-neutral-800/80">
                    {selectedMuscle.exercises.map((ex) => {
                      const roleLabel =
                        ex.role === 'primary'
                          ? 'Primary'
                          : ex.role === 'secondary'
                            ? 'Secondary'
                            : 'Cardio'
                      const isStrength = ex.role !== 'cardio'
                      const summaryParts: string[] = []
                      if (isStrength) {
                        summaryParts.push(`${ex.sets} ${ex.sets === 1 ? 'set' : 'sets'}`)
                        if (ex.volume_kg > 0) {
                          summaryParts.push(formatVolume(ex.volume_kg, lu))
                        }
                      } else if (ex.cardio_minutes > 0) {
                        summaryParts.push(`${ex.cardio_minutes} min`)
                      }
                      summaryParts.push(
                        formatDay(ex.last_date, { month: 'short', day: 'numeric' }),
                      )

                      return (
                        <li
                          key={`${ex.name}-${ex.role}`}
                          className="py-2 first:pt-1 last:pb-0.5 flex items-center justify-between gap-3 min-h-[44px] sm:min-h-0"
                        >
                          <div className="min-w-0">
                            {isStrength ? (
                              <Link
                                to={`/workouts/exercise/${encodeURIComponent(ex.name)}`}
                                className="font-body text-[14px] font-medium text-neutral-900 dark:text-white underline decoration-dotted underline-offset-2 hover:decoration-solid truncate block"
                              >
                                {ex.name}
                              </Link>
                            ) : (
                              <span className="font-body text-[14px] font-medium text-neutral-900 dark:text-white truncate block">
                                {ex.name}
                              </span>
                            )}
                            <span className="text-[10px] uppercase tracking-[0.12em] text-neutral-500 dark:text-neutral-400">
                              {roleLabel}
                            </span>
                          </div>
                          <span className="text-[11px] tabular-nums text-neutral-600 dark:text-neutral-300 whitespace-nowrap shrink-0">
                            {summaryParts.join(' · ')}
                          </span>
                        </li>
                      )
                    })}
                  </ul>
                )}
              </div>
            </section>
          )}

          {/* Ranked Worked & Unworked Breakdown */}
          <section className="space-y-2.5">
            <div className="flex items-baseline justify-between gap-3">
              <h2 className="text-[11px] font-semibold uppercase tracking-[0.16em] text-neutral-900 dark:text-white">
                Muscle breakdown · {workedMuscles.length} worked
              </h2>
              <span className="text-[10px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400 tabular-nums">
                {unworkedMuscles.length} unworked
              </span>
            </div>

            <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 overflow-hidden">
              <ul className="divide-y divide-neutral-100 dark:divide-neutral-800/80">
                {rankedMuscles.map((m) => {
                  const selected = m.id === effectiveSelectedId
                  const fillPct = Math.round(Math.max(0, Math.min(1, m.intensity)) * 100)
                  const metricText =
                    m.effective_sets > 0
                      ? `${formatSetCount(m.effective_sets)} ${m.effective_sets === 1 ? 'set' : 'sets'}`
                      : m.cardio_minutes > 0
                        ? `${m.cardio_minutes}m`
                        : '0'
                  return (
                    <li key={m.id}>
                      <button
                        type="button"
                        onClick={() => setSelectedId(m.id)}
                        onMouseEnter={() => setHoveredId(m.id)}
                        onMouseLeave={() => setHoveredId(null)}
                        aria-pressed={selected}
                        className={`w-full px-4 sm:px-5 py-2.5 min-h-[44px] sm:min-h-0 flex items-center justify-between gap-3 text-left transition-colors ${
                          selected
                            ? 'bg-neutral-50 dark:bg-neutral-900/70'
                            : 'hover:bg-neutral-50/70 dark:hover:bg-neutral-900/40'
                        }`}
                      >
                        <span className="flex items-center gap-2.5 min-w-0 flex-1">
                          <span
                            className="inline-block w-2.5 h-2.5 rounded-[3px] shrink-0 border border-neutral-200/70 dark:border-neutral-800"
                            style={{ backgroundColor: palette.levels[m.level] }}
                            aria-hidden="true"
                          />
                          <span
                            className={`font-body text-[14px] truncate ${
                              selected
                                ? 'font-semibold text-neutral-900 dark:text-white'
                                : m.level === 'none'
                                  ? 'font-normal text-neutral-500 dark:text-neutral-400'
                                  : 'font-medium text-neutral-900 dark:text-white'
                            }`}
                          >
                            {m.label}
                          </span>
                        </span>

                        <span className="flex items-center gap-3 shrink-0">
                          <span
                            className="hidden sm:block w-20 h-1.5 rounded-full bg-neutral-100 dark:bg-neutral-900 overflow-hidden"
                            aria-hidden="true"
                          >
                            {fillPct > 0 && (
                              <span
                                className="block h-full rounded-full"
                                style={{
                                  width: `${Math.max(8, fillPct)}%`,
                                  backgroundColor: palette.levels[m.level],
                                }}
                              />
                            )}
                          </span>
                          <span className="text-xs tabular-nums text-neutral-700 dark:text-neutral-200 min-w-[58px] text-right">
                            {metricText}
                          </span>
                          <span
                            className="text-[10px] font-medium uppercase tracking-[0.11em] min-w-[64px] text-right"
                            style={{ color: palette.levelText[m.level] }}
                          >
                            {m.level === 'none' ? '—' : MUSCLE_INTENSITY_LABELS[m.level]}
                          </span>
                        </span>
                      </button>
                    </li>
                  )
                })}
              </ul>
            </div>
          </section>
        </div>
      </div>
    </div>
  )
}

export default MuscleHeatmap
