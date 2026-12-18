/**
 * Shared query keys, abort-safe fetchers, and parallel prefetcher for the DNA
 * Insights view (HUD-546).
 *
 * Kept free of React components so `pages/Insights.tsx` can import it on the
 * default Narrative tab without pulling any DNA UI components into its chunk.
 *
 * Security invariants:
 * - Only called from authenticated views (never from `prefetchBoot.ts` or
 *   `routePrefetch.ts`).
 * - NEVER prefetches `/api/genome/apoe` (APOE disclosure gating is strictly
 *   enforced by `useApoePreference` + server-side filtering on every endpoint).
 * - Skips all DNA requests when `genome-connect` reports `has_genome === false`
 *   so users without a genome pay zero wasted requests.
 */
import type { QueryClient } from '@tanstack/react-query'
import { STALE_DEFAULT_MS } from './queryFreshness'
import { DNA_INSIGHTS_STALE_MS, INSIGHTS_QUERY_KEY, fetchInsights } from './dnaInsights'
import type { GenomeConnectStatus } from '../hooks/useGenomeConnect'
import type { PriorPhenotypeResponse } from '../types'

export const GENOME_CONNECT_QUERY_KEY = ['genome-connect'] as const
export const PRIOR_PHENOTYPE_QUERY_KEY = ['genome', 'prior-phenotype'] as const
export const GENOME_QC_QUERY_KEY = ['genome', 'qc'] as const
export const PREFERENCES_QUERY_KEY = ['preferences'] as const

export async function fetchGenomeConnect(ctx?: { signal?: AbortSignal }): Promise<GenomeConnectStatus> {
  const res = await fetch('/api/genome/connect', {
    method: 'GET',
    credentials: 'include',
    signal: ctx?.signal,
  })
  if (!res.ok) {
    const err = await res.json().catch(() => ({ detail: `Request failed (${res.status})` }))
    throw new Error(err.detail || `Request failed (${res.status})`)
  }
  return res.json()
}

export async function fetchPriorPhenotype(ctx?: { signal?: AbortSignal }): Promise<PriorPhenotypeResponse> {
  const r = await fetch('/api/genome/prior-phenotype', {
    credentials: 'include',
    signal: ctx?.signal,
  })
  if (!r.ok) throw new Error(`prior-phenotype ${r.status}`)
  return r.json()
}

export async function fetchGenomeQc(ctx?: { signal?: AbortSignal }): Promise<{ status: string; failures: string[] }> {
  const r = await fetch('/api/genome/qc', {
    credentials: 'include',
    signal: ctx?.signal,
  })
  if (!r.ok) throw new Error(`qc ${r.status}`)
  return r.json()
}

export async function fetchPreferences(ctx?: { signal?: AbortSignal }): Promise<Record<string, unknown>> {
  const r = await fetch('/api/preferences', {
    credentials: 'include',
    signal: ctx?.signal,
  })
  if (!r.ok) throw new Error(`preferences ${r.status}`)
  return r.json()
}

function fireDnaInsightQueries(qc: QueryClient): void {
  void qc.prefetchQuery({
    queryKey: INSIGHTS_QUERY_KEY,
    queryFn: fetchInsights,
    staleTime: DNA_INSIGHTS_STALE_MS,
  })
  void qc.prefetchQuery({
    queryKey: PRIOR_PHENOTYPE_QUERY_KEY,
    queryFn: fetchPriorPhenotype,
    staleTime: DNA_INSIGHTS_STALE_MS,
  })
  void qc.prefetchQuery({
    queryKey: GENOME_QC_QUERY_KEY,
    queryFn: fetchGenomeQc,
    staleTime: DNA_INSIGHTS_STALE_MS,
  })
  void qc.prefetchQuery({
    queryKey: PREFERENCES_QUERY_KEY,
    queryFn: fetchPreferences,
    staleTime: STALE_DEFAULT_MS,
  })
}

/**
 * Parallelize DNA Insights data loading so `<GenomeGate>` and
 * `<GenesVsRealityCard>` do not stack sequential waterfalls.
 *
 * - `eager: true` (mounting `DnaInsightsTab` directly): fires `genome-connect`,
 *   `dna/insights`, `prior-phenotype`, `genome/qc`, and `preferences` in a
 *   single parallel wave (unless cache already knows `has_genome === false`).
 * - `eager: false` (speculative hover/focus/idle on `/insights`): checks
 *   `genome-connect` first so users without a genome never fire DNA queries.
 */
export function prefetchDnaInsights(
  qc: QueryClient,
  opts: { eager?: boolean; onConfirmedGenome?: () => void } = {},
): void {
  const cached = qc.getQueryData<GenomeConnectStatus>(GENOME_CONNECT_QUERY_KEY)
  if (cached?.has_genome === false) return

  if (opts.eager || cached?.has_genome === true) {
    if (!cached) {
      void qc.prefetchQuery({
        queryKey: GENOME_CONNECT_QUERY_KEY,
        queryFn: fetchGenomeConnect,
        staleTime: STALE_DEFAULT_MS,
      })
    }
    opts.onConfirmedGenome?.()
    fireDnaInsightQueries(qc)
    return
  }

  void qc
    .fetchQuery({
      queryKey: GENOME_CONNECT_QUERY_KEY,
      queryFn: fetchGenomeConnect,
      staleTime: STALE_DEFAULT_MS,
    })
    .then((status) => {
      if (status?.has_genome === false) return
      opts.onConfirmedGenome?.()
      fireDnaInsightQueries(qc)
    })
    .catch(() => {
      /* ignore speculative prefetch errors; real view handles error state */
    })
}
