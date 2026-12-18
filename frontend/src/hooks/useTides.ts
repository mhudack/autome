import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'

/** Heights are in the station's own unit: feet for NOAA, metres for the UK
 *  Admiralty. `feet` is the same height in feet, kept for the iOS widgets. */
export interface Tide {
  time: string
  type: 'high' | 'low'
  height: number
  unit: 'ft' | 'm'
  feet?: number
  note?: string
}

export interface TideCurvePoint {
  time: string
  height: number
  unit: 'ft' | 'm'
  feet?: number
}

export interface TideDay {
  enabled: boolean
  station_id: string | null
  station_name: string | null
  day: string
  tides: Tide[]
  /** Hourly heights — the shape of the day, not just its four extremes. */
  curve: TideCurvePoint[]
}

export interface TideStation {
  id: string
  name: string
  state: string
  lat: number | null
  lon: number | null
  distance_km?: number
}

export interface Preferences {
  'tides.enabled': boolean
  'tides.station_id': string | null
  'tides.station_name': string | null
  [key: string]: unknown
}

export function useTides() {
  return useQuery<TideDay>({
    queryKey: ['tides'],
    queryFn: async () => {
      const res = await fetch('/api/tides', { credentials: 'include' })
      if (!res.ok) throw new Error('Failed to load tides')
      return res.json()
    },
    // Predictions are astronomy, not a forecast — they don't revise.
    staleTime: 60 * 60_000,
  })
}

export function usePreferences() {
  return useQuery<Preferences>({
    queryKey: ['preferences'],
    queryFn: async () => {
      const res = await fetch('/api/preferences', { credentials: 'include' })
      if (!res.ok) throw new Error('Failed to load preferences')
      return res.json()
    },
  })
}

export function useUpdatePreferences() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (values: Record<string, unknown>) => {
      const res = await fetch('/api/preferences', {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        credentials: 'include',
        body: JSON.stringify({ values }),
      })
      if (!res.ok) throw new Error('Failed to save preferences')
      return res.json()
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['preferences'] })
      qc.invalidateQueries({ queryKey: ['tides'] })
    },
  })
}

export async function searchTideStations(q: string): Promise<TideStation[]> {
  const res = await fetch(`/api/tides/stations?q=${encodeURIComponent(q)}`, {
    credentials: 'include',
  })
  if (!res.ok) return []
  return (await res.json()).stations ?? []
}

/** Stations near wherever he is — the last location fix, or the home address
 *  before the phone has ever reported. Seeds the picker so it isn't an empty
 *  box asking for a name nobody has memorised. */
export async function suggestTideStations(): Promise<{ origin: string | null; stations: TideStation[]; out_of_range?: boolean }> {
  const res = await fetch('/api/tides/stations/suggest', { credentials: 'include' })
  if (!res.ok) return { origin: null, stations: [], out_of_range: false }
  return res.json()
}
