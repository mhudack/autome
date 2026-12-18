import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { api } from '../lib/api'

export type CorrelationCategory = 'fast_moving' | 'labs_longitudinal' | 'genetics_clinical'
export type CorrelationStatus = 'new' | 'strengthened' | 'reversed' | 'steady'
export type CorrelationTone = 'good' | 'bad' | 'neutral'
export type CorrelationConfidence = 'established' | 'likely' | 'preliminary'
export type CorrelationRangeStatus = 'in_range' | 'high' | 'low' | 'unknown'

export interface GroupComparison {
  kind: 'groups'
  group_a_label: string
  group_a_value: number
  group_a_n: number
  group_b_label: string
  group_b_value: number
  group_b_n: number
  unit: string
}

export interface ScatterComparison {
  kind: 'scatter'
  x_label: string
  x_unit: string
  y_label: string
  y_unit: string
  r: number
  low_q_label?: string
  low_q_value?: number
  high_q_label?: string
  high_q_value?: number
  points: { date: string; x: number; y: number }[]
}

export interface CorrelationFinding {
  id: string
  key: string
  category: CorrelationCategory
  status: CorrelationStatus
  pinned: boolean
  dismissed: boolean
  first_seen?: string
  headline: string
  summary: string
  /** Multi-paragraph plain-English explanation separated by "\n\n" (falls back to summary). */
  detail?: string | null
  /** Secondary technical subtitle/badge, e.g. "*80+*28/*80+*28 · Poor Metabolizer". */
  technical_label?: string | null
  /** Reference-range classification for lab-linked findings. */
  range_status?: CorrelationRangeStatus | null
  /** Human-readable reference-range note, e.g. "Within normal range (ref < 60 U/L)". */
  range_label?: string | null
  /** Product names merged under one active ingredient (e.g. ["Super EPA Pro", "Super EPA"]). */
  merged_products?: string[] | null
  /** Deterministic 1–100 importance ranking score (clinical priority + rigor + novelty). */
  importance_score?: number
  /** Deterministic 5–100 novelty/freshness score. */
  novelty_score?: number
  /** Factual US-date or shift freshness label, e.g. "Updated Nov 18", "Lab Aug 1". */
  freshness_label?: string | null
  exposure: string
  outcome: string
  effect_label: string
  effect_value: number
  effect_unit: string
  effect_strength: number
  direction: 'positive' | 'negative' | 'mixed'
  tone: CorrelationTone
  confidence: CorrelationConfidence
  method: 'mann_whitney' | 'spearman' | 'period_delta' | 'gene_reconcile'
  sample_size: number
  p_value: number | null
  p_adjusted: number | null
  stability: 'consistent' | 'shifting' | 'insufficient_split'
  window_label: string
  lag_label: string
  qualifiers?: string[]
  comparison?: GroupComparison | ScatterComparison
  gene_context?: {
    gene: string
    call: string
    reconcile_status: string
  }
  links: { label: string; path: string }[]
  caveat: string | null
}

export interface CorrelationsResponse {
  generated_at: string
  window_days: number
  cached: boolean
  summary: {
    total: number
    dismissed_count: number
    new_count: number
    by_category: Record<CorrelationCategory, number>
    streams_analyzed: string[]
  }
  data_coverage: Record<string, number>
  findings: CorrelationFinding[]
}

export const CATEGORY_LABELS: Record<CorrelationCategory, string> = {
  fast_moving: 'Fast-moving',
  labs_longitudinal: 'Labs & Interventions',
  genetics_clinical: 'Genetics × Record',
}

export const CATEGORY_SHORT_LABELS: Record<CorrelationCategory, string> = {
  fast_moving: 'Fast-moving',
  labs_longitudinal: 'Labs',
  genetics_clinical: 'Genetics',
}

export function useCorrelations(windowDays = 180, includeDismissed = false) {
  return useQuery({
    queryKey: ['correlations', windowDays, includeDismissed],
    queryFn: () =>
      api.get<CorrelationsResponse>(
        `/api/insights/correlations?window_days=${windowDays}&include_dismissed=${includeDismissed ? 'true' : 'false'}`,
      ),
    staleTime: 5 * 60 * 1000,
  })
}

export function useRefreshCorrelations(windowDays = 180, includeDismissed = false) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: () =>
      api.post<CorrelationsResponse>(
        `/api/insights/correlations/refresh?window_days=${windowDays}&include_dismissed=${includeDismissed ? 'true' : 'false'}`,
        {},
      ),
    onSuccess: (data) => {
      qc.setQueryData(['correlations', windowDays, includeDismissed], data)
      qc.invalidateQueries({ queryKey: ['correlations'] })
    },
  })
}

export function useUpdateCorrelationState() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (payload: { key: string; action: 'dismiss' | 'undismiss' | 'pin' | 'unpin' }) =>
      api.post('/api/insights/correlations/state', payload),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['correlations'] })
    },
  })
}
