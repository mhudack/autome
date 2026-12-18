/** One run at a time, unless the run in flight has stopped moving.
 *
 *  The launch and foreground syncs share whatever run is in flight, so they
 *  don't read the same anchor or push the same workouts twice. Before HUD-316
 *  that run was shared forever: a HealthKit call that never answered (or a
 *  run iOS suspended mid-call) left Read now and Pull now sitting at "…"
 *  until the app was killed. Now a run that hasn't called its `touch` for
 *  `staleMs` counts as dead and the next caller starts a fresh one. `touch`
 *  belongs to its run, so an abandoned run waking up can't keep the slot. If the
 *  old one was only suspended and wakes up, the two overlap once; every
 *  upload here is idempotent on the server, so that costs a repeat, not data.
 */
export function singleFlight<T>(staleMs: number) {
  let current: { promise: Promise<T>; touched: number } | null = null
  return {
    /** `start` gets this run's `touch`, to call whenever it makes progress. */
    run(start: (touch: () => void) => Promise<T>): Promise<T> {
      if (current && Date.now() - current.touched < staleMs) return current.promise
      const entry = { touched: Date.now() } as { promise: Promise<T>; touched: number }
      current = entry
      const touch = () => { entry.touched = Date.now() }
      // Only the run that is current clears the slot: an abandoned run
      // finishing late must not drop the fresh one.
      entry.promise = start(touch).finally(() => { if (current === entry) current = null })
      return entry.promise
    },
  }
}

/** Reject with `message` if `p` hasn't settled within `ms`. */
export function withTimeout<T>(p: Promise<T>, ms: number, message: string): Promise<T> {
  let timer: ReturnType<typeof setTimeout> | undefined
  const timeout = new Promise<never>((_, reject) => {
    timer = setTimeout(() => reject(new Error(message)), ms)
  })
  return Promise.race([p, timeout]).finally(() => clearTimeout(timer))
}
