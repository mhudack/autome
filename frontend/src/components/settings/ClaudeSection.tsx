import { useEffect, useState } from 'react'
import { ACTION_PILL_CLS, FIELD_CLS } from '../common/controls'
import { SECONDARY_PILL_CLS } from '../common/EmptyState'
import { AssistantLoginCard } from '../common/AssistantLogin'
import { ItemHead } from './SettingsKit'
import {
  useClaudeApiKey, useClaudeDisconnect, useClaudeLoginComplete, useClaudeLoginStart,
  useClaudeStatus, useClaudeTest,
} from '../../hooks/useClaude'

/** Settings → Claude. Each person's AI features run on their own Claude:
 *  signed in with their claude.ai account (or an Anthropic API key), run on
 *  the server as their own isolated account, with access to their data only.
 *  The operator's account runs on the server session and keeps the renewal
 *  card it always had. */
export function ClaudeSection() {
  const { data: status, isLoading } = useClaudeStatus()
  // The setup checklist links here as /settings#claude; the section renders
  // after its status loads, so the browser's own jump to the anchor misses.
  useEffect(() => {
    if (!isLoading && window.location.hash === '#claude') {
      document.getElementById('claude')?.scrollIntoView({ behavior: 'smooth', block: 'start' })
    }
  }, [isLoading])
  if (isLoading) return null
  if (status?.method === 'server') return <AssistantLoginCard />

  return (
    <div>
      <ItemHead
        title="Your Claude"
        desc="Food estimates, lab reading and insights run on your own Claude, with access to your data and nothing else."
      />
      <div className="mt-3">
        {status?.method === 'shared' ? (
          // Working already, on Autome's Claude; connecting their own
          // is an option, not a step.
          <div className="space-y-3">
            <p className="text-sm text-neutral-700 dark:text-neutral-300">
              Running on Autome's Claude. Sign in to use your own account instead.
            </p>
            <Connect />
          </div>
        ) : status?.connected ? <Connected method={status.method} state={status.state} /> : <Connect />}
      </div>
    </div>
  )
}

export function Connected({ method, state, setup }: { method: string | null; state: string; setup?: boolean }) {
  const disconnect = useClaudeDisconnect()
  const test = useClaudeTest()
  return (
    <div className="space-y-3">
      <p className="text-sm text-neutral-700 dark:text-neutral-300">
        {setup ? 'Signed in' : 'Connected'} {method === 'api_key' ? 'with an API key' : 'with your Claude account'}
        {state === 'stale' ? ' (signing in again on next use)' : ''}.
      </p>
      <div className="flex flex-wrap items-center gap-2">
        <button type="button" onClick={() => test.mutate()} disabled={test.isPending} className={`${SECONDARY_PILL_CLS} disabled:opacity-50`}>
          {test.isPending ? 'Checking…' : 'Check it works'}
        </button>
        <button type="button" onClick={() => disconnect.mutate()} disabled={disconnect.isPending}
          className="text-[10px] uppercase tracking-[0.12em] text-neutral-500 hover:text-neutral-900 dark:hover:text-white px-2">
          {setup ? 'Sign out' : 'Disconnect'}
        </button>
      </div>
      {test.isSuccess && <p className="text-xs text-neutral-500">Working.</p>}
      {test.isError && <p className="text-xs text-red-600 dark:text-red-400">{(test.error as Error).message}</p>}
    </div>
  )
}

export function Connect() {
  const start = useClaudeLoginStart()
  const complete = useClaudeLoginComplete()
  const apiKey = useClaudeApiKey()
  const [authorizeUrl, setAuthorizeUrl] = useState<string | null>(null)
  const [code, setCode] = useState('')
  const [useKey, setUseKey] = useState(false)
  const [key, setKey] = useState('')

  const begin = () => start.mutate(undefined, {
    onSuccess: (d) => {
      setAuthorizeUrl(d.authorize_url)
      window.open(d.authorize_url, '_blank', 'noreferrer')
    },
  })

  const error = (start.error || complete.error || apiKey.error) as Error | null

  return (
    <div className="space-y-3">
      {useKey ? (
        <div className="space-y-2">
          <div className="flex gap-2">
            <input type="password" value={key} onChange={e => setKey(e.target.value)}
              placeholder="sk-ant-…" autoComplete="off"
              className={`${FIELD_CLS} flex-1 text-sm font-mono`} />
            <button type="button" onClick={() => apiKey.mutate(key.trim())}
              disabled={!key.trim() || apiKey.isPending} className={`${ACTION_PILL_CLS} disabled:opacity-50`}>
              {apiKey.isPending ? 'Saving…' : 'Save'}
            </button>
          </div>
          <button type="button" onClick={() => setUseKey(false)}
            className="text-xs text-neutral-500 underline decoration-dotted underline-offset-2 hover:text-neutral-900 dark:hover:text-white">
            Sign in with Claude instead
          </button>
        </div>
      ) : !authorizeUrl ? (
        <div className="flex flex-wrap items-center gap-3">
          <button type="button" onClick={begin} disabled={start.isPending} className={`${ACTION_PILL_CLS} disabled:opacity-50`}>
            {start.isPending ? 'Opening…' : 'Sign in with Claude'}
          </button>
          <button type="button" onClick={() => setUseKey(true)}
            className="text-xs text-neutral-500 underline decoration-dotted underline-offset-2 hover:text-neutral-900 dark:hover:text-white">
            Use an API key instead
          </button>
        </div>
      ) : (
        <div className="space-y-2">
          <p className="text-sm text-neutral-700 dark:text-neutral-300">
            Approve access on the Claude page that opened
            {' '}(<a href={authorizeUrl} target="_blank" rel="noreferrer" className="underline underline-offset-2">open it again</a>),
            then paste the code it shows:
          </p>
          <div className="flex gap-2">
            <input type="text" value={code} onChange={e => setCode(e.target.value)}
              placeholder="Paste the code" autoComplete="off"
              className={`${FIELD_CLS} flex-1 text-sm font-mono`} />
            <button type="button" onClick={() => complete.mutate(code.trim())}
              disabled={!code.trim() || complete.isPending} className={`${ACTION_PILL_CLS} disabled:opacity-50`}>
              {complete.isPending ? 'Connecting…' : 'Connect'}
            </button>
          </div>
        </div>
      )}

      {error && <p className="text-xs text-red-600 dark:text-red-400">{error.message}</p>}
    </div>
  )
}
