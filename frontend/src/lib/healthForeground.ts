import { App as CapApp } from '@capacitor/app'
import { IS_NATIVE } from './config'

/** Apple Health re-sync on return to the foreground, as one batch (HUD-406).
 *
 *  Workouts, readings and nutrition each kept their own listener and their
 *  own five-minute gap, so a return could start one, two or three HealthKit
 *  passes depending on how the clocks fell, and most returns started all
 *  three. Now one listener, one timestamp and a 30-minute gap: when the gap
 *  has passed, every registered sync runs together; otherwise none does.
 *  Each sync is still single-flight on its own. */
export const FOREGROUND_GAP_MS = 30 * 60_000

let lastBatch = 0
const jobs = new Map<string, () => void>()
let listening = false

/** The launch syncs just ran: the next foreground batch is a gap away. */
export function markHealthSynced(now = Date.now()): void {
  lastBatch = now
}

/** True when a return to the foreground at `now` should start the batch. */
export function foregroundBatchDue(now = Date.now()): boolean {
  return now - lastBatch >= FOREGROUND_GAP_MS
}

/** Add a sync to the foreground batch. Registered once per name; a sign-out
 *  clears each sync's switch, so a job left behind does nothing. */
export function onHealthForeground(name: string, job: () => void): void {
  if (!IS_NATIVE) return
  jobs.set(name, job)
  if (listening) return
  listening = true
  void CapApp.addListener('appStateChange', ({ isActive }) => {
    if (!isActive || !foregroundBatchDue()) return
    markHealthSynced()
    for (const [jobName, run] of jobs) {
      try {
        run()
      } catch (e) {
        console.error(`[health] foreground ${jobName} failed`, e)
      }
    }
  })
}
