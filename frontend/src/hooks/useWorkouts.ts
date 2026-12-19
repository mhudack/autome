import { keepPreviousData, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { api } from '../lib/api'
import { FRESH_ON_RETURN_MS } from '../lib/queryFreshness'

const API_BASE = '/api/workouts'

export interface WorkoutSummary {
  total_workouts: number
  strong_workouts: number
  oura_workouts: number
  total_sets: number
  unique_exercises: number
  first_workout: string | null
  last_workout: string | null
  total_volume: number
  avg_duration_minutes: number
  total_calories: number
}

export interface PelotonSummary {
  peloton_workout_id: string
  title: string | null
  instructor_name: string | null
  fitness_discipline: string | null
  workout_type: string | null
  is_total_work_personal_record: boolean
  is_outdoor: boolean
  total_work_kj: number | null
  avg_output_watts: number | null
  max_output_watts: number | null
  avg_cadence: number | null
  max_cadence: number | null
  avg_resistance: number | null
  max_resistance: number | null
  avg_speed_kmh: number | null
  max_speed_kmh: number | null
  calories?: number | null
  average_heart_rate?: number | null
  max_heart_rate?: number | null
  leaderboard_rank: number | null
  total_leaderboard_users: number | null
  strive_score: number | null
}

export interface PelotonPerformanceGraph {
  seconds?: number[]
  output?: (number | null)[]
  cadence?: (number | null)[]
  resistance?: (number | null)[]
  heart_rate?: (number | null)[]
  speed_kmh?: (number | null)[]
  hr_zones?: Array<{
    name?: string | null
    slug?: string | null
    min_bpm?: number | null
    max_bpm?: number | null
    duration?: number | null
  }>
}

export interface MatchedHealthKitDetail {
  id: number
  name: string | null
  source_app: string | null
  start_time: string | null
  end_time: string | null
  duration_seconds: number | null
  calories: number | null
  average_heart_rate: number | null
  max_heart_rate: number | null
  hr_sample_count: number
}

export interface MatchedOuraDetail {
  id: string
  day: string | null
  activity: string | null
  start_time: string | null
  end_time: string | null
  duration_seconds: number | null
  calories: number | null
  distance: number | null
  intensity: string | null
  average_heart_rate: number | null
  max_heart_rate: number | null
}

export interface HeartRateSeries {
  source: 'oura' | 'apple_health' | 'peloton'
  samples: Array<{ second: number; bpm: number }>
}

export interface PelotonWorkoutDetail {
  workout: UnifiedWorkout
  peloton: PelotonSummary
  performance_graph: PelotonPerformanceGraph | null
  matched_sources: string[]
  matched_healthkit: MatchedHealthKitDetail | null
  matched_oura: MatchedOuraDetail | null
  heart_rate_series: HeartRateSeries | null
  zone2_range?: { min_bpm: number; max_bpm: number } | null
}

export interface UnifiedWorkout {
  id: string
  // 'healthkit' and 'peloton' have to be here so every `switch` on source
  // handles them explicitly instead of falling through.
  source: 'strong' | 'oura' | 'manual' | 'healthkit' | 'peloton'
  date: string
  // Null on a planned row: it has not started.
  start_time: string | null
  /** Planned rows: the day the workout is planned for. */
  plan_date?: string | null
  // Manual workouts only: the IANA zone the session was performed in, with
  // start_time an absolute instant. The imported sources have no zone.
  timezone?: string | null
  name: string
  duration_seconds: number | null
  activity_type: string | null
  calories: number | null
  distance: number | null
  // Strong/Manual-specific
  exercise_count: number | null
  set_count: number | null
  total_volume: number | null
  // Oura-specific
  intensity: string | null
  average_heart_rate: number | null
  max_heart_rate: number | null
  // Manual-specific
  status: string | null
  /** Finished by the app after six idle hours, not by the person. */
  auto_closed?: boolean
  notes?: string | null
  /** /list only: minutes in zone 2 inside the session; null without heart rate. */
  zone2_minutes?: number | null
  /** Cross-source match provenance when Peloton merged with Apple Health / Oura (HUD-572). */
  matched_sources?: string[] | null
  matched_healthkit_id?: number | null
  matched_oura_id?: string | null
  peloton?: PelotonSummary | null
}

export interface WorkoutSet {
  id: number
  workout_id: number
  exercise_name: string
  set_order: string | null
  weight_kg: number | null
  reps: number | null
  rpe: number | null
  distance_meters: number | null
  duration_seconds: number | null
  notes: string | null
  // Manual workout specific
  set_type?: string
  is_warmup_exercise?: boolean
}

export interface ExerciseGroup {
  name: string
  sets: WorkoutSet[]
  total_volume: number
  max_weight: number | null
  notes?: string | null
}

export interface StrongWorkoutDetail {
  workout: UnifiedWorkout
  sets: WorkoutSet[]
  exercises: ExerciseGroup[]
}

export interface OuraWorkoutDetail {
  workout: UnifiedWorkout
  matched_peloton?: PelotonSummary | null
}

export interface ExerciseStats {
  exercise_name: string
  total_sets: number
  total_reps: number
  max_weight: number | null
  total_volume: number
  first_performed: string
  last_performed: string
  workout_count: number
}

export interface WeeklyStats {
  week: string
  week_start: string
  strong_count: number
  oura_count: number
  total_count: number
  total_minutes: number
  total_volume: number
  total_calories: number
}

export interface DailyStats {
  day: string
  strong_count: number
  oura_count: number
  manual_count: number
  total_count: number
  total_minutes: number
  total_volume: number
  total_calories: number
}

export interface MonthlyStats {
  month: string
  strong_count: number
  oura_count: number
  manual_count: number
  total_count: number
  total_minutes: number
  total_volume: number
  total_sets: number
  total_calories: number
}

export interface ActivityType {
  activity: string
  count: number
}

export function useWorkoutSummary() {
  return useQuery<WorkoutSummary>({
    queryKey: ['workouts', 'summary'],
    queryFn: async () => {
      const res = await fetch(`${API_BASE}/summary`)
      if (!res.ok) throw new Error('Failed to fetch workout summary')
      return res.json()
    },
  })
}

export function workoutsListQueryOptions(
  limit = 50,
  offset = 0,
  source: 'all' | 'strong' | 'oura' | 'manual' | 'healthkit' | 'peloton' = 'all',
  startDate?: string,
  endDate?: string,
  activityType?: string,
  q?: string,
) {
  return {
    queryKey: ['workouts', 'list', limit, offset, source, startDate, endDate, activityType, q] as const,
    queryFn: async (): Promise<UnifiedWorkout[]> => {
      const params = new URLSearchParams({
        limit: String(limit),
        offset: String(offset),
        source,
      })
      if (startDate) params.set('start_date', startDate)
      if (endDate) params.set('end_date', endDate)
      if (activityType) params.set('activity_type', activityType)
      if (q) params.set('q', q)
      const res = await fetch(`${API_BASE}/list?${params}`)
      if (!res.ok) throw new Error('Failed to fetch workouts')
      return res.json()
    },
  }
}

export function useWorkouts(
  limit = 50,
  offset = 0,
  source: 'all' | 'strong' | 'oura' | 'manual' | 'healthkit' | 'peloton' = 'all',
  startDate?: string,
  endDate?: string,
  activityType?: string,
  /** Free text over the session's name, its activity, and — for a strength
   *  session — the exercises inside it. Server-side, because "the day I
   *  squatted" cannot be answered from a list of workout names. */
  q?: string,
  enabled = true,
  /** Keep previous page/filter rows visible during refetches (opt-in so day-scoped
   *  callers like DayWorkouts don't mistake another day's cached rows for empty). */
  keepPrevious = false,
) {
  return useQuery<UnifiedWorkout[]>({
    ...workoutsListQueryOptions(limit, offset, source, startDate, endDate, activityType, q),
    enabled,
    placeholderData: keepPrevious ? keepPreviousData : undefined,
  })
}

export function useWorkoutCount(
  source: 'all' | 'strong' | 'oura' = 'all',
  startDate?: string,
  endDate?: string
) {
  return useQuery<{ count: number }>({
    queryKey: ['workouts', 'count', source, startDate, endDate],
    queryFn: async () => {
      const params = new URLSearchParams({ source })
      if (startDate) params.set('start_date', startDate)
      if (endDate) params.set('end_date', endDate)
      const res = await fetch(`${API_BASE}/count?${params}`)
      if (!res.ok) throw new Error('Failed to fetch workout count')
      return res.json()
    },
  })
}

export function useStrongWorkoutDetail(workoutId: number | null) {
  return useQuery<StrongWorkoutDetail>({
    queryKey: ['workouts', 'detail', 'strong', workoutId],
    queryFn: async () => {
      const res = await fetch(`${API_BASE}/detail/strong/${workoutId}`)
      if (!res.ok) throw new Error('Failed to fetch workout detail')
      return res.json()
    },
    enabled: workoutId !== null,
  })
}

export function useOuraWorkoutDetail(workoutId: string | null) {
  return useQuery<OuraWorkoutDetail>({
    queryKey: ['workouts', 'detail', 'oura', workoutId],
    queryFn: async () => {
      const res = await fetch(`${API_BASE}/detail/oura/${workoutId}`)
      if (!res.ok) throw new Error('Failed to fetch workout detail')
      return res.json()
    },
    enabled: workoutId !== null,
  })
}

export function usePelotonWorkoutDetail(pelotonWorkoutId: string | null) {
  return useQuery<PelotonWorkoutDetail>({
    queryKey: ['workouts', 'detail', 'peloton', pelotonWorkoutId],
    queryFn: async () => {
      const res = await fetch(`${API_BASE}/detail/peloton/${encodeURIComponent(pelotonWorkoutId!)}`, {
        credentials: 'include',
      })
      if (!res.ok) throw new Error('Failed to fetch Peloton workout detail')
      return res.json()
    },
    enabled: pelotonWorkoutId !== null,
  })
}

export interface OuraWalkingSession {
  id: number
  day: string
  start_datetime: string | null
  end_datetime: string | null
  duration: number | null
  calories: number | null
  distance: number | null
  average_heart_rate: number | null
  max_heart_rate: number | null
  intensity: string | null
}

export interface OuraWalkingDay {
  day: string
  totals: { sessions: number; duration_seconds: number; calories: number; distance: number }
  sessions: OuraWalkingSession[]
}

// Aggregated view behind a consolidated "Walking" list entry (#58).
export function useOuraWalkingDay(day: string | null) {
  return useQuery<OuraWalkingDay>({
    queryKey: ['workouts', 'oura-walking', day],
    queryFn: async () => {
      const res = await fetch(`${API_BASE}/oura-walking/${day}`)
      if (!res.ok) throw new Error('Failed to fetch walking day')
      return res.json()
    },
    enabled: day !== null,
  })
}

export function useActivityTypes() {
  return useQuery<ActivityType[]>({
    queryKey: ['workouts', 'activity-types'],
    queryFn: async () => {
      const res = await fetch(`${API_BASE}/activity-types`)
      if (!res.ok) throw new Error('Failed to fetch activity types')
      return res.json()
    },
  })
}

export function useExercises(search?: string, limit = 100) {
  return useQuery<ExerciseStats[]>({
    queryKey: ['workouts', 'exercises', search, limit],
    queryFn: async () => {
      const params = new URLSearchParams({ limit: String(limit) })
      if (search) params.set('search', search)
      const res = await fetch(`${API_BASE}/exercises?${params}`)
      if (!res.ok) throw new Error('Failed to fetch exercises')
      return res.json()
    },
  })
}

export function useExerciseHistory(exerciseName: string, limit = 50) {
  return useQuery<{ exercise_name: string; history: Array<{
    workout_id: number
    date: string
    workout_name: string
    sets_summary: string
    max_weight: number | null
    volume: number
    set_count: number
  }>; total_workouts: number }>({
    queryKey: ['workouts', 'exercise-history', exerciseName, limit],
    queryFn: async () => {
      const res = await fetch(`${API_BASE}/exercise/${encodeURIComponent(exerciseName)}/history?limit=${limit}`)
      if (!res.ok) throw new Error('Failed to fetch exercise history')
      return res.json()
    },
    enabled: !!exerciseName,
  })
}

export function useExerciseBacklinks(exerciseName: string, limit = 50) {
  return useQuery<{
    exercise_name: string
    backlinks: Array<{ page_title: string; block_id: number; content: string }>
  }>({
    queryKey: ['workouts', 'exercise-backlinks', exerciseName, limit],
    queryFn: async () => {
      const res = await fetch(`${API_BASE}/exercise/${encodeURIComponent(exerciseName)}/backlinks?limit=${limit}`)
      if (!res.ok) throw new Error('Failed to fetch exercise backlinks')
      return res.json()
    },
    enabled: !!exerciseName,
  })
}

export function useExerciseProgress(exerciseName: string) {
  return useQuery<{ exercise_name: string; data: Array<{
    workout_id: number
    date: string
    max_weight: number | null
    volume: number
    max_reps: number | null
    // What was written about this lift that day — the workout's own note,
    // a per-exercise note, or a note on one of its sets.
    notes: Array<{ kind: 'workout' | 'exercise' | 'set'; text: string }>
  }> }>({
    queryKey: ['workouts', 'exercise-progress', exerciseName],
    queryFn: async () => {
      const res = await fetch(`${API_BASE}/exercise/${encodeURIComponent(exerciseName)}/progress`)
      if (!res.ok) throw new Error('Failed to fetch exercise progress')
      return res.json()
    },
    enabled: !!exerciseName,
  })
}

export function useRecentWorkouts(days = 30) {
  return useQuery<{ workouts: UnifiedWorkout[]; count: number; days: number }>({
    queryKey: ['workouts', 'recent', days],
    queryFn: async () => {
      const res = await fetch(`${API_BASE}/recent?days=${days}`)
      if (!res.ok) throw new Error('Failed to fetch recent workouts')
      return res.json()
    },
  })
}

export function useDailyStats(days = 90, enabled = true) {
  return useQuery<DailyStats[]>({
    queryKey: ['workouts', 'daily-stats', days],
    queryFn: async () => {
      const res = await fetch(`${API_BASE}/stats/daily?days=${days}`)
      if (!res.ok) throw new Error('Failed to fetch daily stats')
      return res.json()
    },
    enabled,
  })
}

export function useWeeklyStats(weeks = 12, enabled = true) {
  return useQuery<WeeklyStats[]>({
    queryKey: ['workouts', 'weekly-stats', weeks],
    queryFn: async () => {
      const res = await fetch(`${API_BASE}/stats/weekly?weeks=${weeks}`)
      if (!res.ok) throw new Error('Failed to fetch weekly stats')
      return res.json()
    },
    enabled,
  })
}

export function useMonthlyStats(months = 12, enabled = true) {
  return useQuery<MonthlyStats[]>({
    queryKey: ['workouts', 'monthly-stats', months],
    queryFn: async () => {
      const res = await fetch(`${API_BASE}/stats/monthly?months=${months}`)
      if (!res.ok) throw new Error('Failed to fetch monthly stats')
      return res.json()
    },
    enabled,
  })
}

export interface ManualWorkoutSet {
  id: number
  workout_id: number
  exercise_name: string
  set_order: number
  set_type: string
  weight_kg: number | null
  reps: number | null
  rpe: number | null
  distance_meters: number | null
  duration_seconds: number | null
  notes: string | null
  completed_at: string | null
  is_warmup_exercise: boolean
}

export interface ManualWorkoutDetail {
  id: number
  name: string
  start_time: string | null
  end_time: string | null
  timezone?: string | null
  duration_seconds: number | null
  notes: string | null
  status: string
  auto_closed?: boolean
  sets: ManualWorkoutSet[]
  exercise_count: number
  set_count: number
  total_volume: number
  calories: number | null
  // Where it came from. This sheet renders imported cardio as well as lifts
  // now, and the two want different stats.
  source?: 'manual' | 'healthkit'
  source_app?: string | null
  activity_type?: string | null
  average_heart_rate?: number | null
  max_heart_rate?: number | null
  // Per-exercise notes, keyed by exercise name. The endpoint has always
  // returned these; nothing typed or rendered them.
  exercise_notes?: Record<string, string>
  plan_date?: string | null
  has_plan?: boolean
}

export function useManualWorkoutDetail(workoutId: number | null) {
  return useQuery<ManualWorkoutDetail>({
    queryKey: ['workouts', 'detail', 'manual', workoutId],
    queryFn: async () => {
      const res = await fetch(`${API_BASE}/log/${workoutId}`, { credentials: 'include' })
      if (!res.ok) throw new Error('Failed to fetch manual workout detail')
      return res.json()
    },
    enabled: workoutId !== null,
  })
}

export type MuscleId =
  | 'chest'
  | 'shoulders'
  | 'biceps'
  | 'forearms'
  | 'abs'
  | 'obliques'
  | 'quads'
  | 'calves'
  | 'traps'
  | 'upper_back'
  | 'lats'
  | 'triceps'
  | 'lower_back'
  | 'glutes'
  | 'hamstrings'

export type MuscleSide = 'front' | 'back' | 'both'
export type MuscleIntensityLevel = 'none' | 'light' | 'moderate' | 'high' | 'peak'
export type AnatomyFigure = 'male' | 'female'

export interface MuscleExerciseContribution {
  name: string
  sets: number
  role: 'primary' | 'secondary' | 'cardio'
  volume_kg: number
  cardio_minutes: number
  last_date: string
}

export interface MuscleRegionStats {
  id: MuscleId
  label: string
  side: MuscleSide
  effective_sets: number
  direct_sets: number
  secondary_sets: number
  volume_kg: number
  sessions: number
  cardio_sessions: number
  cardio_minutes: number
  last_worked: string | null
  days_since: number | null
  intensity: number
  level: MuscleIntensityLevel
  exercises: MuscleExerciseContribution[]
}

export interface MuscleHeatmapWindow {
  days: 7 | 14
  start_date: string
  end_date: string
  workout_count: number
  strength_workout_count: number
  cardio_workout_count: number
  total_sets: number
  muscles_worked: number
  muscles_total: number
  muscles: MuscleRegionStats[]
}

export interface MuscleHeatmapResponse {
  as_of: string
  anatomy: AnatomyFigure
  anatomy_source: 'profile' | 'default'
  windows: {
    '7': MuscleHeatmapWindow
    '14': MuscleHeatmapWindow
  }
}

export function useMuscleHeatmap(enabled = true) {
  return useQuery<MuscleHeatmapResponse>({
    queryKey: ['workouts', 'muscle-heatmap'],
    queryFn: () => api.get<MuscleHeatmapResponse>(`${API_BASE}/muscle-heatmap`),
    staleTime: FRESH_ON_RETURN_MS,
    enabled,
  })
}

export interface FitnessBriefCoverage {
  workouts_90d: number
  strength_sessions_90d: number
  muscles_worked_14d: number
  body_comp_points_90d: number
  dexa_scans: number
  nutrition_days_30d: number
  cardio_weeks_12w: number
  recovery_days_14d: number
  has_any_data: boolean
}

export interface FitnessBriefHighlight {
  category: string
  headline: string
  detail: string
}

export interface FitnessBriefCitation {
  label: string
  url: string
  kind?: 'workouts' | 'strength' | 'muscles' | 'cardio' | 'body' | 'nutrition' | 'recovery' | string
}

export interface FitnessBriefExplanation {
  id: string
  category?: string
  title: string
  summary: string
  paragraphs: string[]
  metrics?: { label: string; value: string; note?: string }[]
  what_to_do?: string
  link?: { label: string; url: string }
}

export interface FitnessInsightsBrief {
  id?: number | null
  engine: 'agy' | 'anthropic' | 'gemini' | 'fallback' | string
  model?: string | null
  title: string
  summary_md: string
  highlights: FitnessBriefHighlight[]
  explanations: FitnessBriefExplanation[]
  citations: FitnessBriefCitation[]
  coverage: FitnessBriefCoverage
  inputs_hash?: string | null
  status: 'ready' | 'generating' | 'error' | string
  error?: string | null
  generated_at?: string | null
}

export interface FitnessInsightsBriefResponse {
  brief: FitnessInsightsBrief | null
  status: 'ready' | 'generating' | 'error' | 'none' | string
  error?: string | null
  stale: boolean
  agy_available: boolean
  can_generate: boolean
  coverage: FitnessBriefCoverage
}

export const FITNESS_INSIGHTS_BRIEF_QUERY_KEY = ['workouts', 'insights-brief'] as const

export async function fetchFitnessInsightsBrief(): Promise<FitnessInsightsBriefResponse> {
  const res = await fetch(`${API_BASE}/insights-brief`, { credentials: 'include' })
  if (!res.ok) throw new Error(`fitness insights brief ${res.status}`)
  return res.json()
}

export async function triggerFitnessInsightsBriefGenerate(): Promise<FitnessInsightsBriefResponse> {
  const res = await fetch(`${API_BASE}/insights-brief/generate`, {
    method: 'POST',
    credentials: 'include',
    headers: { 'X-Requested-With': 'fetch' },
  })
  if (!res.ok) {
    let detail = `http_${res.status}`
    try {
      const body = await res.json()
      if (body && typeof body.detail === 'string' && body.detail.trim()) {
        detail = body.detail.trim()
      }
    } catch {
      /* ignore non-JSON body */
    }
    throw new Error(detail)
  }
  return res.json()
}

export function useFitnessInsightsBrief(enabled = true) {
  return useQuery<FitnessInsightsBriefResponse>({
    queryKey: FITNESS_INSIGHTS_BRIEF_QUERY_KEY,
    queryFn: fetchFitnessInsightsBrief,
    refetchInterval: (q) => (q.state.data?.status === 'generating' ? 3000 : false),
    staleTime: 60_000,
    enabled,
  })
}

export function useGenerateFitnessInsightsBrief() {
  const qc = useQueryClient()
  return useMutation<FitnessInsightsBriefResponse, Error, void>({
    mutationFn: triggerFitnessInsightsBriefGenerate,
    onSuccess: (data) => {
      qc.setQueryData(FITNESS_INSIGHTS_BRIEF_QUERY_KEY, data)
    },
  })
}

export interface DailyTonnage {
  start_date: string
  end_date: string
  /** Dense: 0 on a day without lifting. Counted as /home's weekly tonnage. */
  daily: { date: string; tonnage_kg: number }[]
}

/** Strength tonnage per local day, for the Body comp chart (HUD-560). */
export function useDailyTonnage(days = 365) {
  return useQuery<DailyTonnage>({
    queryKey: ['workouts', 'tonnage-daily', days],
    queryFn: async () => {
      const res = await fetch(`${API_BASE}/tonnage/daily?days=${days}`)
      if (!res.ok) throw new Error('Failed to fetch daily tonnage')
      return res.json()
    },
  })
}
