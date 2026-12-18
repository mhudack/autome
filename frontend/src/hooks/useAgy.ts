import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { api } from '../lib/api'

export interface AgyStatus {
  installed: boolean
  version: string | null
  connected: boolean
  method: 'oauth' | 'api_key' | 'env_api_key' | null
  plugins: string[]
  state: 'ok' | 'missing' | 'unavailable'
  ssh_command?: string
}

/** Operator-only on the server: pass `enabled` false for non-operators so
 *  the app never polls a 403. */
export function useAgyStatus(enabled = true) {
  return useQuery({
    queryKey: ['agy-login-status'],
    enabled,
    queryFn: () => api.get<AgyStatus>('/api/agy/login/status'),
    staleTime: 60_000,
    retry: 1,
  })
}

function useInvalidateAgy() {
  const qc = useQueryClient()
  return () => qc.invalidateQueries({ queryKey: ['agy-login-status'] })
}

export function useAgyLoginStart() {
  return useMutation({
    mutationFn: () =>
      api.post<{ authorize_url: string; session_id: string }>('/api/agy/login/start'),
  })
}

export function useAgyLoginComplete() {
  const invalidate = useInvalidateAgy()
  return useMutation({
    mutationFn: (payload: { code: string; session_id: string }) =>
      api.post<AgyStatus>('/api/agy/login/complete', payload),
    onSuccess: invalidate,
  })
}

export function useAgyApiKey() {
  const invalidate = useInvalidateAgy()
  return useMutation({
    mutationFn: (key: string) => api.post<AgyStatus>('/api/agy/login/api-key', { key }),
    onSuccess: invalidate,
  })
}

export function useAgyDisconnect() {
  const invalidate = useInvalidateAgy()
  return useMutation({
    mutationFn: () => api.delete<AgyStatus>('/api/agy/login'),
    onSuccess: invalidate,
  })
}

export function useAgyTest() {
  return useMutation({
    mutationFn: () => api.post<{ ok: boolean; detail: string }>('/api/agy/login/test'),
  })
}
