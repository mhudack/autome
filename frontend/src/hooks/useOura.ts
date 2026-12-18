import { useEffect, useRef } from 'react'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { syncPollInterval } from '../lib/syncPoll'
import { onConnectBrowserClosed, startConnect, type ConnectEntry } from '../lib/deviceConnect'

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

export interface OuraSummary {
  total_days: number
  first_date: string | null
  last_date: string | null
  avg_sleep_score: number | null
  avg_activity_score: number | null
  avg_readiness_score: number | null
  avg_steps: number | null
  avg_active_calories: number | null
  total_heart_rate_records: number
  avg_stress_high: number | null
  avg_recovery_high: number | null
  avg_spo2?: number | null
  avg_bdi?: number | null
}

export interface DailySleep {
  id: string
  day: string
  score: number | null
  contributors_deep_sleep: number | null
  contributors_efficiency: number | null
  contributors_latency: number | null
  contributors_rem_sleep: number | null
  contributors_restfulness: number | null
  contributors_timing: number | null
  contributors_total_sleep: number | null
}

export interface DailyActivity {
  id: string
  day: string
  score: number | null
  active_calories: number | null
  steps: number | null
  total_calories: number | null
  high_activity_time: number | null
  medium_activity_time: number | null
  low_activity_time: number | null
  sedentary_time: number | null
}

export interface DailyReadiness {
  id: string
  day: string
  score: number | null
  temperature_deviation: number | null
  contributors_activity_balance: number | null
  contributors_hrv_balance: number | null
  contributors_resting_heart_rate: number | null
  contributors_sleep_balance: number | null
}

export interface HeartRatePoint {
  timestamp: string
  bpm: number
  source: string | null
}

export interface TrendPoint {
  day: string
  value: number | null
}

export interface DailyStress {
  id: string
  day: string
  stress_high: number | null
  recovery_high: number | null
  day_summary: string | null
}

export interface DailySpo2Point {
  day: string
  spo2_average: number | null
  breathing_disturbance_index: number | null
}

export interface OuraSpo2Response {
  data: DailySpo2Point[]
  total: number
  latest: DailySpo2Point | null
  avg_spo2: number | null
  min_spo2: number | null
  avg_bdi: number | null
  max_bdi: number | null
}

export interface DailyScores {
  day: string
  sleep_score: number | null
  activity_score: number | null
  readiness_score: number | null
  steps: number | null
  active_calories: number | null
  /** Seconds asleep in the night's main sleep session (naps excluded). */
  total_sleep_duration: number | null
  /** Average HRV in ms over that same session. */
  average_hrv: number | null
  stress_high: number | null
  recovery_high: number | null
  stress_summary: string | null
}

export interface Workout {
  id: string
  day: string
  activity: string | null
  start_datetime: string | null
  end_datetime: string | null
  duration: number | null
  distance: number | null
  calories: number | null
  average_heart_rate: number | null
  max_heart_rate: number | null
  source: string | null
  intensity: string | null
  label: string | null
}

export interface WorkoutSummary {
  total_workouts: number
  total_duration_seconds: number | null
  total_calories: number | null
  total_distance_meters: number | null
  by_activity: { activity: string; count: number; total_duration: number; avg_hr: number | null }[]
}

export function useOuraSummary(days?: number) {
  return useQuery({
    queryKey: ['oura-summary', days],
    queryFn: () => fetchJson<OuraSummary>(`${API_BASE}/oura/summary${days ? `?days=${days}` : ''}`),
  })
}

export function useOuraSleep(days: number = 30) {
  return useQuery({
    queryKey: ['oura-sleep', days],
    queryFn: () => fetchJson<{ data: DailySleep[]; total: number }>(`${API_BASE}/oura/sleep?days=${days}`),
  })
}

export function useOuraActivity(days: number = 30) {
  return useQuery({
    queryKey: ['oura-activity', days],
    queryFn: () => fetchJson<{ data: DailyActivity[]; total: number }>(`${API_BASE}/oura/activity?days=${days}`),
  })
}

export function useOuraReadiness(days: number = 30) {
  return useQuery({
    queryKey: ['oura-readiness', days],
    queryFn: () => fetchJson<{ data: DailyReadiness[]; total: number }>(`${API_BASE}/oura/readiness?days=${days}`),
  })
}

export function useOuraStress(days: number = 30) {
  return useQuery({
    queryKey: ['oura-stress', days],
    queryFn: () => fetchJson<{ data: DailyStress[]; total: number }>(`${API_BASE}/oura/stress?days=${days}`),
  })
}

export function useOuraSpo2(days: number = 30) {
  return useQuery<OuraSpo2Response>({
    queryKey: ['oura-spo2', days],
    queryFn: () => fetchJson<OuraSpo2Response>(`${API_BASE}/oura/spo2?days=${days}`),
  })
}

export function useOuraHeartRate(date: string) {
  return useQuery({
    queryKey: ['oura-heart-rate', date],
    queryFn: () => fetchJson<{ data: HeartRatePoint[]; total: number }>(`${API_BASE}/oura/heart-rate?date=${date}`),
    enabled: !!date,
  })
}

export function useOuraDaily(day: string) {
  return useQuery({
    queryKey: ['oura-daily', day],
    queryFn: () => fetchJson<{
      day: string
      sleep: DailySleep | null
      activity: DailyActivity | null
      readiness: DailyReadiness | null
      sleep_sessions: any[]
      heart_rate_summary: { min_hr: number; max_hr: number; avg_hr: number; data_points: number } | null
    }>(`${API_BASE}/oura/daily/${day}`),
    enabled: !!day,
  })
}

export function useOuraTrend(metric: string, days: number = 30) {
  return useQuery({
    queryKey: ['oura-trend', metric, days],
    queryFn: () => fetchJson<{ metric: string; data: TrendPoint[]; total: number }>(`${API_BASE}/oura/trends/${metric}?days=${days}`),
    enabled: !!metric,
  })
}

export function useOuraScores(days: number = 7) {
  return useQuery({
    queryKey: ['oura-scores', days],
    queryFn: () => fetchJson<{ data: DailyScores[]; total: number }>(`${API_BASE}/oura/scores?days=${days}`),
  })
}

export function useOuraWorkouts(days: number = 30) {
  return useQuery({
    queryKey: ['oura-workouts', days],
    queryFn: () => fetchJson<{ data: Workout[]; total: number }>(`${API_BASE}/oura/workouts?days=${days}`),
  })
}

export function useOuraWorkoutSummary(days: number = 30) {
  return useQuery({
    queryKey: ['oura-workout-summary', days],
    queryFn: () => fetchJson<WorkoutSummary>(`${API_BASE}/oura/workouts/summary?days=${days}`),
  })
}

// Aggregation periods for time-based summaries
export type AggregationPeriod = 'day' | 'week' | 'month' | 'quarter' | 'semester' | 'year'

export const AGGREGATION_PERIODS: { value: AggregationPeriod; label: string; periodsBack: number }[] = [
  { value: 'day', label: 'Daily', periodsBack: 30 },
  { value: 'week', label: 'Weekly', periodsBack: 12 },
  { value: 'month', label: 'Monthly', periodsBack: 12 },
  { value: 'quarter', label: 'Quarterly', periodsBack: 8 },
  { value: 'semester', label: 'Semester', periodsBack: 4 },
  { value: 'year', label: 'Yearly', periodsBack: 5 },
]

export interface WorkoutPeriodActivity {
  activity: string
  count: number
  duration_seconds: number | null
  calories: number | null
}

export interface WorkoutPeriod {
  period: string
  period_start: string
  period_end: string
  workout_count: number
  total_duration_seconds: number | null
  total_calories: number | null
  total_distance_meters: number | null
  avg_heart_rate: number | null
  activities: WorkoutPeriodActivity[]
}

export interface WorkoutAggregatedResponse {
  period_type: string
  periods_back: number
  date_range: { start: string; end: string }
  periods: WorkoutPeriod[]
}

export function useOuraWorkoutsAggregated(period: AggregationPeriod = 'month', periodsBack: number = 6) {
  return useQuery({
    queryKey: ['oura-workouts-aggregated', period, periodsBack],
    queryFn: () => fetchJson<WorkoutAggregatedResponse>(`${API_BASE}/oura/workouts/aggregated?period=${period}&periods_back=${periodsBack}`),
  })
}

// Auth types
export interface OuraAuthStatus {
  /** A live grant, or one that can still be renewed. Not "a row exists in
   *  oauth_tokens", which is what it used to mean and why a dead connection
   *  showed a green dot for a day. */
  connected: boolean
  has_token: boolean
  /** The access token's own clock has run out. Normal: the refresh renews it
   *  silently, and the status check does that renewal itself. */
  expired: boolean
  /** The refresh was refused. Only re-authorising fixes this. */
  needs_reauth: boolean
  /** What Oura said when it refused. */
  auth_error: string | null
  has_credentials: boolean
  expires_at?: string | null
  last_token_update?: string | null
  scope?: string | null
  /** The most recent sync of anything — "when did this last work". */
  last_sync?: string | null
  sync_state?: Array<{
    data_type: string
    last_sync_date: string | null
    last_sync_time: string | null
    total_records: number | null
  }>
}

export interface OuraSyncStatus {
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

// Auth hooks
export function useOuraAuthStatus() {
  return useQuery({
    queryKey: ['oura-auth-status'],
    queryFn: () => fetchJson<OuraAuthStatus>(`${API_BASE}/oura/auth/status`),
    // Coming back from the OAuth redirect, the answer from thirty seconds ago
    // is the wrong one.
    staleTime: 15_000,
  })
}

export function useOuraConnect() {
  const queryClient = useQueryClient()
  // iOS: the sign-in happens in the in-app browser; when it closes, look
  // again — the first sync is already running if it worked.
  useEffect(() => onConnectBrowserClosed(() => {
    queryClient.invalidateQueries({ queryKey: ['oura-auth-status'] })
    queryClient.invalidateQueries({ queryKey: ['oura-sync-status'] })
  }), [queryClient])
  return useMutation({
    // device_connect_started is sent by startConnect, as a beacon before the
    // navigation — a mutation-meta event is lost to it.
    mutationFn: (v: ConnectEntry | { entry: ConnectEntry; returnTo?: string }) =>
      startConnect('oura', typeof v === 'string' ? { entry: v } : v),
  })
}

export function useOuraDisconnect() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: () => postJson<{ status: string }>(`${API_BASE}/oura/auth/disconnect`),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['oura-auth-status'] })
      invalidateOuraData(queryClient)
    },
  })
}

export function useOuraSync() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (days?: number) =>
      postJson<{ status: string; message: string }>(`${API_BASE}/oura/sync${days ? `?days=${days}` : ''}`),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['oura-sync-status'] })
      // Invalidate all oura data queries after sync
      queryClient.invalidateQueries({ queryKey: ['oura-summary'] })
      queryClient.invalidateQueries({ queryKey: ['oura-sleep'] })
      queryClient.invalidateQueries({ queryKey: ['oura-activity'] })
      queryClient.invalidateQueries({ queryKey: ['oura-readiness'] })
      queryClient.invalidateQueries({ queryKey: ['oura-scores'] })
      queryClient.invalidateQueries({ queryKey: ['oura-spo2'] })
    },
  })
}

/** Every cached Oura read: the page's modules and the dashboard's. */
export function invalidateOuraData(queryClient: ReturnType<typeof useQueryClient>) {
  queryClient.invalidateQueries({
    predicate: (q) => {
      const k = q.queryKey[0]
      return typeof k === 'string' && k.startsWith('oura-')
        && k !== 'oura-sync-status' && k !== 'oura-auto-sync'
    },
  })
}

export function useOuraSyncStatus() {
  const queryClient = useQueryClient()
  const query = useQuery({
    queryKey: ['oura-sync-status'],
    queryFn: () => fetchJson<OuraSyncStatus>(`${API_BASE}/oura/sync/status`),
    // While a sync runs: every 2 s for five minutes, then every 30 s.
    refetchInterval: (q) => syncPollInterval('oura', q.state.data),
  })
  // The sync saves one collection at a time, so reload what's shown each
  // time it moves on (sleep lands first), and once more when it finishes —
  // nothing needs a page refresh to appear.
  const progress = query.data?.progress
  const running = query.data?.running
  const wasRunning = useRef(false)
  useEffect(() => {
    if (running || wasRunning.current) invalidateOuraData(queryClient)
    wasRunning.current = !!running
  }, [progress, running, queryClient])
  return query
}

// Webhook types and hooks
export interface WebhookStatus {
  active: boolean
  count: number
  subscriptions: {
    id: string
    data_type: string
    event_type: string
    callback_url: string
    expiration_time: string | null
    created_at: string
  }[]
}

export function useOuraWebhookStatus() {
  return useQuery({
    queryKey: ['oura-webhook-status'],
    queryFn: () => fetchJson<WebhookStatus>(`${API_BASE}/oura/webhooks/status`),
  })
}

export function useOuraSubscribeWebhooks() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: () => postJson<{ subscriptions: unknown[]; callback_url: string }>(`${API_BASE}/oura/webhooks/subscribe`),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['oura-webhook-status'] })
    },
  })
}

export function useOuraUnsubscribeWebhooks() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async () => {
      const response = await fetch(`${API_BASE}/oura/webhooks/unsubscribe`, { method: 'DELETE' })
      if (!response.ok) throw new Error('Failed to unsubscribe')
      return response.json()
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['oura-webhook-status'] })
    },
  })
}

interface AutoSyncResult {
  triggered: boolean
  reason: string
  hours_since_sync?: number | null
  syncing_days?: number
  threshold_hours?: number
}

/**
 * Hook to automatically sync Oura data if stale.
 * Call this on page load to ensure fresh data.
 * Only triggers sync if data is more than 6 hours old.
 */
export function useOuraAutoSync() {
  const queryClient = useQueryClient()
  return useQuery({
    queryKey: ['oura-auto-sync'],
    queryFn: async () => {
      const result = await postJson<AutoSyncResult>(`${API_BASE}/oura/sync/auto`)
      // A sync started: fetch its status again. That query polls while it
      // runs, and useOuraSyncStatus reloads the data as it lands and once
      // more when it ends. Every screen that calls this also shows the status.
      if (result.triggered) {
        queryClient.invalidateQueries({ queryKey: ['oura-sync-status'] })
      }
      return result
    },
    staleTime: 5 * 60 * 1000, // Consider fresh for 5 minutes
    refetchOnWindowFocus: false,
    retry: false,
  })
}

export interface Zone2Response {
  zone2: { min_bpm: number; max_bpm: number }
  weekly_goal_minutes: number
  daily: { date: string; minutes: number }[]
  weekly: { week_start: string; minutes: number; goal: number; pct: number }[]
  this_week: { minutes: number; goal: number; pct: number }
}

/** Time in HR zone 2 per day, with the weekly goal. */
export function useZone2(days: number = 56) {
  return useQuery({
    queryKey: ['oura-zone2', days],
    queryFn: () => fetchJson<Zone2Response>(`${API_BASE}/oura/zone2?days=${days}`),
  })
}

export interface OuraCardiovascularAge {
  data: { day: string; value: number }[]
  latest: { day: string; value: number } | null
  chronological_age: number | null
}

/** Oura's daily vascular-age estimate. Empty until the Oura token carries the
 *  `heart_health` scope — reconnecting Oura is what grants it. */
export function useOuraCardiovascularAge(days = 180) {
  return useQuery<OuraCardiovascularAge>({
    queryKey: ['oura-cardiovascular-age', days],
    queryFn: () => fetchJson<OuraCardiovascularAge>(`${API_BASE}/oura/cardiovascular-age?days=${days}`),
  })
}

export interface Vo2MaxReading {
  day: string
  value: number
  source: 'oura' | 'apple_health' | 'lab'
  method: string
}

export interface Vo2MaxFreshness {
  last_measured: string | null
  days_ago: number | null
  out_of_date: boolean
  out_of_date_after_days: number
}

export interface OuraVo2Max {
  data: Vo2MaxReading[]
  all_time_data: Vo2MaxReading[]
  latest: Vo2MaxReading | null
  delta: number | null
  source: 'oura' | 'apple_health' | 'lab' | null
  age_years: number | null
  sex: string | null
  freshness?: Vo2MaxFreshness | null
}

/** Unified VO2 max series (Oura > Apple Health, Lab/CPET overrides; HUD-489). */
export function useOuraVo2Max(days = 365) {
  return useQuery<OuraVo2Max>({
    queryKey: ['oura-vo2-max', days],
    queryFn: () => fetchJson<OuraVo2Max>(`${API_BASE}/oura/vo2-max?days=${days}`),
  })
}
