import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { api } from '../lib/api'

/** The person's own Claude: food estimates, lab reading and the rest
 *  run on it. The operator's account runs on the server session instead
 *  (method "server"). */
export interface ClaudeStatus {
  connected: boolean
  /** shared = not connected, running on Autome's own Claude. */
  method: 'claude_ai' | 'api_key' | 'server' | 'shared' | null
  state: string
}

export function useClaudeStatus() {
  return useQuery({
    queryKey: ['claude-status'],
    queryFn: () => api.get<ClaudeStatus>('/api/claude/status'),
    staleTime: 60_000,
    // A broker that's down answers 503; the setup checklist waits on this,
    // so fail after one retry instead of the default backoff (HUD-296).
    retry: 1,
  })
}

function useInvalidate() {
  const qc = useQueryClient()
  return () => qc.invalidateQueries({ queryKey: ['claude-status'] })
}

export function useClaudeLoginStart() {
  return useMutation({
    mutationFn: () => api.post<{ authorize_url: string }>('/api/claude/login/start'),
  })
}

export function useClaudeLoginComplete() {
  const invalidate = useInvalidate()
  return useMutation({
    meta: { event: 'claude_connected', props: () => ({ method: 'claude_ai' }) },
    mutationFn: (code: string) => api.post<ClaudeStatus>('/api/claude/login/complete', { code }),
    onSuccess: invalidate,
  })
}

export function useClaudeApiKey() {
  const invalidate = useInvalidate()
  return useMutation({
    meta: { event: 'claude_connected', props: () => ({ method: 'api_key' }) },
    mutationFn: (key: string) => api.post<ClaudeStatus>('/api/claude/api-key', { key }),
    onSuccess: invalidate,
  })
}

export function useClaudeDisconnect() {
  const invalidate = useInvalidate()
  return useMutation({
    meta: { event: 'claude_disconnected' },
    mutationFn: () => api.post<ClaudeStatus>('/api/claude/disconnect'),
    onSuccess: invalidate,
  })
}

export function useClaudeTest() {
  return useMutation({
    mutationFn: () => api.post<{ ok: boolean; reply: string }>('/api/claude/test'),
  })
}
