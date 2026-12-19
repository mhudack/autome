import { useEffect, useMemo, useRef } from 'react'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { syncPollInterval } from '../lib/syncPoll'
import { onConnectBrowserClosed, startConnect, type ConnectEntry } from '../lib/deviceConnect'
import { headlineTrends } from '../lib/bodyTrend'
import { localDay } from './useToday'

export const BODY_TREND_HISTORY_DAYS = 3650

const API_BASE = '/api'

async function fetchJson<T>(url: string): Promise<T> {
  const response = await fetch(url)
  if (!response.ok) {
    throw new Error(`API error: ${response.status}`)
  }
  return response.json()
}

async function postJson<T>(url: string, body?: unknown): Promise<T> {
  const response = await fetch(url, {
    method: 'POST',
    headers: body ? { 'Content-Type': 'application/json' } : {},
    body: body ? JSON.stringify(body) : undefined,
  })
  if (!response.ok) {
    const error = await response.json().catch(() => ({ detail: 'Request failed' }))
    throw new Error(error.detail || `API error: ${response.status}`)
  }
  return response.json()
}

export interface WithingsSummary {
  total_measurements: number
  first_date: string | null
  last_date: string | null
  mixed_scales?: boolean
  latest_source?: string | null
  latest_weight: number | null
  latest_fat_ratio: number | null
  latest_muscle_mass: number | null
  latest_fat_free_mass: number | null
  weight_change_30d: number | null
  fat_ratio_change_30d: number | null
  muscle_mass_change_30d: number | null
  fat_free_mass_change_30d: number | null
}

export interface Measurement {
  source?: string
  id: number
  date: string
  timestamp: string
  weight: number | null
  fat_mass: number | null
  fat_free_mass: number | null
  fat_ratio: number | null
  muscle_mass: number | null
  bone_mass: number | null
  hydration: number | null
  pulse_wave_velocity: number | null
}

export interface BloodPressure {
  id: number
  date: string
  timestamp: string
  systolic: number | null
  diastolic: number | null
  heart_rate: number | null
}

export interface TrendPoint {
  date: string
  value: number | null
}

export type SegmentKey = 'torso' | 'left_arm' | 'right_arm' | 'left_leg' | 'right_leg'

export interface SegmentValues {
  position: number
  muscle_mass: number | null
  fat_mass: number | null
  fat_free_mass: number | null
  fat_ratio: number | null
  muscle_share_pct?: number | null
  fat_share_pct?: number | null
  fat_free_share_pct?: number | null
}

export interface SegmentalSymmetry {
  arms_muscle_diff_kg: number | null
  arms_muscle_pct_diff: number | null
  legs_muscle_diff_kg: number | null
  legs_muscle_pct_diff: number | null
  arms_fat_diff_kg: number | null
  arms_fat_pct_diff: number | null
  legs_fat_diff_kg: number | null
  legs_fat_pct_diff: number | null
}

export interface SegmentalScanPoint {
  date: string
  timestamp: string
  grpid: number
  device_model?: string | null
  segments: Partial<Record<SegmentKey, SegmentValues>>
}

export interface BodyScanWholeBody {
  date: string | null
  timestamp: string | null
  device_model: string | null
  visceral_fat: number | null
  extracellular_water: number | null
  intracellular_water: number | null
  basal_metabolic_rate: number | null
  metabolic_age: number | null
}

export type TrainableRegion = 'torso' | 'arms' | 'legs'

export interface RegionalTrainingBucket {
  effective_sets: number
  direct_sets: number
  volume_kg: number
}

export interface RegionalTrainingDay {
  date: string
  total_sets: number
  total_volume_kg: number
  regions: Record<TrainableRegion, RegionalTrainingBucket>
}

export interface RegionalMuscleLoad {
  id: string
  label: string
  region: TrainableRegion
  direct_sets: number
  effective_sets: number
  volume_kg: number
  intensity: number
  level: 'none' | 'light' | 'moderate' | 'high' | 'peak'
}

export interface WithingsSegmentalTraining {
  has_data: boolean
  region_muscles: Record<TrainableRegion, string[]>
  daily: RegionalTrainingDay[]
  muscles: {
    '7': RegionalMuscleLoad[]
    '14': RegionalMuscleLoad[]
  }
}

export interface WithingsSegmentalResponse {
  has_data: boolean
  anatomy: 'male' | 'female'
  anatomy_source: 'profile' | 'default'
  first_date: string | null
  latest_date: string | null
  total_scans: number
  latest: (SegmentalScanPoint & { symmetry: SegmentalSymmetry }) | null
  whole_body: BodyScanWholeBody | null
  series: SegmentalScanPoint[]
  training?: WithingsSegmentalTraining | null
}

export interface WithingsAuthStatus {
  connected: boolean
  last_sync: string | null
  token_expires: string | null
}

export interface WithingsAverages {
  weight_7d_avg: number | null
  weight_4w_ago_7d_avg: number | null
  weight_change_4w: number | null
  fat_ratio_7d_avg: number | null
  fat_ratio_4w_ago_7d_avg: number | null
  fat_ratio_change_4w: number | null
  muscle_mass_7d_avg: number | null
  muscle_mass_4w_ago_7d_avg: number | null
  muscle_mass_change_4w: number | null
  fat_free_mass_7d_avg: number | null
  fat_free_mass_4w_ago_7d_avg: number | null
  fat_free_mass_change_4w: number | null
}

export interface WithingsSyncStatus {
  running: boolean
  progress: string
  error: string | null
  last_sync: string | null
  /** Durable (survives a server reload); absent from older responses. */
  state?: 'running' | 'complete' | 'interrupted' | 'failed' | 'idle' | null
  step?: number | null
  steps?: number | null
  /** True while this is the account's first import. */
  first_sync?: boolean
  history_complete?: boolean
  started_at?: string | null
}

// Data hooks
export function useWithingsSummary() {
  return useQuery({
    queryKey: ['withings-summary'],
    queryFn: () => fetchJson<WithingsSummary>(`${API_BASE}/withings/summary`),
  })
}

export function useWithingsMeasurements(days: number = 90) {
  return useQuery({
    queryKey: ['withings-measurements', days],
    queryFn: () => fetchJson<{ data: Measurement[]; total: number }>(`${API_BASE}/withings/measurements?days=${days}`),
  })
}

export function useWithingsLatest() {
  return useQuery({
    queryKey: ['withings-latest'],
    queryFn: () => fetchJson<Measurement | null>(`${API_BASE}/withings/latest`),
  })
}

export function useWithingsAverages() {
  return useQuery({
    queryKey: ['withings-averages'],
    queryFn: () => fetchJson<WithingsAverages>(`${API_BASE}/withings/averages`),
  })
}

export function useWithingsWeightTrend(days: number = 365) {
  return useQuery({
    queryKey: ['withings-weight-trend', days],
    queryFn: () => fetchJson<{ metric: string; data: TrendPoint[]; total: number }>(`${API_BASE}/withings/weight/trend?days=${days}`),
  })
}

export function useWithingsFatRatioTrend(days: number = 365) {
  return useQuery({
    queryKey: ['withings-fat-ratio-trend', days],
    queryFn: () => fetchJson<{ metric: string; data: TrendPoint[]; total: number }>(`${API_BASE}/withings/fat-ratio/trend?days=${days}`),
  })
}

export function useWithingsSegmental(days: number = BODY_TREND_HISTORY_DAYS) {
  return useQuery({
    queryKey: ['withings-segmental', days],
    queryFn: () => fetchJson<WithingsSegmentalResponse>(`${API_BASE}/withings/segmental?days=${days}`),
  })
}

/** Shared 5-day half-life EWMA headline figures (weight in kg, body fat %)
 *  using the same full-history query keys as `/scales`, so the Dashboard,
 *  Food & Body panel, Food Goals, and Body Composition page always agree
 *  and share one cached fetch. */
export function useBodyTrendHeadlines() {
  const weightQuery = useWithingsWeightTrend(BODY_TREND_HISTORY_DAYS)
  const fatQuery = useWithingsFatRatioTrend(BODY_TREND_HISTORY_DAYS)
  const today = localDay()
  const trends = useMemo(
    () => headlineTrends(weightQuery.data?.data, fatQuery.data?.data, today),
    [weightQuery.data, fatQuery.data, today],
  )
  return {
    ...trends,
    weightSeries: weightQuery.data?.data,
    fatSeries: fatQuery.data?.data,
    isLoading: weightQuery.isLoading || fatQuery.isLoading,
  }
}

export function useWithingsMuscleMassTrend(days: number = 365) {
  return useQuery({
    queryKey: ['withings-muscle-mass-trend', days],
    queryFn: () => fetchJson<{ metric: string; data: TrendPoint[]; total: number }>(`${API_BASE}/withings/muscle-mass/trend?days=${days}`),
  })
}

export function useWithingsBloodPressure(days: number = 90) {
  return useQuery({
    queryKey: ['withings-blood-pressure', days],
    queryFn: () => fetchJson<{ data: BloodPressure[]; total: number }>(`${API_BASE}/withings/blood-pressure?days=${days}`),
  })
}

// Auth hooks
export function useWithingsAuthStatus() {
  return useQuery({
    queryKey: ['withings-auth-status'],
    queryFn: () => fetchJson<WithingsAuthStatus>(`${API_BASE}/withings/auth/status`),
  })
}

export function useWithingsConnect() {
  const queryClient = useQueryClient()
  // iOS: the sign-in happens in the in-app browser; look again when it closes.
  useEffect(() => onConnectBrowserClosed(() => {
    queryClient.invalidateQueries({ queryKey: ['withings-auth-status'] })
    queryClient.invalidateQueries({ queryKey: ['withings-sync-status'] })
  }), [queryClient])
  return useMutation({
    // device_connect_started is sent by startConnect, as a beacon before the
    // navigation — a mutation-meta event is lost to it.
    mutationFn: (v: ConnectEntry | { entry: ConnectEntry; returnTo?: string }) =>
      startConnect('withings', typeof v === 'string' ? { entry: v } : v),
  })
}

export function useWithingsDisconnect() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: () => postJson<{ status: string }>(`${API_BASE}/withings/auth/disconnect`),
    onSuccess: () => {
      queryClient.removeQueries({
        predicate: (q) => {
          const k = q.queryKey[0]
          return typeof k === 'string' && k.startsWith('withings-') && k !== 'withings-auth-status'
        },
      })
      queryClient.invalidateQueries({ queryKey: ['withings-auth-status'] })
      queryClient.invalidateQueries({ queryKey: ['withings-summary'] })
    },
  })
}

export function useWithingsSync() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (days?: number) =>
      postJson<{ status: string; message: string }>(`${API_BASE}/withings/sync${days ? `?days=${days}` : ''}`),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['withings-sync-status'] })
      queryClient.invalidateQueries({ queryKey: ['withings-summary'] })
      queryClient.invalidateQueries({ queryKey: ['withings-measurements'] })
      queryClient.invalidateQueries({ queryKey: ['withings-latest'] })
      queryClient.invalidateQueries({ queryKey: ['withings-weight-trend'] })
      queryClient.invalidateQueries({ queryKey: ['withings-fat-ratio-trend'] })
      queryClient.invalidateQueries({ queryKey: ['withings-segmental'] })
    },
  })
}

/** Every cached Withings read: the page's charts and the dashboard's. */
export function invalidateWithingsData(queryClient: ReturnType<typeof useQueryClient>) {
  queryClient.invalidateQueries({
    predicate: (q) => {
      const k = q.queryKey[0]
      return typeof k === 'string' && k.startsWith('withings-')
        && k !== 'withings-sync-status' && k !== 'withings-auto-sync'
    },
  })
}

export function useWithingsSyncStatus() {
  const queryClient = useQueryClient()
  const query = useQuery({
    queryKey: ['withings-sync-status'],
    queryFn: () => fetchJson<WithingsSyncStatus>(`${API_BASE}/withings/sync/status`),
    // While a sync runs: every 2 s for five minutes, then every 30 s.
    refetchInterval: (q) => syncPollInterval('withings', q.state.data),
  })
  // Same as Oura: reload what's shown each time the sync moves on, and once
  // more when it finishes, so nothing needs a page refresh to appear.
  const progress = query.data?.progress
  const running = query.data?.running
  const wasRunning = useRef(false)
  useEffect(() => {
    if (running || wasRunning.current) invalidateWithingsData(queryClient)
    wasRunning.current = !!running
  }, [progress, running, queryClient])
  return query
}

interface AutoSyncResult {
  triggered: boolean
  reason: string
  hours_since_sync?: number | null
  syncing_days?: number
  threshold_hours?: number
}

/**
 * Hook to automatically sync Withings data if stale.
 * Call this on page load to ensure fresh data.
 * Only triggers sync if data is more than 6 hours old.
 */
export function useWithingsAutoSync() {
  const queryClient = useQueryClient()
  return useQuery({
    queryKey: ['withings-auto-sync'],
    queryFn: async () => {
      const result = await postJson<AutoSyncResult>(`${API_BASE}/withings/sync/auto`)
      // A sync started: fetch its status again. That query polls while it
      // runs, and useWithingsSyncStatus reloads the data as it lands and once
      // more when it ends. Every screen that calls this also shows the status.
      if (result.triggered) {
        queryClient.invalidateQueries({ queryKey: ['withings-sync-status'] })
      }
      return result
    },
    staleTime: 5 * 60 * 1000, // Consider fresh for 5 minutes
    refetchOnWindowFocus: false,
    retry: false,
  })
}
