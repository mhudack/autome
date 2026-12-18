import type { UnifiedWorkout } from '../../hooks/useWorkouts'
import { formatDay } from '../../lib/datetime'
import { useUnits } from '../../hooks/useUnits'
import { formatVolumeFull, type LiftingUnit } from '../../lib/units'

// Activity type display names
export const ACTIVITY_NAMES: Record<string, string> = {
  walking: 'Walking',
  cycling: 'Cycling',
  strengthTraining: 'Strength Training',
  strength_training: 'Strength Training',
  swimming: 'Swimming',
  running: 'Running',
  hiking: 'Hiking',
  yoga: 'Yoga',
  HIIT: 'HIIT',
  houseWork: 'House Work',
  yardwork: 'Yard Work',
  tennis: 'Tennis',
  baseball: 'Baseball',
  other: 'Other',
  fitnessClass: 'Fitness Class',
  kettlebell: 'Kettlebell',
  pilates: 'Pilates',
  cardiovascularExercise: 'Cardio',
  pickleball: 'Pickleball',
  martialArts: 'Martial Arts',
  rowing: 'Rowing',
  stretching: 'Stretching',
  meditation: 'Meditation',
  cardio: 'Cardio',
  boxing: 'Boxing',
}

export function getActivityName(activity: string | null | undefined): string {
  if (!activity) return 'Workout'
  return ACTIVITY_NAMES[activity] || activity.replace(/([A-Z])/g, ' $1').trim()
}

export function formatDuration(seconds: number | null | undefined): string {
  if (!seconds) return '--'
  const mins = Math.floor(seconds / 60)
  if (mins < 60) return `${mins}m`
  const hours = Math.floor(mins / 60)
  const remainingMins = mins % 60
  return `${hours}h ${remainingMins}m`
}

const n = (v: number) => Math.round(v).toLocaleString('en-US')

/** "8,420 kg · 18 min Z2 · 455 kcal" (or "245 kJ · 22 min Z2+ · 340 kcal"
 *  for a Peloton ride): each figure only when there is one, so a ride never
 *  reads "0 kg". The tonnage is in the lifting unit. */
export function workoutFigures(
  w: Pick<UnifiedWorkout, 'total_volume' | 'zone2_minutes' | 'calories' | 'peloton'>,
  lu: LiftingUnit = 'kg',
): string {
  return [
    w.total_volume != null && w.total_volume > 0 ? formatVolumeFull(w.total_volume, lu) : null,
    w.peloton?.total_work_kj != null && w.peloton.total_work_kj > 0
      ? `${n(w.peloton.total_work_kj)} kJ`
      : null,
    w.zone2_minutes != null ? `${n(w.zone2_minutes)} min Z2+` : null,
    w.calories != null && w.calories > 0 ? `${n(w.calories)} kcal` : null,
  ].filter(Boolean).join(' · ')
}

function formatDate(dateStr: string): string {
  return formatDay(dateStr, { weekday: 'short', day: 'numeric', month: 'short', year: 'numeric' })
}

/** What a session is called in a list. An Oura row's name is its activity. */
export function workoutRowName(w: Pick<UnifiedWorkout, 'source' | 'name' | 'activity_type'>): string {
  return w.source === 'oura' ? getActivityName(w.activity_type) : (w.name || 'Strength Training')
}

/**
 * One session in the /workouts log: name, source tag, date, duration, then
 * tonnage, zone 2 minutes and calories where each exists. The Food Log's
 * Workouts section lists a day with the same row, without the date.
 */
export function WorkoutRow({
  workout: w,
  name,
  shortDate,
  hideDate = false,
  onClick,
}: {
  workout: UnifiedWorkout
  /** Overrides the derived name, e.g. a consolidated walking day. */
  name?: string
  /** "Oct 9", shown on phones only, where the full date is hidden. The
   *  dashboard card passes it; /workouts doesn't. */
  shortDate?: string
  /** A list that is already one day (the Food Log) has no date column. */
  hideDate?: boolean
  onClick: () => void
}) {
  const lu = useUnits().lifting
  const planned = w.status === 'planned'
  // A plan has done nothing yet: its row carries the day and what's in it,
  // never a duration or tonnage.
  const figures = planned
    ? [
        w.exercise_count ? `${w.exercise_count} exercises` : null,
        w.set_count ? `${w.set_count} sets` : null,
      ].filter(Boolean).join(' · ')
    : workoutFigures(w, lu)
  const extraMatches =
    w.matched_sources && w.matched_sources.length > 1
      ? w.matched_sources.filter((s) => s !== w.source)
      : []
  const sourceLabel =
    w.source === 'healthkit'
      ? 'Health'
      : extraMatches.length > 0
        ? `${w.source} +${extraMatches.length}`
        : w.source
  return (
    <button
      type="button"
      onClick={onClick}
      className="w-full text-left flex items-baseline gap-3 px-2 py-1.5 border-b border-neutral-100 dark:border-neutral-800 hover:bg-neutral-50 dark:hover:bg-neutral-950 transition-colors"
    >
      {/* On a phone the figures take a second line under the name rather
          than squeezing the row. */}
      <span className="flex-1 min-w-0">
        <span className="block text-sm text-neutral-900 dark:text-white truncate">
          {name ?? workoutRowName(w)}
          {w.peloton?.is_total_work_personal_record && (
            <span className="ml-1.5 text-[10px] font-semibold uppercase tracking-[0.08em] text-green-600 dark:text-green-400">
              PR
            </span>
          )}
          {w.auto_closed && (
            <span className="ml-2 text-[10px] text-neutral-400 dark:text-neutral-500">Auto-finished</span>
          )}
        </span>
        {figures && (
          <span className="block sm:hidden text-[10px] tabular-nums text-neutral-400 dark:text-neutral-500 truncate">
            {figures}
          </span>
        )}
      </span>
      <span
        className="shrink-0 text-[9px] uppercase tracking-[0.12em] text-neutral-400 dark:text-neutral-600"
        title={
          extraMatches.length > 0
            ? `Matched: ${w.matched_sources?.map((s) => (s === 'healthkit' ? 'Apple Health' : s)).join(', ')}`
            : undefined
        }
      >
        {sourceLabel}
      </span>
      {/* w-24 wrapped the year onto its own line for any date whose
          weekday and month are both long — "Thu, Aug 27," / "2026". */}
      {!hideDate && (
        <span className="shrink-0 hidden sm:inline whitespace-nowrap text-[10px] tabular-nums text-neutral-500 dark:text-neutral-400 w-32 text-right">
          {w.date ? formatDate(w.date) : ''}
        </span>
      )}
      {/* No shortDate on /workouts, and a plan's day is its whole point. */}
      {!hideDate && planned && !shortDate && w.date && (
        <span className="shrink-0 sm:hidden whitespace-nowrap text-[10px] tabular-nums text-neutral-500 dark:text-neutral-400">
          {formatDay(w.date, { month: 'short', day: 'numeric' })}
        </span>
      )}
      {shortDate && (
        <span className="shrink-0 sm:hidden whitespace-nowrap text-[10px] tabular-nums text-neutral-500 dark:text-neutral-400">
          {shortDate}
        </span>
      )}
      <span className="shrink-0 text-[10px] tabular-nums text-neutral-500 dark:text-neutral-400 w-14 text-right">
        {planned ? '' : formatDuration(w.duration_seconds)}
      </span>
      <span className="shrink-0 hidden sm:inline whitespace-nowrap text-[10px] tabular-nums text-neutral-400 dark:text-neutral-500 w-48 text-right">
        {figures}
      </span>
    </button>
  )
}
