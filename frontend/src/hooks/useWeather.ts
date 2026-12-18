import { useQuery } from '@tanstack/react-query'

const API_BASE = '/api/weather'

export interface WeatherDay {
  date: string
  location: string
  sunshine_duration: number | null   // seconds
  daylight_duration: number | null   // seconds
  cloud_cover_mean: number | null    // percent
  precipitation_sum: number | null   // mm
  precipitation_hours: number | null // hours
}

export function useWeatherForDate(day: string | undefined, location?: string) {
  const qs = location ? `?location=${encodeURIComponent(location)}` : ''
  return useQuery<WeatherDay | null>({
    queryKey: ['weather-day', day, location ?? 'default'],
    queryFn: async () => {
      const res = await fetch(`${API_BASE}/by-date/${day}${qs}`, { credentials: 'include' })
      if (!res.ok) throw new Error(`API error: ${res.status}`)
      return res.json()
    },
    enabled: !!day,
    staleTime: 5 * 60_000,
  })
}
