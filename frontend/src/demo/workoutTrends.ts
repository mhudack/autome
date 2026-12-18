import { mondayIndex, trendRows, weekStarts, type TrendRow, type WeekLike } from '../components/dashboard/workoutsCardState'
import { shiftDay } from '../hooks/useToday'
import type { DemoWorkout } from './api'

export const DEMO_ZONE2_GOAL = { goal: 150, minBpm: 125, maxBpm: 145 }

function daysBetween(older: string, newer: string): number {
  const a = new Date(`${older}T00:00:00Z`).getTime()
  const b = new Date(`${newer}T00:00:00Z`).getTime()
  return Math.max(0, Math.round((b - a) / 86_400_000))
}

/** Build the 12-week TrendRow series that WorkoutTrendBandsView draws, plus
 *  days since the last strength session and the 7-day headline summary. */
export function buildDemoWorkoutTrends(workouts: DemoWorkout[], anchorDay: string): {
  rows: TrendRow[]
  lastStrengthDaysAgo: number | null
  last7Count: number
  last7Minutes: number
} {
  const starts = weekStarts(anchorDay)
  const buckets = new Map<string, { z2: number; sessions: number; tonnage: number; hardSets: number }>()
  for (const ws of starts) buckets.set(ws, { z2: 0, sessions: 0, tonnage: 0, hardSets: 0 })

  let latestStrengthDate: string | null = null
  const weekCutoff = shiftDay(anchorDay, -6)
  let last7Count = 0
  let last7Minutes = 0

  for (const w of workouts) {
    if (w.date > anchorDay) continue
    if (w.date >= weekCutoff) {
      last7Count += 1
      last7Minutes += w.duration_min
    }
    if (w.type === 'Strength' && (!latestStrengthDate || w.date > latestStrengthDate)) {
      latestStrengthDate = w.date
    }
    const ws = shiftDay(w.date, -mondayIndex(w.date))
    const b = buckets.get(ws)
    if (!b) continue
    if (w.type === 'Run' || w.type === 'Ride') {
      b.z2 += w.duration_min
    } else if (w.type === 'Strength') {
      b.sessions += 1
      for (const ex of w.exercises) {
        b.tonnage += ex.sets * ex.reps * ex.weight_kg
        b.hardSets += ex.sets
      }
    }
  }

  const weeks: WeekLike[] = starts.map((ws) => {
    const b = buckets.get(ws)!
    return {
      week_start: ws,
      zone2_minutes: b.z2,
      zone2_goal_met: b.z2 >= DEMO_ZONE2_GOAL.goal,
      strength_sessions: b.sessions,
      tonnage_kg: b.hardSets > 0 ? Math.round(b.tonnage) : null,
      hard_sets: b.hardSets > 0 ? b.hardSets : null,
    }
  })

  return {
    rows: trendRows(anchorDay, weeks),
    lastStrengthDaysAgo: latestStrengthDate ? daysBetween(latestStrengthDate, anchorDay) : null,
    last7Count,
    last7Minutes,
  }
}
