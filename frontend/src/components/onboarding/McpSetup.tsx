import { useId, useRef, useState, type KeyboardEvent } from 'react'
import { IS_NATIVE } from '../../lib/config'

export type McpClient = 'claude' | 'claude_code' | 'antigravity' | 'chatgpt' | 'codex'

const CLIENT_TABS: { id: McpClient; label: string }[] = [
  { id: 'claude', label: 'Claude' },
  { id: 'claude_code', label: 'Claude Code' },
  { id: 'antigravity', label: 'Antigravity' },
  { id: 'chatgpt', label: 'ChatGPT' },
  { id: 'codex', label: 'Codex' },
]

export function serverUrl(): string {
  const origin = IS_NATIVE ? ((import.meta.env.VITE_API_ORIGIN as string | undefined) || 'https://example.com') : window.location.origin
  return `${origin}/api/mcp`
}

export function CopyRow({ label, value, wrap = false }: { label: string; value: string; wrap?: boolean }) {
  const [copied, setCopied] = useState(false)
  return (
    <div className="mt-2 flex items-center gap-3 rounded-xl border border-neutral-200 dark:border-neutral-800 px-3 py-2">
      <span className="shrink-0 text-[10px] uppercase tracking-[0.14em] text-neutral-400">{label}</span>
      {wrap ? (
        <span className="flex-1 min-w-0 text-sm text-neutral-900 dark:text-white">{value}</span>
      ) : (
        <code className="flex-1 min-w-0 font-mono text-xs truncate text-neutral-900 dark:text-white">{value}</code>
      )}
      <button
        type="button"
        aria-label={copied ? `Copied ${label}` : `Copy ${label}`}
        className="shrink-0 min-h-[28px] px-2 text-[10px] uppercase tracking-[0.12em] text-neutral-500 hover:text-neutral-900 dark:hover:text-white transition-colors"
        onClick={async () => {
          try { await navigator.clipboard.writeText(value); setCopied(true); setTimeout(() => setCopied(false), 1500) } catch { /* no clipboard */ }
        }}
      >
        {copied ? 'Copied' : 'Copy'}
      </button>
    </div>
  )
}

/**
 * The shared MCP connector guide (HUD-299): client-tabbed setup for Claude
 * (web/desktop), Claude Code (CLI), Antigravity (CLI), ChatGPT, and Codex
 * (CLI). OAuth 2.1 with dynamic client registration handles auth, so nothing
 * asks for a key, client ID, or secret. Claude's steps follow
 * support.claude.com's custom connectors article and ChatGPT's follow
 * developers.openai.com/apps-sdk/deploy/connect-chatgpt; their menus move, so
 * check those pages when this stops matching.
 */

const STEP_LIST_CLS = 'mt-3 space-y-2 prose-body !max-w-none text-[15px] text-neutral-700 dark:text-neutral-300 list-decimal list-outside pl-5'
const LINK_CLS = 'underline decoration-dotted underline-offset-2 hover:decoration-solid hover:text-neutral-900 dark:hover:text-white'

/** HUD-327: Claude asks before every tool call until told otherwise. Only the
 *  lookup tools get Always allow: the ones that log or edit stay on Ask, the
 *  one guard against text inside stored data steering a write. The menu path
 *  isn't named because it moves between Claude versions. */
export const ALWAYS_ALLOW = "In Claude's tool permissions for Autome, set the tools that only look things up to Always allow and leave the ones that log or edit on Ask. Otherwise Claude asks before every lookup."

const CLAUDE_HELP = 'https://support.claude.com/en/articles/11175166-get-started-with-custom-connectors-using-remote-mcp'
const CHATGPT_HELP = 'https://developers.openai.com/apps-sdk/deploy/connect-chatgpt'

export function McpSetup({
  defaultClient,
  chatgptOpen = false,
}: {
  defaultClient?: McpClient
  chatgptOpen?: boolean
}) {
  const preferred: McpClient = defaultClient ?? (chatgptOpen ? 'chatgpt' : 'claude')
  // Follow `defaultClient` as onboarding data loads asynchronously until the
  // user explicitly selects a tab.
  const [selectedClient, setSelectedClient] = useState<McpClient | null>(null)
  const client: McpClient = selectedClient ?? preferred
  const idPrefix = useId()
  const tabRefs = useRef<(HTMLButtonElement | null)[]>([])

  const url = serverUrl()
  const claudeCodeCmd = `claude mcp add --transport http autome ${url}`
  const antigravityCmd = `agy mcp add autome ${url}`
  const codexCmd = `codex mcp add autome --url ${url}`

  const selectTab = (index: number, focusTab: boolean) => {
    const target = CLIENT_TABS[index]
    if (!target) return
    setSelectedClient(target.id)
    const el = tabRefs.current[index]
    if (el) {
      el.scrollIntoView({ block: 'nearest', inline: 'nearest' })
      if (focusTab) el.focus()
    }
  }

  const onTabKeyDown = (e: KeyboardEvent<HTMLButtonElement>, index: number) => {
    let next: number | null = null
    if (e.key === 'ArrowRight') next = (index + 1) % CLIENT_TABS.length
    else if (e.key === 'ArrowLeft') next = (index - 1 + CLIENT_TABS.length) % CLIENT_TABS.length
    else if (e.key === 'Home') next = 0
    else if (e.key === 'End') next = CLIENT_TABS.length - 1
    if (next !== null) {
      e.preventDefault()
      selectTab(next, true)
    }
  }

  return (
    <div className="space-y-4">
      <div
        role="tablist"
        aria-label="Choose your AI app"
        className="flex flex-nowrap overflow-x-auto gap-1 border-b border-neutral-200 dark:border-neutral-800"
      >
        {CLIENT_TABS.map((t, i) => {
          const selected = client === t.id
          return (
            <button
              key={t.id}
              ref={el => { tabRefs.current[i] = el }}
              type="button"
              role="tab"
              id={`${idPrefix}-tab-${t.id}`}
              aria-selected={selected}
              tabIndex={selected ? 0 : -1}
              onClick={() => selectTab(i, false)}
              onKeyDown={(e) => onTabKeyDown(e, i)}
              className="relative flex-none min-h-[36px] px-3 py-2 text-[11px] uppercase tracking-[0.12em] whitespace-nowrap transition-colors text-neutral-500 dark:text-neutral-400 hover:text-neutral-900 dark:hover:text-white aria-selected:text-neutral-900 dark:aria-selected:text-white aria-selected:after:content-[''] aria-selected:after:absolute aria-selected:after:inset-x-0 aria-selected:after:bottom-0 aria-selected:after:border-b-2 aria-selected:after:border-neutral-900 dark:aria-selected:after:border-white"
            >
              {t.label}
            </button>
          )
        })}
      </div>

      {/* Claude (web & desktop) */}
      <div
        role="tabpanel"
        aria-labelledby={`${idPrefix}-tab-claude`}
        hidden={client !== 'claude'}
      >
        <div className="space-y-3">
          <CopyRow label="Server URL" value={url} />
          <ol className={STEP_LIST_CLS}>
            <li>On <strong className="font-semibold text-neutral-900 dark:text-white">claude.ai</strong> or in the Claude desktop app, open <strong className="font-semibold text-neutral-900 dark:text-white">Customize → Connectors</strong> <span className="text-neutral-500">(Settings → Connectors in older versions)</span>.</li>
            <li>Click <strong className="font-semibold text-neutral-900 dark:text-white">Add custom connector</strong>, name it <strong className="font-semibold text-neutral-900 dark:text-white">Autome</strong>, and paste the Server URL above.</li>
            <li>Leave any OAuth client fields empty, then click <strong className="font-semibold text-neutral-900 dark:text-white">Add</strong>.</li>
            <li>Click <strong className="font-semibold text-neutral-900 dark:text-white">Connect</strong> and approve access on the Autome page that opens.</li>
            <li>{ALWAYS_ALLOW}</li>
          </ol>
          <p className="text-xs text-neutral-500">
            A connector added on the web or desktop also shows up in Claude&apos;s mobile apps.{' '}
            <a href={CLAUDE_HELP} target="_blank" rel="noreferrer" className={LINK_CLS}>Claude&apos;s guide</a>
          </p>
        </div>
      </div>

      {/* Claude Code (CLI) */}
      <div
        role="tabpanel"
        aria-labelledby={`${idPrefix}-tab-claude_code`}
        hidden={client !== 'claude_code'}
      >
        <div className="space-y-3">
          <CopyRow label="Command" value={claudeCodeCmd} />
          <ol className={STEP_LIST_CLS}>
            <li>Run the command above in your terminal to add Autome as an HTTP MCP server.</li>
            <li>Start Claude Code, run <code className="text-xs text-neutral-900 dark:text-white">/mcp</code>, pick <strong className="font-semibold text-neutral-900 dark:text-white">autome</strong>, and select <strong className="font-semibold text-neutral-900 dark:text-white">Authenticate</strong>.</li>
            <li>Approve access on the Autome page that opens in your browser.</li>
          </ol>
          <p className="text-xs text-neutral-500">
            Works in Claude Code CLI and IDE extensions. OAuth 2.1 refreshes automatically.
          </p>
        </div>
      </div>

      {/* Antigravity (CLI) */}
      <div
        role="tabpanel"
        aria-labelledby={`${idPrefix}-tab-antigravity`}
        hidden={client !== 'antigravity'}
      >
        <div className="space-y-3">
          <CopyRow label="Command" value={antigravityCmd} />
          <ol className={STEP_LIST_CLS}>
            <li>Run the command above in your terminal to add Autome as an HTTP MCP server.</li>
            <li>Start <code className="text-xs text-neutral-900 dark:text-white">agy</code> (or run <code className="text-xs text-neutral-900 dark:text-white">/mcp</code> inside Antigravity CLI) and complete OAuth sign-in for <strong className="font-semibold text-neutral-900 dark:text-white">autome</strong>.</li>
            <li>Approve access on the Autome page that opens in your browser.</li>
          </ol>
          <p className="text-xs text-neutral-500">
            Google&apos;s pre-installed <code className="text-xs text-neutral-700 dark:text-neutral-300">science</code>/<code className="text-xs text-neutral-700 dark:text-neutral-300">genomics</code> plugin works right alongside Autome&apos;s MCP tools.
          </p>
        </div>
      </div>

      {/* ChatGPT */}
      <div
        role="tabpanel"
        aria-labelledby={`${idPrefix}-tab-chatgpt`}
        hidden={client !== 'chatgpt'}
      >
        <div className="space-y-3">
          <CopyRow label="Server URL" value={url} />
          <ol className={STEP_LIST_CLS}>
            <li>Open <strong className="font-semibold text-neutral-900 dark:text-white">chatgpt.com/plugins</strong>, click <strong className="font-semibold text-neutral-900 dark:text-white">+</strong>, then select <strong className="font-semibold text-neutral-900 dark:text-white">Add custom MCP server</strong>.</li>
            <li>Name it <strong className="font-semibold text-neutral-900 dark:text-white">Autome</strong>, paste the Server URL above, and choose <strong className="font-semibold text-neutral-900 dark:text-white">OAuth</strong> for authentication.</li>
            <li>Select <strong className="font-semibold text-neutral-900 dark:text-white">I understand and want to continue</strong>, click <strong className="font-semibold text-neutral-900 dark:text-white">Create as a plugin</strong>, and approve on the Autome page.</li>
            <li>In a new chat, type <code className="text-xs text-neutral-900 dark:text-white">@</code> and choose <strong className="font-semibold text-neutral-900 dark:text-white">Autome</strong>.</li>
          </ol>
          <p className="text-xs text-neutral-500">
            Needs ChatGPT Plus, Pro, Business, Enterprise or Edu.{' '}
            <a href={CHATGPT_HELP} target="_blank" rel="noreferrer" className={LINK_CLS}>OpenAI&apos;s guide</a>
          </p>
        </div>
      </div>

      {/* Codex (CLI) */}
      <div
        role="tabpanel"
        aria-labelledby={`${idPrefix}-tab-codex`}
        hidden={client !== 'codex'}
      >
        <div className="space-y-3">
          <CopyRow label="Command" value={codexCmd} />
          <ol className={STEP_LIST_CLS}>
            <li>Run the command above in your terminal to register Autome.</li>
            <li>Run <code className="text-xs text-neutral-900 dark:text-white">codex mcp login autome</code> (or run <code className="text-xs text-neutral-900 dark:text-white">/mcp</code> inside Codex) to start OAuth sign-in.</li>
            <li>Approve access on the Autome page that opens in your browser.</li>
          </ol>
          <p className="text-xs text-neutral-500">
            Uses OAuth 2.1 with dynamic client registration.
          </p>
        </div>
      </div>

      <p className="text-xs text-neutral-500">
        You&apos;ll be asked to sign in to Autome and approve access. No keys or secrets needed.
      </p>
    </div>
  )
}
