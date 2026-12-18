import { useState } from 'react'
import { Link, Navigate, useParams } from 'react-router-dom'
import { ACTION_PILL_CLS, FIELD_CLS, togglePillCls } from '../components/common/controls'
import { SECONDARY_PILL_CLS } from '../components/common/EmptyState'
import { LoadingSpinner } from '../components/common/LoadingSpinner'
import { Section } from '../components/common/Section'
import {
  AccessLog,
  Attachments,
  formatDate,
  formatWhen,
  KindWord,
  MessageThread,
  SentWithList,
  StatusWord,
  SUPPORT_LABEL_CLS,
} from '../components/support/SupportKit'
import {
  useGrantedRecord,
  useOperatorInbox,
  useOperatorReply,
  useOperatorRequest,
  useOperatorUpdate,
} from '../hooks/useSupport'
import { ApiRequestError } from '../lib/api'
import {
  capitalize,
  contextOf,
  contextRows,
  KIND_LABEL,
  KINDS,
  MESSAGE_MAX,
  OPERATOR_STATUS_LABEL,
  previewLine,
  recordNoun,
  STATUSES,
  type GrantedRead,
  type SupportStatus,
} from '../lib/support'

/**
 * The support inbox, for operators (HUD-68), at /operator/support — the path
 * the operator alert email links to. Settings → Account → Support inbox,
 * shown only when the inbox answers.
 *
 * Every operator route answers 404 to anyone else, so a 404 or 403 here
 * sends the person home and nothing about the inbox is drawn. People are
 * "User {id}", as in the operator alert email.
 *
 * The granted record is read only when the operator presses View record:
 * each read writes a row the person sees in their thread, so a read on
 * page load would log reads nobody made.
 */

const H1_CLS = 'text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white'
const CARD_CLS = 'bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800'
const ERR_CLS = 'text-xs text-red-600 dark:text-red-400'

function refused(e: unknown) {
  return e instanceof ApiRequestError && (e.status === 404 || e.status === 403 || e.status === 401)
}

export function SupportInbox() {
  const [tab, setTab] = useState<SupportStatus | 'all'>('open')
  const { data, isLoading, error } = useOperatorInbox(tab)
  if (refused(error)) return <Navigate to="/" replace />
  const rows = data?.requests ?? []

  return (
    <div className="max-w-4xl mx-auto space-y-4">
      <div className="flex flex-wrap items-center gap-3">
        <h1 className={H1_CLS}>Support inbox</h1>
        <div className="flex gap-2 overflow-x-auto">
          {[...STATUSES, 'all' as const].map(s => (
            <button key={s} type="button" onClick={() => setTab(s)} className={togglePillCls(tab === s)}>
              {s === 'all' ? 'All' : OPERATOR_STATUS_LABEL[s]}
            </button>
          ))}
        </div>
        {data && (
          <span className="text-[10px] uppercase tracking-[0.14em] tabular-nums text-neutral-400 dark:text-neutral-500">
            {rows.length} {rows.length === 1 ? 'request' : 'requests'}
          </span>
        )}
      </div>

      {isLoading ? (
        <div className="py-12 flex justify-center"><LoadingSpinner size="lg" /></div>
      ) : error ? (
        <p className={ERR_CLS}>Couldn't load the inbox.</p>
      ) : rows.length === 0 ? (
        <p className="text-sm text-neutral-500 dark:text-neutral-400">No requests.</p>
      ) : (
        <ul className={`${CARD_CLS} divide-y divide-neutral-100 dark:divide-neutral-800`}>
          {rows.map(r => (
            <li key={r.id}>
              <Link to={`/operator/support/${r.id}`} className="block px-4 py-3 hover:bg-neutral-50 dark:hover:bg-neutral-950">
                <div className="flex items-baseline justify-between gap-3">
                  <span className="text-sm tabular-nums font-semibold text-neutral-900 dark:text-white">
                    #{r.id} · User {r.user_id}
                  </span>
                  <StatusWord status={r.status} operator />
                </div>
                {r.preview && (
                  <p className="mt-1 text-sm text-neutral-700 dark:text-neutral-200 truncate">{previewLine(r.preview)}</p>
                )}
                <div className="mt-1 flex flex-wrap gap-x-2 text-[10px] uppercase tracking-[0.14em] tabular-nums text-neutral-400 dark:text-neutral-500">
                  <KindWord kind={r.kind} />
                  <span>· {formatDate(r.created_at)}</span>
                  {r.updated_at !== r.created_at && <span>· last {formatWhen(r.updated_at)}</span>}
                  {r.message_count != null && <span>· {r.message_count} {r.message_count === 1 ? 'message' : 'messages'}</span>}
                  {r.last_author && <span>· last from {r.last_author === 'operator' ? 'support' : 'them'}</span>}
                  {r.platform && <span>· {r.platform === 'ios' ? 'iOS' : 'web'}</span>}
                  {r.ref_table && <span>· {recordNoun(r.ref_table)}{r.has_live_grant ? ', granted' : ''}</span>}
                </div>
              </Link>
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}

function GrantedRows({ result }: { result: GrantedRead }) {
  if (result.outcome === 'hidden_by_preference') {
    return <p className="text-xs text-neutral-500 dark:text-neutral-400">Hidden by their APOE preference.</p>
  }
  if (result.outcome === 'gone') {
    return <p className="text-xs text-neutral-500 dark:text-neutral-400">The record no longer exists.</p>
  }
  const tables = Object.entries(result.data ?? {}).filter(([, v]) => Array.isArray(v)) as [string, Record<string, unknown>[]][]
  if (!tables.length) return <p className="text-xs text-neutral-500 dark:text-neutral-400">No rows.</p>
  return (
    <div className="space-y-4">
      {tables.map(([table, rows]) => (
        <div key={table} className="space-y-2">
          <div className="text-[10px] uppercase tracking-[0.14em] tabular-nums text-neutral-400 dark:text-neutral-500">
            {capitalize(recordNoun(table))} · {table} · {rows.length} {rows.length === 1 ? 'row' : 'rows'}
          </div>
          {rows.map((row, i) => (
            <dl key={i} className="rounded-xl border border-neutral-200 dark:border-neutral-800 divide-y divide-neutral-100 dark:divide-neutral-800">
              {Object.entries(row).map(([k, v]) => (
                <div key={k} className="flex items-baseline gap-3 px-3 py-1.5 text-xs">
                  <dt className="w-32 sm:w-40 shrink-0 text-neutral-500 dark:text-neutral-400 break-all">{k}</dt>
                  <dd className="min-w-0 flex-1 break-words whitespace-pre-wrap tabular-nums text-neutral-900 dark:text-white">
                    {v == null ? '—' : typeof v === 'object' ? JSON.stringify(v) : String(v)}
                  </dd>
                </div>
              ))}
            </dl>
          ))}
        </div>
      ))}
    </div>
  )
}

function OperatorReply({ id, emailInFull = false }: { id: number; emailInFull?: boolean }) {
  const [body, setBody] = useState('')
  const reply = useOperatorReply(id)
  const t = body.trim()
  const over = body.length > MESSAGE_MAX
  return (
    <form
      className="space-y-2"
      onSubmit={(e) => {
        e.preventDefault()
        if (!t || over || reply.isPending) return
        reply.mutate({ message: t }, { onSuccess: () => setBody('') })
      }}
    >
      <div className="flex items-baseline justify-between gap-3">
        <label htmlFor={`op-reply-${id}`} className={SUPPORT_LABEL_CLS}>Reply</label>
        <span className={`text-[10px] tabular-nums ${over ? 'text-red-600 dark:text-red-400' : 'text-neutral-400 dark:text-neutral-500'}`}>
          {body.length.toLocaleString('en-US')} / {MESSAGE_MAX.toLocaleString('en-US')}
        </span>
      </div>
      <textarea
        id={`op-reply-${id}`}
        value={body}
        onChange={(e) => setBody(e.target.value)}
        rows={5}
        className={`${FIELD_CLS} w-full text-base sm:text-sm leading-relaxed resize-y`}
      />
      {emailInFull && (
        <p className="text-xs text-neutral-600 dark:text-neutral-400">
          This reply will be emailed in full. Don't quote records shared under a grant.
        </p>
      )}
      {reply.isError && <p className={ERR_CLS}>Couldn't send. Try again.</p>}
      <div className="flex flex-wrap gap-2">
        <button type="submit" disabled={!t || over || reply.isPending} className={`${ACTION_PILL_CLS} disabled:opacity-50`}>
          {reply.isPending ? 'Sending…' : 'Send reply'}
        </button>
        <button
          type="button"
          disabled={!t || over || reply.isPending}
          onClick={() => reply.mutate({ message: t, status: 'waiting' }, { onSuccess: () => setBody('') })}
          className={`${SECONDARY_PILL_CLS} disabled:opacity-50`}
        >
          Send and mark waiting
        </button>
      </div>
    </form>
  )
}

export function SupportInboxThread() {
  const { id: raw } = useParams()
  const id = /^\d+$/.test(raw ?? '') ? Number(raw) : null
  const { data: t, isLoading, error } = useOperatorRequest(id)
  const req = t?.request
  const update = useOperatorUpdate(id ?? 0)
  const granted = useGrantedRecord(id ?? 0)

  if (id == null || refused(error)) return <Navigate to="/" replace />
  if (isLoading) return <div className="py-12 flex justify-center"><LoadingSpinner size="lg" /></div>
  if (error || !t || !req) return <p className={ERR_CLS}>Couldn't load this request.</p>

  const g = t.grant
  const ref = t.reference

  return (
    <div className="max-w-3xl mx-auto space-y-4">
      <Link to="/operator/support" className="text-[10px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400 hover:text-neutral-900 dark:hover:text-white">
        ← Support inbox
      </Link>
      <div className="flex flex-wrap items-baseline justify-between gap-3">
        <div>
          <h1 className={`${H1_CLS} tabular-nums`}>Request #{req.id} · User {req.user_id}</h1>
          <p className="mt-1 text-[10px] uppercase tracking-[0.14em] tabular-nums text-neutral-400 dark:text-neutral-500">
            Opened {formatWhen(req.created_at)}
          </p>
        </div>
        <StatusWord status={req.status} operator />
      </div>

      <section className={`${CARD_CLS} p-3 sm:p-4 space-y-3`}>
        <div>
          <div className={`${SUPPORT_LABEL_CLS} mb-2`}>Status</div>
          <div className="flex flex-wrap gap-2">
            {STATUSES.map(s => (
              <button key={s} type="button" disabled={update.isPending}
                onClick={() => s !== req.status && update.mutate({ status: s })}
                className={togglePillCls(req.status === s)}>
                {OPERATOR_STATUS_LABEL[s]}
              </button>
            ))}
          </div>
        </div>
        <div>
          <div className={`${SUPPORT_LABEL_CLS} mb-2`}>Kind</div>
          <div className="flex flex-wrap gap-2">
            {KINDS.map(k => (
              <button key={k} type="button" disabled={update.isPending}
                onClick={() => k !== req.kind && update.mutate({ kind: k })}
                className={togglePillCls(req.kind === k)}>
                {KIND_LABEL[k]}
              </button>
            ))}
          </div>
        </div>
        {update.isError && <p className={ERR_CLS}>Couldn't save. Try again.</p>}
      </section>

      <Section title="Messages">
        <div className="space-y-5">
          <MessageThread messages={t.messages ?? []} viewer="operator" userId={req.user_id} />
          <Attachments items={t.attachments ?? []} requestId={req.id} viewer="operator" />
          <div className="pt-4 border-t border-neutral-100 dark:border-neutral-800">
            <OperatorReply id={req.id} emailInFull={t.email_in_full === true} />
          </div>
        </div>
      </Section>

      {ref && (
        <Section title="Record">
          <div className="space-y-3">
            <div className="text-xs tabular-nums text-neutral-900 dark:text-white">
              {capitalize(ref.noun || recordNoun(ref.table))}
              <span className="ml-2 text-neutral-400 dark:text-neutral-500">{ref.table} #{ref.id}</span>
            </div>
            {g ? (
              <>
                <div className="flex flex-wrap items-center justify-between gap-3">
                  <p className="text-xs text-neutral-900 dark:text-white">
                    Granted: {g.scope === 'import' ? 'the import it came from' : 'this record'}, until {formatWhen(g.expires_at)}.
                  </p>
                  <button type="button" disabled={granted.isPending} onClick={() => granted.mutate()} className={`${SECONDARY_PILL_CLS} disabled:opacity-50`}>
                    {granted.isPending ? 'Reading…' : 'View record'}
                  </button>
                </div>
                <p className="text-[11px] text-neutral-400 dark:text-neutral-500">Each view is logged in their thread.</p>
              </>
            ) : (
              <p className="text-xs text-neutral-500 dark:text-neutral-400">No access granted.</p>
            )}
            {granted.isError && (
              <p className={ERR_CLS}>
                {granted.error instanceof ApiRequestError && granted.error.code && granted.error.detail
                  ? granted.error.detail
                  : "Couldn't read the record."}
              </p>
            )}
            {granted.data && <GrantedRows result={granted.data} />}
            <div>
              <div className={`${SUPPORT_LABEL_CLS} mb-1`}>Reads</div>
              <AccessLog entries={t.access_log ?? []} empty="None." />
            </div>
          </div>
        </Section>
      )}

      <Section title="Sent with it">
        <SentWithList rows={[
          ...contextRows(contextOf(req), ref ? { label: `${ref.table} #${ref.id}` } : null),
          ['Entry', req.entry ?? '—'],
          ['Screenshot', t.attachments?.length ? `${t.attachments.length} attached` : 'None'],
        ]} />
      </Section>
    </div>
  )
}
