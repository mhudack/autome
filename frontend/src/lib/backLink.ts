/**
 * A detail page's back link goes where you came from (THEME.md "Genetic
 * findings"). The page that links to it passes `backState(to, label)` as the
 * router `state`; the detail page reads it with `readBackLink`, and without
 * it falls back to the section's root.
 *
 * Router state survives a reload and history, but it is still read as
 * untrusted: only an in-app path is followed, and the label is capped.
 *
 * Plain functions with no imports, so frontend/test_back_link.py runs them
 * in node. The hook that reads the current location is `useBackHere`
 * (hooks/useBackHere.ts).
 */

export interface BackLinkState {
  backTo: string
  backLabel: string
  /** The state the page at `backTo` was itself opened with, so going back
   *  there keeps its own back link: insight → variant → gene → back → back
   *  ends on the insight (HUD-367). */
  backThen?: BackLinkState
}

export interface BackLink {
  to: string
  label: string
}

export const MAX_LABEL = 40
/** How many hops back a chain keeps; older ones fall to the fallback. */
export const MAX_DEPTH = 4

export function backState(to: string, label: string, then?: unknown): BackLinkState {
  const prior = readBackState(then, 1)
  return prior ? { backTo: to, backLabel: label, backThen: prior } : { backTo: to, backLabel: label }
}

/** Control characters, whitespace and backslashes. Browsers strip tab, CR
 *  and LF from a URL and read `\` as `/`, so "/\t/evil.com" and "/\evil.com"
 *  both resolve to another host. */
const UNSAFE_PATH_CHARS = /[\u0000-\u001F\u007F\s\\]/

/** Any origin works as the base: what matters is that resolving the path
 *  against it does not leave it. Fixed, so this runs outside a browser. */
const PROBE_ORIGIN = 'https://app.invalid'

/** An app-relative path: one leading slash, nothing a browser would read as
 *  another host, and it resolves to the origin it started on. */
export function isInAppPath(p: unknown): p is string {
  if (typeof p !== 'string' || !p.startsWith('/') || p.startsWith('//')) return false
  if (UNSAFE_PATH_CHARS.test(p)) return false
  try {
    return new URL(p, PROBE_ORIGIN).origin === PROBE_ORIGIN
  } catch {
    return false
  }
}

/** Router state as a back-link chain, every hop checked as readBackLink
 *  checks one, cut at MAX_DEPTH hops; undefined when the head is invalid. */
export function readBackState(state: unknown, depth = 0): BackLinkState | undefined {
  if (depth >= MAX_DEPTH || !state || typeof state !== 'object' || Array.isArray(state)) return undefined
  const { backTo, backLabel, backThen } = state as Partial<BackLinkState>
  if (!isInAppPath(backTo) || typeof backLabel !== 'string') return undefined
  const label = backLabel.trim()
  if (!label || label.length > MAX_LABEL) return undefined
  const prior = readBackState(backThen, depth + 1)
  return prior ? { backTo, backLabel: label, backThen: prior } : { backTo, backLabel: label }
}

/** The state to open the back link's page with: the one it was itself
 *  opened with, so its own back link still works. */
export function backThen(state: unknown): BackLinkState | undefined {
  return readBackState(state)?.backThen
}

export function readBackLink(state: unknown, fallback: BackLink): BackLink {
  if (!state || typeof state !== 'object' || Array.isArray(state)) return fallback
  const { backTo, backLabel } = state as Partial<BackLinkState>
  if (!isInAppPath(backTo)) return fallback
  if (typeof backLabel !== 'string') return fallback
  const label = backLabel.trim()
  if (!label || label.length > MAX_LABEL) return fallback
  return { to: backTo, label }
}

/** The current view, path and query, for a list that wants back to return
 *  to it (`/dna?tab=clinical`, with any filters the URL carries). */
export function pathHere(pathname: string, search: string): string {
  return `${pathname}${search}`
}

/** The way back to one insight from its citation: the same view, on the
 *  DNA Insights (or Medications) tab, with that insight highlighted. `tab` and
 *  `highlight` are set, not appended, so going back and forth never stacks them. */
export function citationBackPath(pathname: string, search: string, insightId: number): string {
  const params = new URLSearchParams(search)
  if (pathname === '/insights') {
    params.set('tab', 'dna')
  } else {
    params.set('tab', params.get('tab') === 'medications' ? 'medications' : 'insights')
  }
  params.set('highlight', String(insightId))
  return `${pathname}?${params}`
}

/** Where a "Cited in" row goes: the insight on /insights?tab=dna in its domain
 *  (or on /dna's dedicated Medications tab), opened and scrolled to (`highlight`, HUD-367 step 2). */
export function insightPath(domain: string, insightId: number): string {
  if (domain === 'medications') {
    const params = new URLSearchParams({ tab: 'medications', highlight: String(insightId) })
    return `/dna?${params}`
  }
  const params = new URLSearchParams({ tab: 'dna', domain, highlight: String(insightId) })
  return `/insights?${params}`
}
