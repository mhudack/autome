import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { api } from '../lib/api'
import { FRESH_ON_RETURN_MS } from '../lib/queryFreshness'
import {
  HABITS_PREF_KEY,
  applyCompletionToggleToList,
  applyCompletionToggleToMap,
  applyCompletionToggleToSummary,
  habitToggleCoordinator,
  resetHabitToggleState,
  type HabitToggleContext,
} from '../lib/habits'
import { localDay, type Today } from './useToday'
import { useHabitsEnabled } from './useHabitsEnabled'

export { useHabitsEnabled, resetHabitToggleState }

export function useSetHabitsEnabled() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (on: boolean) => api.put('/api/preferences', { values: { [HABITS_PREF_KEY]: on } }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['preferences'] }),
  })
}

const API_BASE = '/api/habits'

// Types
export interface Habit {
  id: number
  name: string
  description: string | null
  color: string
  icon: string
  frequency_type: 'daily' | 'weekly' | 'specific_days'
  frequency_value: number
  frequency_days: string | null
  target_count: number
  position: number
  created_at: string
  archived_at: string | null
  current_streak: number
  best_streak: number
  completion_rate: number
  completions_this_week: number
}

export interface HabitCreate {
  name: string
  description?: string
  color?: string
  icon?: string
  frequency_type?: 'daily' | 'weekly' | 'specific_days'
  frequency_value?: number
  frequency_days?: string
  target_count?: number
}

export interface HabitUpdate extends Partial<HabitCreate> {
  position?: number
}

export interface HabitsSummary {
  total_habits: number
  active_habits: number
  completed_today: number
  total_completions_today: number
  current_streak_average: number
  habits_with_streaks: number
}

export interface Completion {
  date: string
  count: number
  notes: string | null
}

// Hooks
export function useHabitsSummary() {
  return useQuery({
    queryKey: ['habitsSummary'],
    staleTime: FRESH_ON_RETURN_MS,  // streaks move with the ticks
    queryFn: () => api.get<HabitsSummary>(`${API_BASE}/summary`),
  })
}

export function useHabits(includeArchived = false) {
  return useQuery({
    queryKey: ['habits', includeArchived],
    staleTime: FRESH_ON_RETURN_MS,
    queryFn: () => api.get<Habit[]>(`${API_BASE}/list?include_archived=${includeArchived}`),
  })
}

export function useHabit(habitId: number | undefined) {
  return useQuery({
    queryKey: ['habit', habitId],
    staleTime: FRESH_ON_RETURN_MS,
    queryFn: () => api.get<Habit>(`${API_BASE}/${habitId}`),
    enabled: !!habitId,
  })
}

export function useHabitCompletions(
  habitId: number | undefined,
  startDate?: string,
  endDate?: string,
  all = false,
) {
  const params = new URLSearchParams()
  if (startDate) params.append('start_date', startDate)
  if (endDate) params.append('end_date', endDate)
  if (all) params.append('all', 'true')
  const queryString = params.toString()

  return useQuery({
    queryKey: ['habitCompletions', habitId, startDate, endDate, all],
    staleTime: FRESH_ON_RETURN_MS,
    queryFn: () => api.get<Completion[]>(
      `${API_BASE}/${habitId}/completions${queryString ? `?${queryString}` : ''}`
    ),
    enabled: !!habitId,
  })
}

// Completions for all habits in a date range
export type CompletionsMap = Record<number, Record<string, number>>

export function useAllCompletions(startDate: string, endDate: string) {
  return useQuery({
    queryKey: ['allCompletions', startDate, endDate],
    staleTime: FRESH_ON_RETURN_MS,
    queryFn: () => api.get<CompletionsMap>(
      `${API_BASE}/completions/range?start_date=${startDate}&end_date=${endDate}`
    ),
    enabled: !!startDate && !!endDate,
  })
}

export function useCreateHabit() {
  const queryClient = useQueryClient()

  return useMutation({
    meta: { event: 'habit_created' },
    mutationFn: (habit: HabitCreate) => api.post<Habit>(`${API_BASE}/`, habit),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['habits'] })
      queryClient.invalidateQueries({ queryKey: ['habitsSummary'] })
    },
  })
}

export function useUpdateHabit() {
  const queryClient = useQueryClient()

  return useMutation({
    mutationFn: ({ id, ...habit }: HabitUpdate & { id: number }) =>
      api.put<Habit>(`${API_BASE}/${id}`, habit),
    onSuccess: (_data, vars) => {
      queryClient.invalidateQueries({ queryKey: ['habits'] })
      queryClient.invalidateQueries({ queryKey: ['habit', vars.id] })
      queryClient.invalidateQueries({ queryKey: ['habitsSummary'] })
    },
  })
}

export function useDeleteHabit() {
  const queryClient = useQueryClient()

  return useMutation({
    mutationFn: (habitId: number) => api.delete(`${API_BASE}/${habitId}`),
    onSuccess: (_data, habitId) => {
      queryClient.invalidateQueries({ queryKey: ['habits'] })
      queryClient.invalidateQueries({ queryKey: ['habit', habitId] })
      queryClient.invalidateQueries({ queryKey: ['habitsSummary'] })
    },
  })
}

// Read the freshest cached completion count for (habitId, date) across both
// `allCompletions` and `habitCompletions` (preferring highest dataUpdatedAt,
// and active queries on ties) so stale inactive ranges cannot poison deltas or
// error rollbacks on HabitDetail.
function readCurrentCompletionCount(
  queryClient: ReturnType<typeof useQueryClient>,
  habitId: number,
  date: string,
): number {
  const cache = queryClient.getQueryCache()
  let bestCount = 0
  let bestUpdatedAt = -1
  let bestActive = false

  for (const q of cache.findAll({ queryKey: ['allCompletions'] })) {
    const data = q.state.data as CompletionsMap | undefined
    if (!data) continue
    const key = q.queryKey
    const startDate = typeof key[1] === 'string' ? key[1] : undefined
    const endDate = typeof key[2] === 'string' ? key[2] : undefined
    if (startDate && date < startDate) continue
    if (endDate && date > endDate) continue
    const updatedAt = q.state.dataUpdatedAt
    const active = q.isActive()
    if (updatedAt > bestUpdatedAt || (updatedAt === bestUpdatedAt && active && !bestActive)) {
      bestUpdatedAt = updatedAt
      bestActive = active
      bestCount = data[habitId]?.[date] ?? 0
    }
  }

  for (const q of cache.findAll({ queryKey: ['habitCompletions', habitId] })) {
    const list = q.state.data as Completion[] | undefined
    if (!list) continue
    const key = q.queryKey
    const startDate = typeof key[2] === 'string' ? key[2] : undefined
    const endDate = typeof key[3] === 'string' ? key[3] : undefined
    if (startDate && date < startDate) continue
    if (endDate && date > endDate) continue
    const updatedAt = q.state.dataUpdatedAt
    const active = q.isActive()
    if (updatedAt > bestUpdatedAt || (updatedAt === bestUpdatedAt && active && !bestActive)) {
      bestUpdatedAt = updatedAt
      bestActive = active
      const hit = list.find((c) => c.date === date)
      bestCount = hit ? hit.count : 0
    }
  }

  return bestCount
}

function applyOptimisticCaches(
  queryClient: ReturnType<typeof useQueryClient>,
  habitId: number,
  date: string,
  completed: boolean,
  count: number,
  prevCount: number,
) {
  const nextCount = completed ? Math.max(1, count) : 0
  const allEntries = queryClient.getQueriesData<CompletionsMap>({ queryKey: ['allCompletions'] })
  for (const [key, prev] of allEntries) {
    const startDate = typeof key[1] === 'string' ? key[1] : undefined
    const endDate = typeof key[2] === 'string' ? key[2] : undefined
    const updated = applyCompletionToggleToMap(prev, habitId, date, completed, count, startDate, endDate)
    if (updated !== prev) {
      queryClient.setQueryData<CompletionsMap>(key, updated)
    }
  }

  const detailEntries = queryClient.getQueriesData<Completion[]>({
    queryKey: ['habitCompletions', habitId],
  })
  for (const [key, prev] of detailEntries) {
    const startDate = typeof key[2] === 'string' ? key[2] : undefined
    const endDate = typeof key[3] === 'string' ? key[3] : undefined
    const updated = applyCompletionToggleToList(prev, date, completed, count, startDate, endDate)
    if (updated !== prev) {
      queryClient.setQueryData<Completion[]>(key, updated)
    }
  }

  const today = queryClient.getQueryData<Today>(['location-today'])?.date ?? localDay()
  queryClient.setQueryData<HabitsSummary>(['habitsSummary'], (prev) =>
    applyCompletionToggleToSummary(prev, date, today, prevCount, nextCount),
  )
}

export function useToggleCompletion() {
  const queryClient = useQueryClient()

  return useMutation<
    unknown,
    Error,
    { habitId: number; date: string; completed: boolean; count?: number },
    HabitToggleContext
  >({
    meta: { event: 'habit_toggled' },
    mutationFn: ({ habitId, date, completed, count = 1 }) => {
      const epoch = habitToggleCoordinator.epoch
      return habitToggleCoordinator.enqueue(`${habitId}:${date}`, epoch, () =>
        api.post(`${API_BASE}/${habitId}/toggle`, { date, completed, count }),
      )
    },
    onMutate: ({ habitId, date, completed, count = 1 }) => {
      // Abort in-flight refetches without awaiting so the checkbox flips on the
      // very first frame (<16ms) instead of waiting on a microtask yield.
      void queryClient.cancelQueries({ queryKey: ['allCompletions'] })
      void queryClient.cancelQueries({ queryKey: ['habitCompletions', habitId] })
      void queryClient.cancelQueries({ queryKey: ['habitsSummary'] })

      const prevCount = readCurrentCompletionCount(queryClient, habitId, date)
      const nextCount = completed ? Math.max(1, count) : 0
      const ctx = habitToggleCoordinator.begin(habitId, date, prevCount, nextCount)
      applyOptimisticCaches(queryClient, habitId, date, completed, count, prevCount)
      return ctx
    },
    onSuccess: (_data, _vars, ctx) => {
      if (ctx) habitToggleCoordinator.onSuccess(ctx)
    },
    onError: (_err, { habitId, date }, ctx) => {
      if (!ctx) return
      const { shouldRollback, baselineCount } = habitToggleCoordinator.onError(ctx)
      if (!shouldRollback) return
      applyOptimisticCaches(
        queryClient,
        habitId,
        date,
        baselineCount > 0,
        Math.max(1, baselineCount),
        ctx.nextCount,
      )
    },
    onSettled: (_data, _err, _vars, ctx) => {
      if (!ctx) return
      const flushedIds = habitToggleCoordinator.onSettled(ctx)
      // Reconcile streaks and server state once the rapid-tap burst settles so
      // earlier responses never race with or revert subsequent taps.
      if (flushedIds) {
        void queryClient.invalidateQueries({ queryKey: ['habits'], refetchType: 'active' })
        void queryClient.invalidateQueries({ queryKey: ['habitsSummary'], refetchType: 'active' })
        void queryClient.invalidateQueries({ queryKey: ['allCompletions'], refetchType: 'active' })
        for (const hid of flushedIds) {
          void queryClient.invalidateQueries({ queryKey: ['habit', hid], refetchType: 'active' })
          void queryClient.invalidateQueries({ queryKey: ['habitCompletions', hid], refetchType: 'active' })
        }
      }
    },
  })
}

export function useReorderHabits() {
  const queryClient = useQueryClient()

  return useMutation({
    mutationFn: (habitIds: number[]) => api.post(`${API_BASE}/reorder`, habitIds),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['habits'] })
    },
  })
}

// Helper functions
export function getFrequencyLabel(habit: Habit): string {
  switch (habit.frequency_type) {
    case 'daily':
      return habit.target_count > 1 ? `${habit.target_count}x daily` : 'Daily'
    case 'weekly':
      return `${habit.frequency_value}x per week`
    case 'specific_days': {
      if (!habit.frequency_days) return 'Specific days'
      const days = habit.frequency_days.split(',').map(Number)
      const dayNames = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun']
      return days.map(d => dayNames[d]).join(', ')
    }
    default:
      return 'Unknown'
  }
}

export function shouldCompleteToday(habit: Habit): boolean {
  const today = new Date().getDay()
  // Convert JS day (0=Sun) to our format (0=Mon)
  const todayIdx = today === 0 ? 6 : today - 1

  switch (habit.frequency_type) {
    case 'daily':
      return true
    case 'weekly':
      return true // Can complete any day for weekly goals
    case 'specific_days':
      if (!habit.frequency_days) return false
      const days = habit.frequency_days.split(',').map(Number)
      return days.includes(todayIdx)
    default:
      return true
  }
}
