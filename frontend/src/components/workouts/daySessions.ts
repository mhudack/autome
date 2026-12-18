import type { UnifiedWorkout } from '../../hooks/useWorkouts'

/**
 * What the Food Log's Workouts section lists for one day (HUD-476), and what
 * a row opens. Kept apart from the component so it runs under node in
 * frontend/test_food_day_workouts.py.
 */

type Listed = Pick<UnifiedWorkout, 'id' | 'source' | 'status' | 'date'>

/** The day's sessions out of a /api/workouts/list response. A plan is not a
 *  session (HUD-355), and the list sends plans dated that day alongside
 *  them. The day check is for a response still cached from another day. */
export function daySessions<T extends Listed>(workouts: T[] | null | undefined, day: string): T[] {
  return (workouts ?? []).filter(
    (w) => w.status !== 'planned' && String(w.date ?? '').slice(0, 10) === day,
  )
}

export type SessionTarget =
  | { kind: 'walking-day'; day: string }
  | { kind: 'session'; id: string; source: UnifiedWorkout['source'] }

const WALKING_PREFIX = 'walking:'

/** Oura's walks arrive as one row per day (id "walking:<day>"), which opens
 *  the day's walks; every other row opens its own session. */
export function sessionTarget(w: Pick<Listed, 'id' | 'source'>): SessionTarget {
  const id = String(w.id)
  if (w.source === 'oura' && id.startsWith(WALKING_PREFIX)) {
    return { kind: 'walking-day', day: id.slice(WALKING_PREFIX.length) }
  }
  return { kind: 'session', id, source: w.source }
}

/** A tap on a row: exactly one of the two things it can open. */
export function openTarget(
  target: SessionTarget,
  open: {
    walkingDay: (day: string) => void
    session: (selected: { id: string; source: UnifiedWorkout['source'] }) => void
  },
): void {
  if (target.kind === 'walking-day') open.walkingDay(target.day)
  else open.session({ id: target.id, source: target.source })
}
