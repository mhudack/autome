import type { DailyStats, MonthlyStats, WeeklyStats } from '../hooks/useWorkouts'
import { volumeChart, type LiftingUnit } from './units'

export const FOCUS_LIFTS_KEY = 'workouts.focus_lifts'

export const DEFAULT_FOCUS_LIFTS = [
  'Bench Press (Barbell)',
  'Squat (Barbell)',
  'Deadlift (Barbell)',
] as const

export const MAX_FOCUS_LIFTS = 12

export type TrendGranularity = 'day' | 'week' | 'month'

/** Pick bar-chart cadence for a range in months:
 *  - 3 mths -> daily
 *  - 6 & 12 mths -> weekly
 *  - 24 mths+ -> monthly */
export function granularityForMonths(months: number): TrendGranularity {
  if (months <= 3) return 'day'
  if (months <= 12) return 'week'
  return 'month'
}

/** Resolve the user's configured focus lifts from preferences.
 *  Unset (null/undefined) falls back to the classic three; an explicit array
 *  (including empty) is respected after trimming and deduplicating. */
export function resolveFocusLifts(prefs: Record<string, unknown> | null | undefined): string[] {
  const raw = prefs?.[FOCUS_LIFTS_KEY]
  if (!Array.isArray(raw)) return [...DEFAULT_FOCUS_LIFTS]
  const seen = new Set<string>()
  const out: string[] = []
  for (const item of raw) {
    if (typeof item !== 'string') continue
    const name = item.trim()
    if (!name || seen.has(name)) continue
    seen.add(name)
    out.push(name)
    if (out.length >= MAX_FOCUS_LIFTS) break
  }
  return out
}

/** Drop the parenthetical equipment suffix ("Bench Press (Barbell)" -> "Bench Press")
 *  unless another selected focus lift shares the same base name. */
export function focusLiftDisplayName(exerciseName: string, allSelected: readonly string[]): string {
  const base = exerciseName.split(' (')[0]
  const clashes = allSelected.some((other) => other !== exerciseName && other.split(' (')[0] === base)
  return clashes ? exerciseName : base
}

export interface WorkoutTrendPoint {
  date: string
  strength: number
  oura: number
  total: number
  volume: number
  calories: number
}

function emptyPoint(date: string): WorkoutTrendPoint {
  return { date, strength: 0, oura: 0, total: 0, volume: 0, calories: 0 }
}

function parseIsoUtc(iso: string): Date | null {
  const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(iso)
  if (!m) return null
  return new Date(Date.UTC(Number(m[1]), Number(m[2]) - 1, Number(m[3])))
}

function formatIsoUtc(d: Date): string {
  const y = d.getUTCFullYear()
  const mo = String(d.getUTCMonth() + 1).padStart(2, '0')
  const day = String(d.getUTCDate()).padStart(2, '0')
  return `${y}-${mo}-${day}`
}

function localTodayIso(): string {
  const now = new Date()
  return `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}-${String(now.getDate()).padStart(2, '0')}`
}

export function mondayOfIso(iso: string): string | null {
  const d = parseIsoUtc(iso)
  if (!d) return null
  const dow = (d.getUTCDay() + 6) % 7
  d.setUTCDate(d.getUTCDate() - dow)
  return formatIsoUtc(d)
}

/** Build a contiguous daily series from sparse `/stats/daily` rows, filling
 *  rest days with zeros from the earliest logged day in range through today. */
export function buildDailyWorkoutSeries(
  stats: readonly DailyStats[] | undefined,
  lu: LiftingUnit = 'kg',
  todayIso: string = localTodayIso(),
): WorkoutTrendPoint[] {
  if (!stats?.length) return []

  const byDay = new Map<string, WorkoutTrendPoint>()
  for (const row of stats) {
    const parsed = parseIsoUtc(row.day)
    if (!parsed) continue
    const key = formatIsoUtc(parsed)
    const prev = byDay.get(key)
    const vol = volumeChart(row.total_volume || 0, lu)
    const cals = Math.round(row.total_calories || 0)
    if (prev) {
      prev.strength += row.strong_count
      prev.oura += row.oura_count
      prev.total += row.total_count
      prev.volume += vol
      prev.calories += cals
    } else {
      byDay.set(key, {
        date: key,
        strength: row.strong_count,
        oura: row.oura_count,
        total: row.total_count,
        volume: vol,
        calories: cals,
      })
    }
  }

  const days = [...byDay.keys()].toSorted()
  if (!days.length) return []

  const first = days[0]
  const latest = days[days.length - 1]
  const todayParsed = parseIsoUtc(todayIso)
  const todayKey = todayParsed ? formatIsoUtc(todayParsed) : null
  const end = todayKey && todayKey > latest ? todayKey : latest

  const cursor = parseIsoUtc(first)
  const endDate = parseIsoUtc(end)
  if (!cursor || !endDate) return days.map((d) => byDay.get(d)!)

  const out: WorkoutTrendPoint[] = []
  const maxSteps = 370
  for (let i = 0; i < maxSteps && cursor <= endDate; i++) {
    const key = formatIsoUtc(cursor)
    out.push(byDay.get(key) ?? emptyPoint(key))
    cursor.setUTCDate(cursor.getUTCDate() + 1)
  }
  return out
}

/** Build a contiguous Monday-aligned weekly series from sparse `/stats/weekly`
 *  rows, filling zero-workout weeks between the earliest logged week in range
 *  and the current week so gaps show honestly on a bar chart. */
export function buildWeeklyWorkoutSeries(
  stats: readonly WeeklyStats[] | undefined,
  lu: LiftingUnit = 'kg',
  todayIso: string = localTodayIso(),
): WorkoutTrendPoint[] {
  if (!stats?.length) return []

  const byMonday = new Map<string, WorkoutTrendPoint>()
  for (const row of stats) {
    const monday = mondayOfIso(row.week_start)
    if (!monday) continue
    const prev = byMonday.get(monday)
    const vol = volumeChart(row.total_volume || 0, lu)
    const cals = Math.round(row.total_calories || 0)
    if (prev) {
      prev.strength += row.strong_count
      prev.oura += row.oura_count
      prev.total += row.total_count
      prev.volume += vol
      prev.calories += cals
    } else {
      byMonday.set(monday, {
        date: monday,
        strength: row.strong_count,
        oura: row.oura_count,
        total: row.total_count,
        volume: vol,
        calories: cals,
      })
    }
  }

  const mondays = [...byMonday.keys()].toSorted()
  if (!mondays.length) return []

  const first = mondays[0]
  const latest = mondays[mondays.length - 1]
  const todayMonday = mondayOfIso(todayIso)
  const end = todayMonday && todayMonday > latest ? todayMonday : latest

  const cursor = parseIsoUtc(first)
  const endDate = parseIsoUtc(end)
  if (!cursor || !endDate) return mondays.map((m) => byMonday.get(m)!)

  const out: WorkoutTrendPoint[] = []
  const maxSteps = 540
  for (let i = 0; i < maxSteps && cursor <= endDate; i++) {
    const key = formatIsoUtc(cursor)
    out.push(byMonday.get(key) ?? emptyPoint(key))
    cursor.setUTCDate(cursor.getUTCDate() + 7)
  }
  return out
}

function parseMonth(ym: string): { y: number; m: number } | null {
  const match = /^(\d{4})-(\d{2})$/.exec(ym)
  if (!match) return null
  const y = Number(match[1])
  const m = Number(match[2])
  if (m < 1 || m > 12) return null
  return { y, m }
}

function formatMonth(y: number, m: number): string {
  return `${y}-${String(m).padStart(2, '0')}`
}

/** Build a contiguous monthly series from sparse `/stats/monthly` rows,
 *  filling empty months between the earliest logged month and the current month. */
export function buildMonthlyWorkoutSeries(
  stats: readonly MonthlyStats[] | undefined,
  lu: LiftingUnit = 'kg',
  todayIso: string = localTodayIso(),
): WorkoutTrendPoint[] {
  if (!stats?.length) return []

  const byMonth = new Map<string, WorkoutTrendPoint>()
  for (const row of stats) {
    if (!parseMonth(row.month)) continue
    byMonth.set(row.month, {
      date: row.month,
      strength: row.strong_count,
      oura: row.oura_count,
      total: row.total_count,
      volume: volumeChart(row.total_volume || 0, lu),
      calories: Math.round(row.total_calories || 0),
    })
  }

  const months = [...byMonth.keys()].toSorted()
  if (!months.length) return []

  const first = parseMonth(months[0])
  const latestKey = months[months.length - 1]
  const todayMonthKey = todayIso.slice(0, 7)
  const endKey = parseMonth(todayMonthKey) && todayMonthKey > latestKey ? todayMonthKey : latestKey
  const end = parseMonth(endKey)
  if (!first || !end) return months.map((m) => byMonth.get(m)!)

  const out: WorkoutTrendPoint[] = []
  let y = first.y
  let m = first.m
  const maxSteps = 250
  for (let i = 0; i < maxSteps && (y < end.y || (y === end.y && m <= end.m)); i++) {
    const key = formatMonth(y, m)
    out.push(byMonth.get(key) ?? emptyPoint(key))
    m += 1
    if (m > 12) {
      m = 1
      y += 1
    }
  }
  return out
}
