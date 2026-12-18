import { useEffect, useMemo, useRef, useState, type CSSProperties } from 'react'
import { Link, useLocation, useParams } from 'react-router-dom'
import { BarChart, Bar, YAxis, Tooltip, ResponsiveContainer } from 'recharts'
import {
  useHabit,
  useHabitCompletions,
  useToggleCompletion,
  getFrequencyLabel,
} from '../hooks/useHabits'
import { useToday, localDay } from '../hooks/useToday'
import { ApiRequestError } from '../lib/api'
import {
  buildCalendarWeeks,
  habitLongTermStats,
  mondayOf,
  weeklyAdherenceSeries,
  type CalendarCell,
} from '../lib/habits'
import { readBackLink } from '../lib/backLink'
import { formatDay } from '../lib/datetime'
import { Metric, MetricSlab } from '../components/common/Metric'
import { LoadingSpinner } from '../components/common/LoadingSpinner'
import { togglePillCls } from '../components/common/controls'
import { Band, PanelTooltip, longAxis, usePanelChrome, weekOf } from '../components/charts/panelKit'

type CalendarRange = '13w' | '26w' | '52w' | 'all'

const DAY_ROW_LABELS = ['M', '', 'W', '', 'F', '', 'S']

function cellStatusLabel(cell: CalendarCell): string {
  if (cell.completed) return 'Done'
  if (cell.targetMet) return 'Weekly target met'
  if (cell.beforeStart) return 'Before start'
  if (cell.unscheduled) return 'Off day'
  return 'Missed'
}

export default function HabitDetail() {
  const { id: idParam } = useParams<{ id: string }>()
  const id = idParam ? parseInt(idParam, 10) : undefined
  const location = useLocation()
  const back = readBackLink(location.state, { to: '/habits', label: 'Habits' })

  const { data: todayInfo } = useToday()
  const today = todayInfo?.date ?? localDay()
  const { data: habit, isLoading: habitLoading, error: habitError } = useHabit(id)
  const {
    data: completions,
    isLoading: compLoading,
    error: compError,
    refetch: refetchCompletions,
  } = useHabitCompletions(id, undefined, today, true)
  const toggleCompletion = useToggleCompletion()

  const [range, setRange] = useState<CalendarRange>('52w')
  const [selectedDay, setSelectedDay] = useState<string | null>(null)
  const [toggleError, setToggleError] = useState<string | null>(null)
  const toggleSeqRef = useRef(0)
  const selectedDayRef = useRef<string | null>(null)
  selectedDayRef.current = selectedDay
  const gridScrollRef = useRef<HTMLDivElement>(null)

  const counts = useMemo(() => {
    const map: Record<string, number> = {}
    for (const c of completions ?? []) {
      if (c.count > 0) map[c.date] = c.count
    }
    return map
  }, [completions])

  const stats = useMemo(
    () => (habit ? habitLongTermStats(habit, counts, today) : null),
    [habit, counts, today],
  )

  const weekCount = useMemo(() => {
    if (range === '13w') return 13
    if (range === '26w') return 26
    if (range === '52w') return 52
    // 'all': span from earliest activity/creation to today, minimum 13 weeks.
    if (!stats?.firstDate) return 52
    const [y1, m1, d1] = mondayOf(stats.firstDate).split('-').map(Number)
    const [y2, m2, d2] = mondayOf(today).split('-').map(Number)
    const diffWeeks = Math.round((Date.UTC(y2, m2 - 1, d2) - Date.UTC(y1, m1 - 1, d1)) / (7 * 86_400_000)) + 1
    return Math.max(13, Math.min(diffWeeks, 260))
  }, [range, stats?.firstDate, today])

  const calendar = useMemo(
    () => (habit ? buildCalendarWeeks(habit, counts, today, weekCount) : null),
    [habit, counts, today, weekCount],
  )

  const weeklySeries = useMemo(
    () => (habit ? weeklyAdherenceSeries([habit], { [habit.id]: counts }, today) : []),
    [habit, counts, today],
  )

  // Keep the calendar scrolled to the most recent week on load and range switch.
  useEffect(() => {
    const el = gridScrollRef.current
    if (el) el.scrollLeft = el.scrollWidth
  }, [range, calendar?.weeks.length])

  const { ink, track, axisStroke, cursorFill } = usePanelChrome()

  if (!id || Number.isNaN(id)) {
    return (
      <div className="space-y-3">
        <p className="text-sm text-red-600 dark:text-red-400">Invalid habit ID.</p>
        <Link to="/habits" className="text-sm text-neutral-900 dark:text-white underline decoration-dotted underline-offset-2 hover:decoration-solid">
          ← Habits
        </Link>
      </div>
    )
  }

  if (habitLoading || compLoading) {
    return (
      <div className="flex justify-center py-12">
        <LoadingSpinner />
      </div>
    )
  }

  if (habitError || !habit) {
    const isNotFound = habitError instanceof ApiRequestError && habitError.status === 404
    return (
      <div className="space-y-3">
        <p className="text-sm text-red-600 dark:text-red-400">
          {isNotFound ? 'Habit not found.' : 'Could not load habit.'}
        </p>
        <Link to={back.to} className="text-sm text-neutral-900 dark:text-white underline decoration-dotted underline-offset-2 hover:decoration-solid">
          ← {back.label}
        </Link>
      </div>
    )
  }

  if (compError || !stats || !calendar) {
    return (
      <div className="space-y-4">
        <Link
          to={back.to}
          className="inline-flex items-center gap-1 text-sm text-neutral-500 dark:text-neutral-400 hover:text-neutral-900 dark:hover:text-white transition-colors"
        >
          ← {back.label}
        </Link>
        <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-4 sm:p-5 space-y-2">
          <h1 className="text-lg sm:text-xl font-semibold text-neutral-900 dark:text-white">{habit.name}</h1>
          <p className="text-sm text-red-600 dark:text-red-400">
            Could not load habit history.{' '}
            <button
              type="button"
              onClick={() => refetchCompletions()}
              className="underline underline-offset-2 hover:opacity-75"
            >
              Retry
            </button>
          </p>
        </div>
      </div>
    )
  }

  const selectedCell = selectedDay
    ? calendar.weeks.flat().find((c) => c.date === selectedDay) ?? null
    : null
  const avgWeeklyPct = weeklySeries.length
    ? Math.round(weeklySeries.reduce((s, w) => s + w.pct, 0) / weeklySeries.length)
    : null

  const handleToggleSelected = async (cell: CalendarCell) => {
    const seq = ++toggleSeqRef.current
    const targetDate = cell.date
    setToggleError(null)
    try {
      await toggleCompletion.mutateAsync({
        habitId: habit.id,
        date: targetDate,
        completed: !cell.completed,
      })
    } catch (err) {
      if (toggleSeqRef.current === seq && selectedDayRef.current === targetDate) {
        setToggleError(err instanceof Error ? err.message : 'Could not update completion')
      }
    }
  }

  return (
    <div className="space-y-4 sm:space-y-6">
      {/* Back link */}
      <div>
        <Link
          to={back.to}
          className="inline-flex items-center gap-1 text-sm text-neutral-500 dark:text-neutral-400 hover:text-neutral-900 dark:hover:text-white transition-colors"
        >
          ← {back.label}
        </Link>
      </div>

      {/* Header + Summary Slab */}
      <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-4 sm:p-5 space-y-4">
        <div className="flex items-baseline justify-between gap-3 flex-wrap">
          <div className="min-w-0">
            <h1 className="text-lg sm:text-xl font-semibold text-neutral-900 dark:text-white break-words">
              {habit.name}
            </h1>
            <p className="text-xs text-neutral-500 dark:text-neutral-400 mt-0.5">
              {getFrequencyLabel(habit)}
              {stats.firstDate && (
                <span> · since {formatDay(stats.firstDate, { month: 'short', day: 'numeric', year: 'numeric' })}</span>
              )}
              {habit.archived_at && (
                <span> · archived</span>
              )}
            </p>
          </div>
        </div>

        <MetricSlab className="grid-cols-2 sm:grid-cols-4">
          <Metric
            label="Current streak"
            value={habit.current_streak}
            unit="d"
          />
          <Metric
            label="Best streak"
            value={habit.best_streak}
            unit="d"
          />
          <Metric
            label="Last 30 days"
            value={stats.rate30d != null ? `${stats.rate30d}%` : '--'}
            sub="adherence"
          />
          <Metric
            label="Completions"
            value={stats.totalCompletions}
            sub={stats.rateAllTime != null ? `${stats.rateAllTime}% all-time` : undefined}
          />
        </MetricSlab>
      </div>

      {/* Long-term Calendar Heatmap */}
      <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-4 sm:p-5">
        <div className="mb-3 flex items-center justify-between gap-3 flex-wrap">
          <h2 className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white">
            History
          </h2>
          <div className="flex items-center gap-1.5">
            {([
              ['13w', '3m'],
              ['26w', '6m'],
              ['52w', '1y'],
              ['all', 'All'],
            ] as const).map(([val, label]) => (
              <button
                key={val}
                type="button"
                onClick={() => setRange(val)}
                className={togglePillCls(range === val)}
              >
                {label}
              </button>
            ))}
          </div>
        </div>

        {/* Container-responsive calendar grid: scales cell size smoothly down to
            7.5px / 2px gap before introducing horizontal scroll, keeping 1-year
            history scroll-free across ~35% more viewport widths. */}
        <div className="[container-type:inline-size]">
          <div
            ref={gridScrollRef}
            tabIndex={0}
            role="region"
            aria-label="Habit history calendar"
            className="overflow-x-auto pb-1"
            style={
              {
                '--h-weeks': calendar.weeks.length,
                '--h-gap': 'clamp(2px, 0.35cqi, 3px)',
                '--h-cell':
                  calendar.weeks.length <= 54
                    ? `clamp(7.5px, calc((100cqi - 1.25rem - (${calendar.weeks.length - 1}) * clamp(2px, 0.35cqi, 3px)) / ${calendar.weeks.length}), 12px)`
                    : 'clamp(7.5px, 1.4cqi, 11px)',
              } as CSSProperties
            }
          >
            <div className="inline-flex flex-col gap-1 min-w-max">
              {/* Month labels row */}
              <div className="relative h-4 ml-5">
                {calendar.monthLabels.map((m) => (
                  <span
                    key={`${m.weekIndex}-${m.label}`}
                    className="absolute top-0 text-[10px] tabular-nums text-neutral-400 dark:text-neutral-500 whitespace-nowrap"
                    style={{ left: `calc(${m.weekIndex} * (var(--h-cell) + var(--h-gap)))` }}
                  >
                    {m.label}
                  </span>
                ))}
              </div>

              <div className="flex gap-1.5">
                {/* Day-of-week rail */}
                <div
                  className="grid grid-rows-7 w-3.5 shrink-0"
                  style={{ gap: 'var(--h-gap)' }}
                >
                  {DAY_ROW_LABELS.map((lbl, idx) => (
                    <span
                      key={idx}
                      style={{ height: 'var(--h-cell)' }}
                      className="flex items-center text-[9px] text-neutral-400 dark:text-neutral-500 select-none leading-none"
                    >
                      {lbl}
                    </span>
                  ))}
                </div>

                {/* Week columns */}
                <div className="flex" style={{ gap: 'var(--h-gap)' }}>
                  {calendar.weeks.map((week, wi) => (
                    <div
                      key={wi}
                      className="grid grid-rows-7"
                      style={{ gap: 'var(--h-gap)' }}
                    >
                      {week.map((cell) => {
                        const isSelected = selectedDay === cell.date
                        const tone = cell.isFuture
                          ? 'bg-transparent'
                          : cell.completed
                            ? 'bg-neutral-900 dark:bg-white'
                            : cell.targetMet
                              ? 'bg-neutral-900/35 dark:bg-white/35'
                              : cell.beforeStart || cell.unscheduled
                                ? 'bg-neutral-100/50 dark:bg-neutral-900/50'
                                : 'bg-neutral-100 dark:bg-neutral-900'

                        const statusText = cellStatusLabel(cell)

                        return (
                          <button
                            key={cell.date}
                            type="button"
                            disabled={cell.isFuture}
                            onClick={() => {
                              setToggleError(null)
                              setSelectedDay(isSelected ? null : cell.date)
                            }}
                            title={cell.isFuture ? undefined : `${formatDay(cell.date, { month: 'short', day: 'numeric', year: 'numeric' })} · ${statusText}`}
                            aria-label={cell.isFuture ? undefined : `${cell.date}: ${statusText}`}
                            style={{ width: 'var(--h-cell)', height: 'var(--h-cell)' }}
                            className={`rounded-[2px] touch-manipulation select-none transition-opacity ${tone} ${
                              cell.isFuture ? 'cursor-default' : 'cursor-pointer hover:opacity-80'
                            } ${
                              isSelected ? 'ring-1 ring-offset-1 ring-neutral-900 dark:ring-white dark:ring-offset-black' : ''
                            } ${
                              cell.isToday && !isSelected ? 'ring-1 ring-neutral-400 dark:ring-neutral-500' : ''
                            }`}
                          />
                        )
                      })}
                    </div>
                  ))}
                </div>
              </div>
            </div>
          </div>
        </div>

        {/* Key + selected day inspector */}
        <div className="mt-3 pt-3 border-t border-neutral-100 dark:border-neutral-800 flex items-center justify-between gap-3 flex-wrap text-xs">
          {selectedCell ? (
            <div className="flex items-center gap-3 flex-wrap">
              <span className="text-neutral-900 dark:text-white font-medium tabular-nums">
                {formatDay(selectedCell.date, { weekday: 'short', month: 'short', day: 'numeric', year: 'numeric' })}
              </span>
              <span className="text-neutral-500 dark:text-neutral-400">
                {cellStatusLabel(selectedCell)}
              </span>
              {!habit.archived_at && (
                <button
                  type="button"
                  onClick={() => handleToggleSelected(selectedCell)}
                  className="min-h-[36px] sm:min-h-0 px-3 py-1.5 sm:px-2.5 sm:py-0.5 rounded-full text-[10px] uppercase tracking-[0.12em] border border-neutral-200 dark:border-neutral-800 text-neutral-700 dark:text-neutral-200 hover:border-neutral-900 dark:hover:border-white touch-manipulation select-none transition-colors active:scale-95 motion-reduce:active:scale-100"
                >
                  {selectedCell.completed ? 'Mark not done' : 'Mark done'}
                </button>
              )}
              {toggleError && (
                <span className="text-red-600 dark:text-red-400">{toggleError}</span>
              )}
            </div>
          ) : (
            <span className="text-[11px] text-neutral-400 dark:text-neutral-500">
              Select a day to inspect or update
            </span>
          )}

          <div className="flex items-center gap-3 text-[10px] uppercase tracking-[0.12em] text-neutral-400 dark:text-neutral-500">
            <span className="inline-flex items-center gap-1.5">
              <span className="w-2.5 h-2.5 rounded-[2px] bg-neutral-100 dark:bg-neutral-900 border border-neutral-200 dark:border-neutral-800" />
              Missed
            </span>
            {habit.frequency_type === 'weekly' && (
              <span className="inline-flex items-center gap-1.5">
                <span className="w-2.5 h-2.5 rounded-[2px] bg-neutral-900/35 dark:bg-white/35" />
                Target met
              </span>
            )}
            <span className="inline-flex items-center gap-1.5">
              <span className="w-2.5 h-2.5 rounded-[2px] bg-neutral-900 dark:bg-white" />
              Done
            </span>
          </div>
        </div>
      </div>

      {/* Weekly Adherence Trend */}
      {weeklySeries.length >= 2 && (
        <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-4 sm:p-5">
          <Band
            title="Weekly adherence"
            height="h-44"
            meta={avgWeeklyPct != null ? `${avgWeeklyPct}% avg` : undefined}
          >
            <ResponsiveContainer width="100%" height="100%">
              <BarChart data={weeklySeries} margin={{ top: 5, right: 10, left: 0, bottom: 0 }}>
                {longAxis(axisStroke, weeklySeries.map((w) => w.date))}
                <YAxis
                  domain={[0, 100]}
                  ticks={[0, 50, 100]}
                  tickFormatter={(v: number) => `${v}%`}
                  tick={{ fontSize: 10 }}
                  stroke={axisStroke}
                  tickLine={false}
                  axisLine={false}
                  width={36}
                />
                <Tooltip
                  cursor={{ fill: cursorFill }}
                  content={
                    <PanelTooltip
                      heading={weekOf}
                      rows={(d: { pct: number; done: number; expected: number }) => (
                        <div className="tabular-nums">
                          {d.pct}% ({d.done}/{d.expected})
                        </div>
                      )}
                    />
                  }
                />
                <Bar
                  dataKey="pct"
                  fill={ink}
                  radius={[2, 2, 0, 0]}
                  maxBarSize={14}
                  background={{ fill: track }}
                  isAnimationActive={false}
                />
              </BarChart>
            </ResponsiveContainer>
          </Band>
        </div>
      )}

      {/* Monthly Breakdown */}
      {stats.monthly.length > 0 && (
        <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-4 sm:p-5">
          <h2 className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white mb-3">
            Monthly breakdown
          </h2>
          <div className="divide-y divide-neutral-100 dark:divide-neutral-800 border-t border-neutral-100 dark:border-neutral-800">
            {stats.monthly.map((m) => (
              <div key={m.month} className="py-2.5 flex items-center gap-3 text-sm">
                <span className="w-24 shrink-0 text-neutral-900 dark:text-neutral-100 tabular-nums">
                  {m.label}
                </span>
                <div className="flex-1 h-1.5 rounded-full bg-neutral-100 dark:bg-neutral-900 overflow-hidden">
                  <div
                    className="h-full rounded-full bg-neutral-900 dark:bg-white"
                    style={{ width: `${m.pct}%` }}
                  />
                </div>
                <span className="w-16 text-right text-xs tabular-nums text-neutral-500 dark:text-neutral-400">
                  {m.done}/{m.expected}
                </span>
                <span className="w-10 text-right text-xs font-medium tabular-nums text-neutral-900 dark:text-white">
                  {m.pct}%
                </span>
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  )
}
