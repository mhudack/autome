import type { CalorieBalanceDay } from '../hooks/useFood'

function mean(values: number[]): number | null {
  if (!values.length) return null
  return Math.round(values.reduce((a, b) => a + b, 0) / values.length)
}

/** Europe/London "today" (matches the backend's day boundaries). */
export function balanceToday(): string {
  return new Date().toLocaleDateString('en-CA', { timeZone: 'Europe/London' })
}

/**
 * Period averages of each balance over the days that are actually tracked.
 * The current day is excluded — it's still in progress, so counting its
 * partial intake would drag the average toward a fake deficit (#55).
 */
export function computeBalanceAverages(
  data: CalorieBalanceDay[],
  today: string = balanceToday(),
): {
  avgBurn: number | null
  avgGoal: number | null
  days: number
} {
  const past = data.filter((d) => d.date !== today)
  const burn = past.map((d) => d.net_burn).filter((v): v is number => v != null)
  const goal = past.map((d) => d.net_goal).filter((v): v is number => v != null)
  return { avgBurn: mean(burn), avgGoal: mean(goal), days: Math.max(burn.length, goal.length) }
}

export function balanceAverages(data: CalorieBalanceDay[]): {
  avgBurn: number | null
  avgGoal: number | null
  days: number
} {
  return computeBalanceAverages(data, balanceToday())
}
