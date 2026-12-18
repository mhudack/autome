import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { ItemHead } from '../settings/SettingsKit'

/** In-app renewal of the assistant's claude.ai login.
 *
 * When the server-side session's credentials die, every AI feature dies
 * with them — and the only fix used to be an interactive terminal over
 * SSH. This walks the same OAuth flow from the app: open the claude.ai
 * authorization page, approve, paste the code it shows back here. */

interface CredentialStatus {
  state: 'ok' | 'stale' | 'expired' | 'missing' | 'unknown'
  expires_at: string | null
}

/** Operator-only on the server: pass `enabled` false for anyone whose
 *  assistant isn't the server session, or it polls a 403. */
export function useAssistantStatus(enabled = true) {
  return useQuery({
    queryKey: ['assistant-login-status'],
    enabled,
    queryFn: async (): Promise<CredentialStatus> => {
      const r = await fetch('/api/assistant/login/status', { credentials: 'include' })
      if (!r.ok) throw new Error(`status ${r.status}`)
      return r.json()
    },
    refetchInterval: 5 * 60 * 1000,
  })
}

export function AssistantLoginFlow({ onRenewed }: { onRenewed?: () => void }) {
  const queryClient = useQueryClient()
  const [authorizeUrl, setAuthorizeUrl] = useState<string | null>(null)
  const [code, setCode] = useState('')
  const [done, setDone] = useState(false)

  const start = useMutation({
    mutationFn: async (): Promise<{ authorize_url: string }> => {
      const r = await fetch('/api/assistant/login/start', {
        method: 'POST',
        credentials: 'include',
      })
      if (!r.ok) throw new Error(`start ${r.status}`)
      return r.json()
    },
    onSuccess: (data) => {
      setAuthorizeUrl(data.authorize_url)
      setDone(false)
      window.open(data.authorize_url, '_blank', 'noreferrer')
    },
  })

  const complete = useMutation({
    mutationFn: async () => {
      const r = await fetch('/api/assistant/login/complete', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        credentials: 'include',
        body: JSON.stringify({ code: code.trim() }),
      })
      if (!r.ok) {
        const err = await r.json().catch(() => ({ detail: `HTTP ${r.status}` }))
        throw new Error(typeof err.detail === 'string' ? err.detail : `HTTP ${r.status}`)
      }
      return r.json()
    },
    onSuccess: () => {
      setDone(true)
      setAuthorizeUrl(null)
      setCode('')
      queryClient.invalidateQueries({ queryKey: ['assistant-login-status'] })
      queryClient.invalidateQueries({ queryKey: ['assistant-health'] })
      onRenewed?.()
    },
  })

  if (done) {
    return (
      <p className="text-sm text-neutral-700 dark:text-neutral-300">
        Login renewed — the assistant is restarting and will be back in a few
        seconds.
      </p>
    )
  }

  return (
    <div className="space-y-3">
      {!authorizeUrl ? (
        <button
          onClick={() => start.mutate()}
          disabled={start.isPending}
          className="px-4 py-1.5 rounded-full bg-neutral-900 dark:bg-white text-white dark:text-black text-[11px] uppercase tracking-[0.14em] font-medium hover:opacity-80 transition-opacity disabled:opacity-50"
        >
          {start.isPending ? 'Starting…' : 'Renew login'}
        </button>
      ) : (
        <div className="space-y-2">
          <p className="text-sm text-neutral-700 dark:text-neutral-300">
            A claude.ai authorization page has opened
            {' '}(<a href={authorizeUrl} target="_blank" rel="noreferrer" className="underline underline-offset-2">reopen it</a>).
            Approve it, copy the code it shows, and paste it here:
          </p>
          <div className="flex gap-2">
            <input
              type="text"
              value={code}
              onChange={(e) => setCode(e.target.value)}
              placeholder="Paste the authorization code"
              className="flex-1 px-3 py-2 text-sm border border-neutral-200 dark:border-neutral-800 rounded-xl bg-white dark:bg-black text-neutral-900 dark:text-white placeholder-neutral-400 font-mono"
            />
            <button
              onClick={() => complete.mutate()}
              disabled={!code.trim() || complete.isPending}
              className="px-4 py-1.5 rounded-full bg-neutral-900 dark:bg-white text-white dark:text-black text-[11px] uppercase tracking-[0.14em] font-medium hover:opacity-80 transition-opacity disabled:opacity-50"
            >
              {complete.isPending ? 'Verifying…' : 'Submit'}
            </button>
          </div>
        </div>
      )}
      {(start.isError || complete.isError) && (
        <p className="text-xs text-red-600 dark:text-red-400">
          {(start.error as Error)?.message || (complete.error as Error)?.message}
        </p>
      )}
    </div>
  )
}

/** Settings card: always visible, shows credential state and hosts the
 * renewal flow so it can be exercised before it's an emergency. */
export function AssistantLoginCard() {
  const { data } = useAssistantStatus()
  const state = data?.state ?? 'unknown'
  const healthy = state === 'ok'

  return (
    <div>
      <ItemHead
        title="Server assistant"
        desc={healthy
          ? <>Your AI features run on the server's Claude session. Its login is working
              {data?.expires_at && <>; the current token renews itself and expires {new Date(data.expires_at).toLocaleString('en-US', { hour: 'numeric', minute: '2-digit', month: 'short', day: 'numeric' })}</>}.</>
          : <>Your AI features run on the server's Claude session. Its login is <span className="text-red-600 dark:text-red-400 font-medium">{state}</span>, so they're down until it's renewed.</>}
      />
      <div className="mt-3" />
      <AssistantLoginFlow />
    </div>
  )
}
