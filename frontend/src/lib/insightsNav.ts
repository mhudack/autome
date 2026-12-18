/**
 * Pure URL & tab navigation helpers for the consolidated Insights page
 * (`/insights`, HUD-533 / HUD-539 / HUD-545) and legacy `/dna` & `/workouts`
 * insights redirects. Kept React-free so Node/esbuild tests can verify
 * redirect and query-param invariants directly.
 */

export type InsightsTab = 'narrative' | 'dna'

/** The Training and Genome & Labs sections of the Daily Brief tab (HUD-548). */
export type BriefSection = 'training' | 'genome-labs'

export type CorrelationCategoryFilter =
  | 'all'
  | 'fast_moving'
  | 'labs_longitudinal'
  | 'genetics_clinical'

export type FindingsFilter =
  | 'all'
  | 'actionable'
  | 'statistical'
  | 'fast_moving'
  | 'labs_longitudinal'
  | 'genetics_clinical'
  | 'pinned'

export type FindingsWindow = 90 | 180 | 365

const VALID_CATEGORIES = new Set<string>([
  'fast_moving',
  'labs_longitudinal',
  'genetics_clinical',
])

const VALID_VIEWS = new Set<string>([
  'actionable',
  'statistical',
  'fast_moving',
  'labs_longitudinal',
  'genetics_clinical',
  'pinned',
])

const VALID_WINDOWS = new Set<number>([90, 180, 365])

const DNA_NATIVE_TABS = new Set<string>([
  'browse',
  'important',
  'clinical',
  'traits',
  'drugs',
  'gwas',
  'clingen',
  'scores',
  'medications',
  'ancestry',
])

const LEGACY_DNA_INSIGHTS_TABS = new Set<string>([
  'insights',
  'overview',
  'findings',
])

const DNA_INSIGHT_DEEP_LINK_PARAMS = [
  'domain',
  'highlight',
  'finding',
  'system',
  'rec',
  'apoe',
  'gvr',
] as const

/**
 * Resolve top-level Insights tab from URL search params. Defaults to 'narrative'
 * (the Daily Brief). Legacy `?tab=correlations`, `?tab=brief` and
 * `?tab=fitness` all resolve to it: the two briefs are sections of the Daily
 * Brief since HUD-548 (see `resolveBriefSection`).
 */
export function resolveInsightsTab(searchParams: URLSearchParams): InsightsTab {
  return searchParams.get('tab') === 'dna' ? 'dna' : 'narrative'
}

/**
 * Which Daily Brief section a URL points at: `#training` / `#genome-labs`, or
 * the legacy `?tab=fitness` / `?tab=brief` tabs those sections replaced.
 */
export function resolveBriefSection(
  searchParams: URLSearchParams,
  hash = '',
): BriefSection | null {
  if (hash === '#training') return 'training'
  if (hash === '#genome-labs') return 'genome-labs'
  const tab = searchParams.get('tab')
  if (tab === 'fitness') return 'training'
  if (tab === 'brief') return 'genome-labs'
  return null
}

/** Resolve Correlations category filter from `?category=` (defaults to 'all'). */
export function resolveCorrelationCategory(
  searchParams: URLSearchParams,
): CorrelationCategoryFilter {
  const raw = searchParams.get('category')
  return raw && VALID_CATEGORIES.has(raw) ? (raw as CorrelationCategoryFilter) : 'all'
}

/**
 * Resolve unified Findings filter from URL search params.
 *
 * Precedence:
 *   1. Valid `?category=` (`fast_moving` | `labs_longitudinal` | `genetics_clinical`)
 *   2. Valid `?view=` (`actionable` | `statistical` | category | `pinned`)
 *   3. Legacy `?tab=correlations` -> `'statistical'`
 *   4. Default -> `'all'`
 */
export function resolveFindingsFilter(searchParams: URLSearchParams): FindingsFilter {
  const category = searchParams.get('category')
  if (category && VALID_CATEGORIES.has(category)) {
    return category as FindingsFilter
  }

  const view = searchParams.get('view')
  if (view && VALID_VIEWS.has(view)) {
    return view as FindingsFilter
  }

  if (searchParams.get('tab') === 'correlations') {
    return 'statistical'
  }

  return 'all'
}

/** Resolve statistical correlations window (days) from `?window=` (defaults to 180). */
export function resolveFindingsWindow(searchParams: URLSearchParams): FindingsWindow {
  const raw = Number(searchParams.get('window') || 180)
  return VALID_WINDOWS.has(raw) ? (raw as FindingsWindow) : 180
}

/**
 * Whether arrival at `/insights` should smoothly scroll to the Findings section
 * (e.g., arriving from `/correlations`, `?tab=correlations`, `?view=statistical`,
 * `?category=...`, or `#findings`).
 */
export function shouldScrollToFindings(
  searchParams: URLSearchParams,
  hash = '',
): boolean {
  if (resolveInsightsTab(searchParams) !== 'narrative') return false
  // A legacy `?tab=fitness` / `?tab=brief` link scrolls to its Daily Brief
  // section instead (HUD-548); one page can't scroll to two places.
  const tab = searchParams.get('tab')
  if (tab === 'fitness' || tab === 'brief') return false
  if (hash === '#findings') return true
  if (searchParams.get('tab') === 'correlations') return true
  const category = searchParams.get('category')
  if (category && VALID_CATEGORIES.has(category)) return true
  const view = searchParams.get('view')
  if (view && VALID_VIEWS.has(view)) return true
  return false
}

/** Only keep same-document fragment hashes (`#...`) with no control chars. */
function sanitizeHash(hash: string): string {
  if (!hash || !hash.startsWith('#')) return ''
  for (let i = 0; i < hash.length; i++) {
    const code = hash.charCodeAt(i)
    if (code < 0x20 || code === 0x7f) return ''
  }
  return hash
}

/**
 * Redirect `/narrative` -> `/insights`, preserving query params and hash.
 * Pathname is always the literal `/insights` (never user-controlled) so
 * open redirects are impossible.
 */
export function buildNarrativeRedirect(search: string, hash: string): string {
  const params = new URLSearchParams(search)
  const qs = params.toString()
  const safeHash = sanitizeHash(hash)
  return `/insights${qs ? `?${qs}` : ''}${safeHash}`
}

/**
 * Redirect `/correlations` -> `/insights` (unified Narrative + Findings tab),
 * pre-selecting the matching statistical filter and anchoring to `#findings`
 * (unless an explicit safe hash was already supplied).
 *
 * Legacy `/correlations?tab=<category>` deep links (from older bookmarks,
 * Dashboard cards, and shipped iOS builds) are transparently upgraded to
 * `/insights?category=<category>#findings` unless `category` is already set.
 */
export function buildCorrelationsRedirect(search: string, hash: string): string {
  const incoming = new URLSearchParams(search)
  const out = new URLSearchParams()

  const legacyTab = incoming.get('tab')
  const existingCategory = incoming.get('category')
  const resolvedCategory =
    existingCategory && VALID_CATEGORIES.has(existingCategory)
      ? existingCategory
      : legacyTab && VALID_CATEGORIES.has(legacyTab)
        ? legacyTab
        : null

  if (resolvedCategory) {
    out.set('category', resolvedCategory)
  } else {
    out.set('view', 'statistical')
  }

  incoming.forEach((value, key) => {
    if (key === 'tab' || key === 'category' || key === 'view') return
    out.append(key, value)
  })

  const safeHash = sanitizeHash(hash) || '#findings'
  return `/insights?${out.toString()}${safeHash}`
}

/**
 * Redirect legacy `/dna` insights deep-links (`?tab=insights`, `?tab=overview`,
 * `?tab=findings`, or insight drawer params like `?domain=brain&highlight=12`)
 * to `/insights?tab=dna`, preserving deep-link query params and safe hash.
 *
 * Returns `null` for all native `/dna` browser/scores/medications/ancestry URLs,
 * including legacy `?domain=medications` links which stay on `/dna`'s Medications tab.
 */
export function buildDnaInsightsRedirect(
  searchParams: URLSearchParams,
  hash = '',
): string | null {
  const tab = searchParams.get('tab')
  const domain = searchParams.get('domain')

  if (tab && DNA_NATIVE_TABS.has(tab)) return null
  if (domain === 'medications') return null

  const isLegacyInsightsTab = Boolean(tab && LEGACY_DNA_INSIGHTS_TABS.has(tab))
  const hasInsightDeepLink =
    !tab && DNA_INSIGHT_DEEP_LINK_PARAMS.some((key) => searchParams.has(key))

  if (!isLegacyInsightsTab && !hasInsightDeepLink) return null

  const out = new URLSearchParams()
  out.set('tab', 'dna')
  searchParams.forEach((value, key) => {
    if (key === 'tab') return
    out.append(key, value)
  })

  const safeHash = sanitizeHash(hash)
  return `/insights?${out.toString()}${safeHash}`
}

/**
 * Redirect legacy `/workouts?tab=insights` links to the literal
 * `/insights?tab=fitness`. Returns `null` for all native `/workouts` URLs.
 * Always returns a literal constant path with no untrusted input concatenation,
 * making open redirects impossible.
 */
export function buildWorkoutsInsightsRedirect(
  searchParams: URLSearchParams,
): '/insights?tab=fitness' | null {
  return searchParams.get('tab') === 'insights' ? '/insights?tab=fitness' : null
}
