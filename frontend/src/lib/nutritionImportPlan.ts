// The decisions behind reading other apps' nutrition out of Apple Health
// (HUD-26), kept free of Capacitor so they can be tested under node.

/** First run: how far back to read. */
export const BACKFILL_DAYS = 365
/** Every later run re-reads this many days: other apps log late and edit. */
export const REREAD_DAYS = 7
/** The server accepts at most 400 days and 5000 rows per request. */
export const CHUNK_DAYS = 100
/** The server accepts at most 100 cleared sources per request. */
export const MAX_CLEARED = 100

export interface SourceRef {
  bundle: string
  name: string
}

/** YYYY-MM-DD in the phone's own zone, the frame the food log uses. */
export function localDay(d: Date): string {
  const p = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`
}

function addDays(day: string, n: number): string {
  const d = new Date(`${day}T00:00:00`)
  d.setDate(d.getDate() + n)
  return localDay(d)
}

/** The days to read. No watermark: the whole year. Otherwise the last 7 days,
 *  stretched back to the watermark when the app has been closed longer than
 *  that, and never past the year. */
export function planWindow(today: string, watermark: string | null): { from: string; to: string } {
  const floor = addDays(today, -(BACKFILL_DAYS - 1))
  const valid = !!watermark && /^\d{4}-\d{2}-\d{2}$/.test(watermark)
  if (!valid) return { from: floor, to: today }
  const recent = addDays(today, -(REREAD_DAYS - 1))
  const from = watermark! < recent ? watermark! : recent
  return { from: from < floor ? floor : from, to: today }
}

/** [from, to] split into pieces of at most CHUNK_DAYS, oldest first. */
export function chunkWindow(from: string, to: string): { from: string; to: string }[] {
  const out: { from: string; to: string }[] = []
  let start = from
  while (start <= to) {
    const end = addDays(start, CHUNK_DAYS - 1)
    out.push({ from: start, to: end < to ? end : to })
    start = addDays(start, CHUNK_DAYS)
  }
  return out
}

/** Distinct sources in the rows, by bundle id. */
export function sourcesOf(rows: { source_bundle: string; source_name: string }[]): SourceRef[] {
  const seen = new Map<string, string>()
  for (const r of rows) if (!seen.has(r.source_bundle)) seen.set(r.source_bundle, r.source_name)
  return [...seen].map(([bundle, name]) => ({ bundle, name })).sort((a, b) => a.bundle.localeCompare(b.bundle))
}

/** Bundles in the previous result and absent now: the apps whose data was
 *  deleted (or whose access was withdrawn) in Health. */
export function clearedSources(previous: SourceRef[], current: SourceRef[]): string[] {
  const now = new Set(current.map((s) => s.bundle))
  return previous.map((s) => s.bundle).filter((b) => !now.has(b)).slice(0, MAX_CLEARED)
}

/** What to clear for one posted piece: the apps gone altogether, plus every
 *  other known app with no rows in this piece. The server replaces a window
 *  per app named, so an app whose days here were deleted in Health, but which
 *  still has days elsewhere, would otherwise keep stale rows in this piece. */
export function clearedForPiece(gone: string[], known: SourceRef[], pieceRows: { source_bundle: string }[]): string[] {
  const present = new Set(pieceRows.map((r) => r.source_bundle))
  const out = new Set(gone)
  for (const s of known) if (!present.has(s.bundle)) out.add(s.bundle)
  return [...out].sort().slice(0, MAX_CLEARED)
}

/** Nothing came back and nothing was there before. HealthKit does not say
 *  whether a read was refused, so this is ambiguous and nothing is sent. */
export function shouldPost(rowCount: number, previous: SourceRef[]): boolean {
  return rowCount > 0 || previous.length > 0
}

/** Whether a source's samples must be left out of the import: this app's own
 *  bundle (and anything under it, such as an extension), or any source that
 *  wrote a sample carrying FullDNAFoodId. The Swift in queryNutrition applies
 *  the same rule in `isExcludedNutritionSource`; keep them in step. */
export function isExcludedSource(bundle: string, ownBundle: string, foodIdSources: Iterable<string>): boolean {
  for (const b of foodIdSources) if (b === bundle) return true
  const own = ownBundle.toLowerCase()
  return own !== '' && bundle.toLowerCase().startsWith(own)
}
