import { useEffect, useMemo, useState } from 'react'
import { Navigate } from 'react-router-dom'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { ACTION_PILL_CLS, CONTROL_CLS, FIELD_CLS, FILTER_BAR_CLS, togglePillCls } from '../components/common/controls'
import { inviteLink } from '../hooks/useInvites'
import { LoadingSpinner } from '../components/common/LoadingSpinner'
import { formatDay } from '../lib/datetime'
import { countries } from '../lib/countries'

/**
 * Access, for operators (HUD-17, HUD-19, HUD-18). Three tabs:
 *  - Waitlist: one table sorted by the server's fit score; filters go to the
 *    server; checked rows can be approved, declined or (once approved)
 *    revoked together. Approving grants sign-in (HUD-16's access_grants)
 *    and queues a "you're in" email to each verified address (HUD-55); the
 *    banner says how many were emailed, why the rest weren't, and offers
 *    the ones emailed on an earlier approval to copy.
 *  - Access: every grant — admin, waitlist, invite — with revoke.
 *  - Invites: mint codes in bulk for a launch batch, see who used them,
 *    revoke unused ones.
 *
 * Operator-only on the server; anyone else gets a 404 and is sent home.
 */

type Status = 'pending' | 'approved' | 'declined' | 'revoked'

interface WaitlistEntry {
  id: number
  email: string
  created_at: string
  tracks: string[]
  tracks_other?: string | null
  ai: string | null
  has_blood_test: boolean
  has_dna_file: boolean
  has_wgs: boolean
  country?: string | null
  email_verified?: boolean
  channel?: { utm_source?: string; utm_campaign?: string; invite_code?: string } | null
  status: Status
  fit_score?: number | null
  tracks_count?: number | null
}

interface WaitlistResponse {
  entries: WaitlistEntry[]
  counts?: Partial<Record<Status, number>>
}

class Forbidden extends Error {}

interface Filters {
  status: Status | 'all'; track: string; ai: string; bloodOnly: boolean
  country: string; channel: string; verifiedOnly: boolean; tracksMin: number
}

// Filters go to the server: the list it returns is capped, so filtering only
// what came back would hide matches beyond the cap.
async function fetchWaitlist(f: Filters): Promise<WaitlistResponse> {
  const q = new URLSearchParams()
  if (f.status !== 'all') q.set('status', f.status)
  if (f.track) q.set('tracks', f.track)
  if (f.ai) q.set('ai', f.ai)
  if (f.bloodOnly) q.set('has_blood_test', 'true')
  if (f.country) q.set('country', f.country)
  if (f.channel.startsWith('invite:')) q.set('invite', f.channel.slice(7))
  else if (f.channel) q.set('utm_source', f.channel)
  if (f.verifiedOnly) q.set('email_verified', 'true')
  if (f.tracksMin > 0) q.set('tracks_min', String(f.tracksMin))
  const res = await fetch(`/api/admin/waitlist${q.toString() ? `?${q}` : ''}`, { credentials: 'include' })
  if (res.status === 401 || res.status === 403 || res.status === 404) throw new Forbidden()
  if (!res.ok) throw new Error(`HTTP ${res.status}`)
  const body = await res.json()
  if (Array.isArray(body)) return { entries: body }
  // The server's shape: { counts, rows }, each row with channel_first and a
  // separate invite_code column.
  const rows = (body.rows ?? body.entries ?? []) as Array<WaitlistEntry & {
    channel_first?: WaitlistEntry['channel']; invite_code?: string | null
  }>
  return {
    counts: body.counts,
    entries: rows.map(r => ({
      ...r,
      channel: { ...(r.channel_first ?? r.channel ?? {}), invite_code: r.invite_code ?? r.channel_first?.invite_code ?? r.channel?.invite_code },
    })),
  }
}

/** POST JSON to an operator endpoint; the server's detail on failure. */
async function adminPost<T = Record<string, unknown>>(path: string, body: unknown): Promise<T> {
  const res = await fetch(path, {
    method: 'POST',
    credentials: 'include',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  })
  if (res.status === 401 || res.status === 403 || res.status === 404) throw new Forbidden()
  const json = await res.json().catch(() => ({}))
  if (!res.ok) throw new Error(typeof json?.detail === 'string' ? json.detail : `HTTP ${res.status}`)
  return json as T
}

async function adminGet<T>(path: string): Promise<T> {
  const res = await fetch(path, { credentials: 'include' })
  if (res.status === 401 || res.status === 403 || res.status === 404) throw new Forbidden()
  if (!res.ok) throw new Error(`HTTP ${res.status}`)
  return res.json() as Promise<T>
}

type Decision = 'approve' | 'decline' | 'revoke'

type NotEmailedReason = 'unverified' | 'emailed_before' | 'suppressed'

interface DecideResult {
  // Every approved address, in the same order as `approved`.
  approved?: number[]
  emails?: string[]
  // approve only (HUD-55): waitlist ids a "you're in" email was queued for,
  // and the rest with the reason they weren't emailed.
  emailed?: number[]
  not_emailed?: { id: number; reason: NotEmailedReason }[]
}

async function decide(action: Decision, ids: number[]): Promise<DecideResult> {
  return adminPost(`/api/admin/waitlist/${action}`, { ids })
}

interface Approval {
  approved: number
  emailed: number
  reasons: Record<NotEmailedReason, number>
  // Addresses emailed on an earlier approval: the ones to copy and write to.
  emailedBefore: string[]
}

function toApproval(res: DecideResult): Approval {
  const ids = res.approved ?? []
  const emails = res.emails ?? []
  const reasons: Record<NotEmailedReason, number> = { unverified: 0, emailed_before: 0, suppressed: 0 }
  const emailedBefore: string[] = []
  for (const n of res.not_emailed ?? []) {
    reasons[n.reason] = (reasons[n.reason] ?? 0) + 1
    if (n.reason === 'emailed_before') {
      const email = emails[ids.indexOf(n.id)]
      if (email) emailedBefore.push(email)
    }
  }
  return { approved: emails.length, emailed: res.emailed?.length ?? 0, reasons, emailedBefore }
}

/** "Approved 5. Emailed 2. Not emailed: 1 unverified address, 1 emailed on
 *  an earlier approval, 1 bounced or refused." Only the nonzero reasons. */
function approvalSummary(a: Approval): string {
  const head = `Approved ${a.approved}. Emailed ${a.emailed}.`
  const parts: string[] = []
  const { unverified, emailed_before, suppressed } = a.reasons
  if (unverified) parts.push(`${unverified} unverified ${unverified === 1 ? 'address' : 'addresses'}`)
  if (emailed_before) parts.push(`${emailed_before} emailed on an earlier approval`)
  if (suppressed) parts.push(`${suppressed} bounced or refused`)
  return parts.length ? `${head} Not emailed: ${parts.join(', ')}.` : head
}

function ApprovalBanner({ approval, onDone }: { approval: Approval; onDone: () => void }) {
  const [copied, setCopied] = useState(false)
  const k = approval.emailedBefore.length
  return (
    <div className="flex flex-wrap items-center gap-2 px-3 py-2.5 border-b border-neutral-100 dark:border-neutral-800">
      <span className="text-xs text-neutral-600 dark:text-neutral-300">
        {approvalSummary(approval)}
      </span>
      {k > 0 && (
        <button type="button" className={SECONDARY_BTN}
          onClick={async () => {
            try { await navigator.clipboard.writeText(approval.emailedBefore.join(', ')); setCopied(true) } catch { /* ignore */ }
          }}>
          {copied ? 'Copied' : `Copy ${k} not emailed`}
        </button>
      )}
      <button type="button" onClick={onDone}
        className="text-[10px] uppercase tracking-[0.12em] text-neutral-400 hover:text-neutral-900 dark:hover:text-white">
        Dismiss
      </button>
    </div>
  )
}

const TRACK_LABELS: Record<string, string> = {
  apple_watch: 'Apple Watch', apple_health: 'Apple Health', oura: 'Oura Ring', withings: 'Withings Scale',
  garmin: 'Garmin Watch', whoop: 'Whoop', fitbit: 'Fitbit', google_health: 'Google Health',
  samsung_health: 'Samsung Health', strava: 'Strava', strong: 'Strong',
  myfitnesspal: 'MyFitnessPal', cronometer: 'Cronometer', macrofactor: 'MacroFactor',
  other: 'Other', nothing: 'None of these',
}
const AI_OPTIONS = ['claude', 'chatgpt', 'both', 'neither']
const STATUSES: Status[] = ['pending', 'approved', 'declined', 'revoked']

const SECONDARY_BTN =
  'px-3 py-1.5 rounded-full text-[10px] uppercase tracking-[0.12em] font-medium border border-neutral-200 dark:border-neutral-800 ' +
  'text-neutral-700 dark:text-neutral-200 hover:border-neutral-900 dark:hover:border-white disabled:opacity-50'
const DANGER_BTN =
  'px-3 py-1.5 rounded-full text-[10px] uppercase tracking-[0.12em] font-medium border border-red-500 ' +
  'text-red-600 dark:text-red-400 hover:bg-red-500 hover:text-white disabled:opacity-50'

/** Tracks that count as a source: "Nothing yet" isn't one. */
function trackCount(e: WaitlistEntry): number {
  return e.tracks_count ?? e.tracks.filter(t => t !== 'nothing').length
}

const TH = 'px-3 py-2 text-left text-[10px] uppercase tracking-[0.14em] font-medium text-neutral-400 dark:text-neutral-500 whitespace-nowrap'
const TD = 'px-3 py-2 align-top text-sm text-neutral-800 dark:text-neutral-100'

type Tab = 'waitlist' | 'access' | 'invites'

export default function WaitlistAdmin() {
  const [tab, setTab] = useState<Tab>(() => {
    const t = new URLSearchParams(window.location.search).get('tab')
    return t === 'access' || t === 'invites' ? t : 'waitlist'
  })
  const [forbidden, setForbidden] = useState(false)
  if (forbidden) return <Navigate to="/" replace />
  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between gap-3 flex-wrap">
        <h1 className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white">Access</h1>
        <div className="flex gap-2">
          {(['waitlist', 'access', 'invites'] as const).map(t => (
            <button key={t} type="button" className={togglePillCls(tab === t)} onClick={() => setTab(t)}>{t}</button>
          ))}
        </div>
      </div>
      {tab === 'waitlist' && <WaitlistTab onForbidden={() => setForbidden(true)} />}
      {tab === 'access' && <AccessTab onForbidden={() => setForbidden(true)} />}
      {tab === 'invites' && <InvitesTab onForbidden={() => setForbidden(true)} />}
    </div>
  )
}

function WaitlistTab({ onForbidden }: { onForbidden: () => void }) {
  const qc = useQueryClient()
  const [status, setStatus] = useState<Status | 'all'>('pending')
  const [track, setTrack] = useState('')
  const [ai, setAi] = useState('')
  const [bloodOnly, setBloodOnly] = useState(false)
  const [country, setCountry] = useState('')
  const [channel, setChannel] = useState('')
  const [verifiedOnly, setVerifiedOnly] = useState(false)
  const [tracksMin, setTracksMin] = useState(0)
  const [selected, setSelected] = useState<Set<number>>(new Set())
  const [approval, setApproval] = useState<Approval | null>(null)
  const [armRevoke, setArmRevoke] = useState(false)
  const filters: Filters = { status, track, ai, bloodOnly, country, channel, verifiedOnly, tracksMin }
  const { data, isLoading, error } = useQuery({
    queryKey: ['admin-waitlist', filters],
    queryFn: () => fetchWaitlist(filters),
    retry: (n, e) => !(e instanceof Forbidden) && n < 2,
    placeholderData: prev => prev,
  })

  const act = useMutation({
    onError: e => { if (e instanceof Forbidden) onForbidden() },
    mutationFn: ({ action, ids }: { action: Decision; ids: number[] }) => decide(action, ids),
    onSuccess: (res, { action }) => {
      setSelected(new Set())
      setArmRevoke(false)
      if (action === 'approve' && res?.emails?.length)
        setApproval(toApproval(res))
      qc.invalidateQueries({ queryKey: ['admin-waitlist'] })
      qc.invalidateQueries({ queryKey: ['admin-access'] })
    },
  })

  const entries = data?.entries ?? []
  const countryNames = useMemo(() => new Map(countries().map(c => [c.code, c.name])), [])
  // Channel options: utm sources as-is, invite codes as "invite:<code>".
  // Kept across filter changes so narrowing the list doesn't empty the menu.
  const [knownChannels, setKnownChannels] = useState<string[]>([])
  const [knownCountries, setKnownCountries] = useState<string[]>([])
  useEffect(() => {
    const ch = entries.flatMap(e => [e.channel?.utm_source, e.channel?.invite_code && `invite:${e.channel.invite_code}`])
      .filter(Boolean) as string[]
    const co = entries.map(e => e.country).filter(Boolean) as string[]
    setKnownChannels(prev => Array.from(new Set([...prev, ...ch])).sort())
    setKnownCountries(prev => Array.from(new Set([...prev, ...co])))
  }, [entries])
  const channels = knownChannels
  const presentCountries = useMemo(
    () => knownCountries.toSorted((a, b) => (countryNames.get(a) ?? a).localeCompare(countryNames.get(b) ?? b)),
    [knownCountries, countryNames],
  )
  const counts = useMemo(() => {
    if (data?.counts) return data.counts
    const c: Partial<Record<Status, number>> = {}
    for (const e of entries) c[e.status] = (c[e.status] ?? 0) + 1
    return c
  }, [data, entries])

  // The server filters and sorts; this only keeps the order stable if it doesn't.
  const rows = useMemo(
    () => entries.toSorted((a, b) => (b.fit_score ?? -Infinity) - (a.fit_score ?? -Infinity)),
    [entries],
  )

  useEffect(() => { if (error instanceof Forbidden) onForbidden() }, [error, onForbidden])
  if (isLoading) return <div className="flex justify-center py-12"><LoadingSpinner /></div>

  const allChecked = rows.length > 0 && rows.every(r => selected.has(r.id))
  const toggleAll = () => setSelected(allChecked ? new Set() : new Set(rows.map(r => r.id)))
  const toggle = (id: number) => setSelected(s => {
    const n = new Set(s)
    if (n.has(id)) n.delete(id); else n.add(id)
    return n
  })
  const ids = rows.filter(r => selected.has(r.id)).map(r => r.id)
  const approvedIds = rows.filter(r => selected.has(r.id) && r.status === 'approved').map(r => r.id)

  return (
    <div className="space-y-4">
      <div className="text-[11px] tabular-nums text-neutral-500 dark:text-neutral-400">
        {STATUSES.filter(s => s !== 'revoked' || counts[s]).map(s => `${counts[s] ?? 0} ${s}`).join(' · ')}
      </div>

      {error && !(error instanceof Forbidden) && (
        <p className="text-sm text-red-600 dark:text-red-400">{(error as Error).message}</p>
      )}

      <section className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 overflow-hidden">
        <div className={FILTER_BAR_CLS}>
          {(['pending', 'approved', 'declined', 'revoked', 'all'] as const).map(s => (
            <button key={s} type="button" className={togglePillCls(status === s)} onClick={() => setStatus(s)}>{s}</button>
          ))}
          <select value={track} onChange={e => setTrack(e.target.value)} className={CONTROL_CLS} aria-label="Tracks">
            <option value="">Any device</option>
            {Object.entries(TRACK_LABELS).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
          </select>
          <select value={tracksMin} onChange={e => setTracksMin(Number(e.target.value))} className={CONTROL_CLS} aria-label="Tracks at least">
            <option value={0}>Any number tracked</option>
            {[1, 2, 3].map(n => <option key={n} value={n}>Tracks {n}+</option>)}
          </select>
          <select value={ai} onChange={e => setAi(e.target.value)} className={CONTROL_CLS} aria-label="AI">
            <option value="">Any AI</option>
            {AI_OPTIONS.map(a => <option key={a} value={a}>{a}</option>)}
          </select>
          <select value={country} onChange={e => setCountry(e.target.value)} className={CONTROL_CLS} aria-label="Country">
            <option value="">Any country</option>
            {presentCountries.map(c => <option key={c} value={c}>{countryNames.get(c) ?? c}</option>)}
          </select>
          <select value={channel} onChange={e => setChannel(e.target.value)} className={CONTROL_CLS} aria-label="Channel">
            <option value="">Any channel</option>
            {channels.map(c => <option key={c} value={c}>{c.startsWith('invite:') ? `invite ${c.slice(7)}` : c}</option>)}
          </select>
          <button type="button" className={togglePillCls(bloodOnly)} onClick={() => setBloodOnly(b => !b)}>Has blood test</button>
          <button type="button" className={togglePillCls(verifiedOnly)} onClick={() => setVerifiedOnly(v => !v)}>Verified email</button>
        </div>

        <div className="flex items-center gap-2 px-3 py-2.5 border-b border-neutral-100 dark:border-neutral-800">
          <span className="text-xs text-neutral-500 dark:text-neutral-400 tabular-nums">{ids.length} selected</span>
          <button type="button" disabled={!ids.length || act.isPending} className={`${ACTION_PILL_CLS} disabled:opacity-50`}
            onClick={() => act.mutate({ action: 'approve', ids })}>
            Approve
          </button>
          <button type="button" disabled={!ids.length || act.isPending} className={SECONDARY_BTN}
            onClick={() => act.mutate({ action: 'decline', ids })}>
            Decline
          </button>
          {/* Revoke is apart from the others and asks first: it ends a
              person's access, not just their place in a queue. */}
          <span className="ml-auto flex items-center gap-2">
            {armRevoke ? (
              <>
                <span className="text-xs text-neutral-600 dark:text-neutral-300">
                  Revoke access for {approvedIds.length}? They're signed out within a minute.
                </span>
                <button type="button" disabled={act.isPending} className={DANGER_BTN}
                  onClick={() => act.mutate({ action: 'revoke', ids: approvedIds })}>
                  Revoke
                </button>
                <button type="button" onClick={() => setArmRevoke(false)} className={SECONDARY_BTN}>Keep</button>
              </>
            ) : (
              <button type="button" disabled={!approvedIds.length || act.isPending} onClick={() => setArmRevoke(true)}
                className="text-[10px] uppercase tracking-[0.12em] text-neutral-400 dark:text-neutral-500 hover:text-red-600 dark:hover:text-red-400 disabled:opacity-40 disabled:hover:text-neutral-400">
                Revoke access
              </button>
            )}
          </span>
          {act.isError && <span className="text-xs text-red-600 dark:text-red-400">{(act.error as Error).message}</span>}
        </div>
        {approval && <ApprovalBanner approval={approval} onDone={() => setApproval(null)} />}

        <div className="overflow-x-auto">
          <table className="min-w-full divide-y divide-neutral-100 dark:divide-neutral-800">
            <thead>
              <tr>
                <th className={TH}><input type="checkbox" checked={allChecked} onChange={toggleAll} aria-label="Select all" /></th>
                <th className={TH}>Joined</th>
                <th className={TH}>Email</th>
                <th className={TH}>Tracks</th>
                <th className={TH}>#</th>
                <th className={TH}>AI</th>
                <th className={TH}>Blood · Genetics · WGS</th>
                <th className={TH}>Country</th>
                <th className={TH}>Channel</th>
                <th className={TH}>Status</th>
                <th className={TH}>Fit</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-neutral-100 dark:divide-neutral-800">
              {rows.map(e => (
                <tr key={e.id}>
                  <td className={TD}><input type="checkbox" checked={selected.has(e.id)} onChange={() => toggle(e.id)} aria-label={`Select ${e.email}`} /></td>
                  <td className={`${TD} whitespace-nowrap tabular-nums`}>{formatDay(e.created_at, { month: 'short', day: 'numeric', year: 'numeric' })}</td>
                  <td className={TD}>
                    {e.email}
                    {e.email_verified && (
                      <span className="ml-2 text-[10px] uppercase tracking-[0.12em] text-neutral-400 dark:text-neutral-500" title="Verified by Google sign-in">verified</span>
                    )}
                  </td>
                  <td className={TD}>
                    <div className="flex flex-wrap gap-1">
                      {e.tracks.map(t => (
                        <span key={t} className="px-1.5 py-0.5 rounded-full border border-neutral-200 dark:border-neutral-800 text-[10px] text-neutral-600 dark:text-neutral-300">
                          {t === 'other' && e.tracks_other ? `Other: ${e.tracks_other}` : (TRACK_LABELS[t] ?? t)}
                        </span>
                      ))}
                    </div>
                  </td>
                  <td className={`${TD} tabular-nums`}>{trackCount(e)}</td>
                  <td className={TD}>{e.ai ?? '—'}</td>
                  <td className={`${TD} whitespace-nowrap`}>
                    {[e.has_blood_test, e.has_dna_file, e.has_wgs].map(b => (b ? 'yes' : '—')).join(' · ')}
                  </td>
                  <td className={TD}>{e.country ? (countryNames.get(e.country) ?? e.country) : '—'}</td>
                  <td className={`${TD} text-xs`}>
                    {[e.channel?.utm_source, e.channel?.utm_campaign, e.channel?.invite_code && `invite ${e.channel.invite_code}`]
                      .filter(Boolean).join(' · ') || '—'}
                  </td>
                  <td className={TD}>{e.status}</td>
                  <td className={`${TD} tabular-nums`}>{e.fit_score ?? '—'}</td>
                </tr>
              ))}
              {rows.length === 0 && (
                <tr><td colSpan={11} className="px-3 py-6 text-sm text-neutral-500 dark:text-neutral-400">No one matches these filters.</td></tr>
              )}
            </tbody>
          </table>
        </div>
      </section>
    </div>
  )
}

// ─── Access: every grant ─────────────────────────────────────────────

interface Grant {
  id: number
  email: string
  source: 'admin' | 'waitlist' | 'invite' | string
  granted_by?: string | null
  /** For an invite grant: who invited them (email, or null if an operator
   *  minted the code). */
  inviter_email?: string | null
  invite_code?: string | null
  created_at: string
  first_sign_in_at?: string | null
  revoked_at?: string | null
}

function AccessTab({ onForbidden }: { onForbidden: () => void }) {
  const qc = useQueryClient()
  const [source, setSource] = useState<string>('all')
  const [showRevoked, setShowRevoked] = useState(false)
  const [selected, setSelected] = useState<Set<number>>(new Set())
  const [armed, setArmed] = useState(false)
  const { data, isLoading, error } = useQuery({
    queryKey: ['admin-access'],
    queryFn: async () => {
      const body = await adminGet<{ rows?: Grant[]; grants?: Grant[] } | Grant[]>('/api/admin/access')
      return Array.isArray(body) ? body : (body.rows ?? body.grants ?? [])
    },
    retry: (n, e) => !(e instanceof Forbidden) && n < 2,
  })
  useEffect(() => { if (error instanceof Forbidden) onForbidden() }, [error, onForbidden])
  const revoke = useMutation({
    onError: e => { if (e instanceof Forbidden) onForbidden() },
    mutationFn: (ids: number[]) => adminPost('/api/admin/access/revoke', { ids }),
    onSuccess: () => {
      setSelected(new Set())
      setArmed(false)
      qc.invalidateQueries({ queryKey: ['admin-access'] })
      qc.invalidateQueries({ queryKey: ['admin-waitlist'] })
    },
  })

  if (isLoading) return <div className="flex justify-center py-12"><LoadingSpinner /></div>
  const grants = (data ?? [])
    .filter(g => source === 'all' || g.source === source)
    .filter(g => showRevoked || !g.revoked_at)
  const ids = grants.filter(g => selected.has(g.id) && !g.revoked_at).map(g => g.id)
  const toggle = (id: number) => setSelected(s => {
    const n = new Set(s)
    if (n.has(id)) n.delete(id); else n.add(id)
    return n
  })
  const active = (data ?? []).filter(g => !g.revoked_at).length

  return (
    <div className="space-y-4">
      <div className="text-[11px] tabular-nums text-neutral-500 dark:text-neutral-400">{active} with access</div>
      {error && !(error instanceof Forbidden) && (
        <p className="text-sm text-red-600 dark:text-red-400">{(error as Error).message}</p>
      )}
      <section className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 overflow-hidden">
        <div className={FILTER_BAR_CLS}>
          {['all', 'admin', 'waitlist', 'invite'].map(s => (
            <button key={s} type="button" className={togglePillCls(source === s)} onClick={() => setSource(s)}>{s}</button>
          ))}
          <button type="button" className={togglePillCls(showRevoked)} onClick={() => setShowRevoked(v => !v)}>Show revoked</button>
        </div>
        <div className="flex items-center gap-2 px-3 py-2.5 border-b border-neutral-100 dark:border-neutral-800">
          <span className="text-xs text-neutral-500 dark:text-neutral-400 tabular-nums">{ids.length} selected</span>
          {armed ? (
            <>
              <span className="text-xs text-neutral-600 dark:text-neutral-300">
                Revoke access for {ids.length}? They're signed out within a minute.
              </span>
              <button type="button" disabled={revoke.isPending} className={DANGER_BTN} onClick={() => revoke.mutate(ids)}>Revoke</button>
              <button type="button" onClick={() => setArmed(false)} className={SECONDARY_BTN}>Keep</button>
            </>
          ) : (
            <button type="button" disabled={!ids.length} onClick={() => setArmed(true)} className={SECONDARY_BTN}>Revoke access</button>
          )}
          {revoke.isError && <span className="text-xs text-red-600 dark:text-red-400">{(revoke.error as Error).message}</span>}
        </div>
        <div className="overflow-x-auto">
          <table className="min-w-full divide-y divide-neutral-100 dark:divide-neutral-800">
            <thead>
              <tr>
                <th className={TH}></th>
                <th className={TH}>Email</th>
                <th className={TH}>Source</th>
                <th className={TH}>Granted by</th>
                <th className={TH}>Granted</th>
                <th className={TH}>First sign-in</th>
                <th className={TH}>Status</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-neutral-100 dark:divide-neutral-800">
              {grants.map(g => (
                <tr key={g.id}>
                  <td className={TD}>
                    {!g.revoked_at && (
                      <input type="checkbox" checked={selected.has(g.id)} onChange={() => toggle(g.id)} aria-label={`Select ${g.email}`} />
                    )}
                  </td>
                  <td className={TD}>{g.email}</td>
                  <td className={TD}>{g.source}</td>
                  <td className={`${TD} text-xs`}>
                    {g.source === 'invite'
                      ? [g.inviter_email ?? 'operator', g.invite_code].filter(Boolean).join(' · ')
                      : (g.granted_by ?? '—')}
                  </td>
                  <td className={`${TD} whitespace-nowrap tabular-nums`}>{formatDay(g.created_at, { month: 'short', day: 'numeric', year: 'numeric' })}</td>
                  <td className={`${TD} whitespace-nowrap tabular-nums`}>{g.first_sign_in_at ? formatDay(g.first_sign_in_at, { month: 'short', day: 'numeric' }) : '—'}</td>
                  <td className={TD}>{g.revoked_at ? `revoked ${formatDay(g.revoked_at, { month: 'short', day: 'numeric' })}` : 'active'}</td>
                </tr>
              ))}
              {grants.length === 0 && (
                <tr><td colSpan={7} className="px-3 py-6 text-sm text-neutral-500 dark:text-neutral-400">No grants match.</td></tr>
              )}
            </tbody>
          </table>
        </div>
      </section>
    </div>
  )
}

// ─── Invites: operator-minted codes ──────────────────────────────────

interface AdminInvite {
  code: string
  /** Server-computed: unused | joined | expired | revoked. */
  state?: string
  label?: string | null
  inviter_email?: string | null
  created_at: string
  expires_at?: string | null
  revoked_at?: string | null
  redeemed_at?: string | null
  redeemed_email?: string | null
}

function inviteState(i: AdminInvite): string {
  if (i.state) return i.state === 'joined' ? 'used' : i.state
  if (i.redeemed_at) return 'used'
  if (i.revoked_at) return 'revoked'
  if (i.expires_at && new Date(i.expires_at).getTime() < Date.now()) return 'expired'
  return 'unused'
}

function InvitesTab({ onForbidden }: { onForbidden: () => void }) {
  const qc = useQueryClient()
  const [label, setLabel] = useState('')
  const [filterLabel, setFilterLabel] = useState('')
  const [count, setCount] = useState(10)
  const [expiresDays, setExpiresDays] = useState(30)
  const [minted, setMinted] = useState<string[] | null>(null)
  const [copied, setCopied] = useState(false)
  const [selected, setSelected] = useState<Set<string>>(new Set())

  const { data, isLoading, error } = useQuery({
    queryKey: ['admin-invites', filterLabel],
    queryFn: async () => {
      const body = await adminGet<{ rows?: AdminInvite[]; invites?: AdminInvite[] } | AdminInvite[]>(
        `/api/admin/invites${filterLabel ? `?label=${encodeURIComponent(filterLabel)}` : ''}`)
      return Array.isArray(body) ? body : (body.rows ?? body.invites ?? [])
    },
    retry: (n, e) => !(e instanceof Forbidden) && n < 2,
    placeholderData: prev => prev,
  })
  useEffect(() => { if (error instanceof Forbidden) onForbidden() }, [error, onForbidden])

  const mint = useMutation({
    onError: e => { if (e instanceof Forbidden) onForbidden() },
    mutationFn: () => adminPost<{ codes?: (string | { code: string })[] }>('/api/admin/invites', {
      count, label: label.trim() || undefined, expires_days: expiresDays,
    }),
    onSuccess: res => {
      setMinted((res.codes ?? []).map(c => (typeof c === 'string' ? c : c.code)))
      setCopied(false)
      qc.invalidateQueries({ queryKey: ['admin-invites'] })
    },
  })
  const revoke = useMutation({
    onError: e => { if (e instanceof Forbidden) onForbidden() },
    mutationFn: (codes: string[]) => adminPost('/api/admin/invites/revoke', { codes }),
    onSuccess: () => {
      setSelected(new Set())
      qc.invalidateQueries({ queryKey: ['admin-invites'] })
    },
  })

  // Labels seen so far, for the filter.
  const [labels, setLabels] = useState<string[]>([])
  useEffect(() => {
    const ls = (data ?? []).map(i => i.label).filter(Boolean) as string[]
    setLabels(prev => Array.from(new Set([...prev, ...ls])).sort())
  }, [data])

  const invites = data ?? []
  const revocable = invites.filter(i => selected.has(i.code) && inviteState(i) === 'unused').map(i => i.code)
  const toggle = (c: string) => setSelected(s => {
    const n = new Set(s)
    if (n.has(c)) n.delete(c); else n.add(c)
    return n
  })
  const links = (minted ?? []).map(inviteLink)

  return (
    <div className="space-y-4">
      <section className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-4 space-y-3">
        <div className="text-sm font-semibold text-neutral-900 dark:text-white">New codes</div>
        <div className="flex flex-wrap items-end gap-3">
          <label className="text-xs text-neutral-500 dark:text-neutral-400">
            <span className="block mb-1">How many</span>
            <input type="number" min={1} max={500} value={count}
              onChange={e => setCount(Math.max(1, Math.min(500, Number(e.target.value) || 1)))}
              className={`${FIELD_CLS} w-24 py-1.5 text-sm tabular-nums`} />
          </label>
          <label className="text-xs text-neutral-500 dark:text-neutral-400">
            <span className="block mb-1">Label</span>
            <input type="text" value={label} maxLength={40} placeholder="launch-hn"
              onChange={e => setLabel(e.target.value)} className={`${FIELD_CLS} w-44 py-1.5 text-sm`} />
          </label>
          <label className="text-xs text-neutral-500 dark:text-neutral-400">
            <span className="block mb-1">Expires after (days)</span>
            <input type="number" min={1} max={365} value={expiresDays}
              onChange={e => setExpiresDays(Math.max(1, Math.min(365, Number(e.target.value) || 30)))}
              className={`${FIELD_CLS} w-24 py-1.5 text-sm tabular-nums`} />
          </label>
          <button type="button" disabled={mint.isPending} onClick={() => mint.mutate()} className={`${ACTION_PILL_CLS} disabled:opacity-50`}>
            {mint.isPending ? 'Making' : 'Make codes'}
          </button>
        </div>
        {mint.isError && <p className="text-xs text-red-600 dark:text-red-400">{(mint.error as Error).message}</p>}
        {minted && minted.length > 0 && (
          <div className="space-y-2">
            <div className="flex items-center gap-2">
              <span className="text-xs text-neutral-600 dark:text-neutral-300">{minted.length} codes</span>
              <button type="button" className={SECONDARY_BTN}
                onClick={async () => { try { await navigator.clipboard.writeText(links.join('\n')); setCopied(true) } catch { /* ignore */ } }}>
                {copied ? 'Copied' : 'Copy links'}
              </button>
            </div>
            <pre className="max-h-48 overflow-auto text-xs font-mono text-neutral-700 dark:text-neutral-200 whitespace-pre-wrap">{links.join('\n')}</pre>
          </div>
        )}
      </section>

      {error && !(error instanceof Forbidden) && (
        <p className="text-sm text-red-600 dark:text-red-400">{(error as Error).message}</p>
      )}
      <section className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 overflow-hidden">
        <div className={FILTER_BAR_CLS}>
          <select value={filterLabel} onChange={e => setFilterLabel(e.target.value)} className={CONTROL_CLS} aria-label="Label">
            <option value="">Any label</option>
            {labels.map(l => <option key={l} value={l}>{l}</option>)}
          </select>
          <span className="text-xs text-neutral-500 dark:text-neutral-400 tabular-nums">{revocable.length} selected</span>
          <button type="button" disabled={!revocable.length || revoke.isPending} onClick={() => revoke.mutate(revocable)} className={SECONDARY_BTN}>
            Revoke
          </button>
          {revoke.isError && <span className="text-xs text-red-600 dark:text-red-400">{(revoke.error as Error).message}</span>}
        </div>
        {isLoading ? (
          <div className="flex justify-center py-8"><LoadingSpinner /></div>
        ) : (
          <div className="overflow-x-auto">
            <table className="min-w-full divide-y divide-neutral-100 dark:divide-neutral-800">
              <thead>
                <tr>
                  <th className={TH}></th>
                  <th className={TH}>Code</th>
                  <th className={TH}>Label</th>
                  <th className={TH}>From</th>
                  <th className={TH}>Made</th>
                  <th className={TH}>Expires</th>
                  <th className={TH}>State</th>
                  <th className={TH}>Used by</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-neutral-100 dark:divide-neutral-800">
                {invites.map(i => {
                  const st = inviteState(i)
                  return (
                    <tr key={i.code}>
                      <td className={TD}>
                        {st === 'unused' && (
                          <input type="checkbox" checked={selected.has(i.code)} onChange={() => toggle(i.code)} aria-label={`Select ${i.code}`} />
                        )}
                      </td>
                      <td className={`${TD} font-mono`}>{i.code}</td>
                      <td className={TD}>{i.label ?? '—'}</td>
                      <td className={`${TD} text-xs`}>{i.inviter_email ?? 'operator'}</td>
                      <td className={`${TD} whitespace-nowrap tabular-nums`}>{formatDay(i.created_at, { month: 'short', day: 'numeric' })}</td>
                      <td className={`${TD} whitespace-nowrap tabular-nums`}>{i.expires_at ? formatDay(i.expires_at, { month: 'short', day: 'numeric' }) : '—'}</td>
                      <td className={TD}>{st}</td>
                      <td className={`${TD} text-xs`}>{i.redeemed_email ?? '—'}</td>
                    </tr>
                  )
                })}
                {invites.length === 0 && (
                  <tr><td colSpan={8} className="px-3 py-6 text-sm text-neutral-500 dark:text-neutral-400">No codes yet.</td></tr>
                )}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </div>
  )
}
