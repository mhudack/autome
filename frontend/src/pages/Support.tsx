import { useEffect, useState } from 'react'
import { Link, useLocation, useNavigate, useParams } from 'react-router-dom'
import { useQueryClient } from '@tanstack/react-query'
import { ACTION_PILL_CLS, FIELD_CLS } from '../components/common/controls'
import { EmptyState, SECONDARY_PILL_CLS } from '../components/common/EmptyState'
import { LoadingSpinner } from '../components/common/LoadingSpinner'
import { Section } from '../components/common/Section'
import { useOpenFeedback } from '../components/support/FeedbackProvider'
import { SupportEmailOptIn } from '../components/support/SupportEmailOptIn'
import {
  AccessLog,
  Attachments,
  formatDate,
  formatWhen,
  KindWord,
  MessageText,
  MessageThread,
  SentWithList,
  StatusWord,
  SUPPORT_LABEL_CLS,
} from '../components/support/SupportKit'
import {
  useDiscardDraft,
  useCloseRequest,
  useGrantAccess,
  useReplyToRequest,
  useRevokeAccess,
  useSendDraft,
  useSupportDraft,
  useSupportRequest,
  useSupportRequests,
} from '../hooks/useSupport'
import { ApiRequestError } from '../lib/api'
import { API_ORIGIN, IS_NATIVE } from '../lib/config'
import { Browser } from '@capacitor/browser'
import {
  collectContext,
  contextOf,
  contextRows,
  grantLabel,
  KIND_LABEL,
  MESSAGE_MAX,
  personReferenceLabel,
  previewLine,
  type SupportContext,
  type SupportThread as Thread,
} from '../lib/support'

/**
 * The person's support requests (HUD-68): the list, one thread, and the
 * confirmation for a message their AI drafted.
 */

const H1_CLS = 'text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white'
const CARD_CLS = 'bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800'
const ERR_CLS = 'text-xs text-red-600 dark:text-red-400'
/** The grant pill. Its label is a sentence ("Let support see the whole
 *  upload it came from (a blood test report, 46 results)"), so unlike the
 *  ordinary outlined pill it shrinks and wraps: at phone width the
 *  non-shrinking pill ran past the window. */
const GRANT_PILL_CLS =
  'max-w-full min-w-0 px-3 py-1.5 rounded-full text-xs text-left font-medium whitespace-normal break-words ' +
  'border border-neutral-200 dark:border-neutral-800 text-neutral-700 dark:text-neutral-200 ' +
  'hover:border-neutral-900 dark:hover:border-white transition-colors'
const QUIET_BTN_CLS =
  'text-[10px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400 ' +
  'hover:text-neutral-900 dark:hover:text-white underline decoration-dotted underline-offset-2 hover:decoration-solid'

function isNotFound(e: unknown) {
  return e instanceof ApiRequestError && e.status === 404
}

function BackLink({ to, label }: { to: string; label: string }) {
  return (
    <Link to={to} className="text-[10px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400 hover:text-neutral-900 dark:hover:text-white">
      ← {label}
    </Link>
  )
}

// ─── The list ──────────────────────────────────────────────────────────

export function SupportList() {
  const { data, isLoading, isError } = useSupportRequests()
  const open = useOpenFeedback()
  const requests = data?.requests ?? []
  const waiting = requests.filter(r => r.status === 'waiting').length
  const openCount = requests.filter(r => r.status !== 'resolved').length

  return (
    <div className="max-w-3xl mx-auto space-y-4">
      <div className="flex items-center justify-between gap-3">
        <div>
          <h1 className={H1_CLS}>Support</h1>
          {requests.length > 0 && (
            <p className="mt-1 text-[10px] uppercase tracking-[0.14em] tabular-nums text-neutral-400 dark:text-neutral-500">
              {[`${openCount} open`, waiting ? `${waiting} waiting on you` : null].filter(Boolean).join(' · ')}
            </p>
          )}
        </div>
        <button type="button" onClick={() => open({ entry: 'menu' })} className={ACTION_PILL_CLS}>
          New request
        </button>
      </div>

      {isLoading ? (
        <div className="py-12 flex justify-center"><LoadingSpinner size="lg" /></div>
      ) : isError ? (
        <p className={ERR_CLS}>Couldn't load your requests.</p>
      ) : requests.length === 0 ? (
        <EmptyState
          title="No support requests"
          actions={[{ label: 'New request', onClick: () => open({ entry: 'menu' }) }]}
        />
      ) : (
        <ul className={`${CARD_CLS} divide-y divide-neutral-100 dark:divide-neutral-800`}>
          {requests.map(r => (
            <li key={r.id}>
              <Link to={`/support/${r.id}`} className="block px-4 py-3 hover:bg-neutral-50 dark:hover:bg-neutral-950">
                <div className="flex items-baseline justify-between gap-3">
                  <KindWord kind={r.kind} />
                  <StatusWord status={r.status} />
                </div>
                {r.preview && (
                  <p className="mt-1 text-sm text-neutral-900 dark:text-white truncate">{previewLine(r.preview)}</p>
                )}
                <div className="mt-1 flex items-baseline justify-between gap-3">
                  <span className={`tabular-nums ${r.preview ? 'text-[10px] uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500' : 'text-sm text-neutral-900 dark:text-white'}`}>Request #{r.id}</span>
                  {(r.unread ?? 0) > 0 && (
                    <span className="text-[10px] uppercase tracking-[0.14em] font-semibold tabular-nums text-neutral-900 dark:text-white">
                      {r.unread} new {r.unread === 1 ? 'reply' : 'replies'}
                    </span>
                  )}
                </div>
                <div className="mt-1 text-[10px] uppercase tracking-[0.14em] tabular-nums text-neutral-400 dark:text-neutral-500">
                  {[`Opened ${formatDate(r.created_at)}`,
                    r.updated_at !== r.created_at ? `last ${formatDate(r.updated_at)}` : null,
                    r.message_count ? `${r.message_count} ${r.message_count === 1 ? 'message' : 'messages'}` : null,
                    r.ref_table ? 'about a record' : null,
                  ].filter(Boolean).join(' · ')}
                </div>
              </Link>
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}

// ─── One thread ────────────────────────────────────────────────────────

/** Granting support a look at the record this request is about. The scope
 *  is the server's words ("this blood test from Aug 14, 2026"), so what the
 *  button says is what the grant covers. */
function AccessSection({ t }: { t: Thread }) {
  const grant = useGrantAccess(t.request.id)
  const revoke = useRevokeAccess(t.request.id)
  const ref = t.reference
  if (!ref) return null
  const live = t.grant
  const ended = !live ? (t.grants ?? []).findLast(g => g.revoked_at || new Date(g.expires_at).getTime() <= Date.now()) : undefined
  const options: { scope: 'record' | 'import'; label: string }[] = []
  if (ref.available !== false) {
    options.push({ scope: 'record', label: grantLabel({ scope: 'record' }, ref) })
    if (ref.import_available) options.push({ scope: 'import', label: grantLabel({ scope: 'import' }, ref) })
  }
  const canGrant = t.request.status !== 'resolved' && options.length > 0

  return (
    <Section title="Access">
      <div className="space-y-3">
        <div className="text-xs text-neutral-500 dark:text-neutral-400">
          Record: <span className="text-neutral-900 dark:text-white">{personReferenceLabel(ref)}</span>
        </div>

        {live ? (
          <div className="flex flex-wrap items-baseline justify-between gap-3">
            <p className="text-sm text-neutral-900 dark:text-white">
              Support can see {grantLabel(live, ref)} until {formatWhen(live.expires_at)}.
            </p>
            <button type="button" onClick={() => revoke.mutate()} disabled={revoke.isPending} className={QUIET_BTN_CLS}>
              {revoke.isPending ? 'Revoking…' : 'Revoke'}
            </button>
          </div>
        ) : ended ? (
          <p className="text-xs text-neutral-500 dark:text-neutral-400">
            Access to {grantLabel(ended, ref)} ended {formatWhen(ended.revoked_at ?? ended.expires_at)}.
          </p>
        ) : (
          <p className="text-xs text-neutral-500 dark:text-neutral-400">Support can't see this record.</p>
        )}

        {canGrant && (
          <div className="space-y-2">
            <div className="flex flex-wrap gap-2">
              {options.map(o => {
                const current = live?.scope === o.scope
                if (current) return null
                return (
                  <button
                    key={o.scope}
                    type="button"
                    disabled={grant.isPending}
                    onClick={() => grant.mutate(o.scope)}
                    className={`${GRANT_PILL_CLS} disabled:opacity-50`}
                  >
                    Let support see {o.label}
                  </button>
                )
              })}
            </div>
            {!live && (
              <p className="text-[11px] text-neutral-400 dark:text-neutral-500">
                A person at Autome will see it, only to answer this request. Access ends after
                7 days, when the request is resolved, or when you revoke it. Each time they open it,
                it's listed below.
              </p>
            )}
          </div>
        )}
        {(grant.isError || revoke.isError) && <p className={ERR_CLS}>Couldn't change access. Try again.</p>}

        <div>
          <div className={`${SUPPORT_LABEL_CLS} mb-1`}>Reads by support</div>
          <AccessLog entries={t.access_log ?? []} empty="None." />
        </div>
      </div>
    </Section>
  )
}

/** The person's own Close: marks the request resolved, which also ends any
 *  live grant. Asks once, inline — never a browser confirm(). Replying
 *  afterwards reopens it. */
function CloseRequest({ id }: { id: number }) {
  const [asking, setAsking] = useState(false)
  const close = useCloseRequest(id)
  if (!asking) {
    return <button type="button" onClick={() => setAsking(true)} className={QUIET_BTN_CLS}>Close</button>
  }
  return (
    <span className="flex flex-wrap items-baseline gap-2 text-xs text-neutral-600 dark:text-neutral-300">
      <span>Close this request?</span>
      <button type="button" disabled={close.isPending} onClick={() => close.mutate(undefined, { onSuccess: () => setAsking(false) })} className={QUIET_BTN_CLS}>
        {close.isPending ? 'Closing…' : 'Close it'}
      </button>
      <button type="button" onClick={() => setAsking(false)} className={QUIET_BTN_CLS}>Keep open</button>
      {close.isError && <span className={ERR_CLS}>Couldn't close. Try again.</span>}
    </span>
  )
}

function ReplyBox({ id, label = 'Reply' }: { id: number; label?: string }) {
  const [body, setBody] = useState('')
  const reply = useReplyToRequest(id)
  const t = body.trim()
  const over = body.length > MESSAGE_MAX
  return (
    <form
      className="space-y-2"
      onSubmit={(e) => {
        e.preventDefault()
        if (!t || over || reply.isPending) return
        reply.mutate(t, { onSuccess: () => setBody('') })
      }}
    >
      <div className="flex items-baseline justify-between gap-3">
        <label htmlFor={`reply-${id}`} className={SUPPORT_LABEL_CLS}>{label}</label>
        <span className={`text-[10px] tabular-nums ${over ? 'text-red-600 dark:text-red-400' : 'text-neutral-400 dark:text-neutral-500'}`}>
          {body.length.toLocaleString('en-US')} / {MESSAGE_MAX.toLocaleString('en-US')}
        </span>
      </div>
      <textarea
        id={`reply-${id}`}
        value={body}
        onChange={(e) => setBody(e.target.value)}
        rows={4}
        className={`${FIELD_CLS} w-full text-base sm:text-sm leading-relaxed resize-y`}
      />
      {reply.isError && (
        <p className={ERR_CLS}>
          {reply.error instanceof ApiRequestError && reply.error.code && reply.error.detail
            ? reply.error.detail
            : "Couldn't send. Try again."}
        </p>
      )}
      <button type="submit" disabled={!t || over || reply.isPending} className={`${ACTION_PILL_CLS} disabled:opacity-50`}>
        {reply.isPending ? 'Sending…' : 'Send reply'}
      </button>
    </form>
  )
}

export function SupportThread() {
  const { id: raw } = useParams()
  const id = /^\d+$/.test(raw ?? '') ? Number(raw) : null
  const { data: t, isLoading, error } = useSupportRequest(id)
  const qc = useQueryClient()
  // Opening the thread marks replies seen on the server; the list's and the
  // menu's counts follow.
  useEffect(() => {
    if (t) void qc.invalidateQueries({ queryKey: ['support', 'unread'] })
  }, [t?.request.id]) // eslint-disable-line react-hooks/exhaustive-deps
  const req = t?.request

  if (id == null || isNotFound(error)) {
    return (
      <div className="max-w-3xl mx-auto space-y-4">
        <BackLink to="/support" label="Support" />
        <EmptyState title="No such request" actions={[{ label: 'Your requests', to: '/support' }]} />
      </div>
    )
  }
  if (isLoading) return <div className="py-12 flex justify-center"><LoadingSpinner size="lg" /></div>
  if (error || !t || !req) {
    return (
      <div className="max-w-3xl mx-auto space-y-4">
        <BackLink to="/support" label="Support" />
        <p className={ERR_CLS}>Couldn't load this request.</p>
      </div>
    )
  }

  return (
    <div className="max-w-3xl mx-auto space-y-4">
      <BackLink to="/support" label="Support" />
      <div className="flex flex-wrap items-baseline justify-between gap-3">
        <div>
          <h1 className={`${H1_CLS} tabular-nums`}>Request #{req.id}</h1>
          <p className="mt-1 text-[10px] uppercase tracking-[0.14em] tabular-nums text-neutral-400 dark:text-neutral-500">
            {KIND_LABEL[req.kind]} · {formatDate(req.created_at)}
          </p>
        </div>
        <div className="flex items-baseline gap-3">
          <StatusWord status={req.status} />
          {req.status !== 'resolved' && <CloseRequest id={req.id} />}
        </div>
      </div>

      <Section title="Messages">
        <div className="space-y-5">
          <MessageThread messages={t.messages ?? []} viewer="person" />
          <Attachments items={t.attachments ?? []} requestId={req.id} viewer="person" />
          <div className="pt-4 border-t border-neutral-100 dark:border-neutral-800">
            <ReplyBox id={req.id} />
          </div>
        </div>
      </Section>

      <AccessSection t={t} />

      <Section title="Email">
        <SupportEmailOptIn />
      </Section>

      <Section title="Sent with it">
        <SentWithList rows={[
          ...contextRows(contextOf(req), t.reference ? { label: personReferenceLabel(t.reference)! } : null),
          ['Screenshot', t.attachments?.length ? `${t.attachments.length} attached` : 'None'],
        ]} />
      </Section>
    </div>
  )
}

// ─── A draft from the person's AI ──────────────────────────────────────

/**
 * `send_feedback` over MCP only drafts. Nothing reaches support until the
 * person sends it here, from their signed-in session, bound to the exact
 * text they were shown (the content hash).
 */
export function SupportDraftPage() {
  const { id } = useParams()
  const navigate = useNavigate()
  const { pathname } = useLocation()
  const { data: draft, isLoading, error } = useSupportDraft(id ?? null)
  const send = useSendDraft(id ?? '')
  const discard = useDiscardDraft(id ?? '')
  const [ctx, setCtx] = useState<SupportContext | null>(null)
  useEffect(() => { void collectContext(pathname).then(setCtx) }, []) // eslint-disable-line react-hooks/exhaustive-deps

  const shell = (children: React.ReactNode) => (
    <div className="max-w-2xl mx-auto space-y-4">
      <h1 className={H1_CLS}>Confirm feedback</h1>
      {children}
    </div>
  )

  if (isLoading) return <div className="py-12 flex justify-center"><LoadingSpinner size="lg" /></div>
  if (isNotFound(error) || (!draft && !error)) {
    return shell(<EmptyState title="No such draft" body="Drafts expire after 24 hours." actions={[{ label: 'Your requests', to: '/support' }]} />)
  }
  if (error || !draft) return shell(<p className={ERR_CLS}>Couldn't load this draft.</p>)

  if (draft.status === 'sent') {
    return shell(
      <EmptyState
        title="Already sent"
        actions={[{ label: 'Open request', to: draft.sent_request_id ? `/support/${draft.sent_request_id}` : '/support' }]}
      />,
    )
  }
  if (draft.status === 'discarded' || discard.isSuccess) {
    return shell(<EmptyState title="Discarded" actions={[{ label: 'Your requests', to: '/support' }]} />)
  }
  const expired = draft.status === 'expired' || new Date(draft.expires_at).getTime() <= Date.now()
  if (expired) {
    return shell(<EmptyState title="This draft expired" body="Drafts expire after 24 hours." actions={[{ label: 'Your requests', to: '/support' }]} />)
  }

  // What goes with it is this page's own context: the server attaches the
  // metadata of the session that sends, not of the AI that drafted.
  const rows = contextRows(ctx, draft.reference ? { label: personReferenceLabel(draft.reference)! } : null)

  return shell(
    <section className={`${CARD_CLS} p-4 sm:p-5 space-y-4`}>
      <div className="flex flex-wrap items-baseline justify-between gap-3">
        <span className="text-[10px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
          Drafted by your AI · not sent
        </span>
        <span className="text-[10px] uppercase tracking-[0.14em] tabular-nums text-neutral-400 dark:text-neutral-500">
          Expires {formatWhen(draft.expires_at)}
        </span>
      </div>
      <div>
        <div className={SUPPORT_LABEL_CLS}>Kind</div>
        <div className="mt-1 text-sm text-neutral-900 dark:text-white">{KIND_LABEL[draft.kind] ?? draft.kind}</div>
      </div>
      <div>
        <div className={`${SUPPORT_LABEL_CLS} mb-1`}>Message</div>
        <div className="rounded-xl border border-neutral-200 dark:border-neutral-800 p-3">
          <MessageText text={draft.body} />
        </div>
      </div>
      <div>
        <div className={SUPPORT_LABEL_CLS}>Sent with it</div>
        <SentWithList rows={rows} loading={!ctx} />
      </div>
      {IS_NATIVE ? (
        // The send is a cookie-session POST from the web page (S12); the
        // app's bearer token is refused by design.
        <div className="space-y-3">
          <p className="text-xs text-neutral-500 dark:text-neutral-400">Send this from the web app.</p>
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              onClick={() => { void Browser.open({ url: `${API_ORIGIN}/support/drafts/${encodeURIComponent(draft.id)}` }) }}
              className={ACTION_PILL_CLS}
            >
              Open in browser
            </button>
            <button type="button" disabled={discard.isPending} onClick={() => discard.mutate()} className={SECONDARY_PILL_CLS}>
              Discard
            </button>
          </div>
        </div>
      ) : (
        <>
          {send.isError && (
            <p className={ERR_CLS}>
              {send.error instanceof ApiRequestError && send.error.code && send.error.detail
                ? send.error.detail
                : "Couldn't send. Try again."}
            </p>
          )}
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              disabled={send.isPending || !ctx}
              onClick={() => ctx && send.mutate({ contentHash: draft.content_hash, context: ctx }, {
                onSuccess: (r) => navigate(r?.id ? `/support/${r.id}` : '/support', { replace: true }),
              })}
              className={`${ACTION_PILL_CLS} disabled:opacity-50`}
            >
              {send.isPending ? 'Sending…' : 'Send'}
            </button>
            <button type="button" disabled={discard.isPending} onClick={() => discard.mutate()} className={SECONDARY_PILL_CLS}>
              Discard
            </button>
          </div>
        </>
      )}
    </section>,
  )
}
