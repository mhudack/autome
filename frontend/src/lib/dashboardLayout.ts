/**
 * The dashboard's modules, and each person's order and hidden set (HUD-413).
 *
 * Stored per person in the `dashboard.layout` preference as
 * `{ order: [ids], hidden: [ids] }`, so a layout set on the phone is the
 * layout on the web. The server checks only the shape; the ids are defined
 * here, and anything stored that isn't one of them is dropped on read.
 *
 * The header, the assistant banner, the setup checklist and the connect
 * notices aren't modules: they stay at the top, and setup has its own hide.
 */

export const DASHBOARD_LAYOUT_KEY = 'dashboard.layout'

/** Default order. A module added here later lands in its default place for
 *  everyone, shown, without touching anyone's saved layout. Labels are the
 *  cards' own titles, in sentence case (the cards draw them in small caps).
 *  `private`: the module's place in a layout says something about the
 *  person's health (it can only be moved or hidden once it's switched on,
 *  or once there's a genome), so it never goes into this device's cache.
 *  `defaultHidden`: an optional card (HUD-420). It starts hidden, in the
 *  default layout and in any layout saved before it existed, and shows only
 *  once switched on in Settings. */
export const DASHBOARD_MODULES = [
  { id: 'daily', label: 'Today' },
  { id: 'correlations', label: 'Correlations' },
  { id: 'diary', label: 'Diary', defaultHidden: true },
  { id: 'tides', label: 'Tides' },
  { id: 'food', label: 'Food log' },
  { id: 'workouts', label: 'Workouts' },
  { id: 'glp1', label: 'GLP-1', private: true },
  { id: 'gratitude', label: 'Gratitude', private: true },
  { id: 'biometrics', label: 'Biometrics' },
  { id: 'body_dna', label: 'DNA', private: true },
  { id: 'food_body', label: 'Nutrition' },
  { id: 'mood', label: 'Mood check-in' },
  { id: 'habits', label: 'Habits' },
] as const

export type ModuleId = typeof DASHBOARD_MODULES[number]['id']

export interface DashboardLayout {
  order: ModuleId[]
  hidden: ModuleId[]
}

const DEFAULT_ORDER: ModuleId[] = DASHBOARD_MODULES.map(m => m.id)
const KNOWN = new Set<string>(DEFAULT_ORDER)
const DEFAULT_HIDDEN: ModuleId[] = DASHBOARD_MODULES
  .filter(m => 'defaultHidden' in m && m.defaultHidden).map(m => m.id)

export function moduleLabel(id: ModuleId): string {
  return DASHBOARD_MODULES.find(m => m.id === id)!.label
}

function knownIds(raw: unknown): ModuleId[] {
  if (!Array.isArray(raw)) return []
  const out: ModuleId[] = []
  for (const x of raw) {
    if (typeof x === 'string' && KNOWN.has(x) && !out.includes(x as ModuleId)) out.push(x as ModuleId)
  }
  return out
}

/** A stored value (anything, including null or junk) → a complete layout:
 *  every known module exactly once. Saved ids keep their saved order; a
 *  module missing from it goes in after the module that precedes it by
 *  default, or first if none does, shown unless it's `defaultHidden`. A
 *  saved order that names a `defaultHidden` module keeps the saved hidden
 *  state: once anything is saved, the whole order is, so naming it is how a
 *  layout says it was switched on. */
export function resolveLayout(raw: unknown): DashboardLayout {
  const obj = raw && typeof raw === 'object' ? raw as Record<string, unknown> : {}
  const order = knownIds(obj.order)
  const hidden = knownIds(obj.hidden)
  for (const id of DEFAULT_ORDER) {
    if (order.includes(id)) continue
    const before = DEFAULT_ORDER.slice(0, DEFAULT_ORDER.indexOf(id)).reverse().find(p => order.includes(p))
    order.splice(before ? order.indexOf(before) + 1 : 0, 0, id)
    if (DEFAULT_HIDDEN.includes(id) && !hidden.includes(id)) hidden.push(id)
  }
  return { order, hidden }
}

/** Hidden ids that differ from the default: shown cards someone hid, and
 *  optional ones someone switched on. */
function visibilityChanges(layout: DashboardLayout, among: readonly ModuleId[]) {
  return {
    hidden: among.filter(id => layout.hidden.includes(id) && !DEFAULT_HIDDEN.includes(id)).length,
    added: among.filter(id => !layout.hidden.includes(id) && DEFAULT_HIDDEN.includes(id)).length,
  }
}

/** Whether a layout is the default one, i.e. there's nothing to reset. */
export function isDefaultLayout(layout: DashboardLayout): boolean {
  const v = visibilityChanges(layout, DEFAULT_ORDER)
  return v.hidden === 0 && v.added === 0 && layout.order.every((id, i) => id === DEFAULT_ORDER[i])
}

/** Move one module up (-1) or down (+1) past its nearest neighbor among
 *  `listed`, the modules the editor shows. Modules that aren't listed (GLP-1
 *  while it's off) keep their place relative to the rest. Returns the same
 *  order when there's nowhere to go. */
export function moveModule(order: ModuleId[], id: ModuleId, dir: -1 | 1, listed: ReadonlySet<ModuleId>): ModuleId[] {
  const i = order.indexOf(id)
  if (i < 0) return order
  let j = i + dir
  while (j >= 0 && j < order.length && !listed.has(order[j])) j += dir
  if (j < 0 || j >= order.length) return order
  const next = [...order]
  next.splice(i, 1)
  next.splice(j, 0, id)
  return next
}

/** "Custom order · 2 hidden · 1 added", or null at the default. "Added"
 *  is an optional card switched on. */
export function layoutSummary(layout: DashboardLayout, listed: readonly ModuleId[]): string | null {
  const parts: string[] = []
  const defaultListed = DEFAULT_ORDER.filter(id => listed.includes(id))
  if (listed.some((id, i) => id !== defaultListed[i])) parts.push('Custom order')
  const v = visibilityChanges(layout, listed)
  if (v.hidden) parts.push(`${v.hidden} hidden`)
  if (v.added) parts.push(`${v.added} added`)
  return parts.length ? parts.join(' · ') : null
}

const PRIVATE = new Set<string>(DASHBOARD_MODULES.filter(m => 'private' in m && m.private).map(m => m.id))

/** The layout as this device may keep it (`hh.dashboard-layout`), so the
 *  dashboard can draw at once on the next start: private modules taken out
 *  of both lists. resolveLayout puts them back in their default places. */
export function cacheableLayout(layout: DashboardLayout): DashboardLayout {
  return {
    order: layout.order.filter(id => !PRIVATE.has(id)),
    hidden: layout.hidden.filter(id => !PRIVATE.has(id)),
  }
}

export function setHidden(layout: DashboardLayout, id: ModuleId, hidden: boolean): DashboardLayout {
  const rest = layout.hidden.filter(h => h !== id)
  return { ...layout, hidden: hidden ? [...rest, id] : rest }
}

/** Whether the dashboard can draw its modules. It waits for the preferences
 *  so a hidden module doesn't flash up, but not past their first failure:
 *  the query retries for seconds, and an empty home screen is worse than a
 *  module someone hid showing for a moment. */
export function layoutReady(q: { hasData: boolean; isError: boolean; failureCount: number }): boolean {
  return q.hasData || q.isError || q.failureCount > 0
}

/** Which stored layout to draw, and whether the dashboard may draw yet.
 *  A save in flight beats the preferences (a refetch landing mid-save must
 *  not roll back a tap); the preferences beat this device's copy; the
 *  device's copy alone is enough to draw from on a cold start. */
export function pickLayout(src: {
  inFlight: { value: unknown } | null
  prefs: { data: Record<string, unknown> | undefined; isError: boolean; failureCount: number }
  device: unknown
}): { raw: unknown; loaded: boolean } {
  const { inFlight, prefs, device } = src
  const raw = inFlight ? inFlight.value : prefs.data ? prefs.data[DASHBOARD_LAYOUT_KEY] : device
  const loaded = (!prefs.data && device !== undefined)
    || layoutReady({ hasData: !!prefs.data, isError: prefs.isError, failureCount: prefs.failureCount })
  return { raw, loaded }
}

/** Layout saves, one at a time, in the order they were made (three quick
 *  taps on "up" are three saves; sent together they could land out of
 *  order). While any is in flight, `current()` is the last layout asked
 *  for, so a refetch that lands meanwhile can't put an older order on
 *  screen for the next tap to build on. When the queue empties, `onIdle`
 *  hears the last layout and whether any save failed. */
export function createSaveQueue<T>(
  put: (value: T) => Promise<void>,
  onIdle: (last: T, anyFailed: boolean) => void,
) {
  let chain: Promise<void> = Promise.resolve()
  let pending = 0
  let failed = false
  let last: { value: T } | null = null
  return {
    save(value: T) {
      last = { value }
      pending++
      chain = chain
        .then(() => put(value))
        .catch(() => { failed = true })
        .finally(() => {
          if (--pending > 0) return
          const anyFailed = failed
          failed = false
          onIdle(last!.value, anyFailed)
        })
    },
    /** The layout to show while saves are in flight, or null when idle. */
    current(): { value: T } | null {
      return pending > 0 ? last : null
    },
  }
}
