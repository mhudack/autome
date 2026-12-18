import { Link } from 'react-router-dom'
import { ongoingClock } from '../dashboard/workoutsCardState'

export interface OngoingWorkoutLike {
  id: number
  name?: string | null
  start_time?: string | null
  exercise_count?: number | null
  set_count?: number | null
}

/**
 * Prominent live-session strip shared by the Dashboard Workouts card and the
 * /workouts page so an in-progress workout is unmistakable and 1-tap resumable
 * on both mobile and desktop.
 */
export function OngoingWorkoutBanner({
  workout,
  compact = false,
}: {
  workout: OngoingWorkoutLike
  compact?: boolean
}) {
  const clock = ongoingClock(workout.start_time)
  const title = workout.name?.trim() || 'Live workout'
  const metaParts: string[] = []
  if (clock) metaParts.push(`Started ${clock}`)
  if (workout.exercise_count && workout.exercise_count > 0) {
    metaParts.push(`${workout.exercise_count} ${workout.exercise_count === 1 ? 'exercise' : 'exercises'}`)
  }
  if (workout.set_count && workout.set_count > 0) {
    metaParts.push(`${workout.set_count} ${workout.set_count === 1 ? 'set' : 'sets'}`)
  }

  return (
    <Link
      to="/workouts/log"
      data-ongoing-workout-banner
      className={`flex items-center justify-between gap-3 rounded-xl border border-green-600/30 dark:border-green-400/30 bg-green-50/75 dark:bg-green-950/35 hover:bg-green-50 dark:hover:bg-green-950/55 transition-colors min-h-[44px] ${
        compact ? 'px-3 py-2' : 'px-3.5 py-2.5 sm:px-4'
      }`}
    >
      <span className="min-w-0 flex items-center gap-2.5">
        <span className="relative flex h-2 w-2 shrink-0" aria-hidden="true">
          <span className="animate-ping absolute inline-flex h-full w-full rounded-full bg-green-600 dark:bg-green-400 opacity-75" />
          <span className="relative inline-flex rounded-full h-2 w-2 bg-green-600 dark:bg-green-400" />
        </span>
        <span className="min-w-0 flex flex-col">
          <span className="flex items-center gap-1.5 min-w-0">
            <span className="text-[10px] font-semibold uppercase tracking-[0.14em] text-green-700 dark:text-green-400 shrink-0">
              Ongoing
            </span>
            <span className="text-sm font-medium text-neutral-900 dark:text-white truncate">
              {title}
            </span>
          </span>
          {metaParts.length > 0 && (
            <span className="text-[11px] tabular-nums text-neutral-600 dark:text-neutral-400 truncate">
              {metaParts.join(' · ')}
            </span>
          )}
        </span>
      </span>
      <span className="shrink-0 text-[10.5px] font-semibold uppercase tracking-[0.13em] text-green-700 dark:text-green-400 whitespace-nowrap">
        Resume →
      </span>
    </Link>
  )
}
