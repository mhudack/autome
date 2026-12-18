import { useState } from 'react'
import { Link } from 'react-router-dom'
import { Connect, Connected } from '../components/settings/ClaudeSection'
import { ALWAYS_ALLOW, McpSetup } from '../components/onboarding/McpSetup'
import { Item, ItemHead, SettingsGroup } from '../components/settings/SettingsKit'
import { useClaudeStatus } from '../hooks/useClaude'
import {
  clientNames, connectedClients, examplePrompts, useAiStatus, useOnboarding, useSuggestedQuestions,
} from '../lib/onboarding'

/**
 * AI setup (HUD-296): standalone page for the "Connect your AI" step.
 * Two clearly separated sections, in priority order:
 *   1. Connect your AI app via MCP (Claude, Claude Code, Antigravity, ChatGPT, Codex) — primary
 *   2. Optional: Sign in with Claude for in-app AI features (lab PDF reading,
 *      meal estimates, insights).
 */

function CopyButton({ value }: { value: string }) {
  const [copied, setCopied] = useState(false)
  return (
    <button
      type="button"
      className="shrink-0 min-h-[28px] px-2 text-[10px] uppercase tracking-[0.12em] text-neutral-500 hover:text-neutral-900 dark:hover:text-white"
      onClick={async () => {
        try { await navigator.clipboard.writeText(value); setCopied(true); setTimeout(() => setCopied(false), 1500) } catch { /* no clipboard */ }
      }}
    >
      {copied ? 'Copied' : 'Copy'}
    </button>
  )
}

function ConnectViaMcp() {
  const ai = useAiStatus(true)
  const questions = useSuggestedQuestions()
  const onboarding = useOnboarding()
  const clients = connectedClients(ai.data)
  const connected = !!ai.data?.mcp_granted || clients.length > 0
  const prompts = examplePrompts(onboarding.data?.sources, questions.data?.questions)
  const defaultClient = onboarding.data?.ai === 'chatgpt' ? 'chatgpt' : 'claude'
  const showAlwaysAllow = clients.includes('claude') || (clients.length === 0 && onboarding.data?.ai !== 'chatgpt')

  return (
    <Item>
      <ItemHead
        title="Add Autome to your AI app (MCP)"
        desc="Query your verified genome, medications, and labs from Claude, Claude Code, Antigravity, ChatGPT, or Codex."
      />
      {connected ? (
        <div className="mt-3 space-y-3">
          <p className="text-sm font-semibold text-neutral-900 dark:text-white">
            Connected to {clients.length > 0 ? clientNames(clients) : 'your AI'}
          </p>
          {showAlwaysAllow && (
            <p className="prose-body !max-w-none text-[13px] text-neutral-600 dark:text-neutral-300">
              {ALWAYS_ALLOW}
            </p>
          )}
          {prompts.length > 0 && (
            <>
              <h4 className="text-[10px] font-medium uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500">Try asking</h4>
              <ul className="divide-y divide-neutral-100 dark:divide-neutral-800">
                {prompts.map(q => (
                  <li key={q} className="py-2.5 flex items-center justify-between gap-3">
                    <span className="text-sm text-neutral-900 dark:text-white">{q}</span>
                    <CopyButton value={q} />
                  </li>
                ))}
              </ul>
            </>
          )}
          <details className="pt-2">
            <summary className="cursor-pointer text-[11px] uppercase tracking-[0.12em] text-neutral-500 hover:text-neutral-900 dark:hover:text-white">
              Connect another AI app
            </summary>
            <div className="mt-3">
              <McpSetup defaultClient={defaultClient} />
            </div>
          </details>
        </div>
      ) : (
        <div className="mt-3">
          <McpSetup defaultClient={defaultClient} />
          <p className="mt-2 text-xs text-neutral-500">Waiting for your AI to connect…</p>
        </div>
      )}
    </Item>
  )
}

function SignIn() {
  const { data: status, isLoading } = useClaudeStatus()
  return (
    <Item>
      <ItemHead
        title="Optional: In-app AI with Claude"
        desc="Separate from MCP above — lets Autome use your own Claude account inside the app for scanned lab PDFs, food estimates, and insights."
      />
      <div className="mt-3">
        {isLoading ? null
          : status?.method === 'server' ? <p className="text-sm text-neutral-700 dark:text-neutral-300">Signed in.</p>
          : status?.connected ? <Connected method={status.method} state={status.state} setup />
          : <Connect />}
      </div>
    </Item>
  )
}

export default function ClaudeSetup() {
  return (
    <div className="space-y-4 sm:space-y-6 max-w-2xl">
      <div className="flex items-baseline justify-between gap-3">
        <h1 className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white">Connect your AI</h1>
        <Link to="/" className="text-[10px] uppercase tracking-[0.12em] text-neutral-500 hover:text-neutral-900 dark:hover:text-white">Back</Link>
      </div>
      <SettingsGroup id="claude-setup" title="AI & MCP">
        <ConnectViaMcp />
        <SignIn />
      </SettingsGroup>
    </div>
  )
}
