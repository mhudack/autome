import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { api } from '../lib/api'

const API_BASE = '/api/diary'

export type MoodLevel = 'excellent' | 'good' | 'meh' | 'bad' | 'awful'

export const MOOD_OPTIONS: { value: MoodLevel; label: string; emoji: string; color: string }[] = [
  { value: 'excellent', label: 'Excellent', emoji: '😄', color: 'text-green-600 dark:text-green-400' },
  { value: 'good', label: 'Good', emoji: '🙂', color: 'text-neutral-900 dark:text-neutral-100' },
  { value: 'meh', label: 'Meh', emoji: '😐', color: 'text-neutral-500 dark:text-neutral-400' },
  { value: 'bad', label: 'Bad', emoji: '😔', color: 'text-amber-600 dark:text-amber-400' },
  { value: 'awful', label: 'Awful', emoji: '😢', color: 'text-red-600 dark:text-red-400' },
]

export interface DiaryEntry {
  entry_date: string
  content: string
  mood: MoodLevel | null
  created_at: string | null
  updated_at: string | null
}

export interface DiaryEntrySummary {
  today_content: string | null
  today_mood: MoodLevel | null
  today_date: string
  entries_this_week: number
  streak: number
}

export function useDiarySummary() {
  return useQuery({
    queryKey: ['diary', 'summary'],
    queryFn: () => api.get<DiaryEntrySummary>(`${API_BASE}/summary`),
  })
}

export function useTodayEntry() {
  return useQuery({
    queryKey: ['diary', 'today'],
    queryFn: () => api.get<DiaryEntry | null>(`${API_BASE}/today`),
  })
}

export function useDiaryEntry(date: string) {
  return useQuery({
    queryKey: ['diary', date],
    queryFn: () => api.get<DiaryEntry | null>(`${API_BASE}/${date}`),
    enabled: !!date,
  })
}

export function useDiaryRange(startDate: string, endDate: string) {
  return useQuery({
    queryKey: ['diary', 'range', startDate, endDate],
    queryFn: () => api.get<DiaryEntry[]>(`${API_BASE}/range?start_date=${startDate}&end_date=${endDate}`),
    enabled: !!startDate && !!endDate,
  })
}

export function useSaveDiaryEntry() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: ({ date, content, mood }: { date: string; content: string; mood?: MoodLevel | null }) =>
      api.put<DiaryEntry>(`${API_BASE}/${date}`, { content, mood }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['diary'] })
    },
  })
}

export function useDeleteDiaryEntry() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (date: string) => api.delete(`${API_BASE}/${date}`),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['diary'] })
    },
  })
}

