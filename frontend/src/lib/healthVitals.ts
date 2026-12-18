import { Preferences } from '@capacitor/preferences'
import { onHealthForeground } from './healthForeground'
import { IS_NATIVE } from './config'
import { HealthKit, type VitalsRead, type VitalsType } from './healthkit'
import { isWorkoutSyncEnabled } from './healthSync'
import { singleFlight, withTimeout } from './singleFlight'

// Apple Health readings IN (HUD-25): steps, active energy, heart rate,
// resting heart rate, HRV, sleep, VO2 max and body mass.
//
// The phone reads (HealthKitPlugin.swift readVitals); this uploads. On first
// connect each type is read back as far as Health goes; after that, only what changed,
// through a HealthKit anchor per type. An anchor is stored only once the
// server has answered 2xx for what it covered, so a failed upload is re-read
// next time rather than skipped. The server is idempotent on HealthKit UUIDs
// and replaces whole ranges for aggregates, so reading something twice costs
// nothing. Each sync also re-reads the last three days by date, for samples
// that arrive late (a Watch syncing in the morning) or get edited.
//
// HealthKit hides read authorization: a type that was refused reads exactly
// like a type with no data. So nothing here says "permission denied" — an
// empty read is "No data from Apple Health yet".
const FLAG = 'health_vitals_enabled'
const ANCHORS = 'health_vitals_anchors'
const LAST = 'health_vitals_last'

/** Everything here that belongs to the signed-in account, cleared on sign-out:
 * on a shared phone the next person must not inherit these switches or cursors. */
export const ACCOUNT_KEYS = [FLAG, ANCHORS, LAST]

// Samples and sleep page through an anchored query, so their first read just
// reaches back a century. The aggregates (daily totals, hourly heart rate)
// are computed over a range in one call, so the last 90 days go up the normal
// way and everything older goes up in 180-day chunks, newest first, until four
// chunks in a row (two years) come back empty (or 30 years).
const BACKFILL_DAYS = 36500
const RECENT_DAYS = 90
const CHUNK_DAYS = 180
const MAX_CHUNKS = 60
const TRAILING_DAYS = 3
const MAX_PAGES = 50
// A read HealthKit never answers would hold `running` until the app is
// killed, and every later sync would wait on it.
const READ_TIMEOUT_MS = 120_000
// Every read settles within READ_TIMEOUT_MS, so a run that has gone this long
// without one is dead, not slow: the next sync starts afresh (HUD-316).
const STALE_RUN_MS = 2 * READ_TIMEOUT_MS + 60_000
const DAY_MS = 86_400_000

const SAMPLE_TYPES: VitalsType[] = ['resting_heart_rate', 'hrv_sdnn', 'vo2_max', 'body_mass']
const AGGREGATE_TYPES: VitalsType[] = ['steps', 'active_energy', 'heart_rate']

const LABEL: Record<VitalsType, string> = {
  steps: 'steps', active_energy: 'active energy', heart_rate: 'heart rate',
  resting_heart_rate: 'resting heart rate', hrv_sdnn: 'HRV', vo2_max: 'VO2 max',
  body_mass: 'weight', sleep: 'sleep',
}

export interface VitalsSyncResult {
  ok: boolean
  /** Rows read from Health this sync (samples, segments, days, hours). */
  found: number
  detail: string
}

export interface LastVitalsSync extends VitalsSyncResult {
  at: string
}

export async function isVitalsEnabled(): Promise<boolean> {
  if (!IS_NATIVE) return false
  try {
    const { value } = await Preferences.get({ key: FLAG })
    return value === 'true'
  } catch {
    return false
  }
}

/** "Apple Health is connected on this iPhone": the readings switch is on.
 *  Workout sync alone doesn't count. It was counted once, and a phone with
 *  only workouts on showed "Connected" with no Connect button, so the read
 *  permission for steps, sleep and the rest was never asked for. */
export async function isAppleHealthConnected(): Promise<boolean> {
  return isVitalsEnabled()
}

// The HealthKit anchor per type, plus `older:<type>` for each aggregate: how
// far its older history has gone up, "<next chunk>/<empty run>" or "done".
type Anchors = Record<string, string>

async function loadAnchors(): Promise<Anchors> {
  try {
    const { value } = await Preferences.get({ key: ANCHORS })
    return value ? JSON.parse(value) : {}
  } catch {
    return {}
  }
}

// Coalesces concurrent anchor writes across bounded-concurrency workers so
// parallel completions never issue out-of-order Preferences.set calls while
// still persisting immediately after each upload (needed for cut-short resume).
let anchorWriteChain: Promise<void> = Promise.resolve()
let anchorWriteDirty = false

async function saveAnchors(a: Anchors): Promise<void> {
  anchorWriteDirty = true
  anchorWriteChain = anchorWriteChain.catch(() => {}).then(async () => {
    if (!anchorWriteDirty) return
    anchorWriteDirty = false
    await Preferences.set({ key: ANCHORS, value: JSON.stringify(a) })
  })
  await anchorWriteChain
}

/** Run `fn` over `items` with at most `concurrency` in flight at once.
 *  Preserves stage boundaries (all items settle before resolving) and
 *  rethrows the first fatal error (e.g. HealthKit unavailable). */
async function runBounded<T>(
  items: readonly T[],
  concurrency: number,
  fn: (item: T) => Promise<void>,
): Promise<void> {
  let next = 0
  let fatal: unknown = null
  const workers = Array.from({ length: Math.min(concurrency, items.length) }, async () => {
    while (next < items.length && fatal === null) {
      const item = items[next++]
      try {
        await fn(item)
      } catch (e) {
        if (fatal === null) fatal = e
        return
      }
    }
  })
  await Promise.all(workers)
  if (fatal !== null) throw fatal
}

async function record(r: VitalsSyncResult): Promise<VitalsSyncResult> {
  try {
    await Preferences.set({ key: LAST, value: JSON.stringify({ ...r, at: new Date().toISOString() }) })
  } catch {
    // Diagnostics, not the feature.
  }
  return r
}

export async function lastVitalsSync(): Promise<LastVitalsSync | null> {
  if (!IS_NATIVE) return null
  try {
    const { value } = await Preferences.get({ key: LAST })
    return value ? (JSON.parse(value) as LastVitalsSync) : null
  } catch {
    return null
  }
}

function readVitals(
  opts: Parameters<typeof HealthKit.readVitals>[0], touch: () => void,
): Promise<VitalsRead> {
  return withTimeout(HealthKit.readVitals(opts), READ_TIMEOUT_MS, 'Apple Health did not answer')
    .finally(touch)
}

async function post(path: string, body: unknown): Promise<void> {
  const resp = await fetch(`/api/apple-health/${path}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  })
  if (!resp.ok) {
    // Status only: the body could echo what was sent, and this line is shown
    // in Settings.
    throw new Error(`upload failed (HTTP ${resp.status})`)
  }
}

/** Send one read to the server. Returns how many rows it carried. Throws on
 *  a failed upload, so the caller does not advance the anchor. */
async function upload(type: VitalsType, r: VitalsRead): Promise<number> {
  const timezone = r.timezone
  if (type === 'sleep') {
    const segments = r.segments ?? []
    const deleted = r.deleted ?? []
    if (segments.length || deleted.length) await post('sleep', { timezone, segments, deleted })
    return segments.length
  }
  if (SAMPLE_TYPES.includes(type)) {
    const samples = r.samples ?? []
    const deleted = r.deleted ?? []
    if (samples.length || deleted.length) await post('samples', { timezone, samples, deleted })
    return samples.length
  }
  if (type === 'heart_rate') {
    if (r.from_ts == null || r.to_ts == null) return 0
    await post('heart-rate', { timezone, from_ts: r.from_ts, to_ts: r.to_ts, hours: r.hours ?? [] })
    return r.hours?.length ?? 0
  }
  if (!r.from_day || !r.to_day) return 0
  await post('daily-totals', {
    metric: type, timezone, from_day: r.from_day, to_day: r.to_day, days: r.days ?? [],
  })
  return r.days?.length ?? 0
}

const flight = singleFlight<VitalsSyncResult | null>(STALE_RUN_MS)
/** Read what changed in Apple Health and upload it. One at a time: a launch
 *  sync and a foreground sync overlapping would read the same anchor twice.
 *  A run that has stopped moving doesn't count (see singleFlight). */
export function syncVitals(): Promise<VitalsSyncResult | null> {
  return flight.run((touch) => doSync(touch))
}

async function doSync(touch: () => void): Promise<VitalsSyncResult | null> {
  if (!IS_NATIVE || !(await isVitalsEnabled())) return null
  const anchors = await loadAnchors()
  const problems: string[] = []
  let found = 0

  const readAndSend = async (type: VitalsType, opts: { window?: boolean } = {}) => {
    const r = await readVitals({
      type,
      anchor: opts.window ? undefined : anchors[type],
      backfillDays: AGGREGATE_TYPES.includes(type) ? RECENT_DAYS : BACKFILL_DAYS,
      trailingDays: TRAILING_DAYS,
      window: opts.window,
    }, touch)
    if (!r.available) throw new Error('unavailable')
    if (r.error) throw new Error(r.error)
    found += await upload(type, r)
    if (!opts.window && r.anchor) {
      anchors[type] = r.anchor
      await saveAnchors(anchors)
    }
    return r
  }

  // Aggregates only: the days before the recent window, 180 days at a time,
  // newest first. Progress is saved after every chunk as
  // "<next chunk>/<empty run>/<day the first chunk was measured from>", so a
  // run that iOS cuts short picks up where it stopped, and one days later
  // still lines up with the chunks already sent.
  const backfillOlder = async (type: VitalsType) => {
    const key = `older:${type}`
    if (anchors[key] === 'done') return
    const today = Math.floor(Date.now() / DAY_MS)
    const [a, b, c] = (anchors[key] ?? '').split('/').map(Number)
    let i = Number.isInteger(a) && a >= 0 ? a : 0
    let empty = Number.isInteger(b) && b >= 0 ? b : 0
    const base = Number.isInteger(c) && c > 0 && c <= today ? c : today
    for (; i < MAX_CHUNKS && empty < 4; i++) {
      const end = RECENT_DAYS + i * CHUNK_DAYS + (today - base)
      const r = await readVitals({
        type, backfillDays: end + CHUNK_DAYS, chunkEndDaysAgo: end, trailingDays: TRAILING_DAYS,
      }, touch)
      if (!r.available) throw new Error('unavailable')
      if (r.error) throw new Error(r.error)
      const n = await upload(type, r)
      found += n
      empty = n ? 0 : empty + 1
      anchors[key] = `${i + 1}/${empty}/${base}`
      await saveAnchors(anchors)
    }
    anchors[key] = 'done'
    await saveAnchors(anchors)
  }

  // Before HUD-311 an aggregate's older history went up before its first
  // recent read, so an aggregate with an anchor has already done it.
  for (const type of AGGREGATE_TYPES) {
    if (anchors[type] && !anchors[`older:${type}`]) anchors[`older:${type}`] = 'done'
  }

  const failed = new Set<VitalsType>()
  const attempt = async (type: VitalsType, step: () => Promise<unknown>) => {
    if (failed.has(type)) return
    try {
      await step()
    } catch (e) {
      if (e instanceof Error && e.message === 'unavailable') throw e
      failed.add(type)
      problems.push(`${LABEL[type]}: ${e instanceof Error ? e.message : String(e)}`)
    }
  }

  // Recent first, history last (HUD-311). iOS can suspend the app at any
  // point in a run, and anchored reads come back oldest first. When history
  // went first, runs kept ending inside it: sleep stopped at Oct 7, and steps,
  // active energy and heart rate were never sent at all. Each step below
  // saves its own progress, so the next run carries on from there.
  const HISTORY_TYPES: VitalsType[] = [...SAMPLE_TYPES, 'sleep']
  try {
    // 1. The last few days of each sample type and of sleep, by date (bounded concurrency).
    await runBounded(HISTORY_TYPES, 3, (type) =>
      attempt(type, () => readAndSend(type, { window: true })),
    )
    // 2. Steps, active energy and heart rate: what changed since the anchor,
    //    or the last 90 days on the first read (bounded concurrency).
    for (const type of AGGREGATE_TYPES) {
      // Older history is owed from the moment the first anchor is saved, or
      // a run cut short before step 4 would look like an old phone next time.
      if (!anchors[type]) anchors[`older:${type}`] ??= `0/0/${Math.floor(Date.now() / DAY_MS)}`
    }
    await runBounded(AGGREGATE_TYPES, 3, (type) =>
      attempt(type, () => readAndSend(type)),
    )
    // 3. Sample and sleep history, a page at a time through the anchor.
    await runBounded(HISTORY_TYPES, 2, (type) =>
      attempt(type, async () => {
        for (let page = 0; page < MAX_PAGES; page++) {
          const r = await readAndSend(type)
          if (!r.more) break
        }
      }),
    )
    // 4. The aggregates' older history.
    await runBounded(AGGREGATE_TYPES, 2, (type) =>
      attempt(type, () => backfillOlder(type)),
    )
  } catch {
    return record({ ok: false, found, detail: 'Apple Health is unavailable on this device.' })
  }

  if (problems.length) {
    return record({ ok: false, found, detail: problems.join('; ') })
  }
  if (!found) {
    // The ambiguous case, said as what was observed: HealthKit returns the
    // same nothing for "no data" and for "not allowed to read".
    return record({ ok: true, found: 0, detail: 'No data from Apple Health yet.' })
  }
  return record({ ok: true, found, detail: `${found.toLocaleString('en-US')} records read` })
}

/** Connect or disconnect. Connecting asks for the eight read types — now, at
 *  the moment of connecting, not at launch — and backfills all of Health's history.
 *  Disconnecting stops the sync and forgets the anchors (so reconnecting
 *  backfills again); it leaves what was already stored on the server, which
 *  `deleteVitalsData` removes. */
export async function setVitalsEnabled(on: boolean): Promise<VitalsSyncResult | null> {
  await Preferences.set({ key: FLAG, value: on ? 'true' : 'false' })
  await Preferences.remove({ key: ANCHORS })
  if (!on || !IS_NATIVE) return null
  try {
    const auth = await HealthKit.requestVitalsAuthorization()
    if (!auth.available) {
      return record({ ok: false, found: 0, detail: 'Apple Health is unavailable on this device.' })
    }
  } catch (e) {
    console.error('[vitals] authorization failed', e)
  }
  return syncVitals()
}

/** Delete everything imported from Apple Health on the server. Health itself
 *  is untouched; if the switch is still on, the next sync reads it again. */
export async function deleteVitalsData(): Promise<boolean> {
  const resp = await fetch('/api/apple-health/data', { method: 'DELETE' })
  if (IS_NATIVE) {
    try { await Preferences.remove({ key: ANCHORS }) } catch { /* not native */ }
  }
  return resp.ok
}

/** On launch, once: a phone that syncs workouts but has never had the
 *  readings switch set either way gets it turned on, which asks for the read
 *  types. Absent (null) is "never chosen"; switching it off stores 'false',
 *  so this never overrides a choice. A sign-out removes both flags, so it
 *  can't fire for the next account either. Resolves before the launch sync
 *  starts, so nothing is read ahead of the permission sheet. */
export async function connectVitalsForWorkoutSync(): Promise<void> {
  if (!IS_NATIVE) return
  try {
    const { value } = await Preferences.get({ key: FLAG })
    if (value !== null || !(await isWorkoutSyncEnabled())) return
    await setVitalsEnabled(true)
  } catch (e) {
    console.error('[vitals] connect for workout sync failed', e)
  }
}

/** Sync again on return to the foreground, with the other Apple Health
 *  syncs (lib/healthForeground). */
export function startVitalsForegroundSync(): void {
  onHealthForeground('vitals', () => { void syncVitals() })
}
