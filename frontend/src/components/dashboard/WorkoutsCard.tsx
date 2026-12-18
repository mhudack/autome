import { useMemo, useRef, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { LoadingSpinner } from '../common/LoadingSpinner'
import { CardAddButton } from '../common/CardAddButton'
import { DashboardCardEmpty, type DashboardEmptyAction } from './DashboardCardEmpty'
import { FIELD_CLS, togglePillCls } from '../common/controls'
import { useOuraConnect } from '../../hooks/useOura'
import { useStartPlannedWorkout } from '../../hooks/useWorkoutLog'
import { useToday, localDay } from '../../hooks/useToday'
import { useFitnessBrief } from '../../hooks/useFitnessBrief'
import {
  useWorkoutsHome,
  useEstimateWorkout,
  useSaveWorkout,
  newIdempotencyKey,
  type WorkoutEstimate,
  type WorkoutsHome,
  type EstimatedExercise,
  type EstimatedSet,
} from '../../hooks/useWorkoutsHome'
import {
  workoutsCardState,
  estimateErrorText,
  PARSE_FAILURE,
  trendRows,
  sessionsFrame,
  showZone2,
  showHardSets,
  liftTone,
  formatSignedPct,
  dashboardBriefGaps,
} from './workoutsCardState'
import { WorkoutTrendBands } from './WorkoutTrendBands'
import { InlineFitnessSpark } from '../workouts/WorkoutsVisuals'
import { OngoingWorkoutBanner } from '../workouts/OngoingWorkoutBanner'
import { useUnits } from '../../hooks/useUnits'
import { formatDay } from '../../lib/datetime'
import { daysSince, isOutOfDate } from '../../lib/freshness'
import { formatLift, toDistance, type Units } from '../../lib/units'
import { parseIsoAsOfDate, shortVo2Tier, vo2SourceName } from '../../lib/vo2Max'

/**
 * The dashboard's Workouts card: 90-day compound lifting trend, this week's
 * Zone 2+ progress bar, weekly hard sets & sessions, a compact Key Lifts
 * sparkline table (falling back to 12-week calm SVG trend bands when no
 * weighted lifts exist yet), and one crisp gap callout linking into /workouts.
 *
 * Loading, error, and empty states remain strictly gated on /api/workouts/home
 * so the card degrades gracefully if /api/workouts/fitness-brief is still
 * loading or unavailable.
 */

const CARD_CLS = 'bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 px-2.5 py-2.5 sm:p-4'
const TITLE_CLS = 'text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white'
// The food card's full-width ink button, so Estimate and Save read the same.
const WIDE_BUTTON_CLS =
  'w-full py-2 bg-neutral-900 dark:bg-white text-white dark:text-black rounded-full hover:opacity-80 ' +
  'disabled:opacity-50 font-medium text-xs uppercase tracking-[0.14em] flex items-center justify-center gap-2'
// 16px on a phone: iOS zooms into any field smaller than that (THEME.md, Type).
const INPUT_CLS = `${FIELD_CLS} block w-full min-w-0 text-base sm:text-sm`
const MICRO_LABEL_CLS = 'block text-[10px] uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500 mb-1'
const LINK_CLS = 'text-[11px] text-neutral-900 dark:text-white underline decoration-dotted underline-offset-2 hover:decoration-solid'

const MAX_TEXT = 2000

const SAVE_FAILURE = "Couldn't save the workout."

/** Quick add types, as the backend lists them: the label is sent as the
 *  name, the value as activity_type (docs/plans/hud-135-api.md). */
const QUICK_TYPES = [
  { label: 'Strength', activity: 'strength_training' },
  { label: 'Run', activity: 'running' },
  { label: 'Ride', activity: 'cycling' },
  { label: 'Swim', activity: 'swimming' },
  { label: 'Row', activity: 'rowing' },
  { label: 'Yoga', activity: 'yoga' },
  { label: 'Pilates', activity: 'pilates' },
  { label: 'HIIT', activity: 'hiit' },
  { label: 'Hike', activity: 'hiking' },
  { label: 'Workout', activity: 'other' },
] as const

/** Minutes from a field: null when blank, undefined when it isn't 1–600. */
function parseMinutes(v: string): number | null | undefined {
  if (v.trim() === '') return null
  const n = Number(v)
  return Number.isFinite(n) && n >= 1 && n <= 600 ? Math.round(n) : undefined
}

/** HH:MM from whatever the estimate sent, or blank. */
function asClock(v: string | null | undefined): string {
  const m = typeof v === 'string' ? /^(\d{2}):(\d{2})/.exec(v) : null
  return m ? `${m[1]}:${m[2]}` : ''
}

function asDay(v: string | null | undefined): string {
  return typeof v === 'string' && /^\d{4}-\d{2}-\d{2}$/.test(v) ? v : ''
}

function formatSet(s: EstimatedSet, u: Pick<Units, 'lifting' | 'distance'>): string {
  const parts: string[] = []
  if (s.weight_kg != null && s.reps != null) parts.push(`${formatLift(s.weight_kg, u.lifting)} × ${s.reps}`)
  else if (s.reps != null) parts.push(`× ${s.reps}`)
  else if (s.weight_kg != null) parts.push(formatLift(s.weight_kg, u.lifting))
  if (s.distance_meters != null) parts.push(`${Number(toDistance(s.distance_meters, u.distance).toFixed(2))} ${u.distance}`)
  if (s.duration_seconds != null) parts.push(`${Math.round(s.duration_seconds / 60)} min`)
  return parts.join(' ') || '1 set'
}

// ---- Logging ---------------------------------------------------------------

function ExercisePreview({ exercises }: { exercises: EstimatedExercise[] }) {
  const units = useUnits()
  if (!exercises.length) return null
  // Model output, rendered as text and only as text (S4).
  return (
    <ul className="divide-y divide-neutral-100 dark:divide-neutral-800 border-y border-neutral-100 dark:border-neutral-800">
      {exercises.map((ex, i) => (
        <li key={i} className="py-1.5">
          <div className="text-sm text-neutral-900 dark:text-white break-words">{String(ex.exercise_name ?? '')}</div>
          <div className="text-[11px] tabular-nums text-neutral-500 dark:text-neutral-400 break-words">
            {(ex.sets ?? []).map((st) => formatSet(st, units)).join(', ')}
          </div>
        </li>
      ))}
    </ul>
  )
}

function LogPanel({ today, onClose }: { today: string; onClose: () => void }) {
  const estimate = useEstimateWorkout()
  const save = useSaveWorkout()
  // A double tap can land before the disabled state renders; this catches it,
  // and the idempotency key catches anything that gets past (S8).
  const savingRef = useRef(false)

  const [tab, setTab] = useState<'describe' | 'quick'>('describe')
  const [text, setText] = useState('')
  const [parseFailed, setParseFailed] = useState(false)
  const [preview, setPreview] = useState<WorkoutEstimate | null>(null)
  const [previewKey, setPreviewKey] = useState('')
  const [name, setName] = useState('')
  const [date, setDate] = useState(today)
  const [startTime, setStartTime] = useState('')
  const [minutes, setMinutes] = useState('')

  const [quickType, setQuickType] = useState<number>(0)
  const [quickDate, setQuickDate] = useState(today)
  const [quickStart, setQuickStart] = useState('')
  const [quickMinutes, setQuickMinutes] = useState('')
  const [quickKey] = useState(newIdempotencyKey)

  const minutesNum = parseMinutes(minutes)
  const minutesOk = minutesNum !== undefined
  const quickMinutesNum = parseMinutes(quickMinutes)

  const handleEstimate = async () => {
    const t = text.trim()
    if (!t) return
    setParseFailed(false)
    save.reset()
    try {
      const r = await estimate.mutateAsync(t)
      const exercises = r?.exercises ?? []
      if (!exercises.length && r?.duration_minutes == null) {
        setParseFailed(true)
        return
      }
      setPreview(r)
      // The server issues the preview's key; the fallback is for a response
      // without one, so a save always carries a key of its own.
      setPreviewKey(typeof r.key === 'string' && r.key ? r.key : newIdempotencyKey())
      setName(typeof r.name === 'string' ? r.name : '')
      setDate(asDay(r.date) || today)
      setStartTime(asClock(r.start_time))
      setMinutes(r.duration_minutes != null ? String(Math.round(r.duration_minutes)) : '')
    } catch {
      // Shown from the mutation's error state.
    }
  }

  const submit = async (body: Parameters<typeof save.mutateAsync>[0]) => {
    if (savingRef.current) return
    savingRef.current = true
    try {
      await save.mutateAsync(body)
      onClose()
    } catch {
      // Shown from the mutation's error state.
    } finally {
      savingRef.current = false
    }
  }

  const saveDescribed = () => {
    if (!preview || !name.trim() || !date || minutesNum === undefined) return
    submit({
      key: previewKey,
      name: name.trim(),
      activity_type: preview.activity_type ?? null,
      timezone: preview.timezone ?? null,
      date,
      start_time: startTime || null,
      duration_minutes: minutesNum,
      exercises: preview.exercises ?? [],
    })
  }

  const saveQuick = () => {
    if (!quickDate || quickMinutesNum == null) return
    const t = QUICK_TYPES[quickType] ?? QUICK_TYPES[0]
    submit({
      key: quickKey,
      name: t.label,
      activity_type: t.activity,
      date: quickDate,
      start_time: quickStart || null,
      duration_minutes: quickMinutesNum,
    })
  }

  const switchTab = (next: 'describe' | 'quick') => {
    setTab(next)
    save.reset()
  }

  const dateField = (value: string, set: (v: string) => void) => (
    <label className="min-w-0">
      <span className={MICRO_LABEL_CLS}>Date</span>
      <input type="date" value={value} max={today} onChange={(e) => set(e.target.value)} className={INPUT_CLS} />
    </label>
  )
  const timeField = (value: string, set: (v: string) => void) => (
    <label className="min-w-0">
      <span className={MICRO_LABEL_CLS}>Start time</span>
      <input type="time" value={value} onChange={(e) => set(e.target.value)} className={INPUT_CLS} />
    </label>
  )
  const minutesField = (value: string, set: (v: string) => void) => (
    <label className="min-w-0">
      <span className={MICRO_LABEL_CLS}>Minutes</span>
      <input
        type="number" inputMode="numeric" min={1} max={600} step={1}
        value={value} onChange={(e) => set(e.target.value)} className={INPUT_CLS}
      />
    </label>
  )
  const saveLabel = save.isPending ? <><LoadingSpinner size="sm" /> Saving…</> : 'Save'
  const saveError = save.isError && <p className="text-sm text-red-500">{SAVE_FAILURE}</p>

  return (
    <div className={CARD_CLS}>
      <div className="flex items-center justify-between mb-3">
        <span className={TITLE_CLS}>New workout</span>
        <button
          type="button"
          onClick={onClose}
          className="text-sm text-neutral-500 dark:text-neutral-400 hover:text-neutral-700 dark:hover:text-neutral-200"
        >
          Cancel
        </button>
      </div>

      <div className="flex flex-wrap items-center gap-x-1 gap-y-2 mb-3">
        <button type="button" onClick={() => switchTab('describe')} className={togglePillCls(tab === 'describe')}>
          Describe
        </button>
        <button type="button" onClick={() => switchTab('quick')} className={togglePillCls(tab === 'quick')}>
          Quick add
        </button>
        <Link to="/workouts/log" className={`${LINK_CLS} ml-auto`}>Start live session</Link>
      </div>

      {tab === 'describe' && !preview && (
        <div className="space-y-3">
          <textarea
            value={text}
            onChange={(e) => { setText(e.target.value); setParseFailed(false) }}
            maxLength={MAX_TEXT}
            rows={3}
            autoFocus
            aria-label="Describe the workout"
            placeholder="Squat 115×3, bench 90×6, pull-ups, 67 min"
            className={`${INPUT_CLS} resize-none`}
          />
          {(estimate.isError || parseFailed) && (
            <p className="text-sm text-red-500">{parseFailed ? PARSE_FAILURE : estimateErrorText(estimate.error)}</p>
          )}
          <button
            type="button"
            onClick={handleEstimate}
            disabled={!text.trim() || estimate.isPending}
            className={WIDE_BUTTON_CLS}
          >
            {estimate.isPending ? <><LoadingSpinner size="sm" /> Estimating…</> : 'Estimate'}
          </button>
        </div>
      )}

      {tab === 'describe' && preview && (
        <div className="space-y-3">
          <label className="block min-w-0">
            <span className={MICRO_LABEL_CLS}>Name</span>
            <input
              type="text"
              value={name}
              maxLength={120}
              onChange={(e) => setName(e.target.value)}
              className={INPUT_CLS}
            />
          </label>
          <div className="grid grid-cols-2 sm:grid-cols-3 gap-2">
            {dateField(date, setDate)}
            {timeField(startTime, setStartTime)}
            {minutesField(minutes, setMinutes)}
          </div>
          <ExercisePreview exercises={preview.exercises ?? []} />
          <button
            type="button"
            onClick={() => { setPreview(null); save.reset() }}
            className="text-xs uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400 hover:opacity-60"
          >
            Re-estimate
          </button>
          {saveError}
          <button
            type="button"
            onClick={saveDescribed}
            disabled={save.isPending || !name.trim() || !date || !minutesOk}
            className={WIDE_BUTTON_CLS}
          >
            {saveLabel}
          </button>
        </div>
      )}

      {tab === 'quick' && (
        <div className="space-y-3">
          <div className="grid grid-cols-2 gap-2">
            <label className="min-w-0">
              <span className={MICRO_LABEL_CLS}>Type</span>
              <select value={quickType} onChange={(e) => setQuickType(Number(e.target.value))} className={INPUT_CLS}>
                {QUICK_TYPES.map((t, i) => <option key={t.activity} value={i}>{t.label}</option>)}
              </select>
            </label>
            {minutesField(quickMinutes, setQuickMinutes)}
            {dateField(quickDate, setQuickDate)}
            {timeField(quickStart, setQuickStart)}
          </div>
          {saveError}
          <button
            type="button"
            onClick={saveQuick}
            disabled={save.isPending || !quickDate || quickMinutesNum == null}
            className={WIDE_BUTTON_CLS}
          >
            {saveLabel}
          </button>
        </div>
      )}
    </div>
  )
}

// ---- Card ------------------------------------------------------------------

const MUTED_TEXT_CLS = 'text-sm text-neutral-500 dark:text-neutral-400'
const RETRY_CLS =
  'text-xs uppercase tracking-[0.14em] text-neutral-900 dark:text-white hover:opacity-60 disabled:opacity-50 shrink-0'
const PULSE_LABEL_CLS = 'text-[9.5px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400'
const PULSE_VAL_CLS = 'text-xl leading-7 sm:leading-7 font-bold tabular-nums'

/** Today's planned workouts (HUD-355), each with a Start that begins it and
 *  opens the logger. Past-dated plans are not sent here. */
function PlannedToday({ plans }: { plans: NonNullable<WorkoutsHome['planned_today']> }) {
  const navigate = useNavigate()
  const start = useStartPlannedWorkout()
  if (!plans.length) return null
  return (
    <ul className="mb-3 divide-y divide-neutral-100 dark:divide-neutral-800 border-y border-neutral-100 dark:border-neutral-800">
      {plans.map((p) => (
        <li key={p.id} className="flex items-center justify-between gap-3 min-h-[44px] py-1">
          <Link to={`/workouts/log/${p.id}`} className="min-w-0 text-sm text-neutral-900 dark:text-white truncate hover:opacity-60 transition-opacity">
            Today&apos;s plan: {p.name || 'Workout'}
          </Link>
          <button
            type="button"
            disabled={start.isPending}
            onClick={() => start.mutate(p.id, { onSuccess: (w) => navigate(`/workouts/log/${w.id}`) })}
            className="shrink-0 px-4 min-h-[44px] sm:min-h-0 sm:py-1 rounded-full bg-neutral-900 dark:bg-white text-white dark:text-black text-[11px] uppercase tracking-[0.14em] font-medium hover:opacity-80 disabled:opacity-50"
          >
            Start
          </button>
        </li>
      ))}
    </ul>
  )
}

export function WorkoutsCard() {
  const { data, isLoading, isError, refetch, isFetching } = useWorkoutsHome()
  const { data: fitness } = useFitnessBrief()
  const units = useUnits()
  // The same "today" the food card uses: the server's, where the person is.
  const { data: todayInfo } = useToday()
  const today = todayInfo?.date ?? localDay()
  const ouraConnect = useOuraConnect()
  const [adding, setAdding] = useState(false)

  const rows = useMemo(() => trendRows(today, data?.weeks), [today, data?.weeks])

  const vigorousByWeek = useMemo(() => {
    const map: Record<string, number> = {}
    for (const w of fitness?.cardio_zones?.weeks ?? []) {
      if (w?.week_start && typeof w.vigorous_minutes === 'number' && w.vigorous_minutes > 0) {
        map[w.week_start] = Math.round(w.vigorous_minutes)
      }
    }
    return map
  }, [fitness?.cardio_zones?.weeks])

  if (adding) return <LogPanel today={today} onClose={() => setAdding(false)} />

  const state = workoutsCardState({ isLoading, isError, data })
  const baseHeader = (
    <div className="flex items-center justify-between mb-2 sm:mb-3">
      <Link to="/workouts" className={`${TITLE_CLS} hover:opacity-60 transition-opacity`}>Workouts</Link>
      <CardAddButton label="New workout" onClick={() => setAdding(true)} />
    </div>
  )

  if (state.kind === 'loading') {
    // About the loaded card's height, so the page below doesn't jump as it lands.
    return (
      <div className={CARD_CLS}>
        {baseHeader}
        <div className="min-h-[14rem] flex items-center justify-center"><LoadingSpinner size="sm" /></div>
      </div>
    )
  }

  // A failed request is not an empty log: say so, rather than draw zeros.
  if (state.kind === 'error' || !data) {
    return (
      <div className={CARD_CLS}>
        {baseHeader}
        <div className="flex items-baseline justify-between gap-3">
          <p className={MUTED_TEXT_CLS}>Couldn&apos;t load workouts.</p>
          <button type="button" onClick={() => refetch()} disabled={isFetching} className={RETRY_CLS}>
            Retry
          </button>
        </div>
      </div>
    )
  }

  // Zone 2 that couldn't be read comes as null weeks: that band is left out
  // and the rest of the card stands.
  const goal = data.zone2_goal_minutes
  const zone2Meta =
    typeof goal === 'number' && goal > 0
      ? { goal, minBpm: data.zone2_range?.min_bpm ?? null, maxBpm: data.zone2_range?.max_bpm ?? null }
      : null
  const planned = <PlannedToday plans={data.planned_today ?? []} />
  const hasZone2 = zone2Meta != null && showZone2(rows)
  const useHardSetsBand = showHardSets(rows)

  if (state.kind === 'empty') {
    const actions: DashboardEmptyAction[] = [
      { label: 'Log workout', onClick: () => setAdding(true) },
      ...(state.connectOura
        ? [
            {
              label: 'Connect Oura',
              onClick: () => ouraConnect.mutate({ entry: 'empty_state', returnTo: '/' }),
              outline: true,
              disabled: ouraConnect.isPending,
            },
          ]
        : []),
    ]
    return (
      <div className={CARD_CLS}>
        {baseHeader}
        {planned}
        <DashboardCardEmpty
          body={
            state.connectOura
              ? 'Log your workouts to track weekly volume, strength progression, and Zone 2 cardio — or connect Oura to import detected sessions automatically.'
              : 'Log your workouts to track weekly training volume, strength progression, and Zone 2 cardio across your last 12 weeks.'
          }
          actions={actions}
          note={
            ouraConnect.error?.message ? (
              <p className="text-xs text-red-600 dark:text-red-400">{ouraConnect.error.message}</p>
            ) : undefined
          }
        />
        <WorkoutTrendBands rows={rows} zone2={zone2Meta} lastStrengthDaysAgo={data.last_strength?.days_ago} />
      </div>
    )
  }

  const topLifts = (fitness?.lifts ?? []).slice(0, 4)
  const hasLifts = topLifts.length > 0

  const sessions = data.week?.sessions ?? 0
  const avgSessions = data.week?.avg_sessions_8w ?? null
  const active = data.active

  const currentRow = rows.length ? rows[rows.length - 1] : null
  const currentZ2 = hasZone2 && currentRow?.z2 != null ? currentRow.z2 : null
  const z2Pct = currentZ2 != null && zone2Meta ? Math.min(100, Math.round((currentZ2 / zone2Meta.goal) * 100)) : 0
  const z2Good = currentZ2 != null && zone2Meta ? currentZ2 >= zone2Meta.goal * 0.8 : false

  const sIdx = fitness?.strength_index
  const sDelta = sIdx?.delta_90d_pct ?? null
  const sPoints = (sIdx?.series ?? []).map((p) => p.value)
  const sTone = liftTone(sDelta)
  const sToneCls =
    sTone === 'good'
      ? 'text-green-600 dark:text-green-400'
      : sTone === 'bad'
        ? 'text-red-600 dark:text-red-400'
        : 'text-neutral-900 dark:text-white'

  // VO2 max (HUD-489: strictly same-method trend & delta; HUD-503: omit stale
  // readings (>90d) from the live Workouts pulse so Col 3 falls back to weekly sessions).
  const vo2RefNow = parseIsoAsOfDate(fitness?.as_of)
  const vo2List = fitness?.vo2_max ?? []
  const latestVo2Raw = vo2List.length ? vo2List[vo2List.length - 1] : null
  const latestVo2 = latestVo2Raw && !isOutOfDate('vo2_max', latestVo2Raw.date, vo2RefNow) ? latestVo2Raw : null
  const vo2SameMethod = latestVo2
    ? vo2List.filter((p) => p.method === latestVo2.method && (daysSince(p.date, vo2RefNow) ?? Infinity) <= 365)
    : []
  const vo2Points = vo2SameMethod.slice(-12).map((p) => p.value)
  const vo2Delta =
    latestVo2 && vo2SameMethod.length >= 2
      ? Math.round((latestVo2.value - vo2SameMethod[0].value) * 10) / 10
      : null
  const vo2Tier = latestVo2
    ? shortVo2Tier(latestVo2.value, fitness?.profile?.age_years, fitness?.profile?.sex)
    : null
  const vo2Tone =
    vo2Tier?.tone === 'good' || (vo2Delta != null && vo2Delta >= 0.5)
      ? 'good'
      : vo2Tier?.tone === 'bad' || (vo2Delta != null && vo2Delta <= -1.0)
        ? 'bad'
        : 'neutral'

  const col1IsSessions = sDelta == null && !hasLifts
  const showThirdPulseCol = !(col1IsSessions && !latestVo2 && currentZ2 == null)
  const gaps = dashboardBriefGaps(fitness, hasZone2)
  const hasFlaggedGap = gaps.some((g) => g.flag)
  const latestSession = data.recent?.[0] ?? null

  return (
    <div className={CARD_CLS}>
      {baseHeader}

      {planned}

      {active && (
        <div className="mb-2.5">
          <OngoingWorkoutBanner workout={active} compact />
        </div>
      )}

      {/* ── Weekly pulse ──────────────────────────────────────────────────── */}
      <div
        className={`grid grid-cols-2 ${showThirdPulseCol ? 'sm:grid-cols-3' : 'sm:grid-cols-2'} gap-x-3 gap-y-2.5 sm:gap-x-0 sm:gap-y-0 sm:divide-x sm:divide-neutral-100 dark:sm:divide-neutral-800 pb-2.5 sm:pb-3 border-b border-neutral-100 dark:border-neutral-800`}
      >
        {/* Col 1: 90d Strength trajectory sparkline + compact delta (or sessions fallback) */}
        <Link to="/workouts" className="min-w-0 order-1 sm:pr-5 block group">
          {sDelta != null ? (
            <>
              <div className={PULSE_LABEL_CLS}>Strength · 90d</div>
              <div className="flex items-center gap-2 mt-1">
                {sPoints.length >= 2 ? (
                  <InlineFitnessSpark points={sPoints} tone={sTone} width={72} height={22} />
                ) : null}
                <span className={`text-base leading-7 sm:leading-7 font-bold tabular-nums whitespace-nowrap ${sToneCls}`}>
                  {formatSignedPct(sDelta, 1)}
                </span>
              </div>
              <div className="text-[10.5px] tabular-nums text-neutral-500 dark:text-neutral-400 truncate mt-0.5">
                {sIdx && sIdx.tracked_count > 0
                  ? `${sIdx.improving_count} of ${sIdx.tracked_count} lifts up`
                  : '90d composite e1RM'}
              </div>
            </>
          ) : hasLifts ? (
            <>
              <div className={PULSE_LABEL_CLS}>Key lifts tracked</div>
              <div className="flex items-baseline gap-1.5 mt-0.5 tabular-nums flex-wrap">
                <span className={`${PULSE_VAL_CLS} text-neutral-900 dark:text-white`}>{fitness?.lifts?.length ?? 0}</span>
                <span className="text-[11px] text-neutral-500 dark:text-neutral-400">building 90d trend</span>
              </div>
            </>
          ) : (
            <>
              <div className={PULSE_LABEL_CLS}>This week · Sessions</div>
              <div className="flex items-baseline gap-1 mt-0.5 tabular-nums flex-wrap">
                <span className={`${PULSE_VAL_CLS} text-neutral-900 dark:text-white`}>{sessions}</span>
                <span className="text-[11px] text-neutral-500 dark:text-neutral-400">{sessionsFrame(sessions)}</span>
              </div>
            </>
          )}
        </Link>

        {/* Col 2: Zone 2+ progress bar (or 8-week pace fallback) */}
        <div
          className={`min-w-0 ${
            showThirdPulseCol
              ? 'col-span-2 order-3 pt-2 border-t border-neutral-100 dark:border-neutral-800 sm:col-span-1 sm:order-2 sm:pt-0 sm:border-t-0 sm:px-5'
              : 'order-2 sm:pl-5'
          }`}
        >
          {currentZ2 != null && zone2Meta ? (
            <>
              <div className="flex items-baseline justify-between gap-2">
                <span className={PULSE_LABEL_CLS}>Zone 2+ · This week</span>
                <span className="text-[10px] tabular-nums text-neutral-400 dark:text-neutral-500">
                  {sessions} {sessions === 1 ? 'session' : 'sessions'}
                </span>
              </div>
              <div className="flex items-baseline gap-1.5 mt-0.5 tabular-nums">
                <span className={`${PULSE_VAL_CLS} text-neutral-900 dark:text-white`}>{currentZ2}</span>
                <span className="text-[11px] text-neutral-500 dark:text-neutral-400">/ {zone2Meta.goal} min</span>
              </div>
              <div className="h-1.5 rounded-full bg-neutral-900/[0.08] dark:bg-neutral-100/[0.10] overflow-hidden mt-1">
                <div
                  className={`h-full rounded-full transition-all ${
                    z2Good ? 'bg-green-600 dark:bg-green-400' : 'bg-neutral-900 dark:bg-neutral-100'
                  }`}
                  style={{ width: `${z2Pct}%` }}
                />
              </div>
            </>
          ) : (
            <>
              <div className={PULSE_LABEL_CLS}>Weekly pace · 8w avg</div>
              <div className="flex items-baseline gap-1.5 mt-0.5 tabular-nums flex-wrap">
                <span className={`${PULSE_VAL_CLS} text-neutral-900 dark:text-white`}>
                  {avgSessions != null ? avgSessions : '—'}
                </span>
                <span className="text-[11px] text-neutral-500 dark:text-neutral-400">sessions / wk</span>
              </div>
            </>
          )}
        </div>

        {/* Col 3: VO2 max (critical cardio metric), falling back to weekly sessions */}
        {showThirdPulseCol && (
          <div className="min-w-0 order-2 sm:order-3 sm:pl-5">
            {latestVo2 ? (
              <Link to="/oura#vo2-max" className="block group">
                <div className={PULSE_LABEL_CLS}>VO2 max</div>
                <div className="flex items-center gap-2 mt-0.5">
                  <div className="flex items-baseline gap-1 tabular-nums min-w-0">
                    <span
                      className={`${PULSE_VAL_CLS} ${
                        vo2Tone === 'good'
                          ? 'text-green-600 dark:text-green-400'
                          : vo2Tone === 'bad'
                            ? 'text-red-600 dark:text-red-400'
                            : 'text-neutral-900 dark:text-white'
                      }`}
                    >
                      {latestVo2.value.toFixed(1)}
                    </span>
                    <span className="text-[10.5px] text-neutral-500 dark:text-neutral-400">mL/kg</span>
                  </div>
                  {vo2Points.length >= 2 && (
                    <InlineFitnessSpark points={vo2Points} tone={vo2Tone} width={48} height={18} />
                  )}
                </div>
                <div className="text-[10.5px] tabular-nums text-neutral-500 dark:text-neutral-400 truncate mt-0.5">
                  {vo2Tier ? vo2Tier.label : vo2SourceName(latestVo2.source, latestVo2.method)}
                  {vo2Delta != null && Math.abs(vo2Delta) >= 0.1
                    ? ` · ${vo2Delta > 0 ? '+' : '−'}${Math.abs(vo2Delta).toFixed(1)}`
                    : ''}
                </div>
              </Link>
            ) : col1IsSessions ? (
              <>
                <div className={PULSE_LABEL_CLS}>Weekly pace · 8w avg</div>
                <div className="flex items-baseline gap-1.5 mt-0.5 tabular-nums flex-wrap">
                  <span className={`${PULSE_VAL_CLS} text-neutral-900 dark:text-white`}>
                    {avgSessions != null ? avgSessions : '—'}
                  </span>
                  <span className="text-[11px] text-neutral-500 dark:text-neutral-400">sessions / wk</span>
                </div>
              </>
            ) : (
              <>
                <div className={PULSE_LABEL_CLS}>This week</div>
                <div className="flex items-baseline gap-1.5 mt-0.5 tabular-nums flex-wrap">
                  <span className={`${PULSE_VAL_CLS} text-neutral-900 dark:text-white`}>{sessions}</span>
                  <span className="text-[11px] text-neutral-500 dark:text-neutral-400">
                    {sessions === 1 ? 'session' : 'sessions'}
                    {avgSessions != null ? ` · avg ${avgSessions}/wk` : ''}
                  </span>
                </div>
              </>
            )}
          </div>
        )}
      </div>

      {/* ── Body: Key lifts table (or 12w bands fallback when no lifts) ──── */}
      {hasLifts ? (
        <div className="divide-y divide-neutral-100 dark:divide-neutral-800/80">
          {topLifts.map((lift) => {
            const tone = liftTone(lift.delta_90d_pct)
            const deltaCls =
              tone === 'good'
                ? 'text-green-600 dark:text-green-400'
                : tone === 'bad'
                  ? 'text-red-600 dark:text-red-400'
                  : 'text-neutral-500 dark:text-neutral-400'
            const deltaLabel =
              lift.delta_90d_pct != null
                ? formatSignedPct(lift.delta_90d_pct, 1)
                : lift.is_pr
                  ? 'PR'
                  : ''
            return (
              <Link
                key={lift.exercise_name}
                to={`/workouts/exercise/${encodeURIComponent(lift.exercise_name)}`}
                className="flex items-center justify-between gap-2 py-2 min-h-[44px] sm:min-h-0 px-1 -mx-1 rounded-lg sm:grid sm:grid-cols-[165px_minmax(0,1fr)_72px_52px_78px_12px] md:grid-cols-[165px_minmax(0,1fr)_72px_88px_78px_12px] sm:items-center sm:gap-3 hover:bg-neutral-50/80 dark:hover:bg-neutral-900/50 transition-colors"
              >
                <span className="min-w-0 flex flex-col">
                  <span className="font-body text-[14px] font-medium text-neutral-900 dark:text-white truncate">
                    {lift.display_name}
                  </span>
                  {deltaLabel && (
                    <span className={`sm:hidden text-[11px] tabular-nums ${deltaCls}`}>
                      {deltaLabel}{lift.delta_90d_pct != null ? ' · 90d' : ''}
                    </span>
                  )}
                </span>
                <span className="hidden sm:block min-w-0 truncate font-body text-[12.5px] text-neutral-500 dark:text-neutral-400">
                  {lift.role}
                </span>
                <span className={`hidden sm:block text-[11px] tabular-nums text-right whitespace-nowrap ${deltaCls}`}>
                  {deltaLabel}
                </span>
                <span className="ml-auto sm:ml-0 flex md:hidden items-center justify-end w-[52px] h-[18px] shrink-0">
                  <InlineFitnessSpark points={lift.points.map((p) => p.e1rm_kg)} tone={tone} width={52} height={18} />
                </span>
                <span className="hidden md:flex items-center justify-end w-[88px] h-[22px] shrink-0">
                  <InlineFitnessSpark points={lift.points.map((p) => p.e1rm_kg)} tone={tone} width={88} height={22} />
                </span>
                <span className="text-[13px] font-semibold tabular-nums text-right text-neutral-900 dark:text-neutral-100 whitespace-nowrap">
                  {formatLift(lift.current_e1rm_kg, units.lifting)}
                </span>
                <span className="text-neutral-400 dark:text-neutral-600 text-xs text-right" aria-hidden="true">
                  ›
                </span>
              </Link>
            )
          })}
        </div>
      ) : (
        <WorkoutTrendBands
          rows={rows}
          zone2={zone2Meta}
          lastStrengthDaysAgo={data.last_strength?.days_ago}
          vigorousByWeek={vigorousByWeek}
          strengthMetric={useHardSetsBand ? 'hard_sets' : 'tonnage'}
        />
      )}

      {/* ── Gap callout / Full Brief link ─────────────────────────────────── */}
      {gaps.length > 0 ? (
        <div className="mt-2 px-2.5 py-2 sm:px-3 sm:py-2.5 rounded-xl bg-neutral-50 dark:bg-neutral-950 border border-neutral-100 dark:border-neutral-800/80 flex items-center justify-between gap-x-3 gap-y-1 flex-wrap">
          <span className="font-body text-[12.5px] sm:text-[13px] text-neutral-600 dark:text-neutral-400">
            <strong
              className={`font-medium ${
                hasFlaggedGap ? 'text-red-600 dark:text-red-400' : 'text-neutral-900 dark:text-white'
              }`}
            >
              {hasFlaggedGap ? 'Needs attention:' : 'Training note:'}
            </strong>{' '}
            {gaps.map((g) => g.text).join(' · ')}
          </span>
          <Link
            to="/workouts"
            className="text-[10px] uppercase tracking-[0.13em] text-neutral-900 dark:text-white underline decoration-dotted underline-offset-[3px] hover:decoration-solid whitespace-nowrap shrink-0"
          >
            Open full brief →
          </Link>
        </div>
      ) : (
        <div className="mt-2 pt-2 border-t border-neutral-100 dark:border-neutral-800 flex items-center justify-between gap-3 flex-wrap">
          <span className="font-body text-[12.5px] sm:text-[13px] text-neutral-500 dark:text-neutral-400 truncate">
            {latestSession
              ? `Latest: ${latestSession.name || 'Workout'}${latestSession.date ? ` · ${formatDay(latestSession.date, { month: 'short', day: 'numeric' })}` : ''}`
              : fitness
                ? 'Strength balance and cardio mix on track'
                : 'View training brief & history'}
          </span>
          <Link
            to="/workouts"
            className="text-[10px] uppercase tracking-[0.13em] text-neutral-900 dark:text-white underline decoration-dotted underline-offset-[3px] hover:decoration-solid whitespace-nowrap shrink-0"
          >
            Open full brief →
          </Link>
        </div>
      )}
    </div>
  )
}
