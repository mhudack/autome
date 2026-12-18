import { useQuery } from '@tanstack/react-query'
import type { PrsResponse } from '../types'

async function fetchJson<T>(url: string): Promise<T> {
  const res = await fetch(url, { credentials: 'include' })
  if (!res.ok) throw new Error(`API error: ${res.status}`)
  return res.json()
}

export interface MuscleBalanceRow {
  key: 'push' | 'pull' | 'quads' | 'posterior' | 'core'
  label: string
  weekly_sets: number
  total_sets_28d: number
  target_low: number
  target_high: number
  status: 'ok' | 'low' | 'high' | 'none'
  top_exercises: string[]
}

export interface LiftPoint {
  date: string
  e1rm_kg: number
  max_weight_kg: number
  max_reps: number
  volume_kg: number
  top_set_weight_kg: number
  top_set_reps: number
  variation?: string
}

export interface BriefLift {
  exercise_name: string
  display_name: string
  pattern: string
  role: string
  current_e1rm_kg: number
  prev_90d_e1rm_kg: number | null
  pr_e1rm_kg: number
  is_pr: boolean
  delta_90d_pct: number | null
  sessions_90d: number
  total_sessions: number
  plateau: boolean
  last_date: string
  points: LiftPoint[]
  variations?: string[]
}

export interface StrengthIndex {
  delta_90d_pct: number | null
  improving_count: number
  declining_count: number
  tracked_count: number
  series: { date: string; value: number }[]
}

export interface CardioZonesSummary {
  available: boolean
  vigorous_threshold_bpm: number
  peak_threshold_bpm: number
  vigorous_minutes_28d: number | null
  peak_minutes_28d: number | null
  days_since_vigorous: number | null
  weeks: {
    week_start: string
    vigorous_minutes: number | null
    peak_minutes: number | null
  }[]
}

export interface Vo2MaxPoint {
  date: string
  value: number
  method: string
  source: 'oura' | 'apple_health' | 'lab'
}

export interface FitnessBriefResponse {
  as_of: string
  profile: {
    age_years: number | null
    sex: string | null
  }
  strength_index: StrengthIndex
  lifts: BriefLift[]
  muscle_balance: MuscleBalanceRow[]
  vo2_max?: Vo2MaxPoint[]
  cardio_zones: CardioZonesSummary
}

export interface PhenoAgeBrief {
  available: boolean
  phenoage?: number | null
  chronological_age?: number | null
  delta?: number | null
  as_of_date?: string | null
  creatinine_artifact?: boolean
  cardiovascular_age?: {
    value: number
    as_of_date: string
    source: string | null
  } | null
  history?: { as_of_date: string; phenoage: number; chronological_age: number; delta: number }[]
}

export interface OuraWidgetPayload {
  day?: string | null
  sleep_score?: number | null
  readiness_score?: number | null
  resting_heart_rate?: number | null
  hrv?: number | null
}

export function useFitnessBrief() {
  return useQuery<FitnessBriefResponse>({
    queryKey: ['workouts', 'fitness-brief'],
    queryFn: () => fetchJson<FitnessBriefResponse>('/api/workouts/fitness-brief'),
  })
}

export function usePhenoAgeBrief() {
  return useQuery<PhenoAgeBrief>({
    queryKey: ['phenoage'],
    queryFn: () => fetchJson<PhenoAgeBrief>('/api/health/phenoage'),
    retry: false,
    staleTime: 5 * 60_000,
  })
}

export function useOuraWidgetBrief() {
  return useQuery<OuraWidgetPayload>({
    queryKey: ['oura-widget'],
    queryFn: () => fetchJson<OuraWidgetPayload>('/api/oura/widget'),
    retry: false,
    staleTime: 2 * 60_000,
  })
}

export function usePrsAllBrief() {
  return useQuery<PrsResponse>({
    queryKey: ['genome', 'prs', 'all'],
    queryFn: () => fetchJson<PrsResponse>('/api/genome/prs?panel=all'),
    retry: false,
    staleTime: 10 * 60_000,
  })
}
