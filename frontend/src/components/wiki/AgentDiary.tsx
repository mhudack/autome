import { useMemo, type CSSProperties, type ReactNode } from 'react'
import { Link } from 'react-router-dom'
import ReactMarkdown from 'react-markdown'
import { safeUrlTransform } from '../../lib/safeMarkdown'
import { PALETTE } from '../charts/colors'
import {
  agentHueIndex,
  CLAUDE_HUE,
  CLAUDE_TEXT_CLS,
  CLAUDE_SLUG,
  formatBlockTime,
  isAllowedAgentHref,
  type AgentTreatment,
  type DiaryAgent,
  type DiaryEntry,
} from '../../lib/agentDiary'

// ─── Time gutter ──────────────────────────────────────────────────

/** The quiet time at the start of a row, on daily notes only (HUD-261).
 *  Desktop only; on a phone the column isn't there at all. Always rendered
 *  at a fixed width on desktop, with or without a time, so a row never
 *  shifts as it opens for editing. */
export function BlockTime({ iso }: { iso: string | null | undefined }) {
  const t = formatBlockTime(iso)
  return (
    <span
      className="hidden sm:block w-16 shrink-0 text-right text-[11px] leading-[24px] tabular-nums text-neutral-400 dark:text-neutral-500 select-none"
      aria-hidden={!t}
    >
      {t ? <time dateTime={iso ?? undefined}>{t}</time> : null}
    </span>
  )
}

/** An outline row's dot. Where the row has a time column (a daily note,
 *  desktop) the time marks the row and the dot goes; on a phone it stays. */
export function BlockBullet({ timed }: { timed: boolean }) {
  return (
    <span
      aria-hidden
      className={`mt-[10px] sm:mt-[9px] w-1.5 h-1.5 rounded-full bg-neutral-400 dark:bg-neutral-500 shrink-0${timed ? ' sm:hidden' : ''}`}
    />
  )
}

// ─── Agent text ───────────────────────────────────────────────────

const WIKILINK_RE = /\[\[([^\[\]\n]{1,500})\]\]/g
const BARE_URL_RE = /(?<![\w<(])(https:\/\/[^\s)<>]+)(?![\w>)])/g
const LINK_CLS = 'text-neutral-900 dark:text-white underline decoration-dotted underline-offset-2 hover:decoration-solid'

/** `[[Title]]` becomes an in-app wiki path before markdown sees it. */
export function preprocessAgentText(md: string): string {
  return md
    .replace(WIKILINK_RE, (_f, target: string) => {
      const label = target.trim().replace(/[\[\]\\]/g, '')
      const path = `/wiki/${encodeURIComponent(target.trim())}`
      return `[${label}](<${path}>)`
    })
    .replace(BARE_URL_RE, '<$1>')
}

/** AI note markdown with unsafe HTML/images/off-allowlist links stripped. */
export function AgentMarkdown({ content, inline = true }: { content: string; inline?: boolean }) {
  const processed = useMemo(() => preprocessAgentText(content), [content])
  return (
    <ReactMarkdown
      urlTransform={safeUrlTransform}
      disallowedElements={['img']}
      components={{
        ...(inline ? { p: ({ children }) => <span>{children}</span> } : {}),
        a: ({ href, children }) => {
          if (!href || !isAllowedAgentHref(href)) return <span>{children}</span>
          if (href.startsWith('/wiki/')) {
            return <Link to={href} onClick={(e) => e.stopPropagation()} className={LINK_CLS}>{children}</Link>
          }
          return (
            <a href={href} target="_blank" rel="noopener noreferrer nofollow" className={`${LINK_CLS} break-all`}>
              {children}
            </a>
          )
        },
        code: ({ children }) => (
          <code className="px-1 py-0.5 rounded text-[0.85em] bg-neutral-100 dark:bg-neutral-800 font-mono">{children}</code>
        ),
      }}
    >
      {processed}
    </ReactMarkdown>
  )
}

// ─── One diary entry, among the user's bullets ────────────────────

const NAME_CLS = 'mr-2 font-mono text-[10px] uppercase tracking-[0.14em] font-semibold whitespace-nowrap'
const TEXT_CLS = 'prose-body text-base sm:text-[15px]'

export function agentHue(slug: string): string {
  if (slug === CLAUDE_SLUG) return CLAUDE_HUE
  return PALETTE[agentHueIndex(slug, PALETTE.length)]
}

/** Read-only: no editor, no click-to-edit, no drag handle. It is never part
 *  of the page's blocks, so nothing here can be saved into the user's note. */
export function AgentEntryRow({
  entry,
  agent,
  treatment,
  timed = false,
  body: bodyOverride,
  actions,
}: {
  entry: DiaryEntry
  agent: DiaryAgent | undefined
  treatment: AgentTreatment
  /** A daily note's time column (HUD-261). With it, on desktop, the rows have
   *  no dots, so the entry's mark moves out of the dot's slot and its text
   *  starts where the user's does: otherwise it reads as nested. */
  timed?: boolean
  /** Claude's notes only (HUD-260): the text replaced by an editor, and the
   *  controls after it. Agent lines pass neither and stay read-only. */
  body?: ReactNode
  actions?: ReactNode
}) {
  const name = agent?.display_name || entry.agent_slug
  const hue = agentHue(entry.agent_slug)
  const body = bodyOverride ?? <AgentMarkdown content={entry.content ?? ''} />

  let inner
  if (treatment === 'band') {
    const band: CSSProperties = { backgroundColor: `${hue}1f` }
    inner = (
      <div className="flex-1 min-w-0 rounded-lg px-2 -mx-0.5" style={band}>
        <div className={`${TEXT_CLS} text-neutral-800 dark:text-neutral-200`}>
          <span
            className="inline-block mr-2 px-1.5 rounded-full border font-mono text-[10px] leading-4 uppercase tracking-[0.14em] font-semibold align-[2px] text-neutral-700 dark:text-neutral-200"
            style={{ borderColor: hue }}
          >
            {name}
          </span>
          {body}
          {actions}
        </div>
      </div>
    )
  } else if (treatment === 'glyph') {
    inner = (
      <>
        <span aria-hidden className={`w-1.5 shrink-0 ${timed ? 'flex sm:hidden' : 'flex'} justify-center text-[9px] leading-[25.6px] sm:leading-[24px] text-neutral-400 dark:text-neutral-500`}>
          ◆
        </span>
        <div className={`flex-1 min-w-0 ${TEXT_CLS} text-neutral-600 dark:text-neutral-400`}>
          <span className={`${NAME_CLS} text-neutral-500 dark:text-neutral-400`}>{name}</span>
          {body}
          {actions}
        </div>
      </>
    )
  } else {
    inner = (
      <div className={`flex-1 min-w-0 border-l-2 pl-2.5 -ml-px ${timed ? 'sm:-ml-1.5 sm:pl-1' : ''} ${TEXT_CLS} text-neutral-800 dark:text-neutral-200`} style={{ borderColor: hue }}>
        <span className={`${NAME_CLS} ${entry.agent_slug === CLAUDE_SLUG ? CLAUDE_TEXT_CLS : ''}`} style={entry.agent_slug === CLAUDE_SLUG ? undefined : { color: hue }}>{name}</span>
        {body}
        {actions}
      </div>
    )
  }

  return (
    <div
      className="flex items-start gap-2 px-1 py-1"
      data-agent-entry={entry.agent_slug}
      data-treatment={treatment}
      draggable={false}
    >
      {timed && <BlockTime iso={entry.created_at} />}
      {inner}
    </div>
  )
}
