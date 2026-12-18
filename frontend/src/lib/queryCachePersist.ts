import type { QueryClient, QueryKey } from '@tanstack/react-query'
import { isDemoPath } from '../demo/demoFetch'

declare const __APP_COMMIT__: string
declare const __APP_VERSION__: string

const DB_NAME = 'autome-rq-cache-v1'
const STORE_NAME = 'entries'
const META_KEY = '__meta__'
const MAX_PERSIST_AGE_MS = 24 * 60 * 60_000
const MAX_ENTRY_BYTES = 512 * 1024

/**
 * Strict allowlist of non-APOE, read-only daily telemetry/UI query roots safe
 * to persist across warm reloads / iOS WKWebView restarts. Explicitly excludes:
 * - preferences & all APOE-gated or potentially APOE-carrying roots (dna,
 *   genome, correlations, life-insights, health-actions, blood-test-*,
 *   flagged-blood-results) so APOE consent withdrawal can never leak cached
 *   results on same-device reload or cross-device switch;
 * - auth/session/tokens, analytics-id, assistant/claude, invites, admin,
 *   support, gratitude, mood, wiki notes, location, wallets,
 *   jobs, and uploads.
 */
export const PERSISTABLE_QUERY_ROOTS = new Set<string>([
  'me-features',
  'today',
  'oura-auth',
  'oura-scores',
  'oura-trend',
  'oura-spo2',
  'oura-vo2-max',
  'oura-summary',
  'oura-sleep',
  'oura-readiness',
  'oura-activity',
  'withings-auth',
  'withings-summary',
  'withings-latest',
  'withings-trend',
  'withings-averages',
  'withings-segmental',
  'apple-health-vitals',
  'workouts',
  'workout-summary',
  'food-goals',
  'daily-nutrition',
  'energy-balance',
  'calorie-balance',
  'food-log',
  'habits',
  'allCompletions',
  'habitsSummary',
  'supplements',
  'phenoage',
])

interface PersistedEntry {
  entryKey: string
  scope: string
  queryKey: QueryKey
  queryHash: string
  data: unknown
  dataUpdatedAt: number
  persistedAt: number
}

interface MetaRecord {
  entryKey: typeof META_KEY
  lastScope: string
}

let dbPromise: Promise<IDBDatabase | null> | null = null
let activeScope: string | null = null

export function isPersistableQueryKey(queryKey: QueryKey): boolean {
  if (!Array.isArray(queryKey) || queryKey.length === 0) return false
  const root = queryKey[0]
  if (typeof root !== 'string') return false
  return PERSISTABLE_QUERY_ROOTS.has(root)
}

function appBuster(): string {
  const commit = typeof __APP_COMMIT__ === 'string' && __APP_COMMIT__ ? __APP_COMMIT__ : ''
  const version = typeof __APP_VERSION__ === 'string' && __APP_VERSION__ ? __APP_VERSION__ : ''
  return commit || version || 'dev'
}

function fnv1aHex(input: string): string {
  let h = 0x811c9dc5
  for (let i = 0; i < input.length; i++) {
    h ^= input.charCodeAt(i)
    h = Math.imul(h, 0x01000193)
  }
  return (h >>> 0).toString(16).padStart(8, '0')
}

/**
 * Derive an opaque account+deploy scope key so raw email addresses are never
 * stored as IndexedDB keys and every app deploy cleanly busts stale shapes.
 */
export async function buildCacheScope(accountId: string): Promise<string> {
  const normalized = accountId.trim().toLowerCase()
  const raw = `${normalized}::${appBuster()}`
  try {
    if (typeof crypto !== 'undefined' && crypto.subtle && typeof TextEncoder !== 'undefined') {
      const buf = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(raw))
      const hex = Array.from(new Uint8Array(buf))
        .slice(0, 16)
        .map((b) => b.toString(16).padStart(2, '0'))
        .join('')
      return `v1:${hex}:${appBuster()}`
    }
  } catch {
    /* fall through to FNV-1a */
  }
  return `v1:${fnv1aHex(raw)}:${appBuster()}`
}

function canUseIdb(): boolean {
  if (typeof window === 'undefined' || typeof indexedDB === 'undefined') return false
  if (isDemoPath(window.location?.pathname ?? '')) return false
  return true
}

function openDb(): Promise<IDBDatabase | null> {
  if (!canUseIdb()) return Promise.resolve(null)
  if (dbPromise) return dbPromise
  dbPromise = new Promise((resolve) => {
    try {
      const req = indexedDB.open(DB_NAME, 1)
      req.onupgradeneeded = () => {
        const db = req.result
        if (!db.objectStoreNames.contains(STORE_NAME)) {
          db.createObjectStore(STORE_NAME, { keyPath: 'entryKey' })
        }
      }
      req.onsuccess = () => resolve(req.result)
      req.onerror = () => {
        dbPromise = null
        resolve(null)
      }
      req.onblocked = () => resolve(null)
    } catch {
      dbPromise = null
      resolve(null)
    }
  })
  return dbPromise
}

function idbReq<T>(req: IDBRequest<T>): Promise<T> {
  return new Promise((resolve, reject) => {
    req.onsuccess = () => resolve(req.result)
    req.onerror = () => reject(req.error)
  })
}

async function clearStore(db: IDBDatabase): Promise<void> {
  const tx = db.transaction(STORE_NAME, 'readwrite')
  tx.objectStore(STORE_NAME).clear()
  await new Promise<void>((resolve) => {
    tx.oncomplete = () => resolve()
    tx.onerror = () => resolve()
    tx.onabort = () => resolve()
  })
}

/**
 * Wipe all persisted React Query entries from IndexedDB. Called on logout,
 * 401 session revocation (`forgetAccountState`), and user switch.
 */
export async function clearPersistedQueryCache(): Promise<void> {
  activeScope = null
  try {
    const db = await openDb()
    if (db) await clearStore(db)
  } catch {
    /* storage unavailable or already cleared */
  }
}

/**
 * Hydrate allowlisted entries for `accountId` into `queryClient` and subscribe
 * to future successful query updates. Returns an unsubscribe cleanup.
 */
export function attachQueryCachePersistence(
  queryClient: QueryClient,
  accountId: string | null | undefined,
): () => void {
  if (!accountId || !canUseIdb()) return () => {}

  let disposed = false
  let resolvedScope: string | null = null
  const pendingWrites = new Map<string, PersistedEntry>()
  let flushTimer: ReturnType<typeof setTimeout> | null = null

  const flushWrites = async () => {
    flushTimer = null
    if (disposed || !resolvedScope || activeScope !== resolvedScope || pendingWrites.size === 0) {
      pendingWrites.clear()
      return
    }
    const batch = Array.from(pendingWrites.values())
    pendingWrites.clear()
    try {
      const db = await openDb()
      if (!db || disposed || activeScope !== resolvedScope) return
      const tx = db.transaction(STORE_NAME, 'readwrite')
      const store = tx.objectStore(STORE_NAME)
      for (const entry of batch) {
        store.put(entry)
      }
    } catch {
      /* quota or private mode — silently skip persistence */
    }
  }

  const scheduleWrite = (entry: PersistedEntry) => {
    pendingWrites.set(entry.entryKey, entry)
    if (flushTimer === null) {
      flushTimer = setTimeout(() => { void flushWrites() }, 250)
    }
  }

  // Hydrate existing entries for this account+deploy scope; wipe if account/deploy changed.
  void (async () => {
    const scope = await buildCacheScope(accountId)
    if (disposed) return
    const db = await openDb()
    if (!db || disposed) return

    try {
      const tx = db.transaction(STORE_NAME, 'readonly')
      const store = tx.objectStore(STORE_NAME)
      const all = (await idbReq(store.getAll())) as Array<PersistedEntry | MetaRecord>
      if (disposed) return

      const meta = all.find((r): r is MetaRecord => r.entryKey === META_KEY)
      if (meta && meta.lastScope !== scope) {
        // Account or deploy changed: wipe prior IDB entries before activating
        // the new scope. (In-memory queryClient is already cleared synchronously
        // in AppQueryProvider on user switch so fresh in-flight queries stay intact.)
        await clearStore(db)
        if (disposed) return
      } else {
        const now = Date.now()
        const staleKeys: string[] = []
        for (const rec of all) {
          if (rec.entryKey === META_KEY) continue
          const entry = rec as PersistedEntry
          if (
            entry.scope !== scope ||
            !isPersistableQueryKey(entry.queryKey) ||
            now - entry.persistedAt > MAX_PERSIST_AGE_MS
          ) {
            staleKeys.push(entry.entryKey)
            continue
          }
          // Only hydrate if no fresher in-memory data already landed from the network.
          const existing = queryClient.getQueryState(entry.queryKey)
          if (!existing || existing.data === undefined) {
            queryClient.setQueryData(entry.queryKey, entry.data, {
              updatedAt: entry.dataUpdatedAt,
            })
          }
        }
        if (staleKeys.length > 0) {
          const pruneTx = db.transaction(STORE_NAME, 'readwrite')
          const pruneStore = pruneTx.objectStore(STORE_NAME)
          for (const k of staleKeys) pruneStore.delete(k)
        }
      }

      const metaTx = db.transaction(STORE_NAME, 'readwrite')
      metaTx.objectStore(STORE_NAME).put({ entryKey: META_KEY, lastScope: scope } satisfies MetaRecord)
      resolvedScope = scope
      activeScope = scope
    } catch {
      /* ignore IDB read errors */
    }
  })()

  const unsubscribe = queryClient.getQueryCache().subscribe((event) => {
    if (disposed || !resolvedScope || activeScope !== resolvedScope) return
    if (event.type !== 'updated') return
    const { query } = event
    if (query.state.status !== 'success' || query.state.data === undefined) return
    if (!isPersistableQueryKey(query.queryKey)) return

    // Bound payload size and ensure structured-cloneable plain JSON data.
    try {
      const json = JSON.stringify(query.state.data)
      if (!json || json.length > MAX_ENTRY_BYTES) return
    } catch {
      return
    }

    scheduleWrite({
      entryKey: `${resolvedScope}::${query.queryHash}`,
      scope: resolvedScope,
      queryKey: query.queryKey,
      queryHash: query.queryHash,
      data: query.state.data,
      dataUpdatedAt: query.state.dataUpdatedAt || Date.now(),
      persistedAt: Date.now(),
    })
  })

  return () => {
    disposed = true
    unsubscribe()
    if (flushTimer !== null) {
      clearTimeout(flushTimer)
      flushTimer = null
    }
    pendingWrites.clear()
  }
}
