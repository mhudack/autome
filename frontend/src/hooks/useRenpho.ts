import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

export interface RenphoStatus {
  connected: boolean
  synced_at: string | null
}

export interface RenphoSyncResult {
  count: number
  added: number
}

function invalidateRenphoData(queryClient: ReturnType<typeof useQueryClient>) {
  return Promise.all([
    queryClient.invalidateQueries({ queryKey: ['renpho-status'] }),
    queryClient.invalidateQueries({
      predicate: ({ queryKey: [key] }) =>
        typeof key === 'string' &&
        (key.startsWith('withings-') || key === 'energy-balance'),
    }),
  ])
}

async function fetchJson<T>(url: string): Promise<T> {
  const res = await fetch(url, { credentials: 'include', cache: 'no-store' })
  if (!res.ok) {
    throw new Error(`API error: ${res.status}`)
  }
  return res.json()
}

async function sendJson<T>(
  url: string,
  method: 'POST' | 'DELETE',
  body?: unknown,
): Promise<T> {
  const res = await fetch(url, {
    method,
    credentials: 'include',
    headers: body ? { 'Content-Type': 'application/json' } : {},
    body: body ? JSON.stringify(body) : undefined,
  })
  const data = await res.json().catch(() => null)
  if (!res.ok) {
    const detail = typeof data?.detail === 'string' ? data.detail : 'Could not sync RENPHO.'
    throw new Error(detail)
  }
  return data as T
}

export function useRenphoStatus() {
  return useQuery<RenphoStatus>({
    queryKey: ['renpho-status'],
    queryFn: () => fetchJson<RenphoStatus>('/api/renpho/status'),
    retry: false,
  })
}

export function useRenphoConnect() {
  const queryClient = useQueryClient()
  return useMutation<RenphoSyncResult, Error, { email: string; password: string }>({
    gcTime: 0,
    mutationFn: (payload) => sendJson<RenphoSyncResult>('/api/renpho/connect', 'POST', payload),
    onSuccess: () => {
      void invalidateRenphoData(queryClient)
    },
  })
}

export function useRenphoSync() {
  const queryClient = useQueryClient()
  return useMutation<RenphoSyncResult, Error, void>({
    mutationFn: () => sendJson<RenphoSyncResult>('/api/renpho/sync', 'POST'),
    onSuccess: () => {
      void invalidateRenphoData(queryClient)
    },
  })
}

export function useRenphoDisconnect() {
  const queryClient = useQueryClient()
  return useMutation<{ connected: boolean }, Error, void>({
    mutationFn: () => sendJson<{ connected: boolean }>('/api/renpho/connection', 'DELETE'),
    onSuccess: () => {
      void invalidateRenphoData(queryClient)
    },
  })
}
