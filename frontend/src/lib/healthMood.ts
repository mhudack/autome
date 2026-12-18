import { Preferences } from '@capacitor/preferences'
import { IS_NATIVE } from './config'
import { HealthKit, type StateOfMindSample, type ExportAssessment } from './healthkit'

// Import Apple Health "State of Mind" into FullDNA. Backfills all history
// on first enable, then incrementally imports newer samples on app open.
// The backend dedupes on the HealthKit uuid, so re-imports are harmless.
const FLAG = 'health_import_mood'
const CURSOR = 'health_mood_cursor' // ISO of the latest imported sample
const EXPORT_FLAG = 'health_export_mood'
const EXPORT_WATERMARK = 'health_mood_export_watermark'

/** Everything here that belongs to the signed-in account, cleared on sign-out:
 * on a shared phone the next person must not inherit these switches or cursors. */
export const ACCOUNT_KEYS = [FLAG, CURSOR, EXPORT_FLAG, EXPORT_WATERMARK]
const BATCH = 200

export async function isMoodImportEnabled(): Promise<boolean> {
  if (!IS_NATIVE) return false
  const { value } = await Preferences.get({ key: FLAG })
  return value === 'true'
}

export interface MoodImportResult {
  available: boolean
  queried: number   // samples HealthKit returned
  imported: number  // rows actually inserted (server-deduped)
  granted?: boolean // whether the auth request reported granted
  error?: string
}

async function postBatch(samples: StateOfMindSample[]): Promise<{ inserted: number; latest: string | null }> {
  const resp = await fetch('/api/mood/state-of-mind/import', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ samples }),
  })
  if (!resp.ok) {
    const text = await resp.text().catch(() => '')
    throw new Error(`import HTTP ${resp.status} ${text.slice(0, 200)}`)
  }
  const data = await resp.json()
  return { inserted: data.inserted ?? 0, latest: data.latest_recorded_at ?? null }
}

/** Pull State of Mind since the stored cursor (or all history) and import
 * in batches, advancing the cursor. Reports query + insert counts. */
export async function importMood(): Promise<MoodImportResult | null> {
  if (!IS_NATIVE || !(await isMoodImportEnabled())) return null
  let queried = 0
  try {
    const { value: since } = await Preferences.get({ key: CURSOR })
    console.log('[mood import] querying State of Mind since', since || 'distantPast')
    const res = await HealthKit.queryStateOfMind(since ? { since } : {})
    console.log('[mood import] available=', res.available, 'samples=', res.samples?.length ?? 0, 'legacyCount=', res.legacyCount)
    if (!res.available) return { available: false, queried: 0, imported: 0 }
    const samples = res.samples || []
    queried = samples.length
    let imported = 0
    let latest = since || null
    for (let i = 0; i < samples.length; i += BATCH) {
      const slice = samples.slice(i, i + BATCH)
      const { inserted, latest: newLatest } = await postBatch(slice)
      imported += inserted
      if (newLatest && (!latest || newLatest > latest)) latest = newLatest
    }
    if (latest) await Preferences.set({ key: CURSOR, value: latest })
    console.log('[mood import] queried', queried, 'inserted', imported)
    return { available: true, queried, imported }
  } catch (e: unknown) {
    const error = e instanceof Error ? e.message : String(e)
    console.error('[mood import] failed:', error)
    return { available: true, queried, imported: 0, error }
  }
}

/** Toggle import on/off. Enabling requests authorization and backfills. */
export async function setMoodImportEnabled(on: boolean): Promise<MoodImportResult | null> {
  await Preferences.set({ key: FLAG, value: on ? 'true' : 'false' })
  if (!on || !IS_NATIVE) return null
  let granted: boolean | undefined
  try {
    const auth = await HealthKit.requestMoodAuthorization()
    console.log('[mood import] auth available=', auth.available, 'granted=', auth.granted)
    if (!auth.available) return { available: false, queried: 0, imported: 0, granted: false }
    granted = auth.granted
  } catch (e) {
    console.error('[mood import] authorization failed', e)
  }
  // Enabling always backfills the entire history from the beginning. Clear any
  // cursor a prior (failed) attempt may have left so we never start mid-stream;
  // the server dedupes on hk_uuid, so re-importing everything is harmless.
  await Preferences.remove({ key: CURSOR })
  const res = await importMood()
  return res ? { ...res, granted } : res
}

// ─── Export: FullDNA questionnaires OUT to Apple Health ────────────────────
//
// The sync is bidirectional. Apple's State of Mind comes in; PHQ-9 and GAD-7
// go out as native scored assessments (iOS 18+), whose 0-3 per-question scale
// is exactly how they're stored here.
//
// ASRM and SHAPS stay put. Apple has no type for them, and turning a clinical
// score into a State of Mind valence would be inventing a number.

export interface MoodExportResult {
  available: boolean
  pending: number
  saved: number
  skipped: number
  granted?: boolean
  error?: string
}

export async function isMoodExportEnabled(): Promise<boolean> {
  if (!IS_NATIVE) return false
  const { value } = await Preferences.get({ key: EXPORT_FLAG })
  return value === 'true'
}

async function readExportedIds(): Promise<Set<string>> {
  try {
    const { value } = await Preferences.get({ key: EXPORT_WATERMARK })
    if (!value) return new Set()
    const parsed = JSON.parse(value)
    return Array.isArray(parsed) ? new Set(parsed.filter((x): x is string => typeof x === 'string')) : new Set()
  } catch {
    return new Set()
  }
}

async function writeExportedIds(ids: Set<string>): Promise<void> {
  try {
    await Preferences.set({ key: EXPORT_WATERMARK, value: JSON.stringify(Array.from(ids)) })
  } catch {
    // Non-fatal: HealthKit still dedupes by export_id on the next sync.
  }
}

/** Push new exportable questionnaires to Apple Health. Already-exported ids
 *  are tracked locally in EXPORT_WATERMARK so routine app opens skip the
 *  HealthKit bridge when nothing new was logged; toggling export off/on clears
 *  the watermark for a full backfill. */
export async function exportMood(): Promise<MoodExportResult | null> {
  if (!IS_NATIVE || !(await isMoodExportEnabled())) return null
  try {
    const resp = await fetch('/api/mood/export/assessments')
    if (!resp.ok) {
      const text = await resp.text().catch(() => '')
      throw new Error(`export HTTP ${resp.status} ${text.slice(0, 200)}`)
    }
    const data = await resp.json()
    const assessments: ExportAssessment[] = data.assessments ?? []
    if (!assessments.length) {
      return { available: true, pending: 0, saved: 0, skipped: 0 }
    }
    const exportedIds = await readExportedIds()
    const pending = assessments.filter((a) => !exportedIds.has(a.export_id))
    const alreadyExported = assessments.length - pending.length
    if (!pending.length) {
      return { available: true, pending: 0, saved: 0, skipped: alreadyExported }
    }
    const res = await HealthKit.saveAssessments({ assessments: pending })
    const error = res.error ?? res.reason
    if (res.available && !error) {
      for (const a of pending) exportedIds.add(a.export_id)
      await writeExportedIds(exportedIds)
    }
    return {
      available: res.available,
      pending: pending.length,
      saved: res.saved ?? 0,
      skipped: alreadyExported + (res.skipped ?? 0),
      error,
    }
  } catch (e: unknown) {
    const error = e instanceof Error ? e.message : String(e)
    console.error('[mood export] failed:', error)
    return { available: true, pending: 0, saved: 0, skipped: 0, error }
  }
}

/** Toggle export on/off. Enabling requests write authorization and pushes
 *  the whole back catalogue. */
export async function setMoodExportEnabled(on: boolean): Promise<MoodExportResult | null> {
  await Preferences.set({ key: EXPORT_FLAG, value: on ? 'true' : 'false' })
  if (!on || !IS_NATIVE) return null
  let granted: boolean | undefined
  try {
    const auth = await HealthKit.requestAssessmentAuthorization()
    if (!auth.available) {
      return { available: false, pending: 0, saved: 0, skipped: 0,
               granted: false, error: auth.reason }
    }
    granted = auth.granted
  } catch (e) {
    console.error('[mood export] authorization failed', e)
  }
  await Preferences.remove({ key: EXPORT_WATERMARK })
  const res = await exportMood()
  return res ? { ...res, granted } : res
}

/** Both directions, for app open. */
export async function syncMood(): Promise<{ imported: MoodImportResult | null; exported: MoodExportResult | null }> {
  const imported = await importMood()
  const exported = await exportMood()
  return { imported, exported }
}
