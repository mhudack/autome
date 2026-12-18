import { useMemo, useState } from 'react'
import { useParams, Link } from 'react-router-dom'
import { LineChart, Line, XAxis, YAxis, Tooltip, ResponsiveContainer } from 'recharts'
import {
  useExercises,
  useExerciseHistory,
  useExerciseProgress,
  useExerciseBacklinks,
} from '../hooks/useWorkouts'
import { LoadingSpinner } from '../components/common/LoadingSpinner'
import { ModuleSkeleton } from '../components/common/ModuleSkeleton'
import { Metric, MetricSlab } from '../components/common/Metric'
import { Section } from '../components/common/Section'
import { togglePillCls } from '../components/common/controls'
import { usePanelChrome, Band, PanelTooltip } from '../components/charts/panelKit'
import { formatDay } from '../lib/datetime'
import { useUnits } from '../hooks/useUnits'
import { formatLift, formatVolume, liftNumber, toLift, type LiftingUnit } from '../lib/units'
import { useExerciseVideos, type WorkoutVideo } from '../hooks/useWorkoutVideos'
import { WorkoutVideoPlayerModal } from '../components/workouts/WorkoutVideoPlayerModal'
import { formatVideoDuration } from '../lib/workoutVideos'

/** Brzycki. Above 36 reps the formula's denominator goes to zero and then
 *  negative, so a set that long reports its own weight instead. */
function e1rm(weight: number | null, reps: number | null): number | null {
  if (weight == null) return null
  if (reps == null || reps >= 37) return weight
  return Math.round(weight * (36 / (37 - reps)))
}

function fmtVolume(v: number | null | undefined, lu: LiftingUnit): string {
  if (v == null) return '--'
  return formatVolume(v, lu)
}

function fmtDate(d: string | null | undefined): string {
  if (!d) return '--'
  return formatDay(d, { day: 'numeric', month: 'short', year: 'numeric' })
}

/** The chart's series, in the person's lifting unit (HUD-425): the chart
 *  data is converted before it gets here, so these only label it. */
function metricsFor(lu: LiftingUnit) {
  const big = lu === 'lb' ? 'k lb' : 't'
  return {
    e1rm:   { label: 'Est. 1RM', unit: ` ${lu}`, axis: (v: number) => String(v) },
    weight: { label: 'Top set',  unit: ` ${lu}`, axis: (v: number) => String(v) },
    volume: { label: 'Volume',   unit: '',      axis: (v: number) => (v >= 1000 ? `${(v / 1000).toFixed(1)} ${big}` : String(v)) },
    reps:   { label: 'Reps',     unit: '',      axis: (v: number) => String(v) },
  } as const
}

type MetricKey = keyof ReturnType<typeof metricsFor>
const METRIC_KEYS: MetricKey[] = ['e1rm', 'weight', 'volume', 'reps']

export default function ExerciseDetail() {
  const { name } = useParams<{ name: string }>()
  // useExercises with `search=name` returns matching rows; pick the
  // canonical row whose name equals the URL slug case-insensitively.
  const { data: exercises, isLoading: statsLoading } = useExercises(name, 50)
  const exercise = useMemo(() => {
    if (!exercises) return null
    const lc = (name || '').toLowerCase()
    return exercises.find((e) => e.exercise_name.toLowerCase() === lc) || exercises[0] || null
  }, [exercises, name])

  const { data: progressData, isLoading: progressLoading } = useExerciseProgress(name || '')
  const { data: historyData, isLoading: historyLoading } = useExerciseHistory(name || '', 100)
  const { data: backlinksData } = useExerciseBacklinks(name || '', 50)
  const { data: exerciseVideosData } = useExerciseVideos(name || '')
  const [playingVideo, setPlayingVideo] = useState<WorkoutVideo | null>(null)
  const exerciseVideos = exerciseVideosData?.videos ?? []

  const [metric, setMetric] = useState<MetricKey>('e1rm')
  const { ink, axisStroke, cursorFill } = usePanelChrome()
  const lu = useUnits().lifting
  const METRICS = metricsFor(lu)

  // `date` stays the raw day so the shared axis and tooltip can format it —
  // panelAxis reads dataKey="date" and PanelTooltip titles itself from it.
  const chartData = useMemo(() => {
    if (!progressData?.data) return []
    const lift = (kg: number | null, dp: number) => (kg == null ? null : Number(toLift(kg, lu).toFixed(dp)))
    return progressData.data.map((d) => ({
      date: d.date,
      weight: lift(d.max_weight, 1),
      volume: lift(d.volume, 0),
      reps: d.max_reps,
      e1rm: lift(e1rm(d.max_weight, d.max_reps), lu === 'lb' ? 0 : 1),
    }))
  }, [progressData, lu])

  // Notes against this lift, newest first. The point of putting them here is
  // that the line and the reason for its shape are finally on one page:
  // "first bench session in ~7 weeks, US gym, plate weights" explains a dip
  // that otherwise reads as lost strength, and used to be findable only by
  // opening that one workout.
  const notedSessions = useMemo(() => {
    if (!progressData?.data) return []
    return progressData.data
      .filter((d) => d.notes && d.notes.length > 0)
      .map((d) => ({ date: d.date, workoutId: d.workout_id, notes: d.notes }))
      .reverse()
  }, [progressData])

  const best = useMemo(() => {
    const pick = (key: MetricKey) => {
      const vals = chartData.map((d) => d[key]).filter((v): v is number => v != null)
      return vals.length ? Math.max(...vals) : null
    }
    return { weight: pick('weight'), e1rm: pick('e1rm'), reps: pick('reps'), volume: pick('volume') }
  }, [chartData])

  // The most recent session with a figure for the metric on screen, and how
  // far off its best it is. A line with no number beside it makes you read
  // the axis to answer "where am I now", which is the first question.
  const latest = useMemo(() => {
    for (let i = chartData.length - 1; i >= 0; i--) {
      const v = chartData[i][metric]
      if (v != null) return { value: v, date: chartData[i].date }
    }
    return null
  }, [chartData, metric])

  if (!name) return null

  if (statsLoading && !exercises) {
    return (
      <div className="space-y-4 sm:space-y-6">
        <ModuleSkeleton title="Bests" minHeightClass="min-h-[130px]" lines={2} />
        <ModuleSkeleton title="Progress" minHeightClass="min-h-[320px]" lines={4} />
        <ModuleSkeleton title="History" minHeightClass="min-h-[260px]" lines={4} />
      </div>
    )
  }

  if (!exercise) {
    return (
      <div className="space-y-2">
        <Link
          to="/workouts"
          className="text-[10px] uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500 hover:text-neutral-900 dark:hover:text-white"
        >
          Workouts
        </Link>
        <h1 className="text-xl sm:text-2xl font-semibold text-neutral-900 dark:text-white">{name}</h1>
        <p className="text-sm text-neutral-500 dark:text-neutral-400">Nothing logged on this lift yet.</p>
      </div>
    )
  }

  const cfg = METRICS[metric]

  return (
    <div className="space-y-4 sm:space-y-6">
      <div className="flex items-end justify-between gap-3 flex-wrap">
        <div className="min-w-0">
          <Link
            to="/workouts"
            className="text-[10px] uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500 hover:text-neutral-900 dark:hover:text-white"
          >
            Workouts
          </Link>
          <h1 className="text-xl sm:text-2xl font-semibold text-neutral-900 dark:text-white">
            {exercise.exercise_name}
          </h1>
        </div>
        <span className="text-[10px] uppercase tracking-[0.14em] tabular-nums text-neutral-400 dark:text-neutral-500">
          {exercise.workout_count} sessions · {exercise.total_sets} sets ·{' '}
          since {fmtDate(exercise.first_performed)}
        </span>
      </div>

      <Section title="Bests">
        <MetricSlab className="grid-cols-2 sm:grid-cols-4">
          <Metric label="Top set" value={exercise.max_weight != null ? liftNumber(exercise.max_weight, lu) : '--'} unit={lu} size="compact" />
          <Metric label="Est. 1RM" value={best.e1rm ?? '--'} unit={lu} size="compact" />
          <Metric label="Reps in a set" value={best.reps ?? '--'} size="compact" />
          <Metric label="Total volume" value={fmtVolume(exercise.total_volume, lu)} size="compact" />
        </MetricSlab>
      </Section>

      <Section
        title="Progress"
        meta={
          <span className="inline-flex gap-1">
            {METRIC_KEYS.map((m) => (
              <button key={m} onClick={() => setMetric(m)} className={togglePillCls(metric === m)}>
                {METRICS[m].label}
              </button>
            ))}
          </span>
        }
      >
        <Band
          title=""
          height="h-56 sm:h-64"
          meta={
            latest && (
              <span className="tabular-nums">
                {cfg.axis(latest.value)}{cfg.unit} on {fmtDate(latest.date)}
                {best[metric] != null && best[metric]! > latest.value && (
                  <> · best {cfg.axis(best[metric]!)}{cfg.unit}</>
                )}
              </span>
            )
          }
        >
          {progressLoading ? (
            <div className="flex h-full items-center justify-center">
              <LoadingSpinner size="lg" />
            </div>
          ) : chartData.length ? (
            <ResponsiveContainer width="100%" height="100%">
              <LineChart data={chartData} margin={{ top: 6, right: 6, left: 0, bottom: 0 }}>
                {/* Not the shared panelAxis: that prints day and month, which
                    is right for a fortnight of sleep and useless across seven
                    years of squatting — the ticks read "Apr 9, Dec 28, Jan 13"
                    with no way to tell which year any of them is. */}
                <XAxis
                  dataKey="date"
                  tick={{ fontSize: 10 }}
                  stroke={axisStroke}
                  tickLine={false}
                  axisLine={false}
                  interval="preserveStartEnd"
                  minTickGap={28}
                  tickFormatter={(d: string) =>
                    formatDay(d, { month: 'short', year: '2-digit' })}
                />
                <YAxis
                  tick={{ fontSize: 10 }}
                  stroke={axisStroke}
                  tickLine={false}
                  axisLine={false}
                  width={38}
                  domain={['dataMin - 5', 'dataMax + 5']}
                  tickFormatter={cfg.axis}
                />
                <Tooltip
                  cursor={{ stroke: axisStroke, strokeWidth: 1, fill: cursorFill }}
                  content={
                    <PanelTooltip
                      rows={(d: Record<MetricKey, number | null>) => (
                        <div className="tabular-nums text-neutral-600 dark:text-neutral-300">
                          {METRIC_KEYS.map((m) =>
                            d[m] == null ? null : (
                              <div key={m}>
                                {METRICS[m].label} {METRICS[m].axis(d[m]!)}{METRICS[m].unit}
                              </div>
                            ),
                          )}
                        </div>
                      )}
                    />
                  }
                />
                {/* One series, so it is drawn in ink — the metric pills above
                    say which, and a hue would only be decoration. */}
                <Line
                  type="monotone"
                  dataKey={metric}
                  stroke={ink}
                  strokeWidth={2}
                  dot={false}
                  activeDot={{ r: 3 }}
                  connectNulls
                />
              </LineChart>
            </ResponsiveContainer>
          ) : (
            <div className="flex h-full items-center justify-center text-sm text-neutral-500 dark:text-neutral-400">
              Nothing to plot yet.
            </div>
          )}
        </Band>
      </Section>

      {exerciseVideos.length > 0 && (
        <Section title="Videos" meta={<span className="tabular-nums">{exerciseVideos.length}</span>}>
          <div className="grid grid-cols-2 sm:grid-cols-3 md:grid-cols-4 gap-2.5">
            {exerciseVideos.map((v) => {
              const dur = formatVideoDuration(v.duration_seconds)
              const setLabel =
                v.set_id != null && v.weight_kg != null && v.reps != null
                  ? `${formatLift(v.weight_kg, lu)} × ${v.reps}`
                  : v.set_id != null && v.reps != null
                    ? `${v.reps} reps`
                    : v.set_id != null && v.set_order != null
                      ? `Set ${v.set_order}`
                      : 'Exercise clip'
              return (
                <button
                  key={v.id}
                  type="button"
                  onClick={() => setPlayingVideo(v)}
                  className="text-left group rounded-xl border border-neutral-200 dark:border-neutral-800 overflow-hidden bg-white dark:bg-black hover:border-neutral-900 dark:hover:border-white transition-colors"
                >
                  <div className="relative aspect-video bg-neutral-950 flex items-center justify-center overflow-hidden">
                    {v.thumbnail_url && (
                      <img
                        src={v.thumbnail_url}
                        alt=""
                        className="w-full h-full object-cover opacity-85 group-hover:opacity-100 transition-opacity"
                      />
                    )}
                    <span className="absolute w-8 h-8 rounded-full bg-black/60 text-white flex items-center justify-center">
                      <svg className="w-4 h-4 ml-0.5" fill="currentColor" viewBox="0 0 24 24">
                        <path d="M8 5v14l11-7z" />
                      </svg>
                    </span>
                    {dur && (
                      <span className="absolute bottom-1.5 right-1.5 px-1.5 py-0.5 rounded bg-black/75 text-[10px] tabular-nums text-white">
                        {dur}
                      </span>
                    )}
                  </div>
                  <div className="px-2.5 py-2 space-y-0.5">
                    <div className="text-xs font-medium tabular-nums text-neutral-900 dark:text-white truncate">
                      {setLabel}
                    </div>
                    <div className="text-[10px] uppercase tracking-[0.12em] tabular-nums text-neutral-400 dark:text-neutral-500">
                      {fmtDate(v.workout_date)}
                    </div>
                  </div>
                </button>
              )
            })}
          </div>
        </Section>
      )}

      {notedSessions.length > 0 && (
        <Section title="Notes" meta={<span className="tabular-nums">{notedSessions.length}</span>}>
          <div className="divide-y divide-neutral-100 dark:divide-neutral-800">
            {notedSessions.map((sess) => (
              <div key={`${sess.workoutId}-${sess.date}`} className="py-2.5 first:pt-0 last:pb-0">
                <Link
                  to={`/workouts/manual/${sess.workoutId}`}
                  className="text-[10px] uppercase tracking-[0.14em] tabular-nums text-neutral-400 dark:text-neutral-500 hover:text-neutral-900 dark:hover:text-white"
                >
                  {fmtDate(sess.date)}
                </Link>
                {sess.notes.map((n, i) => (
                  <p key={i} className="prose-body text-[15px] text-neutral-700 dark:text-neutral-300 mt-1 whitespace-pre-wrap">
                    {n.kind !== 'workout' && (
                      <span className="font-mono text-[10px] uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500 mr-2">
                        {n.kind}
                      </span>
                    )}
                    {n.text}
                  </p>
                ))}
              </div>
            ))}
          </div>
        </Section>
      )}

      <Section
        title="History"
        meta={
          historyData?.total_workouts != null && (
            <span className="tabular-nums">{historyData.total_workouts} sessions</span>
          )
        }
      >
        {historyLoading ? (
          <div className="flex justify-center py-8">
            <LoadingSpinner />
          </div>
        ) : historyData?.history.length ? (
          <div>
            {/* Header and rows are the same kind of element with the same
                widths — a table header over flex rows is how a column heading
                ends up sitting beside its own column. */}
            <div className="flex items-baseline gap-3 px-2 pb-1.5 border-b border-neutral-200 dark:border-neutral-800 text-[10px] uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500">
              <span className="w-24 shrink-0">Date</span>
              <span className="flex-1 min-w-0 hidden sm:block">Session</span>
              <span className="flex-1 min-w-0">Sets</span>
              <span className="w-16 shrink-0 text-right">Top</span>
              <span className="w-16 shrink-0 text-right">Volume</span>
            </div>
            {historyData.history.map((h) => (
              <Link
                key={`${h.workout_id}-${h.date}`}
                to={`/workouts/manual/${h.workout_id}`}
                className="flex items-baseline gap-3 px-2 py-1.5 border-b border-neutral-100 dark:border-neutral-800 hover:bg-neutral-50 dark:hover:bg-neutral-950 transition-colors"
              >
                <span className="w-24 shrink-0 text-[10px] tabular-nums text-neutral-500 dark:text-neutral-400">
                  {fmtDate(h.date)}
                </span>
                <span className="flex-1 min-w-0 hidden sm:block truncate text-sm text-neutral-900 dark:text-white">
                  {h.workout_name || '--'}
                </span>
                <span className="flex-1 min-w-0 truncate text-[11px] tabular-nums text-neutral-500 dark:text-neutral-400">
                  {h.sets_summary || '--'}
                </span>
                <span className="w-16 shrink-0 text-right text-[11px] tabular-nums text-neutral-900 dark:text-white">
                  {h.max_weight != null ? formatLift(h.max_weight, lu) : '--'}
                </span>
                <span className="w-16 shrink-0 text-right text-[11px] tabular-nums text-neutral-500 dark:text-neutral-400">
                  {fmtVolume(h.volume, lu)}
                </span>
              </Link>
            ))}
          </div>
        ) : (
          <div className="py-8 text-center text-sm text-neutral-500 dark:text-neutral-400">
            No sessions logged.
          </div>
        )}
      </Section>

      {backlinksData && backlinksData.backlinks.length > 0 && (
        <Section
          title="From the wiki"
          meta={<span className="tabular-nums">{backlinksData.backlinks.length}</span>}
        >
          <div className="divide-y divide-neutral-100 dark:divide-neutral-800">
            {backlinksData.backlinks.map((b, i) => (
              <div key={i} className="py-2.5 first:pt-0 last:pb-0">
                <Link
                  to={`/wiki/${encodeURIComponent(b.page_title)}`}
                  className="text-sm text-neutral-900 dark:text-white underline decoration-dotted underline-offset-2 hover:decoration-solid"
                >
                  {b.page_title}
                </Link>
                <p className="prose-body text-[15px] text-neutral-600 dark:text-neutral-400 mt-1 line-clamp-2">{b.content}</p>
              </div>
            ))}
          </div>
        </Section>
      )}
      <WorkoutVideoPlayerModal
        video={playingVideo}
        onClose={() => setPlayingVideo(null)}
        onUpdated={(updated) => setPlayingVideo(updated)}
      />
    </div>
  )
}
