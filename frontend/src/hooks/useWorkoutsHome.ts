import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { api } from '../lib/api'
import { FRESH_ON_RETURN_MS } from '../lib/queryFreshness'
import type { UnifiedWorkout } from './useWorkouts'

/**
 * The dashboard's workouts card (HUD-135): one request for the whole card,
 * an estimate that reads a free-text description, and a save that writes one
 * completed manual workout.
 *
 * Shapes are docs/plans/hud-135-api.md. Every field is typed as possibly
 * null: the endpoint is widget-safe ("add fields, never rename"), and the
 * card renders what is there and says nothing about what isn't.
 */

const HOME_URL = '/api/workouts/home'
const ESTIMATE_URL = '/api/workouts/estimate'
const SAVE_URL = '/api/workouts/save'

export type WorkoutSource = UnifiedWorkout['source']

export interface HomeSession {
  /** A string: an Oura id is text. */
  id: string
  source: WorkoutSource
  name: string | null
  minutes: number | null
  hard_sets: number | null
  activity_type?: string | null
  start_time?: string | null
}

/** One ISO week of the card's bands (docs/plans/hud-141-api.md). */
export interface HomeWeek {
  /** The week's Monday, YYYY-MM-DD. */
  week_start: string
  /** Null for every week when zone 2 couldn't be read. 0 includes having no
   *  heart-rate source at all. */
  zone2_minutes?: number | null
  zone2_goal_met?: boolean | null
  strength_sessions?: number | null
  /** Null with no strength session, or sessions with no counting set (an
   *  Oura-only session). 0 for sets logged at bodyweight. */
  tonnage_kg?: number | null
  /** Hard sets in the week's strength sessions. Not sent yet; the tooltip
   *  adds the count and tells timed-only weeks apart once it is. */
  hard_sets?: number | null
}

export interface WorkoutsHome {
  today?: {
    date?: string | null
    sessions?: HomeSession[] | null
    minutes?: number | null
    hard_sets?: number | null
  } | null
  week?: {
    sessions?: number | null
    hard_sets?: number | null
    avg_sessions_8w?: number | null
    avg_hard_sets_8w?: number | null
    week_start?: string | null
  } | null
  last_strength?: {
    id: string
    source: WorkoutSource
    name: string | null
    date: string | null
    days_ago: number | null
  } | null
  /** At most 2, the /list row plus `hard_sets`. */
  recent?: (UnifiedWorkout & { hard_sets?: number | null })[] | null
  /** 12 ISO weeks, oldest first, the current week last (HUD-141). */
  weeks?: HomeWeek[] | null
  zone2_goal_minutes?: number | null
  zone2_range?: { min_bpm?: number | null; max_bpm?: number | null } | null
  active?: {
    id: number
    name: string | null
    start_time: string | null
    exercise_count?: number | null
    set_count?: number | null
  } | null
  /** Today's planned workouts (HUD-355). Never past or future days. */
  planned_today?: { id: number; name: string | null; exercise_count: number | null; set_count: number | null }[] | null
  has_any?: boolean | null
  oura_connected?: boolean | null
  peloton_connected?: boolean | null
}

export function useWorkoutsHome() {
  return useQuery<WorkoutsHome>({
    queryKey: ['workouts', 'home'],
    queryFn: () => api.get<WorkoutsHome>(HOME_URL),
    staleTime: FRESH_ON_RETURN_MS,
  })
}

// ---- Estimate ------------------------------------------------------------

export interface EstimatedSet {
  weight_kg?: number | null
  reps?: number | null
  rpe?: number | null
  distance_meters?: number | null
  duration_seconds?: number | null
  set_type?: string | null
}

export interface EstimatedExercise {
  exercise_name: string
  sets?: EstimatedSet[] | null
}

/** What the model read from the description, after the server's schema. It is
 *  model output: the card renders it as text and nothing else (S4). */
export interface WorkoutEstimate {
  /** A fresh idempotency key for this preview, sent back with the save (S8). */
  key?: string | null
  name?: string | null
  activity_type?: string | null
  timezone?: string | null
  date?: string | null
  start_time?: string | null
  duration_minutes?: number | null
  exercises?: EstimatedExercise[] | null
}

export function useEstimateWorkout() {
  return useMutation({
    // No analytics event (S10): PostHog people are keyed by email here.
    mutationFn: (text: string) => api.post<WorkoutEstimate>(ESTIMATE_URL, { text }),
  })
}

// ---- Save ----------------------------------------------------------------

export interface SaveWorkoutBody {
  /** Fresh per preview or per open Quick add form (S8). A second save with
   *  the same key returns the first workout rather than writing another. */
  key: string
  name: string
  date: string
  start_time?: string | null
  duration_minutes?: number | null
  activity_type?: string | null
  /** Omitted, the X-Time-Zone header every request carries decides. */
  timezone?: string | null
  exercises?: EstimatedExercise[] | null
}

export interface SavedWorkout {
  id: number
  /** False when the key had already saved this workout. */
  created?: boolean
}

export function useSaveWorkout() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (body: SaveWorkoutBody) =>
      api.post<SavedWorkout>(SAVE_URL, body),
    // Every workouts query: the card, the list, the stats, the active session.
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ['workouts'] }),
  })
}

/** A new idempotency key. randomUUID needs a secure context, which both
 *  HTTPS origins and capacitor://localhost are; the fallback is for a
 *  dev server reached over plain http on the LAN. */
export function newIdempotencyKey(): string {
  try {
    if (typeof crypto !== 'undefined' && 'randomUUID' in crypto) return crypto.randomUUID()
  } catch { /* fall through */ }
  const bytes = new Uint8Array(16)
  crypto.getRandomValues(bytes)
  return Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('')
}
