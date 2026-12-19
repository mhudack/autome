import { lazy, Suspense, useEffect, useState, useMemo, useRef, type KeyboardEvent } from 'react'
import { Link, Navigate, useNavigate, useSearchParams } from 'react-router-dom'
import { useQueryClient } from '@tanstack/react-query'
import { ModalDialog } from '../components/common/ModalDialog'
import { useWorkouts, useExercises, workoutsListQueryOptions } from '../hooks/useWorkouts'
import { useWorkoutsHome } from '../hooks/useWorkoutsHome'
import {
  useFitnessBrief,
  useOuraWidgetBrief,
  usePhenoAgeBrief,
  usePrsAllBrief,
  type BriefLift,
} from '../hooks/useFitnessBrief'
import { useOuraAuthStatus, useOuraConnect, useOuraReadiness, useOuraScores, useOuraSync, useOuraSyncStatus, useOuraVo2Max } from '../hooks/useOura'
import { usePelotonAuthStatus, usePelotonSync, usePelotonSyncStatus } from '../hooks/usePeloton'
import { PelotonConnectModal } from '../components/devices/PelotonConnectModal'
import { reportSyncRetry } from '../lib/deviceConnect'
import { useVitalsSummary } from '../hooks/useAppleHealth'
import { useWithingsAverages, useWithingsSummary } from '../hooks/useWithings'
import { useBloodTestTrends } from '../hooks/useBloodTests'
import { usePriorPhenotype } from '../components/common/PriorPhenotype'
import { usePreferences, useUpdatePreferences } from '../hooks/useTides'
import { useDebouncedValue } from '../hooks/useDebouncedValue'
import { LoadingSpinner } from '../components/common/LoadingSpinner'
import { EmptyState } from '../components/common/EmptyState'
import { ModuleSkeleton, SkeletonBlock } from '../components/common/ModuleSkeleton'
import {
  ACTION_PILL_CLS,
  SEARCH_CLS,
  SECONDARY_PILL_CLS,
  togglePillCls,
} from '../components/common/controls'
import { WorkoutDetailSheet, type SelectedWorkout } from '../components/WorkoutDetailSheet'
import { WorkoutRow } from '../components/workouts/WorkoutRow'
import { WalkingDayModal } from '../components/workouts/WalkingDayModal'
import { WorkoutSessionPill } from '../components/workouts/WorkoutSessionPill'
import { OngoingWorkoutBanner } from '../components/workouts/OngoingWorkoutBanner'
import { DomainImportStrip } from '../components/import/DomainImportStrip'
import {
  AgingProjectionChart,
  CalmLiftChart,
  InlineFitnessSpark,
  Vo2MaxTrendChart,
  Zone2WeeklyChart,
} from '../components/workouts/WorkoutsVisuals'
import { formatVo2MeasuredLabel, isVo2OutOfDate, shortVo2Tier, vo2SourceName } from '../lib/vo2Max'
import { FRESHNESS_DAYS } from '../lib/freshness'
import {
  ContextDrawerBody,
  GapDrawerBody,
  LiftDrawerBody,
  PillarDrawerBody,
  WorkoutsSlideOver,
} from '../components/workouts/WorkoutsDrawer'
import { useUnits } from '../hooks/useUnits'
import { formatDay } from '../lib/datetime'
import { formatLift } from '../lib/units'
import {
  DEFAULT_FOCUS_LIFTS,
  FOCUS_LIFTS_KEY,
  MAX_FOCUS_LIFTS,
  resolveFocusLifts,
} from '../lib/workouts'
import {
  buildWorkoutsBrief,
  formatBwRatio,
  type DnaLabContextItem,
  type FitnessGap,
  type FitnessPillar,
} from '../lib/workoutsBrief'
import { buildWorkoutsInsightsRedirect } from '../lib/insightsNav'

const MuscleHeatmap = lazy(() => import('../components/workouts/MuscleHeatmap'))

export type WorkoutsTab = 'overview' | 'strength' | 'muscles' | 'cardio' | 'log'
type StrengthViewMode = 'rows' | 'charts'

const WORKOUTS_TAB_ORDER: WorkoutsTab[] = [
  'overview',
  'strength',
  'muscles',
  'cardio',
  'log',
]

const VALID_WORKOUTS_TABS = new Set<WorkoutsTab>(WORKOUTS_TAB_ORDER)

const LOG_PAGE_SIZE = 20

function prefetchWorkoutsTab(tab: WorkoutsTab, queryClient: ReturnType<typeof useQueryClient>) {
  if (tab === 'muscles') void import('../components/workouts/MuscleHeatmap')
  if (tab === 'log') {
    void queryClient.prefetchQuery(workoutsListQueryOptions(LOG_PAGE_SIZE, 0, 'all'))
  }
}

export function resolveWorkoutsTab(searchParams: URLSearchParams): WorkoutsTab {
  const raw = searchParams.get('tab')
  if (raw && VALID_WORKOUTS_TABS.has(raw as WorkoutsTab)) {
    return raw as WorkoutsTab
  }
  return 'overview'
}

type DrawerTarget =
  | null
  | { kind: 'pillar'; id: FitnessPillar['id'] }
  | { kind: 'gap'; id: string }
  | { kind: 'lift'; name: string }
  | { kind: 'context'; id: string }

function FocusLiftsModal({ selected, onClose }: { selected: string[]; onClose: () => void }) {
  const [draft, setDraft] = useState<string[]>(selected)
  const [query, setQuery] = useState('')
  const [error, setError] = useState<string | null>(null)
  const search = useDebouncedValue(query.trim(), 200)
  const { data: exercises, isLoading } = useExercises(search || undefined, 100)
  const updatePrefs = useUpdatePreferences()
  const queryClient = useQueryClient()

  const selectedSet = useMemo(() => new Set(draft), [draft])
  const atLimit = draft.length >= MAX_FOCUS_LIFTS
  const isDefault =
    draft.length === DEFAULT_FOCUS_LIFTS.length &&
    draft.every((name, idx) => name === DEFAULT_FOCUS_LIFTS[idx])

  const toggle = (name: string) => {
    setError(null)
    setDraft((prev) => {
      if (prev.includes(name)) return prev.filter((x) => x !== name)
      if (prev.length >= MAX_FOCUS_LIFTS) return prev
      return [...prev, name]
    })
  }

  const move = (idx: number, delta: -1 | 1) => {
    const nextIdx = idx + delta
    if (nextIdx < 0 || nextIdx >= draft.length) return
    setDraft((prev) => {
      const copy = [...prev]
      const [item] = copy.splice(idx, 1)
      copy.splice(nextIdx, 0, item)
      return copy
    })
  }

  const save = async () => {
    setError(null)
    try {
      await updatePrefs.mutateAsync({ [FOCUS_LIFTS_KEY]: draft })
      void queryClient.invalidateQueries({ queryKey: ['workouts', 'fitness-brief'] })
      onClose()
    } catch {
      setError("Couldn't save focus lifts. Please try again.")
    }
  }

  return (
    <ModalDialog onClose={onClose} ariaLabel="Configure focus lifts" className="w-[calc(100%-2rem)] max-w-lg">
      <div className="bg-white dark:bg-black rounded-2xl w-full max-h-[85vh] flex flex-col border border-neutral-200 dark:border-neutral-800">
        <div className="p-4 border-b border-neutral-200 dark:border-neutral-800 flex items-center justify-between gap-3">
          <div>
            <h2 className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white">
              Focus lifts
            </h2>
            <p className="text-xs text-neutral-500 dark:text-neutral-400 mt-0.5 tabular-nums">
              {draft.length} / {MAX_FOCUS_LIFTS} selected
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close"
            className="text-neutral-400 hover:text-neutral-600 dark:hover:text-neutral-300 text-2xl leading-none"
          >
            &times;
          </button>
        </div>

        <div className="p-4 space-y-4 overflow-y-auto flex-1">
          <div>
            <div className="text-[10px] font-semibold uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400 mb-2">
              Selected
            </div>
            {draft.length === 0 ? (
              <p className="text-xs text-neutral-400 dark:text-neutral-500 py-2">
                No custom lifts picked — Autome will auto-track your most logged weighted lifts.
              </p>
            ) : (
              <ul className="divide-y divide-neutral-100 dark:divide-neutral-800 border border-neutral-200 dark:border-neutral-800 rounded-xl">
                {draft.map((name, idx) => (
                  <li key={name} className="px-3 py-2 flex items-center justify-between gap-2 text-sm">
                    <span className="text-neutral-900 dark:text-white truncate">{name}</span>
                    <span className="inline-flex items-center gap-1 shrink-0">
                      <button
                        type="button"
                        onClick={() => move(idx, -1)}
                        disabled={idx === 0}
                        aria-label={`Move ${name} up`}
                        className="px-1.5 py-0.5 text-xs rounded border border-neutral-200 dark:border-neutral-800 text-neutral-500 dark:text-neutral-400 hover:border-neutral-900 dark:hover:border-white disabled:opacity-30"
                      >
                        ↑
                      </button>
                      <button
                        type="button"
                        onClick={() => move(idx, 1)}
                        disabled={idx === draft.length - 1}
                        aria-label={`Move ${name} down`}
                        className="px-1.5 py-0.5 text-xs rounded border border-neutral-200 dark:border-neutral-800 text-neutral-500 dark:text-neutral-400 hover:border-neutral-900 dark:hover:border-white disabled:opacity-30"
                      >
                        ↓
                      </button>
                      <button
                        type="button"
                        onClick={() => toggle(name)}
                        aria-label={`Remove ${name}`}
                        className="px-1.5 py-0.5 text-xs rounded border border-neutral-200 dark:border-neutral-800 text-neutral-500 dark:text-neutral-400 hover:border-red-500 hover:text-red-500"
                      >
                        ×
                      </button>
                    </span>
                  </li>
                ))}
              </ul>
            )}
          </div>

          <div>
            <div className="text-[10px] font-semibold uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400 mb-2">
              Your exercises
            </div>
            <input
              type="search"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="Filter exercises..."
              aria-label="Filter exercises"
              className={`${SEARCH_CLS} w-full mb-2`}
            />
            <div className="border border-neutral-200 dark:border-neutral-800 rounded-xl max-h-60 overflow-y-auto divide-y divide-neutral-100 dark:divide-neutral-800">
              {isLoading ? (
                <div className="py-6 flex justify-center">
                  <LoadingSpinner size="sm" />
                </div>
              ) : !exercises?.length ? (
                <div className="py-6 text-center text-xs text-neutral-400 dark:text-neutral-500">
                  {search ? `No exercises matching "${search}".` : 'No logged exercises yet.'}
                </div>
              ) : (
                exercises.map((ex) => {
                  const isPicked = selectedSet.has(ex.exercise_name)
                  const disabled = !isPicked && atLimit
                  return (
                    <button
                      key={ex.exercise_name}
                      type="button"
                      onClick={() => toggle(ex.exercise_name)}
                      disabled={disabled}
                      className="w-full px-3 py-2 flex items-center justify-between gap-2 text-left text-sm hover:bg-neutral-50 dark:hover:bg-neutral-900 disabled:opacity-40 transition-colors"
                    >
                      <span className="min-w-0">
                        <span className="block text-neutral-900 dark:text-white truncate">
                          {ex.exercise_name}
                        </span>
                        <span className="text-[11px] tabular-nums text-neutral-400 dark:text-neutral-500">
                          {ex.workout_count} {ex.workout_count === 1 ? 'session' : 'sessions'}
                        </span>
                      </span>
                      <span
                        className={`shrink-0 px-2 py-0.5 rounded-full text-[10px] uppercase tracking-[0.1em] ${
                          isPicked
                            ? 'bg-neutral-900 dark:bg-white text-white dark:text-black'
                            : 'border border-neutral-200 dark:border-neutral-800 text-neutral-500 dark:text-neutral-400'
                        }`}
                      >
                        {isPicked ? 'Added' : '+ Add'}
                      </span>
                    </button>
                  )
                })
              )}
            </div>
          </div>

          {error && <p className="text-xs text-red-600 dark:text-red-400">{error}</p>}
        </div>

        <div className="p-4 border-t border-neutral-200 dark:border-neutral-800 flex items-center justify-between gap-2">
          <button
            type="button"
            onClick={() => setDraft([...DEFAULT_FOCUS_LIFTS])}
            disabled={isDefault || updatePrefs.isPending}
            className="text-xs text-neutral-500 dark:text-neutral-400 hover:text-neutral-900 dark:hover:text-white disabled:opacity-40"
          >
            Reset defaults
          </button>
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={onClose}
              disabled={updatePrefs.isPending}
              className={SECONDARY_PILL_CLS}
            >
              Cancel
            </button>
            <button
              type="button"
              onClick={save}
              disabled={updatePrefs.isPending}
              className={`${ACTION_PILL_CLS} disabled:opacity-50`}
            >
              {updatePrefs.isPending ? 'Saving…' : 'Save'}
            </button>
          </div>
        </div>
      </div>
    </ModalDialog>
  )
}

const LOG_SOURCE_FILTERS: Array<{ id: 'all' | 'manual' | 'peloton' | 'oura' | 'healthkit'; label: string }> = [
  { id: 'all', label: 'All' },
  { id: 'manual', label: 'Manual' },
  { id: 'peloton', label: 'Peloton' },
  { id: 'oura', label: 'Oura' },
  { id: 'healthkit', label: 'Apple Health' },
]

function WorkoutsLogTab() {
  const navigate = useNavigate()
  const [selectedWorkout, setSelectedWorkout] = useState<SelectedWorkout>(null)
  const [walkingDay, setWalkingDay] = useState<string | null>(null)
  const [sourceFilter, setSourceFilter] = useState<'all' | 'manual' | 'peloton' | 'oura' | 'healthkit'>('all')
  const [page, setPage] = useState(0)
  const pageSize = LOG_PAGE_SIZE

  const { data: workouts, isLoading, isPlaceholderData } = useWorkouts(
    pageSize,
    page * pageSize,
    sourceFilter,
    undefined,
    undefined,
    undefined,
    undefined,
    true,
    true,
  )

  const planned = useMemo(
    () =>
      (workouts ?? [])
        .filter((w) => w.status === 'planned')
        .sort((a, b) => (a.date ?? '').localeCompare(b.date ?? '')),
    [workouts],
  )
  const sessions = useMemo(
    () => (workouts ?? []).filter((w) => w.status !== 'planned'),
    [workouts],
  )

  const openPlan = (w: { id: string | number }) => navigate(`/workouts/log/${w.id}`)

  return (
    <div className="space-y-6">
      {planned.length > 0 && (
        <section className="space-y-3">
          <div className="flex items-baseline justify-between gap-3">
            <h2 className="text-[11px] font-semibold uppercase tracking-[0.16em] text-neutral-900 dark:text-white">
              Planned · {planned.length}
            </h2>
          </div>
          <div
            className={`bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 divide-y divide-neutral-100 dark:divide-neutral-800/80 overflow-hidden px-4 sm:px-5 transition-opacity ${
              isPlaceholderData ? 'opacity-60' : ''
            }`}
          >
            {planned.map((w) => (
              <WorkoutRow key={`plan-${w.id}`} workout={w} onClick={() => openPlan(w)} />
            ))}
          </div>
        </section>
      )}

      <section className="space-y-3">
        <div className="flex items-center justify-between gap-3 flex-wrap">
          <h2 className="text-[11px] font-semibold uppercase tracking-[0.16em] text-neutral-900 dark:text-white">
            Session log
          </h2>
          <span className="inline-flex items-center gap-1 text-xs">
            <button
              type="button"
              onClick={() => setPage((p) => Math.max(0, p - 1))}
              disabled={page === 0}
              className="px-2 py-0.5 rounded-full border border-neutral-200 dark:border-neutral-800 disabled:opacity-40 hover:border-neutral-900 dark:hover:border-white"
              aria-label="Previous page"
            >
              ‹
            </button>
            <span className="tabular-nums px-1 text-neutral-500 dark:text-neutral-400">{page + 1}</span>
            <button
              type="button"
              onClick={() => setPage((p) => p + 1)}
              disabled={isPlaceholderData || (workouts?.length ?? 0) < pageSize}
              className="px-2 py-0.5 rounded-full border border-neutral-200 dark:border-neutral-800 disabled:opacity-40 hover:border-neutral-900 dark:hover:border-white"
              aria-label="Next page"
            >
              ›
            </button>
          </span>
        </div>

        {/* Single-row horizontally scrollable source filter rail (THEME.md Mobile Contract) */}
        <div
          role="group"
          aria-label="Filter workouts by source"
          className="flex items-center gap-1.5 overflow-x-auto no-scrollbar [scrollbar-width:none] -mx-1 px-1 py-0.5"
        >
          {LOG_SOURCE_FILTERS.map((f) => (
            <button
              key={f.id}
              type="button"
              onClick={() => {
                setSourceFilter(f.id)
                setPage(0)
              }}
              className={`${togglePillCls(sourceFilter === f.id)} min-h-[44px] sm:min-h-0 shrink-0 whitespace-nowrap`}
            >
              {f.label}
            </button>
          ))}
        </div>

        <div
          className={`bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 overflow-hidden transition-opacity ${
            isPlaceholderData ? 'opacity-60' : ''
          }`}
        >
          {isLoading ? (
            <div className="divide-y divide-neutral-100 dark:divide-neutral-800 px-4 sm:px-5" aria-busy="true" aria-label="Loading sessions">
              {Array.from({ length: 6 }, (_, i) => (
                <div key={i} className="py-3.5 flex items-center justify-between gap-4" aria-hidden="true">
                  <div className="space-y-1.5 flex-1">
                    <SkeletonBlock className="h-4 w-44" />
                    <SkeletonBlock className="h-3 w-28" />
                  </div>
                  <SkeletonBlock className="h-4 w-16" />
                </div>
              ))}
            </div>
          ) : !sessions.length ? (
            <div className="py-10 text-center text-xs text-neutral-500 dark:text-neutral-400">
              No workouts logged yet.
            </div>
          ) : (
            <div className="px-4 sm:px-5">
              {sessions.map((w) => {
                const isWalkingDay = w.source === 'oura' && String(w.id).startsWith('walking:')
                return (
                  <WorkoutRow
                    key={`${w.source}-${w.id}`}
                    workout={w}
                    name={isWalkingDay ? w.name : undefined}
                    onClick={() =>
                      isWalkingDay
                        ? setWalkingDay(String(w.id).slice('walking:'.length))
                        : setSelectedWorkout({ id: w.id, source: w.source })
                    }
                  />
                )
              })}
            </div>
          )}
        </div>
      </section>

      <WorkoutDetailSheet
        selectedWorkout={selectedWorkout}
        onClose={() => setSelectedWorkout(null)}
      />

      {walkingDay && <WalkingDayModal day={walkingDay} onClose={() => setWalkingDay(null)} />}
    </div>
  )
}

export function Workouts() {
  const [searchParams] = useSearchParams()
  const insightsRedirect = buildWorkoutsInsightsRedirect(searchParams)
  if (insightsRedirect) {
    return <Navigate to={insightsRedirect} replace />
  }
  return <WorkoutsPage />
}

function WorkoutsPage() {
  const navigate = useNavigate()
  const units = useUnits()
  const lu = units.lifting

  const { data: home, isLoading: homeLoading } = useWorkoutsHome()
  // /api/workouts/home already reports `has_any` and `active`; only fall back
  // to /api/workouts/list?limit=1 if `home` settled without `has_any`.
  const { data: anyWorkouts, isLoading: anyLoading } = useWorkouts(
    1,
    0,
    'all',
    undefined,
    undefined,
    undefined,
    undefined,
    !homeLoading && home?.has_any == null,
  )
  const { data: ouraAuth } = useOuraAuthStatus()
  const { data: ouraSyncStatus } = useOuraSyncStatus()
  const ouraSync = useOuraSync()
  const { data: pelotonAuth } = usePelotonAuthStatus()
  const { data: pelotonSyncStatus } = usePelotonSyncStatus()
  const pelotonSync = usePelotonSync()
  const ouraConnect = useOuraConnect()
  const [pelotonModalOpen, setPelotonModalOpen] = useState(false)
  const { data: fitness, isLoading: briefLoading, isError: briefError } = useFitnessBrief()
  const { data: ouraWidget, isLoading: ouraWidgetLoading } = useOuraWidgetBrief()
  const { data: ouraReadiness, isLoading: ouraReadinessLoading } = useOuraReadiness(30)
  const { data: ouraScores } = useOuraScores(30)
  const { data: vo2Data } = useOuraVo2Max(365)
  const { data: vitalsData } = useVitalsSummary(180)
  const { data: withingsSummary } = useWithingsSummary()
  const { data: withingsAverages } = useWithingsAverages()
  const { data: phenoAge } = usePhenoAgeBrief()
  const { data: bloodTrends } = useBloodTestTrends()
  const { data: prior } = usePriorPhenotype()
  const { data: prsAll } = usePrsAllBrief()
  const { data: prefs } = usePreferences()

  const [searchParams, setSearchParams] = useSearchParams()
  const queryClient = useQueryClient()
  const activeTab: WorkoutsTab = resolveWorkoutsTab(searchParams)
  const setActiveTab = (tab: WorkoutsTab) => {
    const next = new URLSearchParams(searchParams)
    if (tab === 'overview') next.delete('tab')
    else next.set('tab', tab)
    setSearchParams(next)
  }
  const [strengthView, setStrengthView] = useState<StrengthViewMode>('rows')
  const [pickerOpen, setPickerOpen] = useState(false)
  const [drawerTarget, setDrawerTarget] = useState<DrawerTarget>(null)
  const tabRefs = useRef<(HTMLButtonElement | null)[]>([])

  const hasCustomFocusLifts = Array.isArray(prefs?.[FOCUS_LIFTS_KEY])
  const focusLifts = useMemo(() => {
    if (hasCustomFocusLifts) return resolveFocusLifts(prefs)
    if (fitness?.lifts?.length) {
      return fitness.lifts.map((l) =>
        l.variations && l.variations.length > 1 ? 'Deadlift (Barbell)' : l.exercise_name,
      )
    }
    return resolveFocusLifts(prefs)
  }, [hasCustomFocusLifts, prefs, fitness?.lifts])

  const liveWorkout = home?.active ?? null

  const brief = useMemo(
    () =>
      buildWorkoutsBrief({
        fitness,
        home,
        ouraWidget,
        ouraReadiness: ouraReadiness?.data,
        ouraScores: ouraScores?.data,
        vitals: vitalsData?.data,
        withingsSummary,
        withingsAverages,
        phenoAge,
        bloodTrends,
        priorEntries: prior?.entries,
        prsScores: prsAll?.scores,
        units,
        activeWorkout: liveWorkout,
      }),
    [
      fitness,
      home,
      ouraWidget,
      ouraReadiness?.data,
      ouraScores?.data,
      vitalsData?.data,
      withingsSummary,
      withingsAverages,
      phenoAge,
      bloodTrends,
      prior?.entries,
      prsAll?.scores,
      units,
      liveWorkout,
    ],
  )

  const empty = !homeLoading && !anyLoading && !anyWorkouts?.length && !liveWorkout && !home?.has_any
  const overviewPending =
    (briefLoading && !fitness) ||
    (homeLoading && !home) ||
    (activeTab === 'overview' &&
      !brief.readiness.available &&
      (ouraWidgetLoading || ouraReadinessLoading))

  const activePillar: FitnessPillar | null =
    drawerTarget?.kind === 'pillar'
      ? brief.verdict.find((v) => v.id === drawerTarget.id) ?? null
      : null
  const activeGap: FitnessGap | null =
    drawerTarget?.kind === 'gap'
      ? brief.gaps.find((g) => g.id === drawerTarget.id) ?? null
      : null
  const activeLift: BriefLift | null =
    drawerTarget?.kind === 'lift'
      ? brief.lifts.find((l) => l.exercise_name === drawerTarget.name) ?? null
      : null
  const activeContext: DnaLabContextItem | null =
    drawerTarget?.kind === 'context'
      ? brief.dnaAndLabs.find((c) => c.id === drawerTarget.id) ?? null
      : null

  const drawerResetKey = drawerTarget
    ? `${drawerTarget.kind}:${'id' in drawerTarget ? drawerTarget.id : drawerTarget.name}`
    : ''

  const tabs: { id: WorkoutsTab; label: string }[] = [
    { id: 'overview', label: 'Overview' },
    { id: 'strength', label: `Strength (${brief.lifts.length})` },
    { id: 'muscles', label: 'Muscles' },
    { id: 'cardio', label: 'Cardio & Aging' },
    { id: 'log', label: 'Log' },
  ]

  useEffect(() => {
    const idx = WORKOUTS_TAB_ORDER.indexOf(activeTab)
    const el = idx >= 0 ? tabRefs.current[idx] : null
    el?.scrollIntoView?.({ block: 'nearest', inline: 'nearest' })
  }, [activeTab])

  const onTabKeyDown = (e: KeyboardEvent<HTMLDivElement>) => {
    if (!['ArrowRight', 'ArrowLeft', 'Home', 'End'].includes(e.key)) return
    const idx = tabs.findIndex((t) => t.id === activeTab)
    if (idx === -1) return
    e.preventDefault()
    const nextIdx =
      e.key === 'ArrowRight'
        ? (idx + 1) % tabs.length
        : e.key === 'ArrowLeft'
          ? (idx - 1 + tabs.length) % tabs.length
          : e.key === 'Home'
            ? 0
            : tabs.length - 1
    setActiveTab(tabs[nextIdx].id)
    tabRefs.current[nextIdx]?.focus()
  }

  // Provenance subtitle matching Labs & DNA Clinical Brief
  const latestVo2Reading = vo2Data?.latest ?? null
  const vo2Stale = isVo2OutOfDate(vo2Data)
  const vo2Readings = vo2Stale ? [] : (vo2Data?.data ?? [])
  const vo2Tier = latestVo2Reading
    ? shortVo2Tier(latestVo2Reading.value, vo2Data?.age_years ?? fitness?.profile?.age_years, vo2Data?.sex ?? fitness?.profile?.sex)
    : null
  const metaParts: string[] = []
  if (home?.last_strength?.date) {
    metaParts.push(`Latest ${formatDay(home.last_strength.date, { month: 'short', day: 'numeric', year: 'numeric' })}`)
  }
  if (home?.week?.avg_sessions_8w != null) {
    metaParts.push(`${home.week.avg_sessions_8w} sessions/wk`)
  }
  if (ouraAuth?.connected) metaParts.push('Oura')
  if (pelotonAuth?.connected) metaParts.push('Peloton')
  if (latestVo2Reading && !vo2Stale) metaParts.push(`VO2 ${latestVo2Reading.value.toFixed(1)}`)
  else if (brief.agingProjection && !brief.agingProjection.vo2OutOfDate) metaParts.push('VO2 linked')
  if (brief.hasDnaOrLabs) metaParts.push('DNA & Labs linked')

  const anyWorkoutDeviceConnected = Boolean(ouraAuth?.connected || pelotonAuth?.connected)
  const syncingWorkoutDevices = Boolean(
    ouraSyncStatus?.running || ouraSync.isPending || pelotonSyncStatus?.running || pelotonSync.isPending,
  )
  const syncWorkoutDevices = () => {
    if (pelotonAuth?.connected) pelotonSync.mutate(undefined)
    if (ouraAuth?.connected) {
      reportSyncRetry('oura', 'manual')
      ouraSync.mutate(undefined)
    }
  }
  const manageWorkoutsDeviceTo =
    pelotonAuth?.connected && !ouraAuth?.connected
      ? '/settings#device-peloton'
      : ouraAuth?.connected && !pelotonAuth?.connected
        ? '/settings#device-oura'
        : '/settings#devices'

  return (
    <div className="space-y-4 sm:space-y-6">
      <div className="space-y-1">
        <div className="flex items-center justify-between gap-3">
          <h1 className="font-body text-2xl sm:text-[28px] font-semibold tracking-tight leading-tight text-neutral-900 dark:text-white">
            Workouts
          </h1>
          <div className="flex items-center gap-2 shrink-0">
            {anyWorkoutDeviceConnected && (
              <button
                type="button"
                onClick={syncWorkoutDevices}
                disabled={syncingWorkoutDevices}
                className={`${SECONDARY_PILL_CLS} disabled:opacity-50`}
              >
                {syncingWorkoutDevices ? 'Syncing' : 'Sync'}
              </button>
            )}
            <WorkoutSessionPill
              active={!!liveWorkout}
              loading={homeLoading && !home}
              onNew={() => navigate('/workouts/log')}
            />
          </div>
        </div>
        <p className="min-h-[17px] text-[11px] tabular-nums text-neutral-500 dark:text-neutral-400">
          {metaParts.length > 0 ? metaParts.join(' · ') : ''}
          {(pelotonSyncStatus?.error || ouraSyncStatus?.error) && (
            <span className="text-red-600 dark:text-red-400">
              {metaParts.length > 0 ? ' · ' : ''}
              {pelotonSyncStatus?.error || ouraSyncStatus?.error}
            </span>
          )}
          {(metaParts.length > 0 || pelotonSyncStatus?.error || ouraSyncStatus?.error) && ' · '}
          <Link
            to={manageWorkoutsDeviceTo}
            className="underline decoration-dotted underline-offset-2 hover:text-neutral-900 dark:hover:text-white"
          >
            {anyWorkoutDeviceConnected ? 'Manage devices' : 'Connect devices'}
          </Link>
        </p>
      </div>

      <DomainImportStrip domains="workouts" />

      {empty ? (
        <EmptyState
          title="No workouts yet"
          body={
            anyWorkoutDeviceConnected
              ? 'Log a strength session set by set; workouts from your connected devices appear here automatically.'
              : 'Log a strength session set by set, connect Oura or Peloton, or import a Strong CSV.'
          }
          actions={[
            { label: 'New workout', onClick: () => navigate('/workouts/log') },
            ...(pelotonAuth?.connected ? [] : [{ label: 'Connect Peloton', onClick: () => setPelotonModalOpen(true) }]),
            ...(ouraAuth?.connected ? [] : [{ label: 'Connect Oura', onClick: () => ouraConnect.mutate('empty_state') }]),
            { label: 'Import Strong CSV', to: '/upload?type=workouts&from=empty_state' },
          ]}
        />
      ) : (
        <div className="space-y-5 sm:space-y-8">
          {/* Zero-scrollbar underline tabs matching Labs & DNA */}
          <div
            role="tablist"
            aria-label="Workouts views"
            onKeyDown={onTabKeyDown}
            className="flex items-center gap-3.5 sm:gap-5 border-b border-neutral-200 dark:border-neutral-800 overflow-x-auto overflow-y-hidden no-scrollbar [scrollbar-width:none] print:hidden"
          >
            {tabs.map((tab, idx) => {
              const selected = activeTab === tab.id
              return (
                <button
                  key={tab.id}
                  id={`workouts-tab-${tab.id}`}
                  ref={(el) => {
                    tabRefs.current[idx] = el
                  }}
                  type="button"
                  role="tab"
                  tabIndex={selected ? 0 : -1}
                  aria-selected={selected}
                  onClick={() => setActiveTab(tab.id)}
                  onMouseEnter={() => prefetchWorkoutsTab(tab.id, queryClient)}
                  onFocus={() => prefetchWorkoutsTab(tab.id, queryClient)}
                  className={`relative shrink-0 min-h-[44px] sm:min-h-0 inline-flex items-center py-2.5 text-[10px] sm:text-[11px] font-medium uppercase tracking-[0.07em] sm:tracking-[0.14em] tabular-nums whitespace-nowrap transition-colors ${
                    selected
                      ? "text-neutral-900 dark:text-white after:content-[''] after:absolute after:inset-x-0 after:bottom-0 after:border-b-2 after:border-neutral-900 dark:after:border-white"
                      : 'text-neutral-500 dark:text-neutral-400 hover:text-neutral-900 dark:hover:text-white'
                  }`}
                >
                  {tab.label}
                </button>
              )
            })}
          </div>

          <div
            id={`workouts-panel-${activeTab}`}
            role="tabpanel"
            aria-labelledby={`workouts-tab-${activeTab}`}
          >
          {activeTab === 'log' ? (
            <div key="workouts-panel-log" className="space-y-5 sm:space-y-6">
              {!homeLoading && liveWorkout && <OngoingWorkoutBanner workout={liveWorkout} />}
              <WorkoutsLogTab />
            </div>
          ) : activeTab === 'muscles' ? (
            <div key="workouts-panel-muscles" className="space-y-5 sm:space-y-6">
              {!homeLoading && liveWorkout && <OngoingWorkoutBanner workout={liveWorkout} />}
              <Suspense fallback={<ModuleSkeleton title="Muscles" minHeightClass="min-h-[420px]" lines={5} />}>
                <MuscleHeatmap />
              </Suspense>
            </div>
          ) : overviewPending ? (
            <div key="workouts-overview-skeleton" className="space-y-6 sm:space-y-9" aria-busy="true" aria-label="Loading workouts overview">
              <ModuleSkeleton minHeightClass="min-h-[84px]" lines={2} />
              <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
                <ModuleSkeleton minHeightClass="min-h-[152px]" lines={3} />
                <ModuleSkeleton minHeightClass="min-h-[152px]" lines={3} />
                <ModuleSkeleton minHeightClass="min-h-[152px]" lines={3} />
              </div>
              <ModuleSkeleton title="Focus lifts" minHeightClass="min-h-[260px]" lines={4} />
            </div>
          ) : briefError && !fitness ? (
            <div key="workouts-brief-error" className="space-y-5 sm:space-y-6">
              {liveWorkout && <OngoingWorkoutBanner workout={liveWorkout} />}
              <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 px-5 py-6 text-center">
                <p className="prose-body text-[15px] text-neutral-600 dark:text-neutral-400 mx-auto">
                  Couldn&apos;t load your fitness brief right now. Refresh or switch to the Log tab to browse sessions.
                </p>
              </div>
            </div>
          ) : activeTab === 'overview' ? (
            <div key="workouts-overview-loaded" className="space-y-6 sm:space-y-9">
              {liveWorkout && <OngoingWorkoutBanner workout={liveWorkout} />}
              {/* 1. Today's readiness strip (only when wearable readiness/vitals exist) */}
              {brief.readiness.available && (
                <section data-workouts-section="readiness">
                  <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 px-3 py-3 sm:px-5 sm:py-4 flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3 sm:gap-5">
                    <div className="min-w-0 sm:min-w-[240px] flex-1 space-y-1">
                      <div className="flex items-center gap-2 text-[10px] font-semibold uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
                        <span
                          className={`inline-block w-1.5 h-1.5 rounded-full ${
                            brief.readiness.tone === 'good'
                              ? 'bg-green-600 dark:bg-green-400'
                              : brief.readiness.tone === 'bad'
                                ? 'bg-red-600 dark:bg-red-400'
                                : 'bg-neutral-400 dark:bg-neutral-500'
                          }`}
                        />
                        {brief.readiness.sourceLabel}
                      </div>
                      <p className="prose-body text-[14.5px] sm:text-[15px] text-neutral-900 dark:text-white">
                        {brief.readiness.headline}
                        {brief.readiness.plannedToday && (
                          <>
                            {' '}
                            <Link
                              to={`/workouts/log/${brief.readiness.plannedToday.id}`}
                              className="text-neutral-500 dark:text-neutral-400 underline decoration-dotted underline-offset-2 hover:text-neutral-900 dark:hover:text-white hover:decoration-solid"
                            >
                              {brief.readiness.plannedToday.name} planned
                              {brief.readiness.plannedToday.setCount ? ` (${brief.readiness.plannedToday.setCount} sets)` : ''}
                            </Link>
                          </>
                        )}
                      </p>
                    </div>
                    <div className="grid grid-cols-3 sm:flex sm:items-center gap-x-4 gap-y-2.5 sm:gap-5 pt-3 border-t border-neutral-100 dark:border-neutral-800/80 sm:border-0 sm:pt-0 w-full sm:w-auto min-w-0">
                      {brief.readiness.score != null && (
                        <div>
                          <div className="text-[9.5px] uppercase tracking-[0.13em] text-neutral-500 dark:text-neutral-400">
                            Readiness
                          </div>
                          <div
                            className={`text-[15px] font-semibold tabular-nums ${
                              brief.readiness.tone === 'good'
                                ? 'text-green-600 dark:text-green-400'
                                : brief.readiness.tone === 'bad'
                                  ? 'text-red-600 dark:text-red-400'
                                  : 'text-neutral-900 dark:text-white'
                            }`}
                          >
                            {brief.readiness.score}
                          </div>
                        </div>
                      )}
                      {brief.readiness.hrv != null && (
                        <div>
                          <div className="text-[9.5px] uppercase tracking-[0.13em] text-neutral-500 dark:text-neutral-400">
                            HRV
                          </div>
                          <div className="text-[15px] font-semibold tabular-nums text-neutral-900 dark:text-white">
                            {brief.readiness.hrv}
                            {brief.readiness.hrvDeltaPct != null && (
                              <span className="ml-1 text-[10.5px] font-normal text-neutral-500 dark:text-neutral-400">
                                {brief.readiness.hrvDeltaPct >= 0 ? '+' : '−'}
                                {Math.abs(brief.readiness.hrvDeltaPct)}%
                              </span>
                            )}
                          </div>
                        </div>
                      )}
                      {brief.readiness.rhr != null && (
                        <div>
                          <div className="text-[9.5px] uppercase tracking-[0.13em] text-neutral-500 dark:text-neutral-400">
                            RHR
                          </div>
                          <div className="text-[15px] font-semibold tabular-nums text-neutral-900 dark:text-white">
                            {brief.readiness.rhr}
                            {brief.readiness.rhrDeltaBpm != null && brief.readiness.rhrDeltaBpm !== 0 && (
                              <span className="ml-1 text-[10.5px] font-normal text-neutral-500 dark:text-neutral-400">
                                {brief.readiness.rhrDeltaBpm > 0 ? '+' : '−'}
                                {Math.abs(brief.readiness.rhrDeltaBpm)} bpm
                              </span>
                            )}
                          </div>
                        </div>
                      )}
                      {brief.readiness.sleepText && (
                        <div>
                          <div className="text-[9.5px] uppercase tracking-[0.13em] text-neutral-500 dark:text-neutral-400">
                            Sleep
                          </div>
                          <div className="text-[15px] font-semibold tabular-nums text-neutral-900 dark:text-white">
                            {brief.readiness.sleepText}
                          </div>
                        </div>
                      )}
                      {brief.readiness.tempText && (
                        <div>
                          <div className="text-[9.5px] uppercase tracking-[0.13em] text-neutral-500 dark:text-neutral-400">
                            Temp
                          </div>
                          <div
                            className={`text-[15px] font-semibold tabular-nums ${
                              brief.readiness.highTemp
                                ? 'text-red-600 dark:text-red-400'
                                : 'text-neutral-900 dark:text-white'
                            }`}
                          >
                            {brief.readiness.tempText}
                          </div>
                        </div>
                      )}
                    </div>
                  </div>
                </section>
              )}

              {/* 2. Are you getting fitter? · 3 pillars */}
              <section className="space-y-3" data-workouts-section="verdict">
                <div className="flex items-baseline justify-between gap-3 flex-wrap">
                  <h2 className="text-[11px] font-semibold uppercase tracking-[0.16em] text-neutral-900 dark:text-white">
                    Are you getting fitter? · {brief.verdict.length} pillars
                  </h2>
                  <span className="text-[10px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
                    Tap any pillar for trajectory &amp; evidence
                  </span>
                </div>

                <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 divide-y divide-neutral-100 dark:divide-neutral-800/80 overflow-hidden">
                  {brief.verdict.map((pillar) => {
                    const valCls =
                      pillar.tone === 'good'
                        ? 'text-green-600 dark:text-green-400'
                        : pillar.tone === 'bad'
                          ? 'text-red-600 dark:text-red-400'
                          : 'text-neutral-900 dark:text-white'
                    return (
                      <button
                        key={pillar.id}
                        type="button"
                        onClick={() => setDrawerTarget({ kind: 'pillar', id: pillar.id })}
                        className="w-full px-3 py-3 sm:px-5 sm:py-5 text-left block hover:bg-neutral-50/80 dark:hover:bg-neutral-900/50 transition-colors"
                      >
                        <div className="flex items-center sm:items-baseline justify-between gap-2.5 sm:gap-4">
                          <div className="min-w-0">
                            <span className="font-body text-[15.5px] sm:text-[17px] font-semibold text-neutral-900 dark:text-white">
                              {pillar.title}
                            </span>
                            <span className="hidden sm:inline font-body text-[14px] text-neutral-500 dark:text-neutral-400 ml-2.5">
                              {pillar.role}
                            </span>
                          </div>
                          <div className="flex items-center gap-2.5 sm:gap-4 shrink-0">
                            {pillar.points.length >= 2 && (
                              <>
                                <span className="flex md:hidden items-center justify-center w-[56px] h-[20px]">
                                  <InlineFitnessSpark points={pillar.points} tone={pillar.tone} width={56} height={20} />
                                </span>
                                <span className="hidden md:flex items-center justify-center w-[88px] h-[22px]">
                                  <InlineFitnessSpark points={pillar.points} tone={pillar.tone} />
                                </span>
                              </>
                            )}
                            <span className={`flex flex-col items-end sm:flex-row sm:items-baseline sm:gap-1.5 text-[15px] sm:text-base font-semibold tabular-nums whitespace-nowrap leading-tight ${valCls}`}>
                              <span>{pillar.value}</span>
                              {pillar.unit && (
                                <span className="text-[10.5px] sm:text-[11.5px] font-normal text-neutral-500 dark:text-neutral-400">
                                  {pillar.unit}
                                </span>
                              )}
                            </span>
                          </div>
                        </div>

                        <p className="mt-2 prose-body text-[14.5px] sm:text-[15px] text-neutral-600 dark:text-neutral-300">
                          {pillar.summary}
                        </p>

                        <div className="mt-2.5 flex items-baseline justify-between gap-3 text-[11px] text-neutral-500 dark:text-neutral-400">
                          <span className="tabular-nums min-w-0">{pillar.meta}</span>
                          <span className="shrink-0 whitespace-nowrap">
                            <span className="hidden sm:inline">Read more →</span>
                            <span className="sm:hidden text-neutral-400 dark:text-neutral-600" aria-hidden="true">›</span>
                          </span>
                        </div>
                      </button>
                    )
                  })}
                </div>
              </section>

              {/* 3. What needs attention · Balance & progression gaps */}
              {brief.gaps.length > 0 && (
                <section className="space-y-3" data-workouts-section="gaps">
                  <div className="flex items-baseline justify-between gap-3 flex-wrap">
                    <h2 className="text-[11px] font-semibold uppercase tracking-[0.16em] text-neutral-900 dark:text-white">
                      What needs attention · {brief.gaps.length}
                    </h2>
                    <span className="text-[10px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
                      Balance &amp; progression gaps
                    </span>
                  </div>

                  <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 divide-y divide-neutral-100 dark:divide-neutral-800/80 overflow-hidden">
                    {brief.gaps.map((gap) => (
                      <button
                        key={gap.id}
                        type="button"
                        onClick={() => setDrawerTarget({ kind: 'gap', id: gap.id })}
                        className="w-full px-4 sm:px-5 py-3.5 flex items-center justify-between gap-4 sm:grid sm:grid-cols-[230px_minmax(0,1fr)_auto] md:grid-cols-[260px_minmax(0,1fr)_auto] sm:items-center sm:gap-4 text-left hover:bg-neutral-50/80 dark:hover:bg-neutral-900/50 transition-colors"
                      >
                        <span className="min-w-0 font-body text-[15px] font-medium text-neutral-900 dark:text-white leading-snug">
                          {gap.title}
                        </span>
                        <span
                          data-col="role"
                          className="hidden sm:block min-w-0 truncate font-body text-[13.5px] text-neutral-500 dark:text-neutral-400"
                        >
                          {gap.role}
                        </span>
                        <span className="flex items-center justify-end gap-3 shrink-0">
                          <span
                            className={`text-sm tabular-nums whitespace-nowrap ${
                              gap.flag
                                ? 'text-red-600 dark:text-red-400 font-semibold'
                                : 'text-neutral-900 dark:text-neutral-100 font-medium'
                            }`}
                          >
                            {gap.value}
                            <span className="text-[11px] font-normal text-neutral-500 dark:text-neutral-400">
                              {' '}
                              {gap.unit}
                            </span>
                          </span>
                          <span className="text-neutral-400 dark:text-neutral-600 text-xs" aria-hidden="true">
                            ›
                          </span>
                        </span>
                      </button>
                    ))}
                  </div>
                </section>
              )}

              {/* 4. From your DNA & Labs (strictly T1/T2 & linked biomarkers) */}
              {brief.dnaAndLabs.length > 0 && (
                <section className="space-y-3" data-workouts-section="dna-labs">
                  <div className="flex items-baseline justify-between gap-3 flex-wrap">
                    <h2 className="text-[11px] font-semibold uppercase tracking-[0.16em] text-neutral-900 dark:text-white">
                      From your DNA &amp; Labs · {brief.dnaAndLabs.length}
                    </h2>
                    <span className="text-[10px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
                      Only T1/T2 evidence &amp; linked biomarkers
                    </span>
                  </div>
                  <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 divide-y divide-neutral-100 dark:divide-neutral-800/80 overflow-hidden">
                    {brief.dnaAndLabs.map((ctx) => (
                      <button
                        key={ctx.id}
                        type="button"
                        onClick={() => setDrawerTarget({ kind: 'context', id: ctx.id })}
                        className="w-full px-4 sm:px-5 py-3.5 sm:py-4 text-left block hover:bg-neutral-50/80 dark:hover:bg-neutral-900/50 transition-colors"
                      >
                        <div className="flex items-center justify-between gap-4 sm:grid sm:grid-cols-[230px_minmax(0,1fr)_auto] md:grid-cols-[260px_minmax(0,1fr)_auto] sm:items-center sm:gap-4">
                          <span className="min-w-0 font-body text-[15px] font-medium text-neutral-900 dark:text-white leading-snug">
                            {ctx.title}
                          </span>
                          <span
                            data-col="source"
                            className="hidden sm:block min-w-0 truncate font-body text-[13.5px] text-neutral-500 dark:text-neutral-400"
                          >
                            {ctx.source}
                          </span>
                          <span className="flex items-center justify-end gap-3.5 shrink-0">
                            <span className="hidden sm:inline text-[11px] text-neutral-500 dark:text-neutral-400 whitespace-nowrap">
                              {ctx.note}
                            </span>
                            <span
                              className={`text-sm tabular-nums whitespace-nowrap sm:min-w-[104px] text-right ${
                                ctx.flag
                                  ? 'text-red-600 dark:text-red-400 font-semibold'
                                  : 'text-neutral-900 dark:text-neutral-100 font-medium'
                              }`}
                            >
                              {ctx.value}
                            </span>
                            <span className="text-neutral-400 dark:text-neutral-600 text-xs" aria-hidden="true">
                              ›
                            </span>
                          </span>
                        </div>
                        <div className="sm:hidden mt-0.5 text-[11px] text-neutral-500 dark:text-neutral-400">
                          {ctx.source} · {ctx.note}
                        </div>
                        <p className="mt-1.5 prose-body text-[13.5px] sm:text-[14px] text-neutral-600 dark:text-neutral-400">
                          {ctx.briefSummary}
                        </p>
                      </button>
                    ))}
                  </div>
                </section>
              )}
            </div>
          ) : activeTab === 'strength' ? (
            <div className="space-y-9">
              {/* Key Lifts with Rows / Charts toggle + FocusLiftsModal */}
              <section className="space-y-3" data-workouts-section="strength-lifts">
                <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2.5 sm:gap-3">
                  <h2 className="text-[11px] font-semibold uppercase tracking-[0.16em] text-neutral-900 dark:text-white">
                    Key lifts · 90-day estimated 1RM
                  </h2>
                  <div className="flex items-center justify-between sm:justify-end gap-2">
                    <button
                      type="button"
                      onClick={() => setPickerOpen(true)}
                      className={SECONDARY_PILL_CLS}
                    >
                      Edit lifts
                    </button>
                    <div
                      role="group"
                      aria-label="Lift layout"
                      className="inline-flex items-center rounded-full border border-neutral-200 dark:border-neutral-800 bg-white dark:bg-black p-0.5 gap-0.5"
                    >
                      <button
                        type="button"
                        onClick={() => setStrengthView('rows')}
                        aria-pressed={strengthView === 'rows'}
                        className={`px-2.5 py-1 rounded-full text-[10px] uppercase tracking-[0.12em] transition-colors ${
                          strengthView === 'rows'
                            ? 'bg-neutral-900 dark:bg-white text-white dark:text-black'
                            : 'text-neutral-500 dark:text-neutral-400 hover:text-neutral-900 dark:hover:text-white'
                        }`}
                      >
                        Rows
                      </button>
                      <button
                        type="button"
                        onClick={() => setStrengthView('charts')}
                        aria-pressed={strengthView === 'charts'}
                        className={`px-2.5 py-1 rounded-full text-[10px] uppercase tracking-[0.12em] transition-colors ${
                          strengthView === 'charts'
                            ? 'bg-neutral-900 dark:bg-white text-white dark:text-black'
                            : 'text-neutral-500 dark:text-neutral-400 hover:text-neutral-900 dark:hover:text-white'
                        }`}
                      >
                        Charts
                      </button>
                    </div>
                  </div>
                </div>

                {!brief.lifts.length ? (
                  <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 px-5 py-8 text-center">
                    <p className="prose-body text-[15px] text-neutral-500 dark:text-neutral-400 mx-auto">
                      No weighted strength sets logged in the past year yet. Log a workout or pick custom focus lifts above.
                    </p>
                  </div>
                ) : strengthView === 'rows' ? (
                  <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 divide-y divide-neutral-100 dark:divide-neutral-800/80 overflow-hidden">
                    {brief.lifts.map((lift) => {
                      const tone =
                        lift.delta_90d_pct != null && lift.delta_90d_pct >= 3.0
                          ? 'good'
                          : lift.delta_90d_pct != null && lift.delta_90d_pct <= -3.0
                            ? 'bad'
                            : 'neutral'
                      const note = lift.is_pr
                        ? 'PR'
                        : lift.plateau
                          ? 'Plateau'
                          : lift.delta_90d_pct != null && lift.delta_90d_pct >= 3.0
                            ? 'Climbing'
                            : lift.delta_90d_pct != null && Math.abs(lift.delta_90d_pct) < 3.0
                              ? 'Steady'
                              : ''
                      return (
                        <button
                          key={lift.exercise_name}
                          type="button"
                          onClick={() => setDrawerTarget({ kind: 'lift', name: lift.exercise_name })}
                          className="w-full px-4 sm:px-5 py-3.5 flex items-center justify-between gap-4 sm:grid sm:grid-cols-[185px_minmax(0,1fr)_auto] sm:items-center sm:gap-4 text-left hover:bg-neutral-50/80 dark:hover:bg-neutral-900/50 transition-colors"
                        >
                          <span className="min-w-0 flex flex-col">
                            <span className="font-body text-[15px] font-medium text-neutral-900 dark:text-white truncate">
                              {lift.display_name}
                            </span>
                            {(lift.delta_90d_pct != null || note) && (
                              <span
                                className={`sm:hidden text-[11px] tabular-nums mt-0.5 ${
                                  tone === 'good'
                                    ? 'text-green-600 dark:text-green-400'
                                    : tone === 'bad'
                                      ? 'text-red-600 dark:text-red-400'
                                      : 'text-neutral-500 dark:text-neutral-400'
                                }`}
                              >
                                {lift.delta_90d_pct != null
                                  ? `${lift.delta_90d_pct >= 0 ? '+' : '−'}${Math.abs(lift.delta_90d_pct)}%`
                                  : ''}
                                {lift.delta_90d_pct != null && note ? ' · ' : ''}
                                {note}
                              </span>
                            )}
                          </span>
                          <span
                            data-col="role"
                            className="hidden sm:block min-w-0 truncate font-body text-[13.5px] text-neutral-500 dark:text-neutral-400"
                          >
                            {lift.role}
                          </span>
                          <span className="flex items-center justify-end gap-3.5 sm:gap-3 lg:gap-4 shrink-0">
                            <span
                              data-col="delta"
                              className={`hidden sm:inline-block min-w-[100px] text-right text-[11px] tabular-nums whitespace-nowrap ${
                                tone === 'good'
                                  ? 'text-green-600 dark:text-green-400'
                                  : tone === 'bad'
                                    ? 'text-red-600 dark:text-red-400'
                                    : 'text-neutral-500 dark:text-neutral-400'
                              }`}
                            >
                              {lift.delta_90d_pct != null
                                ? `${lift.delta_90d_pct >= 0 ? '+' : '−'}${Math.abs(lift.delta_90d_pct)}%`
                                : ''}
                              {lift.delta_90d_pct != null && note ? ' · ' : ''}
                              {note}
                            </span>
                            <span className="flex md:hidden items-center justify-center w-[52px] h-[18px] shrink-0">
                              <InlineFitnessSpark
                                points={lift.points.map((p) => p.e1rm_kg)}
                                tone={tone}
                                width={52}
                                height={18}
                              />
                            </span>
                            <span className="hidden md:flex items-center justify-center w-[88px] h-[22px] shrink-0">
                              <InlineFitnessSpark
                                points={lift.points.map((p) => p.e1rm_kg)}
                                tone={tone}
                              />
                            </span>
                            <span className="text-sm tabular-nums font-medium text-neutral-900 dark:text-neutral-100 whitespace-nowrap min-w-[76px] text-right">
                              {formatLift(lift.current_e1rm_kg, lu)}
                            </span>
                            <span className="text-neutral-400 dark:text-neutral-600 text-xs" aria-hidden="true">
                              ›
                            </span>
                          </span>
                        </button>
                      )
                    })}
                  </div>
                ) : (
                  <div className="grid grid-cols-1 md:grid-cols-2 gap-3.5">
                    {brief.lifts.map((lift) => {
                      const bwRatio = formatBwRatio(lift.current_e1rm_kg, brief.bodyWeightKg)
                      const valCls =
                        lift.delta_90d_pct != null && lift.delta_90d_pct >= 3.0
                          ? 'text-green-600 dark:text-green-400'
                          : lift.delta_90d_pct != null && lift.delta_90d_pct <= -3.0
                            ? 'text-red-600 dark:text-red-400'
                            : 'text-neutral-900 dark:text-white'
                      return (
                        <div
                          key={lift.exercise_name}
                          className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 hover:border-neutral-900 dark:hover:border-white p-4 flex flex-col gap-2.5 transition-colors"
                        >
                          <div className="flex items-baseline justify-between gap-3">
                            <div className="min-w-0">
                              <Link
                                to={`/workouts/exercise/${encodeURIComponent(lift.exercise_name)}`}
                                className="font-body text-[15px] font-medium text-neutral-900 dark:text-white underline decoration-dotted underline-offset-2 hover:decoration-solid truncate block"
                              >
                                {lift.display_name}
                              </Link>
                              <div className="font-body text-[12.5px] text-neutral-500 dark:text-neutral-400 truncate">
                                {lift.role}
                                {bwRatio ? ` · ${bwRatio}` : ''}
                              </div>
                            </div>
                            <div className={`text-sm font-semibold tabular-nums whitespace-nowrap shrink-0 ${valCls}`}>
                              {formatLift(lift.current_e1rm_kg, lu)}
                            </div>
                          </div>
                          <button
                            type="button"
                            onClick={() => setDrawerTarget({ kind: 'lift', name: lift.exercise_name })}
                            className="text-left"
                          >
                            <CalmLiftChart lift={lift} lu={lu} compact />
                          </button>
                          <div className="flex items-baseline justify-between gap-2 text-[10.5px] text-neutral-500 dark:text-neutral-400">
                            <span className="tabular-nums">
                              {lift.delta_90d_pct != null
                                ? `90d ${lift.delta_90d_pct >= 0 ? '+' : '−'}${Math.abs(lift.delta_90d_pct)}% · `
                                : ''}
                              PR {formatLift(lift.pr_e1rm_kg, lu)}
                            </span>
                            <button
                              type="button"
                              onClick={() => setDrawerTarget({ kind: 'lift', name: lift.exercise_name })}
                              className="hover:text-neutral-900 dark:hover:text-white"
                            >
                              Details →
                            </button>
                          </div>
                        </div>
                      )
                    })}
                  </div>
                )}
              </section>

              {/* Weekly Muscle-Group Balance */}
              {brief.muscleBalance.length > 0 && (
                <section className="space-y-3" data-workouts-section="muscle-balance">
                  <div className="flex items-baseline justify-between gap-3 flex-wrap">
                    <h2 className="text-[11px] font-semibold uppercase tracking-[0.16em] text-neutral-900 dark:text-white">
                      Weekly muscle-group balance
                    </h2>
                    <span className="text-[10px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
                      Hard sets / week (28d avg) vs. target band
                    </span>
                  </div>

                  <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 divide-y divide-neutral-100 dark:divide-neutral-800/80 overflow-hidden">
                    {brief.muscleBalance.map((row) => {
                      const maxScale = 16
                      const fillPct = Math.min(100, (row.weekly_sets / maxScale) * 100)
                      const tLeft = (row.target_low / maxScale) * 100
                      const tWidth = ((row.target_high - row.target_low) / maxScale) * 100
                      const isLow = row.status === 'low'
                      return (
                        <div
                          key={row.key}
                          className="px-4 sm:px-5 py-3.5 flex flex-col gap-2 sm:grid sm:grid-cols-[185px_1fr_98px] sm:items-center sm:gap-4"
                        >
                          <div className="min-w-0">
                            <div className="flex items-baseline justify-between gap-2">
                              <div className="font-body text-[14.5px] font-medium text-neutral-900 dark:text-white truncate">
                                {row.label}
                              </div>
                              <div
                                className={`sm:hidden text-xs tabular-nums whitespace-nowrap shrink-0 ${
                                  isLow
                                    ? 'text-red-600 dark:text-red-400 font-semibold'
                                    : 'text-neutral-900 dark:text-neutral-100 font-medium'
                                }`}
                              >
                                {row.weekly_sets}
                                <span className="text-neutral-400 dark:text-neutral-500 font-normal">
                                  {' '}
                                  / {row.target_low}–{row.target_high}
                                </span>
                              </div>
                            </div>
                            {row.top_exercises.length > 0 && (
                              <div className="text-[11px] text-neutral-500 dark:text-neutral-400 truncate mt-0.5">
                                {row.top_exercises.join(', ')}
                              </div>
                            )}
                          </div>
                          <div
                            className="relative h-2 rounded-full bg-neutral-100 dark:bg-neutral-900 overflow-hidden"
                            title={`Target: ${row.target_low}–${row.target_high} hard sets/wk`}
                          >
                            <div
                              className="absolute inset-y-0 bg-neutral-900/[0.06] dark:bg-neutral-50/[0.08] border-x border-dashed border-neutral-300 dark:border-neutral-700"
                              style={{ left: `${tLeft}%`, width: `${tWidth}%` }}
                            />
                            <div
                              className={`relative h-full rounded-full ${
                                isLow
                                  ? 'bg-red-600 dark:bg-red-400'
                                  : 'bg-neutral-900 dark:bg-neutral-100'
                              }`}
                              style={{ width: `${fillPct}%` }}
                            />
                          </div>
                          <div
                            className={`hidden sm:block text-xs tabular-nums sm:text-right whitespace-nowrap ${
                              isLow
                                ? 'text-red-600 dark:text-red-400 font-semibold'
                                : 'text-neutral-900 dark:text-neutral-100 font-medium'
                            }`}
                          >
                            {row.weekly_sets}
                            <span className="text-neutral-400 dark:text-neutral-500 font-normal">
                              {' '}
                              / {row.target_low}–{row.target_high}
                            </span>
                          </div>
                        </div>
                      )
                    })}
                  </div>
                </section>
              )}
            </div>
          ) : (
            /* Cardio & Aging tab */
            <div className="space-y-6 sm:space-y-9">
              {latestVo2Reading && (
                <section className="space-y-2.5 sm:space-y-3" data-workouts-section="vo2-max">
                  <div className="flex items-baseline justify-between gap-3 flex-wrap">
                    <h2 className="text-[11px] font-semibold uppercase tracking-[0.16em] text-neutral-900 dark:text-white">
                      VO2 max · Cardiorespiratory fitness
                    </h2>
                    <Link
                      to="/oura#vo2-max"
                      className="text-[10px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400 underline decoration-dotted underline-offset-2 hover:text-neutral-900 dark:hover:text-white"
                    >
                      Open in Biometrics →
                    </Link>
                  </div>
                  <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 px-3 py-3 sm:p-5 space-y-3">
                    <div className="flex items-baseline justify-between gap-3 flex-wrap">
                      <div className="flex items-baseline gap-2 tabular-nums">
                        <span className="text-2xl font-bold text-neutral-900 dark:text-white">
                          {latestVo2Reading.value.toFixed(1)}
                        </span>
                        <span className="text-xs text-neutral-500 dark:text-neutral-400">mL/kg/min</span>
                        {!vo2Stale && vo2Data?.delta != null && Math.abs(vo2Data.delta) >= 0.1 && (
                          <span
                            className={`text-xs font-medium ${
                              vo2Data.delta > 0
                                ? 'text-green-600 dark:text-green-400'
                                : 'text-red-600 dark:text-red-400'
                            }`}
                          >
                            {vo2Data.delta > 0 ? '+' : '−'}{Math.abs(vo2Data.delta).toFixed(1)}
                          </span>
                        )}
                      </div>
                      <div className="text-[11px] tabular-nums text-neutral-500 dark:text-neutral-400">
                        {[
                          vo2Tier?.label,
                          vo2SourceName(latestVo2Reading.source, latestVo2Reading.method),
                          formatVo2MeasuredLabel(latestVo2Reading.day, vo2Stale),
                        ]
                          .filter(Boolean)
                          .join(' · ')}
                      </div>
                    </div>
                    {vo2Readings.length > 0 ? (
                      <Vo2MaxTrendChart
                        readings={vo2Readings}
                        ageYears={vo2Data?.age_years ?? fitness?.profile?.age_years}
                        sex={vo2Data?.sex ?? fitness?.profile?.sex}
                      />
                    ) : (
                      <p className="border-t border-neutral-100 dark:border-neutral-800 pt-3 text-xs tabular-nums text-neutral-500 dark:text-neutral-400">
                        No VO2 max readings in the last {FRESHNESS_DAYS.vo2_max} days. Last recorded{' '}
                        {formatDay(latestVo2Reading.day, { month: 'short', day: 'numeric', year: 'numeric' })} (
                        {vo2SourceName(latestVo2Reading.source, latestVo2Reading.method)}).
                      </p>
                    )}
                  </div>
                </section>
              )}

              <section className="space-y-3" data-workouts-section="aging-curve">
                <div className="flex items-baseline justify-between gap-3 flex-wrap">
                  <h2 className="text-[11px] font-semibold uppercase tracking-[0.16em] text-neutral-900 dark:text-white">
                    Projected aerobic reserve · Age-to-90 model
                  </h2>
                  {brief.agingProjection && (
                    <span className="text-[10px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
                      VO2 max (mL/kg/min) · Age {brief.agingProjection.currentAge} → 90
                    </span>
                  )}
                </div>

                <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 px-3 py-3 sm:p-5 space-y-3 sm:space-y-4">
                  {brief.agingProjection ? (
                    <>
                      <p className="prose-body text-[15px] text-neutral-600 dark:text-neutral-300">
                        At <strong className="font-semibold text-neutral-900 dark:text-white">{brief.agingProjection.currentVo2} mL/kg/min</strong>
                        {(() => {
                          const quals = [
                            brief.agingProjection.vo2TierLabel,
                            brief.agingProjection.vo2OutOfDate && brief.agingProjection.vo2AsOf
                              ? `last recorded ${formatVo2MeasuredLabel(brief.agingProjection.vo2AsOf, true)}`
                              : null,
                          ].filter(Boolean)
                          return quals.length ? ` (${quals.join(' · ')})` : ''
                        })()}
                        , maintaining your aerobic and strength routine models a slower decline than sedentary aging, helping keep you above the ~18 mL/kg/min everyday independence floor through your 80s.
                      </p>
                      <AgingProjectionChart projection={brief.agingProjection} />
                      <p className="text-[11px] leading-relaxed text-neutral-500 dark:text-neutral-400">
                        Illustrative population-slope model (~6%/decade maintained training vs. ~10%/decade sedentary; decline often accelerates after age 70).{' '}
                        {brief.latestVo2Source === 'lab'
                          ? 'Based on your latest lab/CPET VO2 max — not a clinical forecast.'
                          : 'Wearable VO2 max is a submaximal estimate — not a clinical forecast.'}
                        {!brief.agingProjection.vo2TierLabel ? ' Add biological sex in your genome or profile to show sex-matched peer norms.' : ''}
                      </p>
                    </>
                  ) : (
                    <p className="prose-body text-[15px] text-neutral-600 dark:text-neutral-400">
                      {brief.hasAgeYears && !brief.hasVo2Max ? (
                        'No VO2 max reading on file yet. Sync Apple Watch outdoor walks/runs or upload a VO2 max / CPET lab result to plot your projected aerobic capacity curve through age 90.'
                      ) : !brief.hasAgeYears && brief.hasVo2Max ? (
                        <>
                          Add your date of birth in{' '}
                          <Link
                            to="/health-history"
                            className="text-neutral-900 dark:text-white underline decoration-dotted underline-offset-2 hover:decoration-solid"
                          >
                            Health History
                          </Link>{' '}
                          to plot your projected aerobic capacity curve through age 90.
                        </>
                      ) : (
                        <>
                          Sync Apple Watch VO2 max (or upload a VO2 max / CPET lab result) and add your date of birth in{' '}
                          <Link
                            to="/health-history"
                            className="text-neutral-900 dark:text-white underline decoration-dotted underline-offset-2 hover:decoration-solid"
                          >
                            Health History
                          </Link>{' '}
                          to plot your projected aerobic capacity curve through age 90.
                        </>
                      )}
                    </p>
                  )}

                  {(brief.phenoAgeText || brief.vascularAgeText || brief.leanMassText || brief.gripStrengthText) && (() => {
                    const cardCount = [
                      brief.phenoAgeText,
                      brief.vascularAgeText,
                      brief.leanMassText,
                      brief.gripStrengthText,
                    ].filter(Boolean).length
                    const leanSpansTwoMobile = cardCount === 3 && Boolean(brief.phenoAgeText && brief.vascularAgeText && brief.leanMassText)
                    return (
                    <div
                      className={`grid grid-cols-2 gap-2.5 sm:gap-3 pt-1 ${
                        cardCount >= 4 ? 'lg:grid-cols-4' : 'sm:grid-cols-3'
                      }`}
                    >
                      {brief.phenoAgeText && (
                        <Link
                          to="/biological-age"
                          className="rounded-xl bg-neutral-50 dark:bg-neutral-950 border border-neutral-100 dark:border-neutral-800/80 px-3.5 py-2.5 hover:border-neutral-900 dark:hover:border-white transition-colors"
                        >
                          <div className="text-[9.5px] uppercase tracking-[0.13em] text-neutral-500 dark:text-neutral-400">
                            Levine PhenoAge
                          </div>
                          <div className="mt-0.5 flex flex-col sm:flex-row sm:items-baseline sm:gap-1.5">
                            <span className="text-[15px] font-semibold tabular-nums whitespace-nowrap text-neutral-900 dark:text-white">
                              {brief.phenoAgeText}
                            </span>
                            {brief.phenoAgeDeltaText && (
                              <span className="text-[11px] font-normal tabular-nums text-neutral-500 dark:text-neutral-400">
                                ({brief.phenoAgeDeltaText})
                              </span>
                            )}
                          </div>
                        </Link>
                      )}
                      {brief.vascularAgeText && (
                        <Link
                          to="/oura"
                          className="rounded-xl bg-neutral-50 dark:bg-neutral-950 border border-neutral-100 dark:border-neutral-800/80 px-3.5 py-2.5 hover:border-neutral-900 dark:hover:border-white transition-colors"
                        >
                          <div className="text-[9.5px] uppercase tracking-[0.13em] text-neutral-500 dark:text-neutral-400">
                            Cardiovascular Age
                          </div>
                          <div className="mt-0.5 text-[15px] font-semibold tabular-nums whitespace-nowrap text-neutral-900 dark:text-white">
                            {brief.vascularAgeText}
                          </div>
                        </Link>
                      )}
                      {brief.leanMassText && (
                        <Link
                          to="/scales"
                          className={`${leanSpansTwoMobile ? 'col-span-2 sm:col-span-1 ' : ''}rounded-xl bg-neutral-50 dark:bg-neutral-950 border border-neutral-100 dark:border-neutral-800/80 px-3.5 py-2.5 hover:border-neutral-900 dark:hover:border-white transition-colors`}
                        >
                          <div className="text-[9.5px] uppercase tracking-[0.13em] text-neutral-500 dark:text-neutral-400">
                            {brief.leanMassIs7dAvg ? 'Lean Mass (7d avg)' : 'Lean Mass (Withings)'}
                          </div>
                          <div className="mt-0.5 flex flex-row flex-wrap items-baseline gap-x-1.5">
                            <span className="text-[15px] font-semibold tabular-nums whitespace-nowrap text-neutral-900 dark:text-white">
                              {brief.leanMassText}
                            </span>
                            {brief.leanMassDeltaText && (
                              <span className="text-[11px] font-normal tabular-nums text-neutral-500 dark:text-neutral-400">
                                ({brief.leanMassDeltaText})
                              </span>
                            )}
                          </div>
                        </Link>
                      )}
                      {brief.gripStrengthText && (
                        <Link
                          to="/blood?biomarker=Grip%20strength"
                          className="rounded-xl bg-neutral-50 dark:bg-neutral-950 border border-neutral-100 dark:border-neutral-800/80 px-3.5 py-2.5 hover:border-neutral-900 dark:hover:border-white transition-colors"
                        >
                          <div className="text-[9.5px] uppercase tracking-[0.13em] text-neutral-500 dark:text-neutral-400">
                            Grip Strength
                          </div>
                          <div className="mt-0.5 text-[15px] font-semibold tabular-nums whitespace-nowrap text-neutral-900 dark:text-white">
                            {brief.gripStrengthText}
                          </div>
                        </Link>
                      )}
                    </div>
                    )
                  })()}
                </div>
              </section>

              {/* Zone 2 & Zone 4-5 Consistency */}
              {brief.zone2Weeks.length > 0 && (
                <section className="space-y-3" data-workouts-section="zone2-weeks">
                  <div className="flex items-baseline justify-between gap-3 flex-wrap">
                    <h2 className="text-[11px] font-semibold uppercase tracking-[0.16em] text-neutral-900 dark:text-white">
                      Zone 2 aerobic consistency · {brief.zone2Weeks.length} weeks
                    </h2>
                    <span className="text-[10px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
                      Goal {brief.zone2GoalMinutes} min/wk
                      {brief.zone2RangeText ? ` (${brief.zone2RangeText})` : ''}
                      {brief.vigorousThresholdBpm ? ` · Green dot = Zone 4–5 (≥ ${brief.vigorousThresholdBpm} bpm)` : ''}
                    </span>
                  </div>
                  <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 px-2.5 py-3 sm:p-5">
                    <Zone2WeeklyChart weeks={brief.zone2Weeks} goalMinutes={brief.zone2GoalMinutes} />
                  </div>
                </section>
              )}
            </div>
          )}
          </div>
        </div>
      )}

      {pickerOpen && <FocusLiftsModal selected={focusLifts} onClose={() => setPickerOpen(false)} />}

      <WorkoutsSlideOver
        open={Boolean(activePillar || activeGap || activeLift || activeContext)}
        resetKey={drawerResetKey}
        onClose={() => setDrawerTarget(null)}
      >
        {activePillar ? (
          <PillarDrawerBody
            pillar={activePillar}
            agingProjection={brief.agingProjection}
            onClose={() => setDrawerTarget(null)}
          />
        ) : activeGap ? (
          <GapDrawerBody gap={activeGap} onClose={() => setDrawerTarget(null)} />
        ) : activeLift ? (
          <LiftDrawerBody
            lift={activeLift}
            lu={lu}
            bodyWeightKg={brief.bodyWeightKg}
            onClose={() => setDrawerTarget(null)}
          />
        ) : activeContext ? (
          <ContextDrawerBody item={activeContext} onClose={() => setDrawerTarget(null)} />
        ) : null}
      </WorkoutsSlideOver>
      {pelotonModalOpen && <PelotonConnectModal onClose={() => setPelotonModalOpen(false)} />}
    </div>
  )
}
