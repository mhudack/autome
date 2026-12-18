import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { api } from '../lib/api'

const API_BASE = '/api/supplements'

// =============================================================================
// TRACKING TYPES
// =============================================================================

export type SupplementKind = 'supplement' | 'prescription' | 'otc'

export interface ActiveIngredient {
  name: string
  amount: number | null
  unit: string | null
}

export interface Supplement {
  id: number
  name: string
  kind?: SupplementKind
  brand: string | null
  morning_dose: string | null
  evening_dose: string | null
  category: string | null
  info_url: string | null
  image_url: string | null
  notes: string | null
  active_ingredients?: ActiveIngredient[]
  target_biomarkers?: string[]
  start_date: string | null
  end_date: string | null
  end_reason?: string | null
  position: number
  created_at: string
  archived_at: string | null
  current_period_id?: number | null
  period_count?: number
  morning_amount?: number | null
  evening_amount?: number | null
  dose_unit?: string | null
  form?: string | null
  frequency?: string | null
}

export interface SupplementCreate {
  name: string
  kind?: SupplementKind
  brand?: string
  morning_dose?: string
  evening_dose?: string
  form?: string | null
  frequency?: string | null
  category?: string
  info_url?: string
  notes?: string
  active_ingredients?: ActiveIngredient[]
  target_biomarkers?: string[]
  start_date?: string
  end_date?: string
}

export interface SupplementUpdate {
  name?: string
  kind?: SupplementKind
  brand?: string | null
  morning_dose?: string | null
  evening_dose?: string | null
  form?: string | null
  frequency?: string | null
  end_reason?: string | null
  category?: string | null
  info_url?: string | null
  notes?: string | null
  active_ingredients?: ActiveIngredient[]
  target_biomarkers?: string[]
  start_date?: string | null
  end_date?: string | null
  position?: number
}

export type SupplementFilter = 'current' | 'past' | 'all'

export interface SupplementDnaBadge {
  kind: 'cpic' | 'gene' | 'exclusion'
  gene: string
  label: string
  detail: string
  severity: 'info' | 'warn' | 'alert'
  link: string
}

export interface StackOverlap {
  ingredient: string
  items: { id: number; name: string; dose: string | null }[]
  total_text: string | null
}

export interface BloodDrawTick {
  date: string
  report_id: number
  lab_name: string | null
}

export interface SupplementsContext {
  dna_matches: Record<string, SupplementDnaBadge[]>
  intake_tips: Record<string, string>
  overlaps: StackOverlap[]
  blood_draw_dates: BloodDrawTick[]
}

export interface ImpactPoint {
  date: string
  value: number
  flag: string | null
  range_low: number | null
  range_high: number | null
  range_comparator: string | null
}

export interface BiomarkerImpact {
  biomarker_name: string
  category: string | null
  unit: string | null
  pinned: boolean
  before: ImpactPoint | null
  on_supplement: ImpactPoint | null
  latest: ImpactPoint
  delta: number | null
  pct_change: number | null
  stint_start: string | null
  stint_end: string | null
  data_points: ImpactPoint[]
}

export interface SupplementImpact {
  biomarkers: BiomarkerImpact[]
  available_biomarkers: string[]
  dna_matches: SupplementDnaBadge[]
  intake_tip: string | null
  side_effects: string[]
}

export interface ScannedLabel {
  name: string
  brand: string | null
  kind: SupplementKind
  morning_dose: string | null
  evening_dose: string | null
  morning_amount: number | null
  evening_amount: number | null
  dose_unit: string | null
  timing: 'morning' | 'evening' | 'morning_and_evening'
  form: string | null
  frequency: string | null
  category: string | null
  active_ingredients: ActiveIngredient[]
  notes: string | null
  confidence: 'high' | 'medium' | 'low'
}

// =============================================================================
// RECOMMENDATION TYPES
// =============================================================================

export interface BiomarkerTrigger {
  biomarker: string
  value: number | null
  unit: string | null
  flag: 'H' | 'L' | null
  reference_low: number | null
  reference_high: number | null
  test_date: string | null
}

export interface GeneticTrigger {
  rsid: string
  gene: string
  genotype: string | null
  risk_allele: string | null
}

export interface Contraindication {
  type: string
  drug: string | null
  severity: string
  message: string
}

export interface MatchingProduct {
  id: number
  name: string
  brand: string | null
  source: string | null
  serving_size: string | null
  warnings: string | null
}

export interface Reference {
  title: string
  url: string
  source: string | null
  type: string | null
}

export interface SupplementRecommendation {
  id: number
  ingredient_key: string
  ingredient_name: string
  category: string | null
  priority: number
  confidence: number
  reasoning: string | null
  biomarker_triggers: BiomarkerTrigger[]
  genetic_triggers: GeneticTrigger[]
  suggested_dose: string | null
  suggested_form: string | null
  contraindications: Contraindication[]
  matching_products: MatchingProduct[]
  references: Reference[]
  side_effects: string[]
  intake_tip: string | null
  dismissed_at: string | null
  expires_at: string | null
  created_at: string | null
}

export interface RecommendationSummary {
  total_recommendations: number
  high_priority: number
  dismissed: number
  biomarker_driven: number
  genetic_driven: number
  categories: { category: string; count: number }[]
  data_sources: string[]
}

export interface SupplementProduct {
  id: number
  source: string
  source_id: string | null
  name: string
  brand: string | null
  ingredients: unknown[]
  serving_size: string | null
  claims: string | null
  warnings: string | null
  label_url: string | null
}

export interface RecommendationFilters {
  category?: string
  minPriority?: number
  includeDismissed?: boolean
}

// =============================================================================
// TRACKING HOOKS
// =============================================================================

export function useSupplements(filter: SupplementFilter = 'current') {
  return useQuery({
    queryKey: ['supplements', filter],
    queryFn: () => api.get<Supplement[]>(`${API_BASE}/list?filter=${filter}`),
  })
}

// Every period across every supplement, for the timeline. One request, not
// one per supplement.
export interface TimelinePeriod {
  definition_id: number
  name: string
  kind?: SupplementKind
  morning_dose?: string | null
  evening_dose?: string | null
  end_reason?: string | null
  start_date: string | null
  end_date: string | null
}

export function useAllSupplementPeriods() {
  return useQuery({
    // Under the 'supplements' prefix on purpose: every mutation in this file
    // invalidates ['supplements'], and React Query matches by prefix, so the
    // timeline refreshes with the list instead of going stale behind it.
    queryKey: ['supplements', 'periods'],
    queryFn: () => api.get<TimelinePeriod[]>(`${API_BASE}/periods`),
  })
}

export function useSupplementsContext() {
  return useQuery({
    queryKey: ['supplements', 'context'],
    queryFn: () => api.get<SupplementsContext>(`${API_BASE}/context`),
    staleTime: 60 * 1000,
  })
}

export function useSupplementImpact(supplementId: number | undefined) {
  return useQuery({
    queryKey: ['supplement-impact', supplementId],
    queryFn: () => api.get<SupplementImpact>(`${API_BASE}/${supplementId}/impact`),
    enabled: !!supplementId,
  })
}

export function useScanSupplementLabel() {
  return useMutation({
    mutationFn: (input: File | { file: File; note?: string }) => {
      const file = input instanceof File ? input : input.file
      const note = input instanceof File ? undefined : input.note
      const form = new FormData()
      form.append('file', file)
      if (note && note.trim()) form.append('note', note.trim())
      return api.post<ScannedLabel>(`${API_BASE}/scan-label`, form)
    },
  })
}

export function useParseSupplementText() {
  return useMutation({
    mutationFn: (text: string) =>
      api.post<ScannedLabel>(`${API_BASE}/parse-text`, { text }),
  })
}

export function useChangeSupplementDose() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: ({
      id,
      ...body
    }: {
      id: number
      end_current?: string | null
      start_next?: string | null
      brand?: string | null
      morning_dose?: string | null
      evening_dose?: string | null
      form?: string | null
      frequency?: string | null
      notes?: string | null
    }) => api.post<Supplement>(`${API_BASE}/${id}/change-dose`, body),
    onSuccess: (updated, { id }) => {
      qc.setQueryData(['supplement', id], updated)
      qc.invalidateQueries({ queryKey: ['supplements'] })
      qc.invalidateQueries({ queryKey: ['supplement', id] })
      qc.invalidateQueries({ queryKey: ['supplement-periods', id] })
      qc.invalidateQueries({ queryKey: ['supplement-impact', id] })
    },
  })
}

export function useStopSupplement() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: ({
      id,
      end_date,
      reason = 'stopped',
      notes,
    }: {
      id: number
      end_date?: string | null
      reason?: 'stopped' | 'paused'
      notes?: string | null
    }) => api.post<Supplement>(`${API_BASE}/${id}/stop`, { end_date, reason, notes }),
    onSuccess: (updated, { id }) => {
      qc.setQueryData(['supplement', id], updated)
      // Update cached lists immediately so the stopped/paused row leaves
      // Current without waiting for a background refetch.
      qc.setQueryData<Supplement[]>(['supplements', 'current'], (old) =>
        Array.isArray(old) ? old.filter((s) => s.id !== id) : old,
      )
      qc.setQueryData<Supplement[]>(['supplements', 'all'], (old) =>
        Array.isArray(old) ? old.map((s) => (s.id === id ? updated : s)) : old,
      )
      qc.invalidateQueries({ queryKey: ['supplements'] })
      qc.invalidateQueries({ queryKey: ['supplement', id] })
      qc.invalidateQueries({ queryKey: ['supplement-periods', id] })
      qc.invalidateQueries({ queryKey: ['supplement-impact', id] })
    },
  })
}

export function useResumeSupplement() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: ({
      id,
      ...body
    }: {
      id: number
      start_date?: string | null
      brand?: string | null
      morning_dose?: string | null
      evening_dose?: string | null
      form?: string | null
      frequency?: string | null
      notes?: string | null
    }) => api.post<Supplement>(`${API_BASE}/${id}/resume`, body),
    onSuccess: (updated, { id }) => {
      qc.setQueryData(['supplement', id], updated)
      qc.invalidateQueries({ queryKey: ['supplements'] })
      qc.invalidateQueries({ queryKey: ['supplement', id] })
      qc.invalidateQueries({ queryKey: ['supplement-periods', id] })
      qc.invalidateQueries({ queryKey: ['supplement-impact', id] })
    },
  })
}

export function useMergeSupplement() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: ({ targetId, sourceId }: { targetId: number; sourceId: number }) =>
      api.post<Supplement>(`${API_BASE}/${targetId}/merge`, { source_id: sourceId }),
    onSuccess: (updated, { targetId }) => {
      qc.setQueryData(['supplement', targetId], updated)
      qc.invalidateQueries({ queryKey: ['supplements'] })
      qc.invalidateQueries({ queryKey: ['supplement', targetId] })
      qc.invalidateQueries({ queryKey: ['supplement-periods', targetId] })
      qc.invalidateQueries({ queryKey: ['supplement-impact', targetId] })
    },
  })
}

export function useCreateSupplement() {
  const queryClient = useQueryClient()

  return useMutation({
    meta: { event: 'supplement_created' },
    mutationFn: (supplement: SupplementCreate) =>
      api.post<Supplement>(`${API_BASE}/`, supplement),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['supplements'] })
    },
  })
}

export function useUpdateSupplement() {
  const queryClient = useQueryClient()

  return useMutation({
    mutationFn: ({ id, ...supplement }: SupplementUpdate & { id: number }) =>
      api.put<Supplement>(`${API_BASE}/${id}`, supplement),
    onSuccess: (updated, vars) => {
      // Seed the single-supplement cache with the server response so the
      // detail page re-renders immediately (otherwise the old name lingers
      // until a refresh — we were only invalidating the list query).
      queryClient.setQueryData(['supplement', vars.id], updated)
      queryClient.invalidateQueries({ queryKey: ['supplements'] })
      queryClient.invalidateQueries({ queryKey: ['supplement', vars.id] })
      queryClient.invalidateQueries({ queryKey: ['supplement-impact', vars.id] })
    },
  })
}

export function useDeleteSupplement() {
  const queryClient = useQueryClient()

  return useMutation({
    mutationFn: (supplementId: number) => api.delete(`${API_BASE}/${supplementId}`),
    onSuccess: (_data, supplementId) => {
      // Drop it from every cached list immediately. Invalidation alone marks
      // the query stale and waits for a refetch, so an archive could succeed
      // while the row sat there looking untouched — the same reasoning as
      // useDeleteSupplementPeriod below, which already does this.
      queryClient.setQueriesData<Supplement[]>(
        { queryKey: ['supplements'] },
        (old) => (Array.isArray(old)
          ? old.filter((s) => s.id !== supplementId)
          : old),
      )
      queryClient.invalidateQueries({ queryKey: ['supplements'] })
    },
  })
}

export function useReorderSupplements() {
  const queryClient = useQueryClient()

  return useMutation({
    mutationFn: (supplementIds: number[]) =>
      api.post(`${API_BASE}/reorder`, supplementIds),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['supplements'] })
    },
  })
}

export function useUploadSupplementImage() {
  const queryClient = useQueryClient()

  return useMutation({
    mutationFn: ({ id, file }: { id: number; file: File }) => {
      const form = new FormData()
      form.append('file', file)
      return api.post<Supplement>(`${API_BASE}/${id}/image`, form)
    },
    onSuccess: (updated, vars) => {
      queryClient.setQueryData(['supplement', vars.id], updated)
      queryClient.invalidateQueries({ queryKey: ['supplements'] })
      queryClient.invalidateQueries({ queryKey: ['supplement', vars.id] })
    },
  })
}

export function useRefreshSupplementImage() {
  const queryClient = useQueryClient()

  return useMutation({
    mutationFn: ({ id, url }: { id: number; url?: string }) =>
      api.post<Supplement>(`${API_BASE}/${id}/refresh-image`, url ? { url } : {}),
    onSuccess: (updated, vars) => {
      queryClient.setQueryData(['supplement', vars.id], updated)
      queryClient.invalidateQueries({ queryKey: ['supplements'] })
      queryClient.invalidateQueries({ queryKey: ['supplement', vars.id] })
    },
  })
}

// ─── Permalink page hooks (single supplement + periods + wiki refs) ─

export function useSupplement(id: number | undefined) {
  return useQuery({
    queryKey: ['supplement', id],
    queryFn: () => api.get<Supplement>(`${API_BASE}/${id}`),
    enabled: !!id,
  })
}

export interface SupplementPeriod {
  id: number
  brand: string | null
  morning_dose: string | null
  evening_dose: string | null
  notes: string | null
  start_date: string | null
  end_date: string | null
  created_at: string | null
  morning_amount?: number | null
  evening_amount?: number | null
  dose_unit?: string | null
  form?: string | null
  frequency?: string | null
  end_reason?: string | null
}

export interface PeriodInput {
  brand?: string | null
  morning_dose?: string | null
  evening_dose?: string | null
  form?: string | null
  frequency?: string | null
  end_reason?: string | null
  notes?: string | null
  start_date?: string | null
  end_date?: string | null
}

export function useSupplementPeriods(supplementId: number | undefined) {
  return useQuery({
    queryKey: ['supplement-periods', supplementId],
    queryFn: () =>
      api.get<SupplementPeriod[]>(`${API_BASE}/${supplementId}/periods`),
    enabled: !!supplementId,
  })
}

export function useAddSupplementPeriod() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: ({ supplementId, ...body }: { supplementId: number } & PeriodInput) =>
      api.post<SupplementPeriod>(`${API_BASE}/${supplementId}/periods`, body),
    onSuccess: (_d, { supplementId }) => {
      qc.invalidateQueries({ queryKey: ['supplement-periods', supplementId] })
      qc.invalidateQueries({ queryKey: ['supplement', supplementId] })
      qc.invalidateQueries({ queryKey: ['supplement-impact', supplementId] })
      qc.invalidateQueries({ queryKey: ['supplements'] })
    },
  })
}

export function useUpdateSupplementPeriod() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: ({ supplementId, periodId, ...body }: {
      supplementId: number
      periodId: number
    } & PeriodInput) =>
      api.put<SupplementPeriod>(`${API_BASE}/${supplementId}/periods/${periodId}`, body),
    onSuccess: (_d, { supplementId }) => {
      qc.invalidateQueries({ queryKey: ['supplement-periods', supplementId] })
      qc.invalidateQueries({ queryKey: ['supplement', supplementId] })
      qc.invalidateQueries({ queryKey: ['supplement-impact', supplementId] })
      qc.invalidateQueries({ queryKey: ['supplements'] })
    },
  })
}

export function useDeleteSupplementPeriod() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: ({ supplementId, periodId }: { supplementId: number; periodId: number }) =>
      api.delete(`${API_BASE}/${supplementId}/periods/${periodId}`),
    onSuccess: (_d, { supplementId, periodId }) => {
      // Drop the deleted period from the cached list immediately so the
      // timeline reflects the change without waiting on (or depending on) a
      // refetch — the invalidations below still reconcile with the server.
      qc.setQueryData<SupplementPeriod[]>(
        ['supplement-periods', supplementId],
        (old) => old?.filter((p) => p.id !== periodId),
      )
      qc.invalidateQueries({ queryKey: ['supplement-periods', supplementId] })
      qc.invalidateQueries({ queryKey: ['supplement', supplementId] })
      qc.invalidateQueries({ queryKey: ['supplement-impact', supplementId] })
      qc.invalidateQueries({ queryKey: ['supplements'] })
    },
  })
}

export interface SupplementWikiReference {
  page: {
    id: number
    title: string
    is_daily: boolean
    updated_at: string | null
  }
  matches: Array<
    | {
        kind: 'block'
        id: number
        content: string
        children: Array<{ id: number; content: string; position: number }>
      }
    | { kind: 'markdown'; snippet: string }
  >
}

export function useSupplementWikiReferences(supplementId: number | undefined) {
  return useQuery({
    queryKey: ['supplement-wiki-refs', supplementId],
    queryFn: () =>
      api.get<SupplementWikiReference[]>(
        `${API_BASE}/${supplementId}/wiki-references`,
      ),
    enabled: !!supplementId,
  })
}

export interface SupplementNotesMeta {
  title: string
}

/** Returns the wiki-page title backing this supplement's notes.
 * The endpoint lazily creates the underlying wiki_pages row, so by the
 * time we resolve, the regular wiki page hooks can read/write it. */
export function useSupplementNotes(supplementId: number | undefined) {
  return useQuery({
    queryKey: ['supplement-notes-meta', supplementId],
    queryFn: () =>
      api.get<SupplementNotesMeta>(`${API_BASE}/${supplementId}/notes`),
    enabled: !!supplementId,
  })
}

// Helper function to format dose display
export function formatDoseSchedule(supplement: Supplement): string {
  const parts: string[] = []
  if (supplement.morning_dose) {
    parts.push(`AM: ${supplement.morning_dose}`)
  }
  if (supplement.evening_dose) {
    parts.push(`PM: ${supplement.evening_dose}`)
  }
  return parts.join(' · ') || 'No dose specified'
}

// =============================================================================
// RECOMMENDATION HOOKS
// =============================================================================

export function useSupplementRecommendations(opts?: RecommendationFilters) {
  const params = new URLSearchParams()
  if (opts?.category) params.set('category', opts.category)
  if (opts?.minPriority !== undefined) params.set('min_priority', String(opts.minPriority))
  if (opts?.includeDismissed) params.set('include_dismissed', 'true')
  const qs = params.toString()

  return useQuery({
    queryKey: ['supplement-recommendations', opts?.category, opts?.minPriority, opts?.includeDismissed],
    queryFn: () =>
      api.get<{
        recommendations: SupplementRecommendation[]
        total: number
        disclaimer: string
      }>(`${API_BASE}/recommendations${qs ? `?${qs}` : ''}`),
  })
}

export function useRecommendationSummary() {
  return useQuery({
    queryKey: ['supplement-recommendation-summary'],
    queryFn: () =>
      api.get<RecommendationSummary & { disclaimer: string }>(`${API_BASE}/recommendations/summary`),
  })
}

export function useSupplementRecommendation(recId: number) {
  return useQuery({
    queryKey: ['supplement-recommendation', recId],
    queryFn: () =>
      api.get<{
        recommendation: SupplementRecommendation
        disclaimer: string
      }>(`${API_BASE}/recommendations/${recId}`),
    enabled: !!recId,
  })
}

export function useSupplementProducts(ingredient: string) {
  return useQuery({
    queryKey: ['supplement-products', ingredient],
    queryFn: () =>
      api.get<{
        products: SupplementProduct[]
        total: number
      }>(`${API_BASE}/products/search?ingredient=${encodeURIComponent(ingredient)}`),
    enabled: !!ingredient,
  })
}

export function useDismissRecommendation() {
  const queryClient = useQueryClient()

  return useMutation({
    mutationFn: async (recId: number) =>
      api.post(`${API_BASE}/recommendations/${recId}/dismiss`, {}),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['supplement-recommendations'] })
      queryClient.invalidateQueries({ queryKey: ['supplement-recommendation-summary'] })
    },
  })
}

export function useUndismissRecommendation() {
  const queryClient = useQueryClient()

  return useMutation({
    mutationFn: async (recId: number) =>
      api.post(`${API_BASE}/recommendations/${recId}/undismiss`, {}),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['supplement-recommendations'] })
      queryClient.invalidateQueries({ queryKey: ['supplement-recommendation-summary'] })
    },
  })
}

export function useRegenerateRecommendations() {
  const queryClient = useQueryClient()

  return useMutation({
    mutationFn: async () =>
      api.post(`${API_BASE}/recommendations/regenerate`, {}),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['supplement-recommendations'] })
      queryClient.invalidateQueries({ queryKey: ['supplement-recommendation-summary'] })
    },
  })
}
