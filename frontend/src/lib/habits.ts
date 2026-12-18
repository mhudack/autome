/**
 * Habits on/off (HUD-435): the pure part. No imports, so
 * frontend/test_habits_toggle.py can compile and run it alone.
 *
 * Unlike GLP-1 and the gratitude journal, Habits is on unless the person
 * turned it off, so only exactly `false` is off, as on the server.
 */

export const HABITS_PREF_KEY = 'habits.enabled'
export const HABITS_PATH = '/habits'

export function isHabitsEnabled(prefs: Record<string, unknown> | null | undefined): boolean {
  return prefs?.['habits.enabled'] !== false
}

/**
 * "N times a week" is a rolling 7 days (HUD-481): a day meets the target when
 * the 7 days ending on it hold at least N. It used to be Monday to Sunday,
 * so the count reset every Monday. The server's copy is
 * backend/services/habit_streaks.py.
 */
export const HABIT_WINDOW_DAYS = 7

/**
 * A 'YYYY-MM-DD' day moved by whole days. Calendar arithmetic on the string
 * it was given: UTC in and UTC out, so a clock change can't skip or repeat a
 * day and no local date is ever read. Not a way to get today; that is
 * localDay().
 */
export function shiftDay(day: string, days: number): string {
  const [y, m, d] = day.split('-').map(Number)
  const t = new Date(Date.UTC(y, m - 1, d + days))
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${t.getUTCFullYear()}-${pad(t.getUTCMonth() + 1)}-${pad(t.getUTCDate())}`
}

/** Completions in the 7 days ending on `day`, inclusive. `counts` is day -> count. */
export function rollingCount(counts: Record<string, number> | null | undefined, day: string): number {
  if (!counts) return 0
  let total = 0
  for (let i = 0; i < HABIT_WINDOW_DAYS; i++) total += counts[shiftDay(day, -i)] || 0
  return total
}

export function rollingTargetMet(
  counts: Record<string, number> | null | undefined,
  day: string,
  target: number,
): boolean {
  return target > 0 && rollingCount(counts, day) >= target
}

/** The first day to fetch so the first day shown has its whole window. */
export function windowFetchStart(firstShown: string): string {
  return shiftDay(firstShown, -(HABIT_WINDOW_DAYS - 1))
}

/** What a gray day's tooltip says: "4 in the 7 days ending Nov 17". */
export function rollingLabel(counts: Record<string, number> | null | undefined, day: string): string {
  const [y, m, d] = day.split('-').map(Number)
  const when = new Date(Date.UTC(y, m - 1, d)).toLocaleDateString('en-US', {
    month: 'short', day: 'numeric', timeZone: 'UTC',
  })
  return `${rollingCount(counts, day)} in the ${HABIT_WINDOW_DAYS} days ending ${when}`
}

export interface AdherenceHabit {
  id: number
  frequency_type: 'daily' | 'weekly' | 'specific_days'
  frequency_value: number
  frequency_days: string | null
  created_at: string | null
  archived_at: string | null
}

export interface WeeklyAdherencePoint {
  week: string
  date: string
  pct: number
  done: number
  expected: number
}

/** 0 = Mon .. 6 = Sun, matching backend `date.weekday()` and `frequency_days`. */
function weekdayMon0(day: string): number {
  const [y, m, d] = day.split('-').map(Number)
  return (new Date(Date.UTC(y, m - 1, d)).getUTCDay() + 6) % 7
}

/** Monday ('YYYY-MM-DD') of the ISO week holding `day`. */
export function mondayOf(day: string): string {
  return shiftDay(day, -weekdayMon0(day))
}

function dayDiffInclusive(start: string, end: string): number {
  const [y1, m1, d1] = start.split('-').map(Number)
  const [y2, m2, d2] = end.split('-').map(Number)
  return Math.round((Date.UTC(y2, m2 - 1, d2) - Date.UTC(y1, m1 - 1, d1)) / 86_400_000) + 1
}

function parseSpecificDays(spec: string | null | undefined): Set<number> {
  if (!spec) return new Set()
  return new Set(spec.split(',').filter(Boolean).map(Number).filter((n) => Number.isFinite(n)))
}

function habitWindowScore(
  h: AdherenceHabit,
  counts: Record<string, number> | undefined,
  winStart: string,
  winEnd: string,
): { done: number; expected: number } {
  const activeDays = dayDiffInclusive(winStart, winEnd)
  if (activeDays <= 0) return { done: 0, expected: 0 }

  let expected = 0
  if (h.frequency_type === 'daily') {
    expected = activeDays
  } else if (h.frequency_type === 'weekly') {
    const target = Math.max(1, h.frequency_value || 1)
    expected = Math.min(activeDays, Math.max(1, Math.round((target * activeDays) / HABIT_WINDOW_DAYS)))
  } else if (h.frequency_type === 'specific_days') {
    const daysSet = parseSpecificDays(h.frequency_days)
    for (let i = 0; i < activeDays; i++) {
      if (daysSet.has(weekdayMon0(shiftDay(winStart, i)))) expected++
    }
  }
  if (expected <= 0) return { done: 0, expected: 0 }

  let completedDays = 0
  if (counts) {
    for (let i = 0; i < activeDays; i++) {
      if ((counts[shiftDay(winStart, i)] || 0) > 0) completedDays++
    }
  }
  // Cap each habit's contribution at its target so extra completions on one
  // habit cannot mask missed targets on another.
  return { done: Math.min(completedDays, expected), expected }
}

function habitEffectiveRange(
  h: AdherenceHabit,
  counts: Record<string, number> | undefined,
  today: string,
): { start: string; end: string } | null {
  const createdDay = h.created_at ? h.created_at.slice(0, 10) : null
  let firstComp: string | null = null
  let lastComp: string | null = null
  if (counts) {
    for (const [d, c] of Object.entries(counts)) {
      if ((c || 0) <= 0) continue
      if (firstComp === null || d < firstComp) firstComp = d
      if (lastComp === null || d > lastComp) lastComp = d
    }
  }
  const start = createdDay && firstComp
    ? (createdDay < firstComp ? createdDay : firstComp)
    : (createdDay ?? firstComp)
  if (!start || start > today) return null

  const archivedDay = h.archived_at ? h.archived_at.slice(0, 10) : null
  const rawEnd = archivedDay
    ? (lastComp && lastComp > archivedDay ? lastComp : archivedDay)
    : today
  const end = rawEnd > today ? today : rawEnd
  if (end < start) return null
  return { start, end }
}

/**
 * Overall adherence percentage across active habits over the window
 * `[startDay, endDay]` (inclusive). Returns null when no targets fall in range.
 */
export function windowAdherencePct(
  habits: AdherenceHabit[] | null | undefined,
  completions: Record<number, Record<string, number>> | null | undefined,
  startDay: string,
  endDay: string,
): number | null {
  if (!habits?.length || startDay > endDay) return null
  let done = 0
  let expected = 0
  for (const h of habits) {
    const counts = completions?.[h.id]
    const range = habitEffectiveRange(h, counts, endDay)
    if (!range) continue
    const s = range.start > startDay ? range.start : startDay
    const e = range.end < endDay ? range.end : endDay
    if (s > e) continue
    const sc = habitWindowScore(h, counts, s, e)
    done += sc.done
    expected += sc.expected
  }
  return expected > 0 ? Math.round((done / expected) * 100) : null
}

/**
 * Weekly percentage-based adherence from the first week with recorded activity
 * through the week containing `today`. Each week's denominator counts only
 * habits active during that week, pro-rated for partial first/current weeks.
 */
export function weeklyAdherenceSeries(
  habits: AdherenceHabit[] | null | undefined,
  completions: Record<number, Record<string, number>> | null | undefined,
  today: string,
): WeeklyAdherencePoint[] {
  if (!habits?.length || !completions) return []

  let earliestComp: string | null = null
  for (const byDay of Object.values(completions)) {
    for (const [d, c] of Object.entries(byDay)) {
      if ((c || 0) > 0 && d <= today && (earliestComp === null || d < earliestComp)) {
        earliestComp = d
      }
    }
  }
  if (!earliestComp) return []

  const ranges = new Map<number, { start: string; end: string }>()
  for (const h of habits) {
    const r = habitEffectiveRange(h, completions[h.id], today)
    if (r) ranges.set(h.id, r)
  }

  const out: WeeklyAdherencePoint[] = []
  let weekStart = mondayOf(earliestComp)
  const lastWeekStart = mondayOf(today)

  while (weekStart <= lastWeekStart) {
    const rawEnd = shiftDay(weekStart, HABIT_WINDOW_DAYS - 1)
    const weekEnd = rawEnd > today ? today : rawEnd

    let done = 0
    let expected = 0
    for (const h of habits) {
      const r = ranges.get(h.id)
      if (!r || r.start > weekEnd || r.end < weekStart) continue
      const s = r.start > weekStart ? r.start : weekStart
      const e = r.end < weekEnd ? r.end : weekEnd
      const sc = habitWindowScore(h, completions[h.id], s, e)
      done += sc.done
      expected += sc.expected
    }

    if (expected > 0) {
      out.push({
        week: weekStart,
        date: weekStart,
        pct: Math.round((done / expected) * 100),
        done,
        expected,
      })
    }

    weekStart = shiftDay(weekStart, HABIT_WINDOW_DAYS)
  }

  return out
}

export interface HabitMonthlyBreakdown {
  /** 'YYYY-MM' */
  month: string
  /** 'Nov 2026' */
  label: string
  done: number
  expected: number
  pct: number
}

export interface HabitLongTermStats {
  totalCompletions: number
  firstDate: string | null
  rate30d: number | null
  rateAllTime: number | null
  monthly: HabitMonthlyBreakdown[]
}

function monthLastDay(year: number, month1: number): string {
  const d = new Date(Date.UTC(year, month1, 0))
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${d.getUTCFullYear()}-${pad(d.getUTCMonth() + 1)}-${pad(d.getUTCDate())}`
}

function monthLabel(year: number, month1: number): string {
  return new Date(Date.UTC(year, month1 - 1, 1)).toLocaleDateString('en-US', {
    month: 'short',
    year: 'numeric',
    timeZone: 'UTC',
  })
}

/**
 * All-time, 30-day, and month-by-month stats for a single habit's history page.
 * Monthly rows are returned newest first.
 */
export function habitLongTermStats(
  habit: AdherenceHabit,
  counts: Record<string, number> | null | undefined,
  today: string,
): HabitLongTermStats {
  let totalCompletions = 0
  if (counts) {
    for (const [d, c] of Object.entries(counts)) {
      if ((c || 0) > 0 && d <= today) totalCompletions++
    }
  }

  const range = habitEffectiveRange(habit, counts ?? undefined, today)
  const byHabit = counts ? { [habit.id]: counts } : {}
  const rate30d = windowAdherencePct([habit], byHabit, shiftDay(today, -29), today)
  const rateAllTime = range ? windowAdherencePct([habit], byHabit, range.start, range.end) : null

  const monthly: HabitMonthlyBreakdown[] = []
  if (range) {
    let [y, m] = range.start.split('-').map(Number)
    const [endY, endM] = range.end.split('-').map(Number)
    const pad = (n: number) => String(n).padStart(2, '0')
    while (y < endY || (y === endY && m <= endM)) {
      const mStart = `${y}-${pad(m)}-01`
      const mEnd = monthLastDay(y, m)
      const s = range.start > mStart ? range.start : mStart
      const e = range.end < mEnd ? range.end : mEnd
      if (s <= e) {
        const sc = habitWindowScore(habit, counts ?? undefined, s, e)
        if (sc.expected > 0) {
          monthly.push({
            month: `${y}-${pad(m)}`,
            label: monthLabel(y, m),
            done: sc.done,
            expected: sc.expected,
            pct: Math.round((sc.done / sc.expected) * 100),
          })
        }
      }
      m++
      if (m > 12) { m = 1; y++ }
    }
    monthly.reverse()
  }

  return {
    totalCompletions,
    firstDate: range?.start ?? null,
    rate30d,
    rateAllTime,
    monthly,
  }
}

export interface CalendarCell {
  date: string
  completed: boolean
  targetMet: boolean
  isFuture: boolean
  isToday: boolean
  beforeStart: boolean
  /** True on off-days of a `specific_days` habit when not completed. */
  unscheduled: boolean
}

export interface CalendarGrid {
  /** Columns are ISO weeks (Mon..Sun), oldest left to newest right. */
  weeks: CalendarCell[][]
  monthLabels: { weekIndex: number; label: string }[]
}

/**
 * Build a Mon–Sun calendar grid ending on the week containing `today`.
 * For weekly habits, uncompleted days where the rolling 7-day target was met
 * get `targetMet = true`, matching the dashboard and habits list.
 */
export function buildCalendarWeeks(
  habit: AdherenceHabit,
  counts: Record<string, number> | null | undefined,
  today: string,
  weekCount: number,
): CalendarGrid {
  const numWeeks = Math.max(1, weekCount)
  const lastMonday = mondayOf(today)
  const firstMonday = shiftDay(lastMonday, -(numWeeks - 1) * HABIT_WINDOW_DAYS)
  const range = habitEffectiveRange(habit, counts ?? undefined, today)
  const effectiveStart = range?.start ?? null
  const specificDays = habit.frequency_type === 'specific_days'
    ? parseSpecificDays(habit.frequency_days)
    : null

  const weeks: CalendarCell[][] = []
  const rawMonthStarts: { weekIndex: number; monthKey: string }[] = []

  for (let w = 0; w < numWeeks; w++) {
    const mon = shiftDay(firstMonday, w * HABIT_WINDOW_DAYS)
    const cells: CalendarCell[] = []
    let firstOfMonthInWeek: string | null = null

    for (let d = 0; d < 7; d++) {
      const dateStr = shiftDay(mon, d)
      const isFuture = dateStr > today
      const completed = !isFuture && ((counts?.[dateStr] || 0) > 0)
      const targetMet = !completed && !isFuture && habit.frequency_type === 'weekly'
        && rollingTargetMet(counts, dateStr, habit.frequency_value)
      const beforeStart = !!effectiveStart && dateStr < effectiveStart
      const unscheduled = !isFuture && !beforeStart && specificDays !== null
        && !specificDays.has(weekdayMon0(dateStr))

      cells.push({
        date: dateStr,
        completed,
        targetMet,
        isFuture,
        isToday: dateStr === today,
        beforeStart,
        unscheduled,
      })

      if (dateStr.endsWith('-01')) {
        firstOfMonthInWeek = dateStr.slice(0, 7)
      }
    }

    if (firstOfMonthInWeek) {
      rawMonthStarts.push({ weekIndex: w, monthKey: firstOfMonthInWeek })
    }
    weeks.push(cells)
  }

  // Label week 0 only when the next month doesn't immediately start in week 0 or
  // week 1 (at 15px/column, adjacent labels at week 0 and week 1 would overlap).
  const firstMarkedWeek = rawMonthStarts[0]?.weekIndex
  if (firstMarkedWeek === undefined || firstMarkedWeek >= 2) {
    rawMonthStarts.unshift({ weekIndex: 0, monthKey: firstMonday.slice(0, 7) })
  }

  const monthLabels: { weekIndex: number; label: string }[] = []
  let prevYear = ''
  for (let i = 0; i < rawMonthStarts.length; i++) {
    const { weekIndex, monthKey } = rawMonthStarts[i]
    const [yy, mm] = monthKey.split('-').map(Number)
    const shortMonth = new Date(Date.UTC(yy, mm - 1, 1)).toLocaleDateString('en-US', {
      month: 'short',
      timeZone: 'UTC',
    })
    const yearStr = String(yy)
    const showYear = i === 0 || (prevYear !== '' && yearStr !== prevYear)
    monthLabels.push({
      weekIndex,
      label: showYear ? `${shortMonth} ’${yearStr.slice(2)}` : shortMonth,
    })
    prevYear = yearStr
  }

  return { weeks, monthLabels }
}

// =============================================================================
// OPTIMISTIC TOGGLE HELPERS (pure, zero-import so Node unit tests run them)
// =============================================================================

export interface OptimisticCompletionEntry {
  date: string
  count: number
  notes: string | null
}

export interface OptimisticSummarySlice {
  total_habits: number
  active_habits: number
  completed_today: number
  total_completions_today: number
  current_streak_average: number
  habits_with_streaks: number
}

function dateWithinRange(date: string, startDate?: string, endDate?: string): boolean {
  if (startDate && date < startDate) return false
  if (endDate && date > endDate) return false
  return true
}

/** Immutably apply a single habit completion toggle to a cached CompletionsMap. */
export function applyCompletionToggleToMap(
  prev: Record<number, Record<string, number>> | undefined,
  habitId: number,
  date: string,
  completed: boolean,
  count = 1,
  rangeStart?: string,
  rangeEnd?: string,
): Record<number, Record<string, number>> | undefined {
  if (!prev) return prev
  if (!dateWithinRange(date, rangeStart, rangeEnd)) return prev

  const prevHabit = prev[habitId]
  const nextCount = completed ? Math.max(1, count) : 0
  const curCount = prevHabit?.[date] ?? 0
  if (curCount === nextCount) return prev

  const nextHabit: Record<string, number> = { ...(prevHabit ?? {}) }
  if (nextCount > 0) {
    nextHabit[date] = nextCount
  } else {
    delete nextHabit[date]
  }
  return { ...prev, [habitId]: nextHabit }
}

/** Immutably apply a single toggle to a habit's Completion[] cache entry. */
export function applyCompletionToggleToList(
  prev: OptimisticCompletionEntry[] | undefined,
  date: string,
  completed: boolean,
  count = 1,
  rangeStart?: string,
  rangeEnd?: string,
): OptimisticCompletionEntry[] | undefined {
  if (!prev) return prev
  if (!dateWithinRange(date, rangeStart, rangeEnd)) return prev

  const idx = prev.findIndex((c) => c.date === date)
  const nextCount = completed ? Math.max(1, count) : 0

  if (nextCount <= 0) {
    if (idx === -1) return prev
    return [...prev.slice(0, idx), ...prev.slice(idx + 1)]
  }

  if (idx !== -1) {
    if (prev[idx].count === nextCount) return prev
    const next = [...prev]
    next[idx] = { ...prev[idx], count: nextCount }
    return next
  }

  const entry: OptimisticCompletionEntry = { date, count: nextCount, notes: null }
  const insertAt = prev.findIndex((c) => c.date > date)
  if (insertAt === -1) return [...prev, entry]
  return [...prev.slice(0, insertAt), entry, ...prev.slice(insertAt)]
}

/** Immutably update today's counts in HabitsSummary when toggling today. */
export function applyCompletionToggleToSummary<T extends OptimisticSummarySlice>(
  prev: T | undefined,
  date: string,
  today: string,
  prevCount: number,
  nextCount: number,
): T | undefined {
  if (!prev || date !== today) return prev
  const wasDone = prevCount > 0
  const isDone = nextCount > 0
  const doneDelta = (isDone ? 1 : 0) - (wasDone ? 1 : 0)
  const countDelta = nextCount - prevCount
  if (doneDelta === 0 && countDelta === 0) return prev
  const maxActive = Math.max(0, prev.active_habits)
  return {
    ...prev,
    completed_today: Math.max(0, Math.min(maxActive, prev.completed_today + doneDelta)),
    total_completions_today: Math.max(0, prev.total_completions_today + countDelta),
  }
}

/**
 * Serialize async operations sharing the same key (e.g. `${habitId}:${date}`)
 * while letting distinct keys run concurrently. Prevents rapid check -> uncheck
 * taps on the same checkbox from landing out of order on the server.
 */
export function serializeKeyedTask<T>(
  queues: Map<string, Promise<unknown>>,
  key: string,
  task: () => Promise<T>,
): Promise<T> {
  const prev = queues.get(key) ?? Promise.resolve()
  const next = prev.catch(() => undefined).then(task)
  const marker = next.then(() => undefined, () => undefined)
  queues.set(key, marker)
  void marker.finally(() => {
    if (queues.get(key) === marker) {
      queues.delete(key)
    }
  })
  return next
}

export interface HabitToggleContext {
  key: string
  epoch: number
  version: number
  prevCount: number
  nextCount: number
}

/**
 * Pure session-scoped burst coordinator for optimistic habit toggles.
 * Tracks a monotonic session epoch (cleared on account switch / sign-out),
 * a per-key confirmed baseline count (so rapid offline check -> uncheck bursts
 * roll back to the last server-confirmed count, never an intermediate unconfirmed
 * optimistic write), and a burst ref-count so background invalidation runs once
 * after all concurrent taps settle.
 */
export function createHabitToggleCoordinator() {
  const queues = new Map<string, Promise<unknown>>()
  const pendingVersion = new Map<string, number>()
  const confirmedBaseline = new Map<string, number>()
  const dirtyHabitIds = new Set<number>()
  let sessionEpoch = 0
  let inFlightCount = 0

  return {
    get epoch() {
      return sessionEpoch
    },
    isCurrentSession(epoch: number) {
      return epoch === sessionEpoch
    },
    enqueue<T>(key: string, epoch: number, task: () => Promise<T>): Promise<T | undefined> {
      return serializeKeyedTask(queues, key, () => {
        if (epoch !== sessionEpoch) return Promise.resolve(undefined)
        return task()
      })
    },
    begin(habitId: number, date: string, prevCount: number, nextCount: number): HabitToggleContext {
      const key = `${habitId}:${date}`
      const epoch = sessionEpoch
      const version = (pendingVersion.get(key) ?? 0) + 1
      pendingVersion.set(key, version)
      if (!confirmedBaseline.has(key)) {
        confirmedBaseline.set(key, prevCount)
      }
      dirtyHabitIds.add(habitId)
      inFlightCount += 1
      return { key, epoch, version, prevCount, nextCount }
    },
    onSuccess(ctx: HabitToggleContext): void {
      if (ctx.epoch !== sessionEpoch) return
      confirmedBaseline.set(ctx.key, ctx.nextCount)
    },
    onError(ctx: HabitToggleContext): { shouldRollback: boolean; baselineCount: number } {
      if (ctx.epoch !== sessionEpoch) return { shouldRollback: false, baselineCount: ctx.prevCount }
      if (pendingVersion.get(ctx.key) !== ctx.version) {
        return { shouldRollback: false, baselineCount: ctx.prevCount }
      }
      const baselineCount = confirmedBaseline.get(ctx.key) ?? ctx.prevCount
      return { shouldRollback: true, baselineCount }
    },
    onSettled(ctx: HabitToggleContext): number[] | null {
      if (ctx.epoch !== sessionEpoch) return null
      if (pendingVersion.get(ctx.key) === ctx.version) {
        pendingVersion.delete(ctx.key)
        confirmedBaseline.delete(ctx.key)
      }
      inFlightCount = Math.max(0, inFlightCount - 1)
      if (inFlightCount > 0) return null
      const flushed = Array.from(dirtyHabitIds)
      dirtyHabitIds.clear()
      return flushed
    },
    reset(): void {
      sessionEpoch += 1
      queues.clear()
      pendingVersion.clear()
      confirmedBaseline.clear()
      dirtyHabitIds.clear()
      inFlightCount = 0
    },
  }
}

export const habitToggleCoordinator = createHabitToggleCoordinator()

export function resetHabitToggleState(): void {
  habitToggleCoordinator.reset()
}
