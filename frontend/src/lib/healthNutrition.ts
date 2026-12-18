import { Preferences } from '@capacitor/preferences'
import { IS_NATIVE } from './config'
import { onHealthForeground } from './healthForeground'
import { HealthKit, type ExportNutrition } from './healthkit'
import {
  planWindow, chunkWindow, sourcesOf, clearedSources, clearedForPiece, shouldPost, localDay as localDayOf,
  type SourceRef,
} from './nutritionImportPlan'

// Nutrition sync with Apple Health. Export first: FullDNA's food log becomes
// HKCorrelation(.food) entries, so the Health app charts them as meals rather
// than loose nutrients.
//
// Import (HUD-26, pullNutrition below) has its own toggle and its own table
// on the server. The trap in a bidirectional nutrition sync is reading back
// what you just wrote: export lunch, Health stores it, import it, and lunch
// is in the log twice. The device excludes this app's own source and anything
// carrying our food id, and the server keeps imported rows out of food_log,
// so nothing in the export path can read them.

const EXPORT_FLAG = 'health_export_nutrition'
/** The last day successfully pushed, so a routine sync asks for a handful of
 *  entries instead of the whole back catalogue. */
const WATERMARK = 'health_export_nutrition_through'
/** The instant of the last fully successful push.
 *
 *  Separate from the day watermark, and necessarily so: a deletion is filtered
 *  on when it happened, not on the date of the meal it removed. A lunch from
 *  March deleted this morning falls inside no window over `log_date`, so a
 *  day-granular watermark would never carry it. */
const DELETED_WATERMARK = 'health_export_nutrition_deleted_through'
/** The outcome of the last attempt, so Settings can show what happened.
 *
 *  Added because "it isn't syncing" was, twice, impossible to act on: the push
 *  is fire-and-forget and swallowed every error by design, so a failure and a
 *  no-op looked identical from the outside — including to the person who
 *  wrote it. */
const LAST_RESULT = 'health_export_nutrition_last'

// Import: other apps' nutrition read from Apple Health.
const IMPORT_FLAG = 'health_import_nutrition'
/** The last day a pull completed through. Absent means the next one backfills. */
const IMPORT_WATERMARK = 'health_import_nutrition_through'
/** The apps present in the last successful pull, so a later pull can tell the
 *  server which ones have gone. */
const IMPORT_SOURCES = 'health_import_nutrition_sources'
const IMPORT_LAST = 'health_import_nutrition_last'

/** Everything here that belongs to the signed-in account, cleared on sign-out:
 * on a shared phone the next person must not inherit these switches or cursors. */
export const ACCOUNT_KEYS = [EXPORT_FLAG, WATERMARK, DELETED_WATERMARK, LAST_RESULT,
  IMPORT_FLAG, IMPORT_WATERMARK, IMPORT_SOURCES, IMPORT_LAST]
const BATCH = 100
/** How far back to re-offer on every sync.
 *
 *  Not zero, because entries are not always logged on the day they describe —
 *  yesterday's dinner typed this morning would fall behind a watermark set to
 *  today and never be offered again. The device skips what it already holds,
 *  so the only cost of the overlap is a query it was going to run anyway. */
const OVERLAP_DAYS = 3

export interface NutritionExportResult {
  available: boolean
  pending: number
  saved: number
  skipped: number
  replaced?: number
  removed?: number
  /** Types Apple Health won't let us write. Named, because the underlying
   *  error says only "Authorization is not determined". */
  unauthorized?: string[]
  granted?: boolean
  error?: string
}

export async function isNutritionExportEnabled(): Promise<boolean> {
  if (!IS_NATIVE) return false
  const { value } = await Preferences.get({ key: EXPORT_FLAG })
  return value === 'true'
}

/** The day to ask from, or undefined for everything.
 *
 *  Undefined on the first run after enabling — that is the back catalogue and
 *  it should all go across. */
async function watermarkSince(): Promise<string | undefined> {
  const { value } = await Preferences.get({ key: WATERMARK })
  if (!value) return undefined
  const from = new Date(`${value}T00:00:00`)
  if (Number.isNaN(from.getTime())) return undefined
  from.setDate(from.getDate() - OVERLAP_DAYS)
  return localDay(from)
}

/** YYYY-MM-DD in the phone's own zone — the same frame the food log uses.
 *  toISOString() would be UTC, and an evening in New York is already tomorrow
 *  there, so the watermark would skip a day of eating. */
function localDay(d: Date = new Date()): string {
  const p = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`
}

/** Push food-log entries to Apple Health. The device skips what it already
 *  wrote and unchanged (matched on export_id + revision in sample metadata),
 *  and replaces what has since been edited, so this is safe to run
 *  repeatedly and cheap to run often. */
export async function exportNutrition(since?: string): Promise<NutritionExportResult | null> {
  if (!IS_NATIVE || !(await isNutritionExportEnabled())) return null
  try {
    // NOTHING here may present UI.
    //
    // The previous version called requestNutritionAuthorization on every
    // push, to catch types added to the list after the first grant. That put
    // a HealthKit permission sheet on the app-launch path, and the app began
    // crashing on open. Asking for permission is a foreground, user-initiated
    // act; a background catch-up sync is not the place for it.
    //
    // Nothing is lost by dropping it. saveNutrition checks each type's
    // sharing status — a pure read that presents nothing — writes what it
    // may, and reports the rest by name. Granting is now an explicit button
    // in Settings.
    const from = since ?? (await watermarkSince())
    const { value: deletedFrom } = await Preferences.get({ key: DELETED_WATERMARK })
    const params = new URLSearchParams({ limit: '2000' })
    if (from) params.set('since', from)
    if (deletedFrom) params.set('deleted_since', deletedFrom)
    const qs = `?${params.toString()}`
    const resp = await fetch(`/api/food/export/nutrition${qs}`)
    if (!resp.ok) {
      const text = await resp.text().catch(() => '')
      throw new Error(`export HTTP ${resp.status} ${text.slice(0, 200)}`)
    }
    const data = await resp.json()
    const entries: ExportNutrition[] = data.entries ?? []
    const startedAt = new Date().toISOString()

    // Removals first, so a delete-then-re-add of the same id cannot end with
    // the re-add being wiped by a stale tombstone in the same pass.
    const removed = await applyRemovals(data, entries)
    if (!entries.length) {
      await markSynced(startedAt)
      return { available: true, pending: 0, saved: 0, skipped: 0, removed }
    }

    let saved = 0
    let skipped = 0
    let replaced = 0
    const unauthorized = new Set<string>()
    // Batched: a first export can be hundreds of correlations, and handing
    // the whole lot to HealthKit in one save is a long transaction to fail
    // atomically. Per batch, a failure costs one batch.
    for (let i = 0; i < entries.length; i += BATCH) {
      const res = await HealthKit.saveNutrition({ entries: entries.slice(i, i + BATCH) })
      if (!res.available) {
        return { available: false, pending: entries.length, saved, skipped, removed }
      }
      saved += res.saved ?? 0
      skipped += res.skipped ?? 0
      replaced += res.replaced ?? 0
      for (const t of res.unauthorized ?? []) unauthorized.add(t)
      if (res.error) {
        // Deliberately no watermark advance. A partial push that moved it
        // forward would leave the unwritten remainder behind it forever.
        return { available: true, pending: entries.length, saved, skipped, replaced, removed, error: res.error }
      }
    }
    await markSynced(startedAt)
    return { available: true, pending: entries.length, saved, skipped, replaced, removed,
             unauthorized: [...unauthorized] }
  } catch (e: unknown) {
    const error = e instanceof Error ? e.message : String(e)
    console.error('[nutrition export] failed:', error)
    return { available: true, pending: 0, saved: 0, skipped: 0, error }
  }
}

/** Delete from Health what has been deleted here.
 *
 *  Two mechanisms, and the second is the delicate one:
 *
 *  `remove` is the tombstone list — entries deleted in FullDNA since the last
 *  sync. Unambiguous, always applied.
 *
 *  `keep` asks the device to drop anything it holds that is not in the
 *  payload. That is the only way to clear entries deleted BEFORE tombstones
 *  existed, and it is destructive if the payload is short. So it is passed
 *  only when the server itself reports `complete` — meaning it returned the
 *  whole food log rather than a window, and did not hit its row limit. The
 *  client does not get to decide it is complete; it is told.
 */
async function applyRemovals(data: any, entries: ExportNutrition[]): Promise<number> {
  const remove: string[] = data.deleted ?? []
  const complete: boolean = data.complete === true
  if (!remove.length && !complete) return 0
  const res = await HealthKit.deleteNutrition({
    remove,
    ...(complete ? { keep: entries.map((e) => e.export_id) } : {}),
  })
  return res.deleted ?? 0
}

/** Advance both watermarks together, and only on a clean pass.
 *
 *  `startedAt` is stamped BEFORE the request, not after: anything deleted
 *  while the push was in flight must still be picked up next time, and a
 *  timestamp taken at the end would step over it. */
async function markSynced(startedAt: string): Promise<void> {
  await Preferences.set({ key: WATERMARK, value: localDay() })
  await Preferences.set({ key: DELETED_WATERMARK, value: startedAt })
}

/** Toggle export on/off. Enabling asks for write permission and pushes the
 *  back catalogue. */
export async function setNutritionExportEnabled(on: boolean): Promise<NutritionExportResult | null> {
  await Preferences.set({ key: EXPORT_FLAG, value: on ? 'true' : 'false' })
  // Turning it on means "push everything", so clear the watermark — otherwise
  // a re-enable would resume from wherever the last run stopped and quietly
  // skip the catalogue the toggle exists to send.
  await Preferences.remove({ key: WATERMARK })
  // Cleared together: with no day watermark the next run asks for the whole
  // log, which is what earns `complete` and lets the device reconcile away
  // any orphan left over from before deletions were recorded.
  await Preferences.remove({ key: DELETED_WATERMARK })
  if (!on || !IS_NATIVE) return null
  let granted: boolean | undefined
  try {
    const auth = await HealthKit.requestNutritionAuthorization()
    if (!auth.available) {
      return { available: false, pending: 0, saved: 0, skipped: 0, granted: false }
    }
    granted = auth.granted
  } catch (e) {
    console.error('[nutrition export] authorization failed', e)
  }
  const res = await exportNutrition()
  return res ? { ...res, granted } : res
}

/** For app open, and after anything in the food log changes.
 *
 *  This is the piece that was missing. `exportNutrition` had exactly one
 *  caller — the Settings toggle — so the food log went to Apple Health once,
 *  at the moment export was switched on, and never again. Everything eaten
 *  afterwards stayed in FullDNA. Workouts had this from the start
 *  (AuthContext calls syncWorkouts on every launch); nutrition never did.
 *
 *  Fire-and-forget by design: a failed push is not worth interrupting anyone
 *  over, and the next launch or the next logged meal will carry it.
 */
export function pushNutrition(): void {
  if (!IS_NATIVE) return
  void exportNutrition()
    .then((r) => recordAttempt(r))
    .catch((e) => recordAttempt(null, e instanceof Error ? e.message : String(e)))
}

export interface LastNutritionSync {
  at: string
  ok: boolean
  detail: string
}

/** Keep the outcome where a person can see it. Silent is right for the push
 *  itself — a failed sync should not interrupt anyone — but silent and
 *  unrecorded is how a broken sync goes unnoticed for weeks. */
async function recordAttempt(r: NutritionExportResult | null, thrown?: string): Promise<void> {
  let ok = false
  let detail: string
  if (thrown) {
    detail = thrown
  } else if (!r) {
    detail = 'Export is off, or this is not the iOS app'
    ok = true
  } else if (!r.available) {
    detail = 'Apple Health is unavailable on this device'
  } else if (r.error) {
    detail = r.error
  } else if (r.unauthorized?.length) {
    // Not an error from HealthKit's point of view — the save succeeded for
    // what it was allowed to write. It is still the thing to fix.
    detail = `Apple Health won't accept ${r.unauthorized.map(shortType).join(', ')}`
      + ` — allow them under Settings → Health → Data Access → Autome.`
      + ` Wrote ${r.saved}.`
  } else {
    ok = true
    const bits = [`${r.saved} written`]
    if (r.replaced) bits.push(`${r.replaced} updated`)
    if (r.removed) bits.push(`${r.removed} removed`)
    if (r.skipped) bits.push(`${r.skipped} already there`)
    detail = bits.join(', ')
  }
  const value: LastNutritionSync = { at: new Date().toISOString(), ok, detail }
  try {
    await Preferences.set({ key: LAST_RESULT, value: JSON.stringify(value) })
  } catch {
    // Nothing to do — this is the diagnostics channel, not the feature.
  }
}

/** "HKQuantityTypeIdentifierDietaryFiber" -> "fiber". The raw identifiers are
 *  what the API reports and unreadable in a sentence. */
function shortType(raw: string): string {
  return raw
    .replace('HKQuantityTypeIdentifier', '')
    .replace('Dietary', '')
    .replace('correlation.food', 'food entries')
    .replace(/([a-z])([A-Z])/g, '$1 $2')
    .toLowerCase()
}

export async function lastNutritionSync(): Promise<LastNutritionSync | null> {
  if (!IS_NATIVE) return null
  try {
    const { value } = await Preferences.get({ key: LAST_RESULT })
    return value ? (JSON.parse(value) as LastNutritionSync) : null
  } catch {
    return null
  }
}

/** Force a full re-push, ignoring the watermarks.
 *
 *  The button for when it looks wrong: re-sends the whole log, which is also
 *  the only request that earns `complete` and lets the device clear orphans. */
export async function resyncNutrition(): Promise<NutritionExportResult | null> {
  await Preferences.remove({ key: WATERMARK })
  await Preferences.remove({ key: DELETED_WATERMARK })
  const r = await exportNutrition()
  await recordAttempt(r)
  return r
}

export interface NutritionAccess {
  /** Never asked. A permission sheet will appear, so a button can fix it. */
  askable: string[]
  /** Refused. iOS will NOT ask again — requestAuthorization returns success
   *  and changes nothing — so only the Health app can undo this. */
  refused: string[]
}

/** What Apple Health will and won't accept right now.
 *
 *  The two halves are kept apart because they need opposite instructions, and
 *  merging them produced advice that could not work: the app offered an Allow
 *  button for types that had been refused, where tapping it does nothing at
 *  all, silently, forever. If a sheet was ever dismissed or denied, the Health
 *  app is the only way back.
 *
 *  Returns null when everything is granted — there is nothing to say then, and
 *  a line saying so is the app talking about itself.
 */
export async function nutritionAccess(): Promise<NutritionAccess | null> {
  if (!IS_NATIVE) return null
  try {
    const s = await HealthKit.nutritionAuthorization()
    if (!s.available) return null
    const askable = (s.notDetermined ?? []).map(shortType)
    const refused = (s.denied ?? []).map(shortType)
    if (!askable.length && !refused.length) return null
    return { askable, refused }
  } catch {
    return null
  }
}

/** Ask Apple Health for write access, on purpose and in the foreground.
 *
 *  Deliberately not called from any background path. Asking is a
 *  user-initiated act that presents a sheet, and putting a sheet on the
 *  app-launch path is what made the app impossible to open.
 */
export async function grantNutritionAccess(): Promise<string | null> {
  if (!IS_NATIVE) return null
  try {
    await HealthKit.requestNutritionAuthorization()
  } catch (e) {
    return e instanceof Error ? e.message : String(e)
  }
  return null
}

// ─── Import: nutrition other apps wrote to Apple Health (HUD-26) ───────────
//
// Day totals per app, read on the phone and posted to
// /api/food/import/healthkit-nutrition, where they live in their own table.
// They are never written to the food log, so the export above cannot hand
// them back to Health.

export interface LastNutritionPull {
  at: string
  ok: boolean
  detail: string
  /** Apps found in the last successful pull. */
  sources: SourceRef[]
  /** A pull that completed with no nutrition from other apps. */
  none: boolean
}

export async function isNutritionImportEnabled(): Promise<boolean> {
  if (!IS_NATIVE) return false
  const { value } = await Preferences.get({ key: IMPORT_FLAG })
  return value === 'true'
}

async function storedSources(): Promise<SourceRef[]> {
  try {
    const { value } = await Preferences.get({ key: IMPORT_SOURCES })
    const parsed = value ? JSON.parse(value) : []
    return Array.isArray(parsed)
      ? parsed.filter((s) => s && typeof s.bundle === 'string' && typeof s.name === 'string')
      : []
  } catch {
    return []
  }
}

async function recordPull(v: Omit<LastNutritionPull, 'at'>): Promise<void> {
  try {
    await Preferences.set({ key: IMPORT_LAST, value: JSON.stringify({ at: new Date().toISOString(), ...v }) })
  } catch {
    // Diagnostics only.
  }
}

export async function lastNutritionPull(): Promise<LastNutritionPull | null> {
  if (!IS_NATIVE) return null
  try {
    const { value } = await Preferences.get({ key: IMPORT_LAST })
    return value ? (JSON.parse(value) as LastNutritionPull) : null
  } catch {
    return null
  }
}

let pulling: Promise<LastNutritionPull | null> | null = null

/** Read other apps' nutrition from Health and replace the server's copy of
 *  the window. Safe to run often; two callers share one run.
 *
 *  Never wipes on a failure: an error leaves the watermark, the remembered
 *  apps and the server's rows exactly as they were. */
export function pullNutrition(opts: { backfill?: boolean } = {}): Promise<LastNutritionPull | null> {
  if (!pulling) {
    pulling = doPull(!!opts.backfill).finally(() => { pulling = null })
  }
  return pulling
}

async function doPull(backfill: boolean): Promise<LastNutritionPull | null> {
  if (!IS_NATIVE || !(await isNutritionImportEnabled())) return null
  const previous = await storedSources()
  const fail = async (detail: string): Promise<LastNutritionPull> => {
    const prev = await lastNutritionPull()
    const v = { at: new Date().toISOString(), ok: false, detail,
                sources: prev?.sources ?? previous, none: false }
    await recordPull(v)
    return v
  }
  try {
    if (backfill) await Preferences.remove({ key: IMPORT_WATERMARK })
    const { value: mark } = await Preferences.get({ key: IMPORT_WATERMARK })
    const today = localDayOf(new Date())
    const win = planWindow(today, mark ?? null)

    const res = await HealthKit.queryNutrition(win)
    if (!res.available) return await fail('Apple Health is unavailable on this device')
    if (res.error) return await fail(res.error)
    const rows = res.rows ?? []
    const current = sourcesOf(rows)

    // Ambiguous: HealthKit does not say whether a read was refused, and an
    // empty answer with nothing remembered is also what a person with no
    // other nutrition app looks like. Nothing is sent either way.
    if (!shouldPost(rows.length, previous)) {
      const v = { at: new Date().toISOString(), ok: true, detail: 'No nutrition from other apps found',
                  sources: [], none: true }
      await recordPull(v)
      await Preferences.set({ key: IMPORT_WATERMARK, value: today })
      return v
    }

    const cleared = clearedSources(previous, current)
    const known = [...previous, ...current.filter((c) => !previous.some((p) => p.bundle === c.bundle))]
    for (const piece of chunkWindow(win.from, win.to)) {
      const pieceRows = rows.filter((r) => r.date >= piece.from && r.date <= piece.to)
      const resp = await fetch('/api/food/import/healthkit-nutrition', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          from: piece.from,
          to: piece.to,
          rows: pieceRows,
          cleared_sources: clearedForPiece(cleared, known, pieceRows),
        }),
      })
      if (!resp.ok) {
        const text = await resp.text().catch(() => '')
        return await fail(`import HTTP ${resp.status} ${text.slice(0, 200)}`)
      }
    }
    await Preferences.set({ key: IMPORT_SOURCES, value: JSON.stringify(current) })
    await Preferences.set({ key: IMPORT_WATERMARK, value: today })
    const v = { at: new Date().toISOString(), ok: true,
                detail: current.length ? `${rows.length} days from ${current.length} app${current.length === 1 ? '' : 's'}`
                                       : 'No nutrition from other apps found',
                sources: current, none: current.length === 0 }
    await recordPull(v)
    if (typeof window !== 'undefined') window.dispatchEvent(new Event(NUTRITION_IMPORTED_EVENT))
    return v
  } catch (e: unknown) {
    const error = e instanceof Error ? e.message : String(e)
    console.error('[nutrition import] failed:', error)
    return await fail(error)
  }
}

/** Fired after a pull that wrote to the server, so open food views refetch. */
export const NUTRITION_IMPORTED_EVENT = 'hh:nutrition-imported'

/** Toggle import on/off. Turning it on asks for read access to the nutrition
 *  types, then backfills a year. */
export async function setNutritionImportEnabled(on: boolean): Promise<LastNutritionPull | null> {
  await Preferences.set({ key: IMPORT_FLAG, value: on ? 'true' : 'false' })
  // On: a fresh 365-day backfill. Off: nothing left to resume from.
  await Preferences.remove({ key: IMPORT_WATERMARK })
  if (!on) {
    // Off removes what was imported. The switch and local state are cleared
    // either way, so a failed delete leaves nothing syncing; it is reported
    // so the data is not assumed gone.
    let failure: string | null = null
    if (IS_NATIVE) {
      try {
        const resp = await fetch('/api/food/import/healthkit-nutrition', { method: 'DELETE' })
        if (!resp.ok) failure = `Couldn't remove imported data (HTTP ${resp.status}).`
      } catch {
        failure = "Couldn't remove imported data."
      }
    }
    await Preferences.remove({ key: IMPORT_SOURCES })
    await Preferences.remove({ key: IMPORT_LAST })
    if (typeof window !== 'undefined') window.dispatchEvent(new Event(NUTRITION_IMPORTED_EVENT))
    return failure
      ? { at: new Date().toISOString(), ok: false, detail: failure, sources: [], none: false }
      : null
  }
  if (!IS_NATIVE) return null
  try {
    const auth = await HealthKit.requestNutritionReadAuthorization()
    if (!auth.available) return null
  } catch (e) {
    console.error('[nutrition import] authorization failed', e)
  }
  return pullNutrition({ backfill: true })
}

/** Pull on launch, and again on return to the foreground with the other
 *  Apple Health syncs (lib/healthForeground). */
export function startNutritionImportSync(): void {
  if (!IS_NATIVE) return
  void pullNutrition()
  onHealthForeground('nutrition', () => { void pullNutrition() })
}
