/**
 * The demo's data (HUD-30): GETs to /api/demo/*, no cookies, cached for the
 * life of the page. The server's answers are static fixtures, so nothing
 * here ever refetches on its own.
 */
import { useQuery } from '@tanstack/react-query'
import { ApiRequestError } from '../lib/api'
import type { BiomarkerTrend, BloodFlag } from '../hooks/useBloodTests'
import { unitsFromPrefs, type Units } from '../lib/units'
import { takePrefetchedDemo } from './prefetch'

export interface DemoProfile {
  display_name: string
  first_name: string
  sex: string
  age_years: number
  height_cm: number
  first_day: string
  last_day: string
  synthetic: boolean
  /** The persona's display units, keyed like the preferences
   *  (`units.body_weight` …), resolved from its made-up address (HUD-425).
   *  Absent from an older server: metric. */
  units?: Record<string, unknown> | null
}

export interface DemoDay {
  date: string
  sleep_hours: number
  sleep_score: number
  readiness: number
  hrv_ms: number
  resting_hr: number
  steps: number
  weight_kg: number | null
  calories: number
  protein_g: number
  carbs_g: number
  fat_g: number
  fiber_g: number
  alcohol_drinks: number
  caffeine_mg: number
  mood: number
}

export interface DemoExercise { name: string; sets: number; reps: number; weight_kg: number }

export interface DemoWorkout {
  workout_no: number
  date: string
  type: 'Strength' | 'Run' | 'Ride'
  title: string
  duration_min: number
  avg_hr: number
  kcal: number
  distance_km: number | null
  pace_per_km: string | null
  elapsed?: string
  exercises: DemoExercise[]
  notes: string | null
}

export interface DemoLabResult {
  canonical_id: string
  name: string
  category: string
  unit: string
  value: number
  range_low: number | null
  range_high: number | null
  flag: BloodFlag
}

export interface DemoLabReport {
  id: number
  test_date: string
  lab_name: string
  biomarker_count: number
  fasting: boolean
  results: DemoLabResult[]
}

export interface DemoPgxGene {
  gene: string
  diplotype: string
  phenotype: string
  activity_score: number | null
  guidance: { drugs: string; text: string; source: string }[]
}

export interface DemoStatin { drugs: string; genes: string[]; text: string; source: string }

export interface DemoJournalPage { date: string; title: string; body: string; mood: number }

export interface DemoAnswer { slug: string; question: string; answer: string; sources: string[] }

async function getDemo<T>(path: string): Promise<T> {
  const r = await (takePrefetchedDemo(path) ?? fetch(path, { credentials: 'omit' }))
  if (!r.ok) {
    const body = await r.json().catch(() => null)
    throw new ApiRequestError(r.status, body?.code ?? null, typeof body?.detail === 'string' ? body.detail : null)
  }
  return r.json() as Promise<T>
}

function useDemo<T>(resource: string, days?: number) {
  const qs = days ? `?days=${days}` : ''
  return useQuery({
    queryKey: ['demo', resource, days ?? null],
    queryFn: () => getDemo<T>(`/api/demo/${resource}${qs}`),
    staleTime: Infinity,
    retry: 1,
  })
}

export const useDemoProfile = () => useDemo<DemoProfile>('profile')
export const useDemoDaily = (days: number) => useDemo<{ days: number; rows: DemoDay[] }>('daily', days)
export const useDemoWorkouts = (days: number) => useDemo<{ days: number; workouts: DemoWorkout[] }>('workouts', days)
export const useDemoTrends = () => useDemo<BiomarkerTrend[]>('blood/trends')
export const useDemoReports = () => useDemo<{ reports: DemoLabReport[]; total: number }>('blood/reports')
export const useDemoPgx = () => useDemo<{ source: string; genes: DemoPgxGene[]; statins: DemoStatin[] }>('pgx')
export const useDemoJournal = () => useDemo<{ pages: DemoJournalPage[] }>('journal')
export const useDemoAnswers = () => useDemo<{ model: string; model_name: string; written: string; answers: DemoAnswer[] }>('answers')

/** The demo person's units (HUD-425). The demo has no preferences of its
 *  own and must never read the viewer's, so this is the persona's, metric
 *  until the profile loads or when it carries none. */
export function useDemoUnits(): Units {
  return unitsFromPrefs(useDemoProfile().data?.units ?? null)
}
