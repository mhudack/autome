import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { api } from '../lib/api'

/**
 * Food-log exports (HUD-27): MyFitnessPal, Cronometer, MacroFactor.
 * backend/routers/food_import.py. Every refusal is a fixed string from
 * nutrition/errors.py; nothing parsed is kept before Import.
 */

export interface FoodVendor { vendor: string; label: string; verified: boolean; available: boolean }

export interface FoodConflict {
  date: string
  existing_kcal: number
  file_kcal: number
  /** 'fulldna' (logged here) or another app's vendor key. */
  existing_sources?: string[]
}

export interface FoodPreview {
  vendor: string
  vendor_label: string
  container?: string | null
  granularity: string[]
  granularity_label: string[]
  date_from: string | null
  date_to: string | null
  days: number
  rows: number
  skipped?: Record<string, number>
  energy_unit: string
  /** 'header', 'ratio' or 'default' (too few macro rows to tell: a guess).
   *  Not sent yet; see the kcal/kJ question in FoodImport. */
  energy_unit_source?: string | null
  /** The file's median day in kcal as read. Not sent yet. */
  median_day_kcal?: number | null
  conflicts: FoodConflict[]
  conflicts_message: string | null
}

export interface FoodResult {
  date_from: string | null
  date_to: string | null
  days_imported: number
  days_skipped_conflict: number
  rows_stored: number
  skipped?: Record<string, number>
}

export interface FoodJob {
  job_id: string
  status: 'reading' | 'preview' | 'importing' | 'done' | 'failed' | 'cancelled' | 'deleted'
  import_id?: number | null
  vendor?: string | null
  vendor_label?: string | null
  preview?: FoodPreview
  result?: FoodResult
  error?: { code: string; message: string }
  message?: string
}

export interface FoodUploadAnswer {
  job_id: string | null
  status: string
  duplicate: boolean
  import_id?: number
  message?: string
}

export interface FoodImportRow {
  id: number
  vendor: string
  vendor_label: string
  container?: string | null
  date_from: string | null
  date_to: string | null
  days_imported: number
  days_skipped_conflict: number
  rows_stored: number
  skipped?: Record<string, number>
  imported_at: string | null
}

export function useFoodVendors() {
  return useQuery({
    queryKey: ['food-import', 'vendors'],
    queryFn: () => api.get<{ vendors: FoodVendor[] }>('/api/food/import/vendors'),
    staleTime: 5 * 60_000,
    retry: false,
  })
}

export function useFoodImports() {
  return useQuery({
    queryKey: ['food-import', 'list'],
    queryFn: () => api.get<{ imports: FoodImportRow[] }>('/api/food/imports'),
    retry: false,
  })
}

const LIVE = new Set(['reading', 'preview', 'importing'])

/** One job, polled every 1.5 s while it is reading or importing. */
export function useFoodJob(jobId: string | null) {
  return useQuery({
    queryKey: ['food-import', 'job', jobId],
    queryFn: () => api.get<FoodJob>(`/api/food/import/${jobId}`),
    enabled: !!jobId,
    refetchInterval: (q) => {
      const s = q.state.data?.status
      return s === 'reading' || s === 'importing' ? 1500 : false
    },
  })
}

export function isLiveFoodJob(j: FoodJob | undefined): boolean {
  return !!j && LIVE.has(j.status)
}

export function useDeleteFoodImport() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (id: number) => api.delete<{ status: string; rows_deleted?: number; days_deleted?: number }>(`/api/food/imports/${id}`),
    onSuccess: () => invalidateFood(qc),
  })
}

export function invalidateFood(qc: ReturnType<typeof useQueryClient>) {
  qc.invalidateQueries({ queryKey: ['food-import', 'list'] })
  // An import touches many days, so every food query by prefix (the keys
  // invalidateFoodDay names one day at a time), and first run's status.
  for (const k of ['food-log', 'daily-nutrition', 'caffeine', 'alcohol', 'energy-balance',
    'weekly-nutrition', 'calorie-balance', 'onboarding']) {
    qc.invalidateQueries({ queryKey: [k] })
  }
}
