import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { deviceTimeZone } from '../lib/datetime'
import { FRESH_ON_RETURN_MS } from '../lib/queryFreshness'
import type { WorkoutsHome } from './useWorkoutsHome'

const API_BASE = '/api/workouts'

// Types for exercise library
export interface ExerciseLibraryItem {
  id: number
  name: string
  category: string
  muscle_group: string | null
  equipment: string | null
  is_compound: boolean
  is_custom: boolean
  is_time_based: boolean
}

// Types for workout templates
export interface WorkoutTemplateExercise {
  exercise_name: string
  sets: number
  default_weight: number | null
  default_reps: number | null
}

export interface WorkoutTemplate {
  id: number
  name: string
  exercises: WorkoutTemplateExercise[]
  is_default: boolean
  created_at: string
}

// Types for manual workout logging
export interface ManualSet {
  id: number
  workout_id: number
  exercise_name: string
  set_order: number
  set_type: 'warmup' | 'working' | 'drop' | 'failure'
  weight_kg: number | null
  reps: number | null
  rpe: number | null
  distance_meters: number | null
  duration_seconds: number | null
  notes: string | null
  completed_at: string | null
  is_warmup_exercise: boolean
  band_level: number | null
  // The plan's numbers (HUD-355); null on a set that was never planned.
  target_weight_kg?: number | null
  target_reps?: number | null
  target_rpe?: number | null
  target_duration_seconds?: number | null
  target_distance_meters?: number | null
}

export interface ManualWorkout {
  id: number
  name: string
  // Absolute instants (ISO-8601 UTC). `timezone` is the IANA zone the
  // session was performed in — render wall-clock times in that, not the
  // device's, so a workout done abroad still reads at the hour you did it.
  // Null while status is 'planned': it has not started.
  start_time: string | null
  end_time: string | null
  timezone: string
  duration_seconds: number | null
  notes: string | null
  status: 'planned' | 'in_progress' | 'completed'
  sets: ManualSet[]
  exercise_count: number
  set_count: number
  total_volume: number
  calories: number | null
  exercise_notes: Record<string, string>
  /** The day a planned workout is for (YYYY-MM-DD). */
  plan_date?: string | null
  /** True for any workout that came from a plan: its sets get checkboxes. */
  has_plan?: boolean
  plan_json?: unknown
}

export interface PreviousSetsData {
  exercise_name: string
  // Working sets from the most recent previous session, in execution order.
  recent_sets: Array<{
    date: string
    weight_kg: number | null
    reps: number | null
    rpe: number | null
    duration_seconds?: number | null
  }>
  previous_session_date: string | null
  pr_weight: number | null
  pr_reps: number | null
}

// ============= Exercise Library Hooks =============

export function useExerciseLibrary(search?: string, category?: string, equipment?: string) {
  return useQuery<ExerciseLibraryItem[]>({
    queryKey: ['exercises', 'library', search, category, equipment],
    queryFn: async () => {
      const params = new URLSearchParams()
      if (search) params.set('search', search)
      if (category) params.set('category', category)
      if (equipment) params.set('equipment', equipment)
      const res = await fetch(`${API_BASE}/exercises/library?${params}`, { credentials: 'include' })
      if (!res.ok) throw new Error('Failed to fetch exercises')
      return res.json()
    },
  })
}

export function useExerciseCategories() {
  return useQuery<string[]>({
    queryKey: ['exercises', 'categories'],
    queryFn: async () => {
      const res = await fetch(`${API_BASE}/exercises/library/categories`, { credentials: 'include' })
      if (!res.ok) throw new Error('Failed to fetch categories')
      return res.json()
    },
  })
}

export function useEquipmentTypes() {
  return useQuery<string[]>({
    queryKey: ['exercises', 'equipment'],
    queryFn: async () => {
      const res = await fetch(`${API_BASE}/exercises/library/equipment`, { credentials: 'include' })
      if (!res.ok) throw new Error('Failed to fetch equipment')
      return res.json()
    },
  })
}

/** The server refused a new exercise because it resembles one already known. */
export class SimilarExerciseError extends Error {
  suggestion: string
  constructor(suggestion: string) {
    super(`Did you mean ${suggestion}?`)
    this.suggestion = suggestion
  }
}

export function useAddCustomExercise() {
  const queryClient = useQueryClient()

  return useMutation({
    mutationFn: async (exercise: {
      name: string
      category: string
      muscle_group?: string
      equipment?: string
      is_compound?: boolean
      is_time_based?: boolean
      confirm_new?: boolean
    }) => {
      const res = await fetch(`${API_BASE}/exercises/library`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        credentials: 'include',
        body: JSON.stringify(exercise),
      })
      if (res.status === 409) {
        const body = await res.json().catch(() => null)
        if (body?.detail?.suggestion) throw new SimilarExerciseError(body.detail.suggestion)
        if (body?.detail?.code === 'name_taken') throw new Error('That name is already in use. Pick another.')
      }
      if (res.status === 422) {
        const body = await res.json().catch(() => null)
        if (typeof body?.detail === 'string') throw new Error(body.detail)
      }
      if (!res.ok) throw new Error('Failed to add exercise')
      return res.json()
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['exercises', 'library'] })
    },
  })
}

// ============= Workout Template Hooks =============

export function useWorkoutTemplates() {
  return useQuery<WorkoutTemplate[]>({
    queryKey: ['workouts', 'templates'],
    queryFn: async () => {
      const res = await fetch(`${API_BASE}/templates`, { credentials: 'include' })
      if (!res.ok) throw new Error('Failed to fetch templates')
      return res.json()
    },
  })
}

export function useCreateTemplate() {
  const queryClient = useQueryClient()

  return useMutation({
    mutationFn: async (template: { name: string; exercises: WorkoutTemplateExercise[] }) => {
      const res = await fetch(`${API_BASE}/templates`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        credentials: 'include',
        body: JSON.stringify(template),
      })
      if (!res.ok) throw new Error('Failed to create template')
      return res.json()
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['workouts', 'templates'] })
    },
  })
}

export function useDeleteTemplate() {
  const queryClient = useQueryClient()

  return useMutation({
    mutationFn: async (templateId: number) => {
      const res = await fetch(`${API_BASE}/templates/${templateId}`, {
        method: 'DELETE',
        credentials: 'include',
      })
      if (!res.ok) throw new Error('Failed to delete template')
      return res.json()
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['workouts', 'templates'] })
    },
  })
}

// ============= Manual Workout Hooks =============

/** The workout in progress, if any. `poll` refetches every 30 seconds and is
 *  for the open logger only (HUD-406): it catches sets Claude adds over MCP,
 *  and the logger also refetches on every return to the foreground. Other
 *  screens read it once and on focus, like any other query. */
export function useActiveWorkout({ poll = false }: { poll?: boolean } = {}) {
  return useQuery<ManualWorkout | null>({
    queryKey: ['workouts', 'active'],
    queryFn: async () => {
      const res = await fetch(`${API_BASE}/log/active`, { credentials: 'include' })
      if (!res.ok) throw new Error('Failed to fetch active workout')
      return res.json()
    },
    staleTime: FRESH_ON_RETURN_MS,
    refetchInterval: poll ? 30_000 : false,
  })
}

export function useManualWorkout(workoutId: number | null) {
  return useQuery<ManualWorkout>({
    queryKey: ['workouts', 'manual', workoutId],
    queryFn: async () => {
      const res = await fetch(`${API_BASE}/log/${workoutId}`, { credentials: 'include' })
      if (!res.ok) throw new Error('Failed to fetch workout')
      return res.json()
    },
    enabled: workoutId !== null,
  })
}

function patchHomeActive(
  queryClient: ReturnType<typeof useQueryClient>,
  workout: ManualWorkout | null,
) {
  queryClient.setQueryData<WorkoutsHome | undefined>(['workouts', 'home'], (prev) => {
    if (!prev) return prev
    return {
      ...prev,
      active: workout
        ? {
            id: workout.id,
            name: workout.name,
            start_time: workout.start_time,
            exercise_count: workout.exercise_count,
            set_count: workout.set_count,
          }
        : null,
    }
  })
}

export function useStartWorkout() {
  const queryClient = useQueryClient()

  return useMutation({
    meta: { event: 'workout_started' },
    mutationFn: async (params: { name?: string; template_id?: number }) => {
      const res = await fetch(`${API_BASE}/log`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        credentials: 'include',
        // Stamp the session with where it's being performed.
        body: JSON.stringify({ timezone: deviceTimeZone(), ...params }),
      })
      if (!res.ok) throw new Error('Failed to start workout')
      return res.json() as Promise<ManualWorkout>
    },
    onSuccess: (workout) => {
      queryClient.setQueryData(['workouts', 'active'], workout)
      queryClient.setQueryData(['workouts', 'manual', workout.id], workout)
      patchHomeActive(queryClient, workout)
      queryClient.invalidateQueries({ queryKey: ['workouts', 'home'] })
      queryClient.invalidateQueries({ queryKey: ['workouts', 'list'] })
    },
  })
}

/** Start a planned workout (HUD-355): planned -> in_progress, start now. */
export function useStartPlannedWorkout() {
  const queryClient = useQueryClient()

  return useMutation({
    meta: { event: 'workout_started' },
    mutationFn: async (workoutId: number) => {
      const res = await fetch(`${API_BASE}/log/${workoutId}/start`, {
        method: 'POST',
        credentials: 'include',
      })
      if (!res.ok) throw new Error('Failed to start workout')
      return res.json() as Promise<ManualWorkout>
    },
    onSuccess: (workout) => {
      queryClient.setQueryData(['workouts', 'active'], workout)
      queryClient.setQueryData(['workouts', 'manual', workout.id], workout)
      patchHomeActive(queryClient, workout)
      queryClient.invalidateQueries({ queryKey: ['workouts', 'home'] })
      queryClient.invalidateQueries({ queryKey: ['workouts', 'list'] })
    },
  })
}

export function useUpdateWorkout() {
  const queryClient = useQueryClient()

  return useMutation({
    mutationFn: async ({ workoutId, updates }: { workoutId: number; updates: { name?: string; notes?: string; start_time?: string; end_time?: string | null; timezone?: string } }) => {
      const res = await fetch(`${API_BASE}/log/${workoutId}`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        credentials: 'include',
        body: JSON.stringify(updates),
      })
      if (!res.ok) throw new Error('Failed to update workout')
      return res.json() as Promise<ManualWorkout>
    },
    onSuccess: (workout) => {
      queryClient.setQueryData(['workouts', 'manual', workout.id], workout)
      if (workout.status === 'in_progress') {
        queryClient.setQueryData(['workouts', 'active'], workout)
        patchHomeActive(queryClient, workout)
      }
      queryClient.invalidateQueries({ queryKey: ['workouts', 'home'] })
    },
  })
}

export function useFinishWorkout() {
  const queryClient = useQueryClient()

  return useMutation({
    meta: { event: 'workout_finished' },
    mutationFn: async (workoutId: number) => {
      const res = await fetch(`${API_BASE}/log/${workoutId}/finish`, {
        method: 'POST',
        credentials: 'include',
      })
      if (!res.ok) {
        // The server says why (409: no set is checked); only a missing
        // message falls back to the generic one.
        const body = await res.json().catch(() => null)
        throw new Error(typeof body?.detail === 'string' ? body.detail : 'Failed to finish workout')
      }
      return res.json() as Promise<ManualWorkout>
    },
    onSuccess: (workout) => {
      queryClient.setQueryData(['workouts', 'active'], null)
      queryClient.setQueryData(['workouts', 'manual', workout.id], workout)
      patchHomeActive(queryClient, null)
      queryClient.invalidateQueries({ queryKey: ['workouts', 'home'] })
      queryClient.invalidateQueries({ queryKey: ['workouts', 'fitness-brief'] })
      queryClient.invalidateQueries({ queryKey: ['workouts', 'insights-brief'] })
      queryClient.invalidateQueries({ queryKey: ['workouts', 'list'] })
      queryClient.invalidateQueries({ queryKey: ['workouts', 'summary'] })
      queryClient.invalidateQueries({ queryKey: ['workout-videos', workout.id] })
      queryClient.invalidateQueries({ queryKey: ['exercise-videos'] })
    },
  })
}

export function useDeleteWorkout() {
  const queryClient = useQueryClient()

  return useMutation({
    mutationFn: async (workoutId: number) => {
      const res = await fetch(`${API_BASE}/log/${workoutId}`, {
        method: 'DELETE',
        credentials: 'include',
      })
      if (!res.ok) throw new Error('Failed to delete workout')
      return res.json()
    },
    onSuccess: async (_, workoutId) => {
      queryClient.setQueryData<ManualWorkout | null>(['workouts', 'active'], (prev) =>
        prev?.id === workoutId ? null : prev,
      )
      queryClient.removeQueries({ queryKey: ['workouts', 'manual', workoutId] })
      queryClient.removeQueries({ queryKey: ['workout-videos', workoutId] })
      queryClient.setQueryData<WorkoutsHome | undefined>(['workouts', 'home'], (prev) => {
        if (!prev || prev.active?.id !== workoutId) return prev
        return { ...prev, active: null }
      })
      await queryClient.invalidateQueries({ queryKey: ['workouts', 'active'] })
      await queryClient.invalidateQueries({ queryKey: ['workouts', 'home'] })
      await queryClient.invalidateQueries({ queryKey: ['workouts', 'fitness-brief'] })
      await queryClient.invalidateQueries({ queryKey: ['workouts', 'list'] })
      queryClient.invalidateQueries({ queryKey: ['exercise-videos'] })
    },
  })
}

// ============= Set Hooks =============

export function useAddSet() {
  const queryClient = useQueryClient()

  return useMutation({
    mutationFn: async ({
      workoutId,
      set,
    }: {
      workoutId: number
      set: {
        exercise_name: string
        set_type?: string
        weight_kg?: number
        reps?: number
        rpe?: number
        distance_meters?: number
        duration_seconds?: number
        notes?: string
        is_warmup_exercise?: boolean
        band_level?: number
        completed?: boolean
      }
    }) => {
      const res = await fetch(`${API_BASE}/log/${workoutId}/sets`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        credentials: 'include',
        body: JSON.stringify(set),
      })
      if (!res.ok) throw new Error('Failed to add set')
      return res.json() as Promise<ManualSet>
    },
    onSuccess: async (_, { workoutId }) => {
      await queryClient.refetchQueries({ queryKey: ['workouts', 'active'] })
      await queryClient.refetchQueries({ queryKey: ['workouts', 'manual', workoutId] })
      queryClient.invalidateQueries({ queryKey: ['workouts', 'home'] })
    },
  })
}

export function useUpdateSet() {
  const queryClient = useQueryClient()

  return useMutation({
    mutationFn: async ({
      workoutId,
      setId,
      updates,
    }: {
      workoutId: number
      setId: number
      updates: {
        weight_kg?: number
        reps?: number
        rpe?: number
        distance_meters?: number
        duration_seconds?: number
        notes?: string
        set_type?: string
        band_level?: number | null
        /** Planned workouts: true copies empty actuals from the targets and
         *  checks the set; false unchecks it and keeps the actuals. */
        completed?: boolean
      }
    }) => {
      const res = await fetch(`${API_BASE}/log/${workoutId}/sets/${setId}`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        credentials: 'include',
        body: JSON.stringify(updates),
      })
      if (!res.ok) throw new Error('Failed to update set')
      return res.json() as Promise<ManualSet>
    },
    onSuccess: async (_, { workoutId }) => {
      await queryClient.refetchQueries({ queryKey: ['workouts', 'active'] })
      await queryClient.refetchQueries({ queryKey: ['workouts', 'manual', workoutId] })
      // A set write on a planned workout starts it.
      queryClient.invalidateQueries({ queryKey: ['workouts', 'home'] })
    },
  })
}

export function useDeleteSet() {
  const queryClient = useQueryClient()

  return useMutation({
    mutationFn: async ({ workoutId, setId }: { workoutId: number; setId: number }) => {
      const res = await fetch(`${API_BASE}/log/${workoutId}/sets/${setId}`, {
        method: 'DELETE',
        credentials: 'include',
      })
      if (!res.ok) throw new Error('Failed to delete set')
      return res.json()
    },
    onSuccess: async (_, { workoutId }) => {
      await queryClient.refetchQueries({ queryKey: ['workouts', 'active'] })
      await queryClient.refetchQueries({ queryKey: ['workouts', 'manual', workoutId] })
      queryClient.invalidateQueries({ queryKey: ['workouts', 'home'] })
      queryClient.invalidateQueries({ queryKey: ['workout-videos', workoutId] })
      queryClient.invalidateQueries({ queryKey: ['exercise-videos'] })
    },
  })
}

export function usePreviousSets(workoutId: number, exerciseName: string) {
  return useQuery<PreviousSetsData>({
    queryKey: ['workouts', 'previous', workoutId, exerciseName],
    queryFn: async () => {
      const res = await fetch(`${API_BASE}/log/${workoutId}/previous/${encodeURIComponent(exerciseName)}`, { credentials: 'include' })
      if (!res.ok) throw new Error('Failed to fetch previous sets')
      return res.json()
    },
    enabled: !!exerciseName && workoutId > 0,
  })
}

export function useUpdateExerciseNotes() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async ({
      workoutId,
      exerciseName,
      notes,
    }: {
      workoutId: number
      exerciseName: string
      notes: string
    }) => {
      const res = await fetch(
        `${API_BASE}/log/${workoutId}/exercises/${encodeURIComponent(exerciseName)}/notes`,
        {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          credentials: 'include',
          body: JSON.stringify({ notes }),
        }
      )
      if (!res.ok) throw new Error('Failed to update exercise notes')
      return res.json()
    },
    onSuccess: async (_, { workoutId }) => {
      await queryClient.refetchQueries({ queryKey: ['workouts', 'active'] })
      await queryClient.refetchQueries({ queryKey: ['workouts', 'manual', workoutId] })
      queryClient.invalidateQueries({ queryKey: ['workouts', 'home'] })
    },
  })
}

export function useToggleExerciseWarmup() {
  const queryClient = useQueryClient()

  return useMutation({
    mutationFn: async ({
      workoutId,
      exerciseName,
      isWarmup,
    }: {
      workoutId: number
      exerciseName: string
      isWarmup: boolean
    }) => {
      const res = await fetch(
        `${API_BASE}/log/${workoutId}/exercises/${encodeURIComponent(exerciseName)}/warmup?is_warmup=${isWarmup}`,
        {
          method: 'PUT',
          credentials: 'include',
        }
      )
      if (!res.ok) throw new Error('Failed to toggle exercise warmup')
      return res.json()
    },
    onSuccess: async (_, { workoutId }) => {
      await queryClient.refetchQueries({ queryKey: ['workouts', 'active'] })
      await queryClient.refetchQueries({ queryKey: ['workouts', 'manual', workoutId] })
      queryClient.invalidateQueries({ queryKey: ['workouts', 'home'] })
    },
  })
}
