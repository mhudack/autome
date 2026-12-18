import { useEffect, useSyncExternalStore } from 'react'
import { useQueryClient, type QueryClient } from '@tanstack/react-query'
import { usePreferences } from './useTides'
import {
  DASHBOARD_LAYOUT_KEY, cacheableLayout, createSaveQueue, pickLayout, resolveLayout, type DashboardLayout,
} from '../lib/dashboardLayout'

type Stored = DashboardLayout | null

// This device's copy of the last layout seen, so a cold start draws the cards
// at once instead of waiting on one more request. Private modules are never
// in it (lib/dashboardLayout cacheableLayout).
const DEVICE_KEY = 'hh.dashboard-layout'

function readDevice(): unknown {
  try {
    const raw = localStorage.getItem(DEVICE_KEY)
    return raw ? JSON.parse(raw) : undefined
  } catch { return undefined }
}

function writeDevice(layout: DashboardLayout) {
  try { localStorage.setItem(DEVICE_KEY, JSON.stringify(cacheableLayout(layout))) } catch { /* not kept */ }
}

// The app's one query client, from whichever component last used the hook.
let client: QueryClient | null = null

function setCached(value: Stored) {
  client?.setQueryData<Record<string, unknown>>(['preferences'], old => ({ ...(old ?? {}), [DASHBOARD_LAYOUT_KEY]: value }))
}

// Whether the last batch of saves failed, for the editor's one line.
let saveFailed = false
const listeners = new Set<() => void>()
function setSaveFailed(v: boolean) {
  if (v === saveFailed) return
  saveFailed = v
  listeners.forEach(l => l())
}

const queue = createSaveQueue<Stored>(
  async value => {
    const res = await fetch('/api/preferences', {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      credentials: 'include',
      body: JSON.stringify({ values: { [DASHBOARD_LAYOUT_KEY]: value } }),
    })
    if (!res.ok) throw new Error('Failed to save the dashboard layout')
  },
  (last, anyFailed) => {
    setSaveFailed(anyFailed)
    // Saved: the cache gets the last layout back, in case a refetch put an
    // older one there meanwhile. Not saved: show what's actually stored.
    if (anyFailed) client?.invalidateQueries({ queryKey: ['preferences'] })
    else setCached(last)
  },
)

/**
 * The person's dashboard layout (HUD-413): every module in their order, and
 * which are hidden. `save(null)` goes back to the default.
 *
 * `loaded`: the dashboard may draw. From this device's copy at once, else
 * when the preferences arrive or first fail (then the default), so a hidden
 * module doesn't flash up. `editable`: the stored layout is actually here.
 * Never on a load error, where a tap would save the default over theirs.
 */
export function useDashboardLayout(): {
  layout: DashboardLayout
  loaded: boolean
  editable: boolean
  saveFailed: boolean
  save: (next: Stored) => void
} {
  const prefs = usePreferences()
  client = useQueryClient()
  const failed = useSyncExternalStore(
    l => { listeners.add(l); return () => { listeners.delete(l) } },
    () => saveFailed,
  )
  const { raw, loaded } = pickLayout({
    inFlight: queue.current(),
    prefs: { data: prefs.data, isError: prefs.isError, failureCount: prefs.failureCount },
    device: prefs.data ? undefined : readDevice(),
  })
  const layout = resolveLayout(raw)

  const stored = prefs.data?.[DASHBOARD_LAYOUT_KEY]
  useEffect(() => {
    // Not mid-save: the copy is what's stored, not what's on its way.
    if (prefs.data && !queue.current()) writeDevice(resolveLayout(stored))
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [prefs.data, stored])

  const save = (next: Stored) => {
    queue.save(next)
    // At once, so a row moves when it's tapped.
    setCached(next)
  }
  return { layout, loaded, editable: !!prefs.data, saveFailed: failed, save }
}
