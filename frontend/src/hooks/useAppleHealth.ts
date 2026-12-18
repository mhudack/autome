import { useQuery } from '@tanstack/react-query'

/** One metric's figure for a day, as /api/apple-health/summary picked it.
 *  `source` is the one shown; `by_source` keeps every source's value. */
export interface PickedFigure {
  value: number
  source: 'oura' | 'apple_health' | 'withings'
  /** HRV only: Oura reports RMSSD, Apple Health SDNN. */
  measure?: 'rmssd' | 'sdnn'
  detail?: {
    sources?: string[]
    source_name?: string | null
    device_name?: string | null
    [k: string]: unknown
  }
  by_source: Partial<Record<'oura' | 'apple_health' | 'withings', number>>
}

export interface VitalsDay {
  day: string
  sleep: PickedFigure | null
  hrv: PickedFigure | null
  resting_heart_rate: PickedFigure | null
  steps: PickedFigure | null
  active_energy: PickedFigure | null
  body_mass: PickedFigure | null
  vo2_max: PickedFigure | null
}

export interface AppleHealthStatus {
  connected: boolean
  last_sync: string | null
}

async function fetchJson<T>(url: string): Promise<T> {
  const response = await fetch(url)
  if (!response.ok) throw new Error(`API error: ${response.status}`)
  return response.json()
}

export function useVitalsSummary(days: number = 7) {
  return useQuery({
    queryKey: ['vitals-summary', days],
    queryFn: () => fetchJson<{ days: number; data: VitalsDay[] }>(`/api/apple-health/summary?days=${days}`),
  })
}

export function useAppleHealthStatus() {
  return useQuery({
    queryKey: ['apple-health-status'],
    queryFn: () => fetchJson<AppleHealthStatus>('/api/apple-health/status'),
    staleTime: 15_000,
  })
}
