import { useQuery } from '@tanstack/react-query'
import { useState, useEffect } from 'react'
import { api } from '../lib/api'

export interface UniversalSearchResult {
  source: string
  source_label: string
  id: number
  title: string
  subtitle?: string | null
  snippet?: string | null
  relevance: number
  url: string
}

export interface SearchSourceOption {
  key: string
  label: string
}

export interface SearchSourceMeta {
  key: string
  label: string
  /** Compact label for dense filter pill rails when shorter than `label`. */
  shortLabel?: string
  /** Feature/preference gate controlling visibility for the current user. */
  gate?: 'habits' | 'glp1' | 'gratitude' | 'mike_only'
}

export interface UniversalSearchResponse {
  query: string
  total_results: number
  results: UniversalSearchResult[]
  available_sources?: SearchSourceOption[]
}

/**
 * Canonical list of universal search sources in display order, matching
 * `backend/routers/search.py`. Gated sources are filtered by user prefs /
 * feature flags on both backend and frontend.
 */
export const ALL_SEARCH_SOURCES: readonly SearchSourceMeta[] = [
  { key: 'narrative', label: 'Narrative & Insights', shortLabel: 'Narrative' },
  { key: 'correlations', label: 'Correlations' },
  { key: 'dna_insights', label: 'DNA Insights' },
  { key: 'dna_pgx', label: 'Medications (PGx)', shortLabel: 'PGx' },
  { key: 'dna_scores', label: 'Polygenic Scores', shortLabel: 'Scores' },
  { key: 'dna_ancestry', label: 'Ancestry & Genes', shortLabel: 'Ancestry' },
  { key: 'dna_variants', label: 'DNA Variants', shortLabel: 'Variants' },
  { key: 'blood_tests', label: 'Labs' },
  { key: 'documents', label: 'Medical Documents', shortLabel: 'Documents' },
  { key: 'imaging', label: 'Imaging' },
  { key: 'supplements', label: 'Supplements & Meds', shortLabel: 'Supplements' },
  { key: 'actions', label: 'Health Actions', shortLabel: 'Actions' },
  { key: 'medical_history', label: 'Health History', shortLabel: 'History' },
  { key: 'notes', label: 'Health Notes', shortLabel: 'Notes' },
  { key: 'wiki', label: 'Wiki' },
  { key: 'diary', label: 'Diary' },
  { key: 'mood', label: 'Mood' },
  { key: 'habits', label: 'Habits', gate: 'habits' },
  { key: 'workouts', label: 'Workouts' },
  { key: 'food', label: 'Food & Nutrition', shortLabel: 'Food' },
  { key: 'oura', label: 'Biometrics' },
  { key: 'recommendations', label: 'Recommendations' },
  { key: 'gratitude', label: 'Gratitude', gate: 'gratitude' },
  { key: 'glp1', label: 'GLP-1', gate: 'glp1' },
  { key: 'books', label: 'Books', gate: 'mike_only' },
] as const

const SOURCE_META_BY_KEY = new Map<string, SearchSourceMeta>(
  ALL_SEARCH_SOURCES.map((s) => [s.key, s]),
)

export function getSourceLabel(source: string, fallback?: string): string {
  return SOURCE_META_BY_KEY.get(source)?.label ?? fallback ?? source
}

export function getSourceShortLabel(source: string, fallback?: string): string {
  const meta = SOURCE_META_BY_KEY.get(source)
  return meta?.shortLabel ?? meta?.label ?? fallback ?? source
}

interface UseUniversalSearchOptions {
  sources?: string[]
  limit?: number
  enabled?: boolean
  debounceMs?: number
}

async function fetchUniversalSearch(
  query: string,
  sources?: string[],
  limit?: number,
  signal?: AbortSignal,
): Promise<UniversalSearchResponse> {
  const params = new URLSearchParams({ q: query })

  if (sources && sources.length > 0) {
    params.set('sources', sources.join(','))
  }

  if (limit) {
    params.set('limit', String(limit))
  }

  return api.get<UniversalSearchResponse>(`/api/search/universal?${params}`, { signal })
}

export function useUniversalSearch(
  query: string,
  options: UseUniversalSearchOptions = {},
) {
  const { sources, limit = 10, enabled = true, debounceMs = 150 } = options
  const trimmed = query.trim()

  // Debounce the query while clearing immediately when below 2 characters so
  // empty/short states respond with zero lag.
  const [debouncedQuery, setDebouncedQuery] = useState(trimmed)

  useEffect(() => {
    if (trimmed.length < 2) {
      setDebouncedQuery(trimmed)
      return
    }
    const timer = setTimeout(() => {
      setDebouncedQuery(trimmed)
    }, debounceMs)

    return () => clearTimeout(timer)
  }, [trimmed, debounceMs])

  const sourcesKey = sources && sources.length > 0 ? [...sources].sort().join(',') : ''
  const active = enabled && debouncedQuery.length >= 2

  return useQuery({
    queryKey: ['universalSearch', debouncedQuery, sourcesKey, limit],
    queryFn: ({ signal }) =>
      fetchUniversalSearch(
        debouncedQuery,
        sourcesKey ? sourcesKey.split(',') : undefined,
        limit,
        signal,
      ),
    enabled: active,
    // Keep previous results visible while typing or toggling filters so the UI
    // never flashes a blank spinner between keystrokes.
    placeholderData: (prev) => (enabled && trimmed.length >= 2 ? prev : undefined),
    staleTime: 30_000,
  })
}

// Group results by source preserving insertion order.
export function groupResultsBySource(
  results: UniversalSearchResult[],
): Map<string, UniversalSearchResult[]> {
  const grouped = new Map<string, UniversalSearchResult[]>()

  for (const result of results) {
    const existing = grouped.get(result.source)
    if (existing) {
      existing.push(result)
    } else {
      grouped.set(result.source, [result])
    }
  }

  return grouped
}

export interface RankedSourceGroup {
  source: string
  label: string
  results: UniversalSearchResult[]
  totalInGroup: number
  maxRelevance: number
}

/**
 * Group results by source, ordering items within each group by relevance DESC
 * and ordering groups by their top item's relevance DESC (tie-breaking by
 * canonical source order). That guarantees index 0 is always the single most
 * relevant result while keeping every source cleanly grouped.
 */
export function groupResultsBySourceRanked(
  results: UniversalSearchResult[],
  maxPerGroup?: number,
): RankedSourceGroup[] {
  const canonicalRank = new Map<string, number>(
    ALL_SEARCH_SOURCES.map((s, idx) => [s.key, idx]),
  )
  const bySource = groupResultsBySource(results)
  const groups: RankedSourceGroup[] = []

  for (const [source, items] of bySource.entries()) {
    const sorted = [...items].sort((a, b) => b.relevance - a.relevance)
    const maxRelevance = sorted[0]?.relevance ?? 0
    const visible = maxPerGroup ? sorted.slice(0, maxPerGroup) : sorted
    groups.push({
      source,
      label: getSourceLabel(source, sorted[0]?.source_label),
      results: visible,
      totalInGroup: sorted.length,
      maxRelevance,
    })
  }

  groups.sort((a, b) => {
    if (b.maxRelevance !== a.maxRelevance) return b.maxRelevance - a.maxRelevance
    const ra = canonicalRank.get(a.source) ?? 999
    const rb = canonicalRank.get(b.source) ?? 999
    return ra - rb
  })

  return groups
}

// Legacy icon lookup retained for compatibility; THEME.md prefers monochrome
// small-caps source labels over pictograms in search chrome.
export function getSourceIcon(source: string): string {
  const icons: Record<string, string> = {
    narrative: '✦',
    correlations: '↗',
    dna_insights: '💡',
    dna_pgx: '💊',
    dna_scores: '◈',
    dna_ancestry: '🧬',
    dna_variants: '🧬',
    blood_tests: '🩸',
    documents: '📄',
    imaging: '🩻',
    supplements: '💊',
    actions: '✓',
    medical_history: '🏥',
    notes: '📝',
    wiki: '📖',
    diary: '📓',
    mood: '◐',
    habits: '✓',
    workouts: '💪',
    food: '🍽',
    oura: '💍',
    recommendations: '★',
    gratitude: '◇',
    glp1: '💉',
    books: '📚',
  }
  return icons[source] || '📄'
}

// Monochrome hairline pill styling for source tags (THEME.md: chrome is
// monochrome — the label names the source, so categorical rainbow fills add
// noise rather than information).
export function getSourceColor(_source: string): string {
  return 'border border-neutral-200 dark:border-neutral-800 text-neutral-600 dark:text-neutral-400'
}
