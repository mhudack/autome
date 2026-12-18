/**
 * Support and feedback (HUD-68): the shapes, the words and the calls.
 *
 * Every support screen goes through this module, so a kind or a status has
 * one label everywhere it appears and the API's shape is written down once.
 *
 * Three rules that come from the security checklist
 * (docs/plans/hud-68-support.security.md) and are kept here:
 *
 *  - Message text is health data. It is rendered as React text nodes only —
 *    no markdown, no HTML, no auto-linking — and it never goes to analytics.
 *  - A report about a record carries a reference (table + id), never a copy
 *    of the record. What's attached automatically is listed on screen before
 *    sending, from `contextRows()`, which reads the same object that is sent.
 *  - Analytics get two enums: the kind and the entry point.
 */
import { App as CapApp } from '@capacitor/app'
import { IS_NATIVE } from './config'
import { routeShape } from './analytics'

// ─── Words ─────────────────────────────────────────────────────────────

export const KINDS = ['problem', 'question', 'idea', 'other'] as const
export type SupportKind = typeof KINDS[number]

export const KIND_LABEL: Record<SupportKind, string> = {
  problem: "Something's wrong",
  question: 'A question',
  idea: 'An idea',
  other: 'Other',
}

export const STATUSES = ['open', 'waiting', 'resolved'] as const
export type SupportStatus = typeof STATUSES[number]

/** The person's words for a status. */
export const STATUS_LABEL: Record<SupportStatus, string> = {
  open: 'Open',
  waiting: 'Waiting on you',
  resolved: 'Resolved',
}

/** The operator's words for the same statuses: "waiting on you" is about
 *  the person, so the inbox says who it's waiting on. */
export const OPERATOR_STATUS_LABEL: Record<SupportStatus, string> = {
  open: 'Open',
  waiting: 'Waiting on them',
  resolved: 'Resolved',
}

/** Where a request was started from. */
export type SupportEntry = 'menu' | 'cmdk' | 'record' | 'mcp'

export const MESSAGE_MAX = 5000
export const SCREENSHOT_MAX_BYTES = 10 * 1024 * 1024
/** The server re-encodes PNG and JPEG only. iOS hands the picker a JPEG
 *  when HEIC isn't accepted. */
export const SCREENSHOT_TYPES = ['image/png', 'image/jpeg']

// ─── Records ───────────────────────────────────────────────────────────

/** The tables a report can point at, and what a person calls each one.
 *  The server's REFERENCEABLE map is the authority; a table it doesn't list
 *  is refused there whatever this says. */
export const RECORD_NOUN: Record<string, string> = {
  blood_test_reports: 'blood test',
  blood_test_results: 'blood test result',
  variants: 'variant',
  pharmcat_diplotypes: 'gene result',
  food_log: 'food log entry',
  manual_workouts: 'workout',
  strong_workouts: 'workout',
  dna_insights: 'insight',
  life_insights: 'insight',
  upload_jobs: 'upload',
  nutrition_imports: 'nutrition import',
  genome_sources: 'genome import',
}

export function recordNoun(table: string | null | undefined): string {
  return (table && RECORD_NOUN[table]) || 'record'
}

/** A pointer to one record, and a label for it that the person can read.
 *  The label is shown on screen and never sent: the server writes its own
 *  from the record when it needs one. */
export interface SupportReference {
  table: string
  id: number
  /** "blood test from Aug 14, 2026", "Ferritin on Aug 14, 2026". */
  label: string
}

// ─── What goes with a report ───────────────────────────────────────────

export interface SupportContext {
  app_version: string | null
  app_commit: string | null
  platform: 'web' | 'ios'
  platform_version: string | null
  route: string
}

declare const __APP_VERSION__: string
declare const __APP_COMMIT__: string

function iosVersion(ua: string): string | null {
  const m = ua.match(/OS (\d+)[_.](\d+)(?:[_.](\d+))? like Mac OS X/)
  return m ? `iOS ${[m[1], m[2], m[3]].filter(Boolean).join('.')}` : null
}

/** Browser family and major version — "Safari 18", "Chrome 129". Nothing
 *  finer: this identifies a rendering engine, not a person. */
function browserVersion(ua: string): string | null {
  const pick: [RegExp, string][] = [
    [/Edg\/(\d+)/, 'Edge'],
    [/Firefox\/(\d+)/, 'Firefox'],
    [/Chrome\/(\d+)/, 'Chrome'],
    [/Version\/(\d+)(?:\.\d+)*.*Safari/, 'Safari'],
  ]
  for (const [re, name] of pick) {
    const m = ua.match(re)
    if (m) return `${name} ${m[1]}`
  }
  return null
}

let webCommit: Promise<string | null> | null = null

/** The web bundle is built in Docker without git, so its commit is the
 *  deploy's, from /health — the image both were built into. The iOS bundle
 *  is built from a checkout and carries its own. */
function deployedCommit(): Promise<string | null> {
  if (!webCommit) {
    webCommit = fetch('/health', { credentials: 'omit' })
      .then(r => (r.ok ? r.json() : null))
      .then(b => {
        const c = b?.source?.commit
        return typeof c === 'string' && /^[0-9a-f]{7,40}$/.test(c) ? c.slice(0, 12) : null
      })
      .catch(() => null)
  }
  return webCommit
}

/** Exactly what is attached to a report. The composer lists these rows
 *  before sending, from this same object. */
export async function collectContext(pathname: string): Promise<SupportContext> {
  const ua = typeof navigator !== 'undefined' ? navigator.userAgent : ''
  const bundled = (typeof __APP_COMMIT__ === 'string' && __APP_COMMIT__) || null
  if (IS_NATIVE) {
    let version: string | null = null
    try {
      const info = await CapApp.getInfo()
      // The server takes [0-9A-Za-z.+_-]: "1.4+212", not "1.4 (212)".
      version = info.build ? `${info.version}+${info.build}` : info.version
    } catch { /* plugin missing: the version is left out, not guessed */ }
    return {
      app_version: version,
      app_commit: bundled,
      platform: 'ios',
      platform_version: iosVersion(ua),
      route: routeShape(pathname),
    }
  }
  return {
    app_version: (typeof __APP_VERSION__ === 'string' && __APP_VERSION__) || null,
    app_commit: bundled ?? await deployedCommit(),
    platform: 'web',
    platform_version: browserVersion(ua),
    route: routeShape(pathname),
  }
}

/** The "Sent with it" list: label, value. A missing value is shown as such
 *  rather than dropped, so the list is the same length every time. */
export function contextRows(
  ctx: Partial<SupportContext> | null | undefined,
  record?: { label: string } | null,
): [string, string][] {
  const platform = ctx?.platform === 'ios' ? 'iOS app' : ctx?.platform === 'web' ? 'Web' : '—'
  const rows: [string, string][] = [
    ['App', [ctx?.app_version, ctx?.app_commit].filter(Boolean).join(' · ') || '—'],
    ['Platform', [platform, ctx?.platform_version].filter(Boolean).join(' · ')],
    ['Page', ctx?.route || '—'],
  ]
  if (record) rows.push(['Record', record.label])
  return rows
}

// ─── API shapes (backend/routers/support.py) ─────────────────────────

export interface SupportMessage {
  id: number
  author: 'person' | 'operator'
  body: string
  created_at: string
}

export interface SupportAttachment {
  id: number
  content_type?: string | null
  size_bytes?: number | null
  width?: number | null
  height?: number | null
  created_at?: string
}

/** A reference as the person's own screens get it: the server's labels
 *  ("this blood test from Aug 14, 2026", "the whole upload it came from"). */
export interface PersonReference {
  table: string
  id: number
  noun: string
  record_label?: string | null
  import_available?: boolean
  /** The import scope written out, with what's in it: "the whole upload
   *  it came from (a blood test report, 46 results)". */
  import_label?: string | null
  /** Just the counts part ("a blood test report, 46 results"); already
   *  inside import_label, so not shown again. */
  import_description?: string | null
  /** false when the record is gone or now hidden by a preference. */
  available?: boolean
}

/** What an operator gets: table, id and noun. Never a label or a value. */
export interface OperatorReference {
  table: string
  id: number
  noun: string
}

export interface SupportGrant {
  id: number
  scope: 'record' | 'import'
  created_at: string
  expires_at: string
  revoked_at?: string | null
  revoked_reason?: 'person' | 'resolved' | 'replaced' | 'account' | null
}

export interface AccessLogEntry {
  id: number
  grant_id?: number
  operator_id?: number
  table_name: string
  record_id?: string
  row_count: number
  outcome: 'read' | 'hidden_by_preference' | 'gone'
  created_at: string
}

export interface SupportRequestRow {
  id: number
  user_id?: number
  kind: SupportKind
  status: SupportStatus
  entry?: SupportEntry
  platform?: string | null
  app_version?: string | null
  app_commit?: string | null
  platform_version?: string | null
  route_template?: string | null
  ref_table?: string | null
  ref_id?: number | null
  created_at: string
  updated_at: string
  resolved_at?: string | null
  message_count?: number
  /** The opening message, cut short by the server. Text, never markup. */
  preview?: string | null
  /** Operator replies the person hasn't opened. */
  unread?: number
  last_author?: 'person' | 'operator' | null
  has_live_grant?: boolean
}

export interface SupportThread {
  request: SupportRequestRow
  messages: SupportMessage[]
  attachments: SupportAttachment[]
  reference: PersonReference | null
  /** The live grant, if any. */
  grant: SupportGrant | null
  /** Every grant, live or ended, oldest first. */
  grants: SupportGrant[]
  access_log: AccessLogEntry[]
}

export interface OperatorThread {
  request: SupportRequestRow & { user_id: number }
  messages: (SupportMessage & { author_operator_id?: number | null })[]
  attachments: SupportAttachment[]
  reference: OperatorReference | null
  grant: SupportGrant | null
  access_log: AccessLogEntry[]
  /** HUD-118: the person opted in, so a reply is emailed in full. */
  email_in_full?: boolean
}

export interface SupportDraft {
  id: string
  kind: SupportKind
  body: string
  ref_table?: string | null
  ref_id?: number | null
  content_hash: string
  created_at: string
  expires_at: string
  sent_request_id?: number | null
  status: 'pending' | 'sent' | 'expired' | 'discarded'
  reference?: PersonReference | null
}

export interface GrantedRead {
  outcome: 'read' | 'hidden_by_preference' | 'gone'
  table: string
  record_id: string
  row_count: number
  /** Table name → rows. Explicit columns only, chosen by the server. */
  data: Record<string, unknown> | null
}

/** The metadata object exactly as the server takes it. */
export function toMetadata(ctx: SupportContext) {
  return {
    app_version: ctx.app_version,
    app_commit: ctx.app_commit,
    platform: ctx.platform,
    platform_version: ctx.platform_version,
    route_template: ctx.route,
  }
}

/** A stored request's metadata as SupportContext, for `contextRows`. */
export function contextOf(r: SupportRequestRow | null | undefined): Partial<SupportContext> | null {
  if (!r) return null
  return {
    app_version: r.app_version ?? null,
    app_commit: r.app_commit ?? null,
    platform: (r.platform === 'ios' || r.platform === 'web') ? r.platform : undefined,
    platform_version: r.platform_version ?? null,
    route: r.route_template ?? '',
  }
}

/** "This blood test from Aug 14, 2026", from the server's label. */
export function capitalize(s: string): string {
  return s ? s[0].toUpperCase() + s.slice(1) : s
}

export function personReferenceLabel(ref: PersonReference | null | undefined): string | null {
  if (!ref) return null
  if (ref.available === false) return `${capitalize(ref.noun || recordNoun(ref.table))} (no longer available)`
  return capitalize(ref.record_label || `${ref.noun || recordNoun(ref.table)} #${ref.id}`)
}

/** The scope a grant covers, in the person's words. */
export function grantLabel(g: Pick<SupportGrant, 'scope'>, ref: PersonReference | null | undefined): string {
  if (g.scope === 'import') return ref?.import_label || 'the import it came from'
  return ref?.record_label || `this ${ref?.noun || 'record'}`
}

/** One line of a message, for a list row: whitespace collapsed. */
export function previewLine(text: string | null | undefined, max = 140): string {
  const t = (text ?? '').replace(/\s+/g, ' ').trim()
  return t.length > max ? `${t.slice(0, max - 1)}…` : t
}

export function isKind(v: unknown): v is SupportKind {
  return typeof v === 'string' && (KINDS as readonly string[]).includes(v)
}
