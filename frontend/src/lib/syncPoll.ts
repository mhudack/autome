/** Poll a device sync's status while it runs (HUD-406).
 *
 *  This replaced a hand-rolled 2-second setTimeout loop in each auto-sync
 *  hook, which ran on whether or not anything was on screen. Every 2 s for
 *  the first five minutes of a run, then every 30 s until the status says it
 *  has stopped, so a long first import keeps moving on screen without
 *  polling hard for its whole length. React Query pauses the interval while
 *  the app is in the background (refetchIntervalInBackground is off), so the
 *  slow rate only applies while someone is looking.
 *
 *  The window is keyed on the run's `started_at`: a new run opens a new
 *  window even if no fetch saw the last one end. */
export const SYNC_POLL_MS = 2000
export const SYNC_POLL_SLOW_MS = 30_000
export const SYNC_POLL_FAST_FOR_MS = 5 * 60_000

export interface PolledSyncStatus {
  running?: boolean
  started_at?: string | null
}

const windows = new Map<string, { run: string; opened: number }>()

export function syncPollInterval(key: string, status: PolledSyncStatus | undefined, now = Date.now()): number | false {
  if (!status?.running) {
    windows.delete(key)
    return false
  }
  const run = status.started_at ?? ''
  let w = windows.get(key)
  if (!w || w.run !== run) {
    w = { run, opened: now }
    windows.set(key, w)
  }
  return now - w.opened < SYNC_POLL_FAST_FOR_MS ? SYNC_POLL_MS : SYNC_POLL_SLOW_MS
}
