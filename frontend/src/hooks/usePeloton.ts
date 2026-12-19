import { useEffect, useRef } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { syncPollInterval } from '../lib/syncPoll'

const API_BASE = '/api/peloton'

async function fetchJson<T>(url: string): Promise<T> {
  const res = await fetch(url, { credentials: 'include' })
  if (!res.ok) {
    throw new Error(`API error: ${res.status}`)
  }
  return res.json()
}

async function postJson<T>(url: string, body?: unknown): Promise<T> {
  const res = await fetch(url, {
    method: 'POST',
    credentials: 'include',
    headers: body ? { 'Content-Type': 'application/json' } : {},
    body: body ? JSON.stringify(body) : undefined,
  })
  if (!res.ok) {
    const err = await res.json().catch(() => ({ detail: 'Request failed' }))
    throw new Error(err.detail || `API error: ${res.status}`)
  }
  return res.json()
}

export interface PelotonAuthStatus {
  connected: boolean
  has_refresh_token: boolean
  username: string | null
  peloton_user_id: string | null
  last_sync: string | null
  history_complete: boolean
  workout_count: number
  sync_enabled: boolean
}

export interface PelotonSyncStatus {
  running: boolean
  progress: string | null
  error: string | null
  last_sync: string | null
  state: 'running' | 'complete' | 'interrupted' | 'failed' | 'idle'
  history_complete: boolean
}

export type PelotonConnectPayload =
  | { method: 'password'; username: string; password: string }
  | { method: 'token'; access_token?: string; refresh_token?: string }

export function usePelotonAuthStatus() {
  return useQuery<PelotonAuthStatus>({
    queryKey: ['peloton', 'auth-status'],
    queryFn: () => fetchJson<PelotonAuthStatus>(`${API_BASE}/auth/status`),
  })
}

export function usePelotonSyncStatus() {
  const queryClient = useQueryClient()
  const wasRunning = useRef(false)

  const query = useQuery<PelotonSyncStatus>({
    queryKey: ['peloton', 'sync-status'],
    queryFn: () => fetchJson<PelotonSyncStatus>(`${API_BASE}/sync/status`),
    refetchInterval: (q) => syncPollInterval('peloton', q.state.data),
  })

  useEffect(() => {
    const running = !!query.data?.running
    if (wasRunning.current && !running) {
      void queryClient.invalidateQueries({ queryKey: ['peloton'] })
      void queryClient.invalidateQueries({ queryKey: ['workouts'] })
    }
    wasRunning.current = running
  }, [query.data?.running, queryClient])

  return query
}

export function usePelotonConnect() {
  const queryClient = useQueryClient()
  return useMutation({
    gcTime: 0,
    mutationFn: (payload: PelotonConnectPayload) =>
      postJson<{ connected: boolean; username: string | null; sync_started: boolean }>(
        `${API_BASE}/auth/connect`,
        payload,
      ),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ['peloton'] })
      void queryClient.invalidateQueries({ queryKey: ['workouts'] })
    },
  })
}

export function usePelotonSync() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (opts?: { fullHistory?: boolean }) =>
      postJson<{ started: boolean }>(
        `${API_BASE}/sync${opts?.fullHistory ? '?full_history=true' : ''}`,
      ),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ['peloton', 'sync-status'] })
    },
  })
}

export function usePelotonDisconnect() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: () => postJson<{ success: boolean }>(`${API_BASE}/auth/disconnect`),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ['peloton'] })
      void queryClient.invalidateQueries({ queryKey: ['workouts'] })
    },
  })
}
