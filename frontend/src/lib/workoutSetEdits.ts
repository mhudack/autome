/**
 * The set-row rules of the workout logger (HUD-355) as pure functions: no
 * React, no fetch, no imports, so frontend/test_workout_set_edits.py can
 * compile this file alone and run it under node.
 */

export interface SetEdits {
  weight_kg?: number
  reps?: number
  duration_seconds?: number
}

export type SetUpdate = SetEdits & { completed?: boolean }

/** A planned set with a duration target and no reps target is a timed set
 *  even when the exercise isn't flagged time-based in the library. */
export function isTimedSet(p: {
  isTimeBased: boolean
  hasPlan: boolean
  targetDurationSeconds: number | null | undefined
  targetReps: number | null | undefined
  reps: number | null | undefined
}): boolean {
  return (
    p.isTimeBased ||
    (p.hasPlan && p.targetDurationSeconds != null && p.targetReps == null && p.reps == null)
  )
}

/** The checkbox: any edited values go with the new state, so an edit
 *  replaces the target. Checking sends completed: true, unchecking false. */
export function checkboxUpdate(edits: SetEdits, currentlyChecked: boolean): SetUpdate {
  return { ...edits, completed: !currentlyChecked }
}

/** Saving typed values on blur. Null when there is nothing to send. On a
 *  plan an unchecked set stays unchecked: typing and tapping away must not
 *  tick it. */
export function blurUpdate(edits: SetEdits, hasPlan: boolean, isChecked: boolean): SetUpdate | null {
  if (Object.keys(edits).length === 0) return null
  return hasPlan && !isChecked ? { ...edits, completed: false } : { ...edits }
}

interface SetLike {
  completed_at: string | null
  weight_kg: number | null
  reps: number | null
  rpe: number | null
  duration_seconds: number | null
  distance_meters: number | null
}

/** How many unchecked sets hold an actual number, which a plan's Finish
 *  would delete. */
export function uncheckedSetsWithNumbers(sets: SetLike[]): number {
  return sets.filter(
    (s) =>
      !s.completed_at &&
      (s.weight_kg != null || s.reps != null || s.rpe != null ||
        s.duration_seconds != null || s.distance_meters != null),
  ).length
}

/** The confirmation copy for that count. */
export function finishLossPrompt(n: number): string {
  return `${n} ${n === 1 ? 'set has numbers but isn’t' : 'sets have numbers but aren’t'} checked. Finish and delete ${n === 1 ? 'it' : 'them'}?`
}
