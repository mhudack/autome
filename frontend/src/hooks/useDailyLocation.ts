import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { api } from '../lib/api'

const API_BASE = '/api/daily-location'

export interface DailyLocation {
  date: string
  label: string
  latitude: number | null
  longitude: number | null
  timezone: string | null
  resolved: boolean
}

/** Override for a single daily-note date — null when nothing is set. */
export function useDailyLocation(day: string | undefined) {
  return useQuery<DailyLocation | null>({
    queryKey: ['daily-location', day],
    queryFn: () => api.get<DailyLocation | null>(`${API_BASE}/${day}`),
    enabled: !!day,
    staleTime: 5 * 60_000,
  })
}

export function useSetDailyLocation() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: ({ day, label }: { day: string; label: string }) =>
      api.put<DailyLocation>(`${API_BASE}/${day}`, { label }),
    onSuccess: (_data, vars) => {
      qc.invalidateQueries({ queryKey: ['daily-location', vars.day] })
      // The weather chip depends on the override too, so kick that off.
      qc.invalidateQueries({ queryKey: ['weather-day', vars.day] })
    },
  })
}

export function useDeleteDailyLocation() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (day: string) => api.delete(`${API_BASE}/${day}`),
    onSuccess: (_data, day) => {
      qc.invalidateQueries({ queryKey: ['daily-location', day] })
      qc.invalidateQueries({ queryKey: ['weather-day', day] })
    },
  })
}
