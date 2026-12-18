/** Agent diaries on the operator's daily note (HUD-240): the pure parts.
 *
 *  Assistants keep their own wikis with a diary
 *  per day. Users can lay those entries in among their own bullets. Everything
 *  here is plain functions so frontend/test_agent_diary.py can run it in node
 *  without a browser. */

export interface DiaryAgent {
  slug: string
  display_name: string
}

export interface DiaryEntry {
  id: number | string
  agent_slug: string
  created_at: string | null
  content: string
  /** One of Claude's AI notes, not an agent's diary line (HUD-260). Same row,
   *  but the user can edit and delete it. */
  ai_note?: boolean
}

export const CLAUDE_SLUG = 'claude'
/** Claude's identity color: a clay orange, outside `PALETTE` so it is no
 *  agent's color. */
export const CLAUDE_HUE = '#cc785c'
/** The name's text color in light mode: CLAUDE_HUE is 3.3:1 on white, too
 *  faint for a 10px label, so the text takes a deeper clay (5.4:1). Dark mode
 *  keeps CLAUDE_HUE (6.4:1 on black). Literal classes, so Tailwind finds them. */
export const CLAUDE_TEXT_LIGHT = '#a8502f'
export const CLAUDE_TEXT_CLS = 'text-[#a8502f] dark:text-[#cc785c]'

/** Which of Claude's notes a page shows (HUD-260), as one rule:
 *  - anyone but the operator: the legacy section, when there is a blob;
 *  - the operator with "Show AI" off: nothing;
 *  - the operator with it on: one row per note ('rows': among the bullets on
 *    a daily note, a list below on any other page), and when there are no
 *    items but a blob exists, the blob as an editable section, so nothing
 *    Claude wrote is hidden. */
export type AiNotesView = 'none' | 'section' | 'rows'
export function aiNotesView(o: {
  mikeOnly: boolean
  showAi: boolean
  items: readonly unknown[] | null | undefined
  blob: string | null | undefined
}): AiNotesView {
  const hasBlob = !!o.blob && o.blob.trim() !== ''
  if (!o.mikeOnly) return hasBlob ? 'section' : 'none'
  if (!o.showAi) return 'none'
  if (Array.isArray(o.items) && o.items.length > 0) return 'rows'
  return hasBlob ? 'section' : 'none'
}

/** Entries oldest first by instant (not by string); no usable time goes last. */
export function sortByTime<E extends { created_at: string | null }>(entries: readonly E[]): E[] {
  const t = (e: E) => { const v = ms(e.created_at); return Number.isNaN(v) ? Infinity : v }
  return entries.map((e, i) => ({ e, i })).sort((a, b) => t(a.e) - t(b.e) || a.i - b.i).map(x => x.e)
}

export interface AgentDiary {
  agents: DiaryAgent[]
  entries: DiaryEntry[]
}

// ─── Interleave ───────────────────────────────────────────────────

export type Interleaved<B> =
  | { kind: 'block'; block: B }
  | { kind: 'agent'; entry: DiaryEntry }

function ms(iso: string | null | undefined): number {
  if (!iso) return NaN
  const t = Date.parse(iso)
  return Number.isNaN(t) ? NaN : t
}

/** Lay agent entries in among the page's TOP-LEVEL blocks by time.
 *
 *  User order is never changed: human blocks stay in position order, and an
 *  entry goes in front of the first block written after it. A block's
 *  children travel inside it, so nothing can land between a bullet and its
 *  children. On a tie the block goes first. A block with no `created_at`
 *  takes nothing in front of it, and an entry with no usable time goes last. */
export function interleave<B extends { created_at?: string | null }>(
  roots: readonly B[],
  entries: readonly DiaryEntry[],
): Interleaved<B>[] {
  const pending = entries
    .map((entry, i) => ({ entry, i, t: ms(entry.created_at) }))
    .sort((a, b) => {
      const at = Number.isNaN(a.t) ? Infinity : a.t
      const bt = Number.isNaN(b.t) ? Infinity : b.t
      return at - bt || a.i - b.i
    })
  const out: Interleaved<B>[] = []
  let k = 0
  for (const block of roots) {
    const bt = ms(block.created_at)
    if (!Number.isNaN(bt)) {
      while (k < pending.length && !Number.isNaN(pending[k].t) && pending[k].t < bt) {
        out.push({ kind: 'agent', entry: pending[k++].entry })
      }
    }
    out.push({ kind: 'block', block })
  }
  while (k < pending.length) out.push({ kind: 'agent', entry: pending[k++].entry })
  return out
}

// ─── Times ────────────────────────────────────────────────────────

/** "9:41 AM" in the reader's own timezone, or '' when there's no time. */
export function formatBlockTime(iso: string | null | undefined): string {
  const t = ms(iso)
  if (Number.isNaN(t)) return ''
  return new Date(t).toLocaleTimeString('en-US', { hour: 'numeric', minute: '2-digit' })
}

// ─── Links ────────────────────────────────────────────────────────

const SITE = typeof window !== 'undefined' ? window.location.origin : 'https://example.com'

function origin(): string {
  return typeof window !== 'undefined' && window.location?.origin ? window.location.origin : SITE
}

/** Whether a link in an agent's text may be followed. Agent text is written
 *  by a model that reads things nobody here controls, so a link is a way to
 *  carry data out with one click. Allowed: Linear, GitHub, and this site,
 *  and in-app wiki paths. Everything else renders as plain text.
 *
 *  Decided on the parsed URL, as the browser will read it, never on how the
 *  string starts (`/\evil.com` starts with a slash and points at evil.com). */
export function isAllowedAgentHref(href: string | null | undefined): boolean {
  const raw = (href ?? '').trim()
  if (!raw) return false
  let u: URL
  try {
    u = new URL(raw, origin())
  } catch {
    return false
  }
  if (u.username || u.password) return false
  const relative = !/^[a-z][a-z0-9+.-]*:/i.test(raw) && !raw.startsWith('//')
  if (relative) {
    // In-app: only the wiki, and only if it stays on our origin.
    return u.origin === new URL(origin()).origin && u.pathname.startsWith('/wiki/')
  }
  if (u.protocol !== 'https:' || u.port) return false
  const host = u.hostname.toLowerCase()
  if (host === 'linear.app') return true
  if (host === new URL(SITE).hostname.toLowerCase()) return true
  if (host === 'github.com') {
    return u.pathname.length > 1
  }
  return false
}

// ─── Treatments ───────────────────────────────────────────────────

/** How an agent entry is set apart from human writing. Three styles
 *  are built so the user can pick; `rule` is the default.
 *    rule  — a 2px left rule and the name, in the agent's muted hue
 *    band  — a muted background band, the name as an outlined chip
 *    glyph — monochrome; a ◆ in place of the bullet, and the name */
export type AgentTreatment = 'rule' | 'band' | 'glyph'
export const AGENT_TREATMENTS: AgentTreatment[] = ['rule', 'band', 'glyph']
export const DEFAULT_TREATMENT: AgentTreatment = 'rule'

const TREATMENT_ALIASES: Record<string, AgentTreatment> = {
  a: 'rule', rule: 'rule', b: 'band', band: 'band', c: 'glyph', glyph: 'glyph',
}

export function parseTreatment(v: string | null | undefined): AgentTreatment | null {
  return v ? TREATMENT_ALIASES[v.toLowerCase()] ?? null : null
}

/** A stable palette index for an agent, so one agent keeps one hue on every
 *  day and every page. */
export function agentHueIndex(slug: string, paletteSize: number): number {
  let h = 0
  for (let i = 0; i < slug.length; i++) h = (h * 31 + slug.charCodeAt(i)) >>> 0
  return paletteSize > 0 ? h % paletteSize : 0
}

// ─── Per-device state ─────────────────────────────────────────────

export const DIARY_ON_KEY = 'wiki.agentDiary.on'
export const DIARY_TREATMENT_KEY = 'wiki.agentDiary.treatment'

export function readLocal(key: string): string | null {
  try {
    return window.localStorage.getItem(key)
  } catch {
    return null
  }
}

export function writeLocal(key: string, value: string | null): void {
  try {
    if (value === null) window.localStorage.removeItem(key)
    else window.localStorage.setItem(key, value)
  } catch {
    /* private window, blocked storage: the toggle just won't stick */
  }
}
