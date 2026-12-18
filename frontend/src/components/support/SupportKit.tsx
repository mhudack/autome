import { AuthedImage } from '../common/AuthedImage'
import {
  capitalize,
  KIND_LABEL,
  OPERATOR_STATUS_LABEL,
  recordNoun,
  STATUS_LABEL,
  type AccessLogEntry,
  type SupportAttachment,
  type SupportKind,
  type SupportMessage,
  type SupportStatus,
} from '../../lib/support'
import { useOpenFeedback } from './FeedbackProvider'
import { attachmentUrl } from '../../hooks/useSupport'

/**
 * The pieces every support screen shares (THEME.md, "Support threads").
 *
 * Message text is rendered as a text node with `whitespace-pre-wrap` and
 * nothing else: no markdown, no HTML, no links made out of URLs. A message
 * is something a person typed about their health, and an operator's reply
 * is the same kind of thing; neither is a document.
 */

export const SUPPORT_LABEL_CLS =
  'text-[10px] uppercase tracking-[0.14em] font-semibold text-neutral-500 dark:text-neutral-400'

const MICRO_CLS = 'text-[10px] uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500'

/** "Oct 11, 3:04 PM", with the year when it isn't this one. */
export function formatWhen(iso: string | null | undefined): string {
  if (!iso) return '—'
  const d = new Date(iso)
  if (isNaN(d.getTime())) return '—'
  const sameYear = d.getFullYear() === new Date().getFullYear()
  return d.toLocaleString('en-US', {
    month: 'short', day: 'numeric', ...(sameYear ? {} : { year: 'numeric' }),
    hour: 'numeric', minute: '2-digit',
  })
}

export function formatDate(iso: string | null | undefined): string {
  if (!iso) return '—'
  const d = new Date(iso)
  if (isNaN(d.getTime())) return '—'
  return d.toLocaleDateString('en-US', { month: 'short', day: 'numeric', year: 'numeric' })
}

/** A status is a small-caps word set by weight, like an import state.
 *  "Waiting on you" is the one asking for something, so it's the one in
 *  semibold ink. No color. */
export function StatusWord({ status, operator = false }: { status: SupportStatus; operator?: boolean }) {
  const label = (operator ? OPERATOR_STATUS_LABEL : STATUS_LABEL)[status] ?? status
  const tone = status === 'waiting'
    ? (operator ? 'text-neutral-500 dark:text-neutral-400' : 'font-semibold text-neutral-900 dark:text-white')
    : status === 'open'
      ? (operator ? 'font-semibold text-neutral-900 dark:text-white' : 'text-neutral-700 dark:text-neutral-200')
      : 'text-neutral-400 dark:text-neutral-500'
  return <span className={`text-[10px] uppercase tracking-[0.14em] whitespace-nowrap ${tone}`}>{label}</span>
}

export function KindWord({ kind }: { kind: SupportKind }) {
  return <span className={MICRO_CLS}>{KIND_LABEL[kind] ?? kind}</span>
}

/** Label / value rows: what went with a report. */
export function SentWithList({ rows, loading = false }: { rows: [string, string][]; loading?: boolean }) {
  return (
    <dl className="mt-2 rounded-xl border border-neutral-200 dark:border-neutral-800 divide-y divide-neutral-100 dark:divide-neutral-800">
      {rows.map(([k, v]) => (
        <div key={k} className="flex items-baseline gap-3 px-3 py-2 text-xs">
          <dt className="w-24 shrink-0 text-neutral-500 dark:text-neutral-400">{k}</dt>
          <dd className="min-w-0 flex-1 break-words tabular-nums text-neutral-900 dark:text-white">
            {loading && v === '—' ? '…' : v}
          </dd>
        </div>
      ))}
    </dl>
  )
}

/** A message's text, as text. */
export function MessageText({ text }: { text: string }) {
  return (
    <p className="prose-body text-[15px] whitespace-pre-wrap break-words text-neutral-900 dark:text-white">
      {text}
    </p>
  )
}

/**
 * The thread, oldest first. Support's replies carry a 2px hairline down
 * the left edge, the way AI notes do; the author's name says the rest.
 * `viewer` decides the names: the person reads "You" and "Support"; an
 * operator reads "User {id}" and "Support".
 */
export function MessageThread({
  messages,
  viewer,
  userId,
}: {
  messages: SupportMessage[]
  viewer: 'person' | 'operator'
  userId?: number
}) {
  return (
    <ol className="space-y-4">
      {messages.map(m => {
        const fromSupport = m.author === 'operator'
        const who = fromSupport ? 'Support' : viewer === 'person' ? 'You' : `User ${userId ?? ''}`.trim()
        return (
          <li
            key={m.id}
            className={fromSupport ? 'border-l-2 border-neutral-300 dark:border-neutral-700 pl-3' : ''}
          >
            <div className="mb-1 flex items-baseline justify-between gap-3">
              <span className="text-[10px] uppercase tracking-[0.14em] font-semibold text-neutral-700 dark:text-neutral-200">{who}</span>
              <span className={`${MICRO_CLS} tabular-nums`}>{formatWhen(m.created_at)}</span>
            </div>
            <MessageText text={m.body} />
          </li>
        )
      })}
    </ol>
  )
}

export function Attachments({ items, requestId, viewer }: {
  items: SupportAttachment[]
  requestId: number
  viewer: 'person' | 'operator'
}) {
  if (!items.length) return null
  return (
    <div className="flex flex-wrap gap-2">
      {items.map(a => (
        <AuthedImage
          key={a.id}
          src={attachmentUrl(viewer, requestId, a.id)}
          alt="Attached screenshot"
          loading="lazy"
          className="max-h-56 w-auto rounded-xl border border-neutral-200 dark:border-neutral-800"
          fallback={<span className="text-xs text-neutral-500 dark:text-neutral-400">Screenshot unavailable</span>}
        />
      ))}
    </div>
  )
}

const OUTCOME_LABEL: Record<AccessLogEntry['outcome'], string | null> = {
  read: null,
  hidden_by_preference: 'hidden by APOE preference',
  gone: 'record gone',
}

/** Each operator read under a grant: when, what, how many rows. */
export function AccessLog({ entries, empty }: { entries: AccessLogEntry[]; empty: string }) {
  if (!entries.length) return <p className="text-xs text-neutral-500 dark:text-neutral-400">{empty}</p>
  return (
    <ul className="divide-y divide-neutral-100 dark:divide-neutral-800">
      {entries.map(e => (
        <li key={e.id} className="flex items-baseline gap-3 py-1.5 text-xs tabular-nums">
          <span className="w-32 sm:w-36 shrink-0 text-neutral-500 dark:text-neutral-400">{formatWhen(e.created_at)}</span>
          <span className="min-w-0 flex-1 text-neutral-900 dark:text-white">
            {capitalize(recordNoun(e.table_name))}
            {OUTCOME_LABEL[e.outcome] && <span className="text-neutral-500 dark:text-neutral-400"> · {OUTCOME_LABEL[e.outcome]}</span>}
          </span>
          <span className="shrink-0 text-neutral-500 dark:text-neutral-400">
            {e.row_count} {e.row_count === 1 ? 'row' : 'rows'}
          </span>
        </li>
      ))}
    </ul>
  )
}

/**
 * "Report a problem with this", on a record that came from an import or a
 * calculation. A quiet text button: it belongs to the record's filing line,
 * not to its figures. It carries the reference, never the values.
 */
export function ReportProblem({
  table,
  id,
  label,
  className = '',
}: {
  table: string
  id: number | null | undefined
  /** Shown under "Record" until the server's own label arrives. Never sent. */
  label: string
  className?: string
}) {
  const open = useOpenFeedback()
  if (id == null || !Number.isInteger(id) || id <= 0) return null
  return (
    <button
      type="button"
      onClick={(e) => { e.stopPropagation(); open({ entry: 'record', kind: 'problem', reference: { table, id, label } }) }}
      className={`text-[10px] uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500 hover:text-neutral-900 dark:hover:text-white underline decoration-dotted underline-offset-2 hover:decoration-solid whitespace-nowrap ${className}`}
    >
      Report a problem with this
    </button>
  )
}
