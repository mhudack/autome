import { useState } from 'react'
import { Connect, Connected } from '../settings/ClaudeSection'
import { useClaudeStatus } from '../../hooks/useClaude'
import { RunningDot } from '../import/ImportProgress'
import { ALWAYS_ALLOW, CopyRow, McpSetup, type McpClient } from './McpSetup'
import {
  clientNames, connectedClients, examplePrompts, useAiStatus, useOnboarding, useSuggestedQuestions,
  type Ai,
} from '../../lib/onboarding'

/**
 * HUD-22, HUD-294: Connect your AI inside the setup wizard.
 *
 * Splits the two distinct AI connections cleanly:
 *   - Primary: Connect your external AI app (Claude, Claude Code, Antigravity,
 *     ChatGPT, or Codex) to Autome's OAuth 2.1 MCP server so it can query your
 *     genome and labs. Completing this marks the step done.
 *   - Optional: Sign in with Claude to power Autome's in-app AI (scanned PDF
 *     reading, meal estimates, insights). Clearly separated and optional so
 *     ChatGPT / Codex users are never blocked or confused.
 */

function InAppClaudeOptional({ ai }: { ai: Ai | null }) {
  const { data: status, isLoading } = useClaudeStatus()
  if (isLoading) return null
  const signedIn = status?.method === 'server' || !!status?.connected
  const prefersClaude = ai === 'claude' || ai === 'both'
  return <InAppClaudeDisclosure status={status} signedIn={signedIn} defaultOpen={!signedIn && prefersClaude} />
}

function InAppClaudeDisclosure({
  status,
  signedIn,
  defaultOpen,
}: {
  status: ReturnType<typeof useClaudeStatus>['data']
  signedIn: boolean
  defaultOpen: boolean
}) {
  // Latch initial open state on mount after loading so completing sign-in
  // inside the panel never snaps <Connected /> shut.
  const [open, setOpen] = useState(defaultOpen)

  return (
    <div className="rounded-xl border border-neutral-200 dark:border-neutral-800 px-4 py-3">
      <button
        type="button"
        aria-expanded={open}
        onClick={() => setOpen(v => !v)}
        className="w-full min-h-[28px] flex items-center justify-between gap-3 text-left"
      >
        <span className="text-xs font-semibold text-neutral-900 dark:text-white">
          In-app AI with your Claude account
        </span>
        <span className="shrink-0 inline-flex items-center gap-2 text-[10px] uppercase tracking-[0.12em] text-neutral-500">
          <span>{signedIn ? 'Signed in' : 'Optional'}</span>
          <span aria-hidden="true" className={`inline-block transition-transform ${open ? 'rotate-90' : ''}`}>›</span>
        </span>
      </button>
      {open && (
        <div className="mt-3 pt-3 border-t border-neutral-100 dark:border-neutral-900 space-y-3">
          <p className="prose-body !max-w-none text-[13px] text-neutral-600 dark:text-neutral-300">
            Separate from the MCP connection above. Signing in lets Autome run your own Claude account inside the app for reading scanned lab PDFs, food estimates, and insights. Skip this if you only use ChatGPT or Codex.
          </p>
          <div>
            {status?.method === 'server' ? (
              <p className="text-sm text-neutral-700 dark:text-neutral-300">Signed in.</p>
            ) : status?.connected ? (
              <Connected method={status.method} state={status.state} setup />
            ) : (
              <Connect />
            )}
          </div>
        </div>
      )}
    </div>
  )
}

export function ConnectAI({ ai }: { ai: Ai | null }) {
  const status = useAiStatus(true)
  const questions = useSuggestedQuestions()
  const onboarding = useOnboarding()

  const clients = connectedClients(status.data)
  const granted = !!status.data?.mcp_granted || clients.length > 0
  const legacyActivated = !!status.data?.activation?.activated
  const prompts = examplePrompts(onboarding.data?.sources, questions.data?.questions)
  const defaultClient: McpClient = ai === 'chatgpt' ? 'chatgpt' : 'claude'
  const showAlwaysAllow = clients.includes('claude') || (clients.length === 0 && ai !== 'chatgpt')

  return (
    <div className="space-y-5">
      {/* Primary: External MCP connector */}
      <section className="space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h3 className="text-xs font-semibold uppercase tracking-[0.14em] text-neutral-900 dark:text-white">
            Add Autome to your AI app (MCP)
          </h3>
          <span
            aria-live="polite"
            className={
              granted
                ? 'inline-flex items-center gap-1.5 rounded-full bg-neutral-900 dark:bg-white px-2.5 py-0.5 text-[10px] uppercase tracking-[0.12em] font-medium text-white dark:text-black'
                : 'inline-flex items-center gap-1.5 rounded-full border border-neutral-200 dark:border-neutral-800 px-2.5 py-0.5 text-[10px] uppercase tracking-[0.12em] text-neutral-500'
            }
          >
            {granted ? (
              <>✓ Connected</>
            ) : legacyActivated ? (
              <>Ready to connect</>
            ) : (
              <>
                <RunningDot />
                Waiting for connection
              </>
            )}
          </span>
        </div>

        {granted ? (
          <div className="space-y-4">
            <div className="rounded-xl border border-neutral-200 dark:border-neutral-800 p-4 space-y-2">
              <p className="text-sm font-semibold text-neutral-900 dark:text-white">
                Connected to {clients.length > 0 ? clientNames(clients) : 'your AI'}.
              </p>
              {showAlwaysAllow && (
                <p className="prose-body !max-w-none text-[13px] text-neutral-600 dark:text-neutral-300">
                  {ALWAYS_ALLOW}
                </p>
              )}
            </div>

            <ExamplePrompts prompts={prompts} loading={questions.isLoading || onboarding.isLoading} />

            <details className="pt-1">
              <summary className="cursor-pointer text-[11px] uppercase tracking-[0.12em] text-neutral-500 hover:text-neutral-900 dark:hover:text-white">
                Connect another AI app
              </summary>
              <div className="mt-3">
                <McpSetup defaultClient={defaultClient} />
              </div>
            </details>
          </div>
        ) : (
          <div className="space-y-4">
            <p className="prose-body !max-w-none text-[13px] text-neutral-600 dark:text-neutral-300">
              Pick the AI app you use below and follow the steps. As soon as you approve access on the Autome page, this step completes automatically.
            </p>
            <McpSetup defaultClient={defaultClient} />
            <p className="text-xs text-neutral-500">
              Waiting for your AI to connect… this page updates automatically once you approve.
            </p>
          </div>
        )}
      </section>

      {/* Optional: In-app Claude sign-in */}
      <InAppClaudeOptional ai={ai} />
    </div>
  )
}

/** Starter questions tailored to the user's data, shown once an AI is connected. */
function ExamplePrompts({ prompts, loading }: { prompts: string[]; loading: boolean }) {
  if (loading) return null
  return (
    <section>
      <h4 className="text-[10px] font-medium uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500">
        Try one of these in your AI
      </h4>
      <ul className="mt-1">
        {prompts.map(p => (
          <li key={p}><CopyRow label="Prompt" value={p} wrap /></li>
        ))}
      </ul>
    </section>
  )
}
