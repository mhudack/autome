import { useState } from 'react'
import { ACTION_PILL_CLS, FIELD_CLS } from '../common/controls'
import { SECONDARY_PILL_CLS } from '../common/EmptyState'
import { CopyRow } from '../onboarding/McpSetup'
import { Item, ItemHead } from './SettingsKit'
import { useClaudeStatus } from '../../hooks/useClaude'
import {
  useAgyApiKey,
  useAgyDisconnect,
  useAgyLoginComplete,
  useAgyLoginStart,
  useAgyStatus,
  useAgyTest,
  type AgyStatus,
} from '../../hooks/useAgy'

const DEFAULT_SSH_CMD = 'agy login'

function methodLabel(method: AgyStatus['method']): string {
  if (method === 'oauth') return 'with your Google account'
  if (method === 'api_key') return 'with a Gemini API key'
  if (method === 'env_api_key') return 'with the server GEMINI_API_KEY'
  return ''
}

function AgyConnected({ status }: { status: AgyStatus }) {
  const disconnect = useAgyDisconnect()
  const test = useAgyTest()

  return (
    <div className="space-y-3">
      <p className="text-sm text-neutral-700 dark:text-neutral-300">
        Connected {methodLabel(status.method)}.
      </p>
      <div className="flex flex-wrap items-center gap-2">
        <button
          type="button"
          onClick={() => test.mutate()}
          disabled={test.isPending}
          className={`${SECONDARY_PILL_CLS} disabled:opacity-50`}
        >
          {test.isPending ? 'Checking…' : 'Check it works'}
        </button>
        <button
          type="button"
          onClick={() => disconnect.mutate()}
          disabled={disconnect.isPending}
          className="text-[10px] uppercase tracking-[0.12em] text-neutral-500 hover:text-neutral-900 dark:hover:text-white px-2 disabled:opacity-50"
        >
          {disconnect.isPending ? 'Disconnecting…' : 'Disconnect'}
        </button>
      </div>
      {test.isSuccess && (
        <p className={test.data.ok ? 'text-xs text-neutral-500' : 'text-xs text-red-600 dark:text-red-400'}>
          {test.data.ok ? `Working${test.data.detail ? ` — ${test.data.detail}` : '.'}` : test.data.detail}
        </p>
      )}
      {test.isError && (
        <p className="text-xs text-red-600 dark:text-red-400">{(test.error as Error).message}</p>
      )}
      {disconnect.isError && (
        <p className="text-xs text-red-600 dark:text-red-400">{(disconnect.error as Error).message}</p>
      )}
    </div>
  )
}

function AgyConnect({ sshCommand }: { sshCommand: string }) {
  const start = useAgyLoginStart()
  const complete = useAgyLoginComplete()
  const apiKey = useAgyApiKey()
  const [authorizeUrl, setAuthorizeUrl] = useState<string | null>(null)
  const [sessionId, setSessionId] = useState<string | null>(null)
  const [urlError, setUrlError] = useState<string | null>(null)
  const [code, setCode] = useState('')
  const [useKey, setUseKey] = useState(false)
  const [key, setKey] = useState('')

  const beginOAuth = () => {
    setUrlError(null)
    start.mutate(undefined, {
      onSuccess: (d) => {
        if (!d.authorize_url.startsWith('https://accounts.google.com/o/oauth2/')) {
          setUrlError('Unexpected authorization URL returned by server.')
          return
        }
        setAuthorizeUrl(d.authorize_url)
        setSessionId(d.session_id)
        setCode('')
        window.open(d.authorize_url, '_blank', 'noreferrer')
      },
    })
  }

  const submitCode = () => {
    if (!sessionId) return
    complete.mutate(
      { code: code.trim(), session_id: sessionId },
      {
        onSuccess: () => {
          setAuthorizeUrl(null)
          setSessionId(null)
          setCode('')
        },
      },
    )
  }

  const submitKey = () =>
    apiKey.mutate(key.trim(), {
      onSuccess: () => {
        setKey('')
      },
    })

  const error = (start.error || complete.error || apiKey.error) as Error | null

  return (
    <div className="space-y-3">
      {useKey ? (
        <div className="space-y-2">
          <div className="flex gap-2">
            <input
              type="password"
              value={key}
              onChange={(e) => setKey(e.target.value)}
              placeholder="AIza…"
              autoComplete="off"
              className={`${FIELD_CLS} flex-1 text-sm font-mono`}
            />
            <button
              type="button"
              onClick={submitKey}
              disabled={!key.trim() || apiKey.isPending}
              className={`${ACTION_PILL_CLS} disabled:opacity-50`}
            >
              {apiKey.isPending ? 'Saving…' : 'Save'}
            </button>
          </div>
          <p className="text-xs text-neutral-500">
            Stored privately on the server (mode 0600) with <code className="text-neutral-700 dark:text-neutral-300">modelProvider: &quot;gemini&quot;</code>.
          </p>
          <button
            type="button"
            onClick={() => setUseKey(false)}
            className="text-xs text-neutral-500 underline decoration-dotted underline-offset-2 hover:text-neutral-900 dark:hover:text-white"
          >
            Sign in with Google instead
          </button>
        </div>
      ) : !authorizeUrl ? (
        <div className="flex flex-wrap items-center gap-3">
          <button
            type="button"
            onClick={beginOAuth}
            disabled={start.isPending}
            className={`${ACTION_PILL_CLS} disabled:opacity-50`}
          >
            {start.isPending ? 'Starting…' : 'Sign in with Google'}
          </button>
          <button
            type="button"
            onClick={() => setUseKey(true)}
            className="text-xs text-neutral-500 underline decoration-dotted underline-offset-2 hover:text-neutral-900 dark:hover:text-white"
          >
            Use a Gemini API key instead
          </button>
        </div>
      ) : (
        <div className="space-y-2">
          <p className="text-sm text-neutral-700 dark:text-neutral-300">
            Approve access on the Google page that opened{' '}
            (<a href={authorizeUrl} target="_blank" rel="noreferrer" className="underline underline-offset-2">open it again</a>),
            then paste the authorization code it shows:
          </p>
          <div className="flex gap-2">
            <input
              type="text"
              value={code}
              onChange={(e) => setCode(e.target.value)}
              placeholder="Paste the authorization code"
              autoComplete="off"
              className={`${FIELD_CLS} flex-1 text-sm font-mono`}
            />
            <button
              type="button"
              onClick={submitCode}
              disabled={!code.trim() || !sessionId || complete.isPending}
              className={`${ACTION_PILL_CLS} disabled:opacity-50`}
            >
              {complete.isPending ? 'Connecting…' : 'Connect'}
            </button>
          </div>
          <button
            type="button"
            onClick={() => { setAuthorizeUrl(null); setSessionId(null); setCode('') }}
            className="text-xs text-neutral-500 underline decoration-dotted underline-offset-2 hover:text-neutral-900 dark:hover:text-white"
          >
            Cancel
          </button>
        </div>
      )}

      {(urlError || error) && (
        <p className="text-xs text-red-600 dark:text-red-400">{urlError || error?.message}</p>
      )}

      <details className="pt-1">
        <summary className="cursor-pointer text-[11px] uppercase tracking-[0.12em] text-neutral-500 hover:text-neutral-900 dark:hover:text-white">
          Or sign in over SSH
        </summary>
        <div className="mt-2">
          <CopyRow label="SSH" value={sshCommand} />
        </div>
      </details>
    </div>
  )
}

/** Operator-only Settings card for the server's Antigravity CLI (`agy`).
 *  Renders nothing for non-operators (and never queries `/api/agy/login/*`)
 *  so non-operators never hit a 403 polling loop. */
export function AntigravitySection() {
  const { data: claudeStatus, isLoading: claudeLoading } = useClaudeStatus()
  const isOperator = claudeStatus?.method === 'server'
  const { data: status, isLoading } = useAgyStatus(isOperator)

  if (claudeLoading || !isOperator) return null

  const pluginsText =
    status?.plugins && status.plugins.length > 0
      ? ` Plugins: ${status.plugins.join(', ')}.`
      : ''

  let desc: string
  if (isLoading || !status) {
    desc = 'Checking server Antigravity CLI status…'
  } else if (!status.installed) {
    desc = 'Antigravity CLI (agy) is not installed on this server.'
  } else if (status.connected) {
    desc = `Server Antigravity CLI${status.version ? ` v${status.version}` : ''} is signed in and ready for genomics workflows.${pluginsText}`
  } else {
    desc = `Sign in to Antigravity CLI${status.version ? ` v${status.version}` : ''} on the server with Google OAuth or a Gemini API key.${pluginsText}`
  }

  return (
    <Item>
      <ItemHead title="Server Antigravity" desc={desc} />
      {!isLoading && status && status.installed && (
        <div className="mt-3">
          {status.connected ? (
            <AgyConnected status={status} />
          ) : (
            <AgyConnect sshCommand={status.ssh_command || DEFAULT_SSH_CMD} />
          )}
        </div>
      )}
    </Item>
  )
}
