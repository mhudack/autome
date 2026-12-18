/** Seconds on the workout clock (HUD-406).
 *
 *  A planned workout has no start yet and reads 0. An active one counts from
 *  its start to now; a completed one shows its recorded duration, or start to
 *  now if it has no end. Both ends are absolute instants, so this stays right
 *  across a zone change mid-session. Never negative. */
export function elapsedSeconds(
  start: string | null | undefined,
  end: string | null | undefined,
  running: boolean,
  now: number,
): number {
  if (!start) return 0
  const from = new Date(start).getTime()
  const to = running || !end ? now : new Date(end).getTime()
  return Math.max(0, Math.floor((to - from) / 1000))
}
