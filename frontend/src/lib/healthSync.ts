import { Preferences } from '@capacitor/preferences'
import { onHealthForeground } from './healthForeground'
import { IS_NATIVE } from './config'
import { HealthKit, type SyncResult, type HealthKitWorkout } from './healthkit'
import { singleFlight, withTimeout } from './singleFlight'

const FLAG = 'health_sync_workouts'
/** What the last import did, so "I don't see my ride" has an answer.
 *
 *  HealthKit hides read authorization on purpose: a query for data you may not
 *  read returns an empty list and no error. So "found 0 workouts" and "not
 *  allowed to look" are the same observation from in here, and the only way to
 *  tell them apart is to say out loud what was seen. */
const LAST_IMPORT = 'health_workout_import_last'
/** And what the last push did.
 *
 *  The push is fire-and-forget on launch: its result went to the console and
 *  nowhere else. So the app writing every workout into Health a second time —
 *  which is what happens when the de-dupe query fails, because a failed read
 *  and an empty Health look identical from in here — was invisible until the
 *  duplicates were noticed by eye, in Health, weeks later. */
const LAST_EXPORT = 'health_workout_export_last'

/** Everything here that belongs to the signed-in account, cleared on sign-out:
 * on a shared phone the next person must not inherit these switches or cursors. */
export const ACCOUNT_KEYS = [FLAG, LAST_IMPORT, LAST_EXPORT]

// A workout read HealthKit never answers would otherwise hold the pull, and
// the run sharing it, until the app is killed (HUD-316). Same bound as the
// vitals reads.
const QUERY_TIMEOUT_MS = 120_000
const NO_ANSWER = 'Apple Health did not answer'

export async function isWorkoutSyncEnabled(): Promise<boolean> {
  if (!IS_NATIVE) return false
  const { value } = await Preferences.get({ key: FLAG })
  return value === 'true'
}

/** Turn workout→Health sync on/off. Enabling requests authorization and
 * does an immediate backfill, returning the sync result for the UI. */
export async function setWorkoutSyncEnabled(on: boolean): Promise<SyncResult | null> {
  await Preferences.set({ key: FLAG, value: on ? 'true' : 'false' })
  if (!on || !IS_NATIVE) return null
  try {
    await HealthKit.requestWorkoutAuthorization()
  } catch (e) {
    console.error('HealthKit authorization failed', e)
  }
  return syncWorkouts()
}

/** Push completed manual workouts to Apple Health (de-duped natively).
 * No-op on web or when the toggle is off.
 *
 * The API sends absolute instants (ISO-8601 UTC) plus the IANA zone each
 * session was performed in, so nothing here has to guess a zone — guessing
 * is what used to put every workout an hour late in Health during BST. */
export async function syncWorkouts(): Promise<SyncResult | null> {
  if (!IS_NATIVE || !(await isWorkoutSyncEnabled())) return null
  try {
    // Relative URL → the native fetch shim rewrites origin + adds the bearer.
    // Only what changed since the last good push (HUD-408); the full pull is
    // the first-run fallback.
    // The cursor is taken before the fetch, less a margin for clock skew, so
    // an edit made while this sync runs is still ahead of the next one.
    const cursor = new Date(Date.now() - PUSH_CURSOR_MARGIN_MS).toISOString()
    const since = await readPushCursor()
    const sinceQ = since ? `&since=${encodeURIComponent(since)}` : ''
    const resp = await fetch(`/api/workouts/list?source=manual&limit=500${sinceQ}`)
    if (!resp.ok) {
      await recordExport(`Could not read the workout list from the server (HTTP ${resp.status})`, false)
      return null
    }
    const list: any[] = await resp.json()
    const workouts = (Array.isArray(list) ? list : []).map((w) => ({
      id: String(w.id),
      name: w.name,
      start_time: w.start_time,
      end_time: w.end_time ?? null,
      timezone: w.timezone ?? null,
      duration_seconds: w.duration_seconds ?? null,
      calories: w.calories ?? null,
    }))
    if (!workouts.length) {
      await recordExport('0 sent, 0 written', true)
      await writePushCursor(cursor)
      return { synced: 0, skipped: 0, total: 0 }
    }
    const result = await HealthKit.syncWorkouts({ workouts })
    console.log('HealthKit workout sync:', result)
    if (result?.busy) {
      await recordExport('Another sync was already running; this one did nothing', true)
      return result
    }
    const bits = [`${workouts.length} sent`, `${result?.synced ?? 0} written`]
    if (result?.rewritten) bits.push(`${result.rewritten} corrected`)
    if (result?.duplicatesRemoved) bits.push(`${result.duplicatesRemoved} duplicates removed`)
    if (result?.error) bits.push(result.error)
    await recordExport(bits.join(', '), !result?.error)
    if (!result?.error) await writePushCursor(cursor)
    return result
  } catch (e) {
    await recordExport(e instanceof Error ? e.message : String(e), false)
    console.error('HealthKit workout sync failed', e)
    return null
  }
}

const PUSH_CURSOR = 'workout_push_cursor'
const PUSH_CURSOR_MARGIN_MS = 5 * 60_000

async function readPushCursor(): Promise<string | null> {
  try {
    return (await Preferences.get({ key: PUSH_CURSOR })).value || null
  } catch {
    return null
  }
}

async function writePushCursor(at: string): Promise<void> {
  try {
    await Preferences.set({ key: PUSH_CURSOR, value: at })
  } catch {
    // The next sync falls back to the full pull.
  }
}

async function recordExport(detail: string, ok: boolean): Promise<void> {
  try {
    await Preferences.set({
      key: LAST_EXPORT,
      value: JSON.stringify({ at: new Date().toISOString(), ok, detail }),
    })
  } catch {
    // Diagnostics, not the feature.
  }
}

export async function lastWorkoutExport(): Promise<LastWorkoutSync | null> {
  if (!IS_NATIVE) return null
  try {
    const { value } = await Preferences.get({ key: LAST_EXPORT })
    return value ? (JSON.parse(value) as LastWorkoutSync) : null
  } catch {
    return null
  }
}

/** Force a push, for the button in Settings. */
export async function pushWorkouts(): Promise<void> {
  await syncWorkouts()
}

/** Pull workouts other apps wrote into Apple Health.
 *
 *  The direction that did not exist. `syncWorkouts` pushes FullDNA's own
 *  sessions in and reads back only far enough not to write one twice, so a
 *  Peloton ride sat in Health with nothing on this side looking at it.
 *
 *  A rolling 30-day window, not a bookmark. The server de-dupes on the
 *  workout's HealthKit UUID so re-sending costs nothing, and a window survives
 *  a reinstall — which a bookmark in local storage does not.
 *
 *  Shares the export's toggle. "Sync workouts with Apple Health" reading as
 *  one direction only was the surprise; two switches for one idea would be a
 *  worse answer than one switch that does what it says.
 */
/** What one direction of the workout sync last did. Both halves report
 *  the same shape, and the pair of them is how "it looks wrong" turns
 *  into a sentence. */
export interface LastWorkoutSync {
  at: string
  ok: boolean
  detail: string
}

async function recordImport(detail: string, ok: boolean): Promise<void> {
  try {
    await Preferences.set({
      key: LAST_IMPORT,
      value: JSON.stringify({ at: new Date().toISOString(), ok, detail }),
    })
  } catch {
    // Diagnostics, not the feature.
  }
}

export async function lastWorkoutImport(): Promise<LastWorkoutSync | null> {
  if (!IS_NATIVE) return null
  try {
    const { value } = await Preferences.get({ key: LAST_IMPORT })
    return value ? (JSON.parse(value) as LastWorkoutSync) : null
  } catch {
    return null
  }
}

/** `touch` marks progress for the run this is part of (syncWorkoutsBothWays);
 *  Pull now calls it on its own. */
export async function importWorkouts(
  touch: () => void = () => {},
): Promise<{ imported: number } | null> {
  if (!IS_NATIVE) return null
  if (!(await isWorkoutSyncEnabled())) {
    await recordImport('Apple Health sync is switched off', false)
    return null
  }
  try {
    const res = await withTimeout(HealthKit.queryWorkouts({ days: 30 }), QUERY_TIMEOUT_MS, NO_ANSWER)
    touch()
    if (!res.available) {
      await recordImport('Apple Health is unavailable on this device', false)
      return null
    }
    if (res.error) {
      await recordImport(res.error, false)
      return null
    }
    const found = res.workouts?.length ?? 0
    const own = res.own_skipped ?? 0
    if (!found && own) {
      // Something was readable, so this is not the permission case.
      await recordImport(`0 found, skipped ${own} written by this app`, true)
      return { imported: 0 }
    }
    if (!found) {
      // The important message. An empty result is indistinguishable from
      // "not allowed to read", so it says what to check rather than
      // reporting nothing and leaving it there.
      await recordImport(
        'Apple Health returned no workouts in the last 30 days. If there are '
        + 'some, this app has not been allowed to READ them — Health → '
        + 'Profile → Apps & Services → Autome → Workouts.', false)
      return { imported: 0 }
    }

    const resp = await fetch('/api/workouts/import/healthkit', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ workouts: res.workouts }),
    })
    if (!resp.ok) {
      // The body too. A bare "HTTP 500" is what this looked like from the
      // outside for a day, while the server was saying exactly what was wrong.
      const why = await resp.text().catch(() => '')
      await recordImport(`Upload failed (HTTP ${resp.status}) ${why.slice(0, 200)}`.trim(), false)
      return null
    }
    const out = await resp.json()
    const skipped = Object.entries(out.skipped ?? {})
      .map(([why, n]) => `${n} ${why}`)
      .join(', ')
    // Upload the heart-rate series for workouts the server says it lacks.
    // Only those: a month of samples is thousands of rows and re-sending them
    // every launch would be the bulk of the sync for no gain.
    const series = await uploadHeartRateSeries(out.need_heart_rate ?? [], res.workouts, touch)

    const withHr = res.workouts.filter((w) => w.average_heart_rate).length
    const bits = [`${found} found`, `${out.imported ?? 0} new`]
    if (found) bits.push(`${withHr} with HR`)
    if (series) bits.push(`${series} HR series`)
    if (out.already_had) bits.push(`${out.already_had} already here`)
    if (skipped) bits.push(`skipped ${skipped}`)
    if (own) bits.push(`skipped ${own} written by this app`)
    await recordImport(bits.join(', '), true)
    return { imported: out.imported ?? 0 }
  } catch (e) {
    await recordImport(e instanceof Error ? e.message : String(e), false)
    return null
  }
}

/** Force a pull, for the button in Settings. */
export async function resyncWorkouts(): Promise<void> {
  await importWorkouts()
}

/** Send the per-sample heart rate for the workouts that still need it.
 *
 *  Returns how many series were stored. Failures are counted as absent rather
 *  than thrown: a missing series costs some zone-2 minutes, and the next sync
 *  is told to try again because the server still reports the workout as
 *  lacking one.
 */
async function uploadHeartRateSeries(
  uids: string[],
  workouts: HealthKitWorkout[],
  touch: () => void,
): Promise<number> {
  if (!uids.length) return 0
  const byUid = new Map(workouts.map((w) => [w.uid, w]))
  let stored = 0
  for (const uid of uids) {
    const w = byUid.get(uid)
    if (!w?.start_time || !w?.end_time) continue
    try {
      const res = await withTimeout(HealthKit.queryHeartRateSeries({
        start: new Date(w.start_time).getTime(),
        end: new Date(w.end_time).getTime(),
      }), QUERY_TIMEOUT_MS, NO_ANSWER).finally(touch)
      // An error from Health (a locked phone, say) is not "no heart rate".
      if (!res.available || res.error) continue
      // An empty series is an answer (HUD-408): Health holds no heart rate
      // for this workout, and posting it stops the server asking again.
      const resp = await fetch('/api/workouts/import/healthkit/heart-rate', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ uid, samples: res.samples ?? [] }),
      })
      if (resp.ok) stored += 1
    } catch {
      // Try again next sync — the server will still list this uid.
    }
  }
  return stored
}

// Every HealthKit read above settles within QUERY_TIMEOUT_MS, so a run that
// has gone this long without one is dead, not slow (see singleFlight).
const STALE_RUN_MS = 2 * QUERY_TIMEOUT_MS + 60_000
const flight = singleFlight<void>(STALE_RUN_MS)
/** Both directions, for app open and return to the foreground. One at a
 *  time: a launch sync and a foreground sync overlapping would push twice.
 *
 *  Pull first (HUD-311). The push sends up to 500 workouts and can take long
 *  enough for iOS to suspend the app before it ends; with the pull behind it,
 *  no ride had come in from Apple Health for eight weeks. The pull skips
 *  what this app wrote, so the order changes nothing else. */
export function syncWorkoutsBothWays(): Promise<void> {
  return flight.run(async (touch) => {
    await importWorkouts(touch)
    touch()
    await syncWorkouts()
  })
}

/** Sync again on return to the foreground, with the other Apple Health syncs
 *  (lib/healthForeground). Launch alone wasn't enough: iOS keeps the app in
 *  memory, so a phone could go weeks without a cold launch and so without an
 *  import. */
export function startWorkoutForegroundSync(): void {
  onHealthForeground('workouts', () => { void syncWorkoutsBothWays() })
}
