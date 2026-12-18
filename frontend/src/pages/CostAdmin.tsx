import { useEffect, useState } from 'react'
import { Navigate } from 'react-router-dom'
import { useMutation, useQuery } from '@tanstack/react-query'
import { CONTROL_CLS } from '../components/common/controls'
import { LoadingSpinner } from '../components/common/LoadingSpinner'
import { Metric, MetricSlab } from '../components/common/Metric'
import { formatDay } from '../lib/datetime'

/**
 * Cost per user, for operators (HUD-38). One month at a time, in two views
 * that are never added together: unit economics (each person at API list
 * prices) and cash burn (fixed costs plus metered API spend). A genome
 * import's one-time cost sits apart from the monthly figures.
 *
 * Operator-only on the server; anyone else gets a 404 and is sent home.
 */

type Group = 'free' | 'heavy' | 'genome'

interface GroupStats {
  n: number
  too_few: boolean
  not_recorded: boolean
  doc_estimate: string | null
  median_measured_usd: number | null
  median_estimated_usd: number | null
  mean_measured_usd: number | null
  p90_measured_usd: number | null
  median_breakdown: { ai: number | null; storage: number | null; external: number | null; ai_calls_server: number | null } | null
}

interface OneTime {
  imports: number
  compute_seconds: number
  compute_usd: number
  insights_usd: number
  insights_usd_estimated: number
  total_usd: number
}

interface PersonRow {
  user_id: number
  type: string
  ai_calls_server: number
  ai_calls_own: number
  ai_input_tokens: number
  ai_output_tokens: number
  ai_usd: number
  ai_usd_estimated: number
  db_gb: number
  file_gb: number
  storage_usd: number
  storage_complete: boolean
  storage_measured_on: string | null
  measured_usd: number
  estimated_usd: number
}

interface Feature {
  feature: string
  calls: number
  server_calls: number
  input_tokens: number
  output_tokens: number
  measured_usd: number
  estimated_usd: number
  one_time: boolean
}

interface CostSummary {
  month: string
  recording_since: string | null
  recorded: boolean
  rates: {
    as_of: string
    label: string
    ai_models: Record<string, { input: number; output: number }>
    ai_default_model: string
    ai_unmetered_call_tokens: { input: number; output: number }
    machine_usd_per_month: number | null
    volume_usd_per_gb_month: number | null
    db_usd_per_gb_month: number | null
    db_replication_factor: number | null
    storage_effective_multiplier: number | null
  }
  definitions: Record<string, string>
  typical: Record<Group, GroupStats>
  one_time: {
    imports: ({ user_id: number; type: string; operator: boolean } & OneTime)[]
    median_import_usd: number | null
    n: number
    too_few: boolean
    doc_estimate: string
  }
  cash: {
    fixed: { items: Record<string, number | null>; known_usd: number; not_set: string[] }
    metered_usd: number
    known_total_usd: number
    active_users: number
    per_active_user_usd: number | null
  }
  reported_vs_tokens: { reported_usd: number; at_list_price_usd: number; difference_usd: number }
  users: PersonRow[]
  by_feature: Feature[]
  shared: PersonRow | null
  flags: { key: string; text: string }[]
  snapshot?: { running: boolean; finished_at: string | null; error: string | null }
}

class Forbidden extends Error {}
class LoadError extends Error {}

async function fetchCosts(month: string): Promise<CostSummary> {
  const res = await fetch(`/api/admin/costs?month=${encodeURIComponent(month)}`, { credentials: 'include' })
  if (res.status === 401 || res.status === 403 || res.status === 404) throw new Forbidden()
  if (!res.ok) throw new LoadError(`Costs didn't load (HTTP ${res.status}).`)
  return res.json()
}

function usd(v: number | null | undefined): string {
  if (v == null) return '--'
  if (v > 0 && v < 0.01) return '<$0.01'
  return `$${v.toFixed(2)}`
}

/** "$0.42 · $0.10 est.": measured, and the estimate beside it, never summed. */
function usdEst(measured: number | null | undefined, estimated: number | null | undefined): string {
  return estimated ? `${usd(measured)} · ${usd(estimated)} est.` : usd(measured)
}

function count(v: number): string {
  return v.toLocaleString('en-US')
}

function tokens(v: number): string {
  if (v >= 1e6) return `${(v / 1e6).toFixed(1)}M`
  if (v >= 1e3) return `${Math.round(v / 1e3)}k`
  return String(v)
}

function day(iso: string | null | undefined): string {
  return formatDay(iso ? iso.slice(0, 10) : null, { month: 'short', day: 'numeric', year: 'numeric' })
}

function thisMonth(): string {
  const d = new Date()
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}`
}

const GROUPS: { key: Group; label: string }[] = [
  { key: 'free', label: 'Free' },
  { key: 'heavy', label: 'Heavy (paid proxy)' },
  { key: 'genome', label: 'Genome' },
]

const TYPE_LABELS: Record<string, string> = {
  free: 'Free', heavy: 'Heavy (paid proxy)', genome: 'Genome', operator: 'Operator', inactive: 'Not active',
}

const FEATURE_LABELS: Record<string, string> = {
  dna_insights: 'DNA insights', life_insights: 'Life insights', chat: 'Chat', assistant: 'Assistant',
  onboarding: 'First question', actions: 'Health actions', claude_check: 'Claude connection check',
  food_estimate: 'Food estimate', food_photo: 'Food photo', lab_extract: 'Lab report reading',
  progress_photo: 'Progress photo', other: 'Other',
}

const FIXED_LABELS: Record<string, string> = {
  app_machine: 'App machine', db_machines: 'Database machines', claude_subscription: 'Claude subscription',
  volume_app: 'App volume', volume_db: 'Database volumes', volume_unattached: 'Unattached volumes',
  snapshots: 'Volume snapshots',
}

const DEFINITION_LABELS: Record<string, string> = {
  active: 'Active', operator: 'Operator', genome: 'Genome', heavy: 'Heavy (paid proxy)', free: 'Free',
  typical: 'Typical', measured: 'Measured', estimated: 'Estimated', unit_economics: 'Unit economics',
  cash_burn: 'Cash burn', one_time: 'One-time',
}

const CARD = 'bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 overflow-hidden'
const LABEL = 'px-4 pt-4 pb-2 text-xs uppercase tracking-[0.18em] font-semibold text-neutral-900 dark:text-white'
const TH = 'px-3 py-2 text-left text-[10px] uppercase tracking-[0.14em] font-medium text-neutral-400 dark:text-neutral-500 whitespace-nowrap'
const THR = `${TH} text-right`
const TD = 'px-3 py-2 align-top text-sm text-neutral-800 dark:text-neutral-100 tabular-nums'
const TDR = `${TD} text-right whitespace-nowrap`
const MUTED = 'text-neutral-400 dark:text-neutral-500'
const TABLE = 'min-w-full divide-y divide-neutral-100 dark:divide-neutral-800'
const TBODY = 'divide-y divide-neutral-100 dark:divide-neutral-800'
const LEDGER = 'px-4 pb-4 space-y-1 text-sm'
const LINE = 'flex justify-between gap-3 tabular-nums'

function typicalValue(g: GroupStats): string {
  if (g.not_recorded) return '--'
  if (g.too_few) return '--'
  return usd(g.median_measured_usd)
}

function typicalSub(g: GroupStats): string {
  if (g.not_recorded) return `n = ${g.n}, not recorded`
  if (g.too_few) return `n = ${g.n}, too few`
  const est = g.median_estimated_usd ? ` · ${usd(g.median_estimated_usd)} est.` : ''
  return `n = ${g.n}${est} · p90 ${usd(g.p90_measured_usd)}`
}

function rate(v: number | null | undefined, unit: string): string {
  return v == null ? 'not set' : `${usd(v)} ${unit}`
}

export default function CostAdmin() {
  const [month, setMonth] = useState(thisMonth)
  const [watching, setWatching] = useState(false)
  const { data, isLoading, error, refetch } = useQuery({
    queryKey: ['admin-costs', month],
    queryFn: () => fetchCosts(month),
    retry: false,
    refetchInterval: watching ? 3000 : false,
  })
  const snapshot = useMutation({
    mutationFn: async () => {
      const res = await fetch('/api/admin/costs/snapshot', { method: 'POST', credentials: 'include' })
      if (!res.ok) throw new Error(`Storage measurement didn't start (HTTP ${res.status}).`)
      return res.json() as Promise<{ started: boolean; skipped?: string }>
    },
    onSuccess: () => { setWatching(true); refetch() },
  })
  const running = !!data?.snapshot?.running
  useEffect(() => {
    if (watching && data && !running && snapshot.isSuccess) setWatching(false)
  }, [watching, data, running, snapshot.isSuccess])

  if (error instanceof Forbidden) return <Navigate to="/" replace />

  const people = (data?.users ?? []).filter(u => u.type !== 'inactive')
    .sort((a, b) => (b.measured_usd + b.estimated_usd) - (a.measured_usd + a.estimated_usd))
  const measuredOn = people.map(p => p.storage_measured_on).filter(Boolean).sort().pop()
  const snapError = data?.snapshot?.error
  const state = data ? [
    data.recording_since ? `recording since ${day(data.recording_since)}` : 'nothing recorded',
    `${data.cash.active_users} active`,
    running ? 'measuring storage' : measuredOn ? `storage measured ${day(measuredOn)}` : 'storage not measured',
    snapError === 'partial' ? 'last measurement was partial' : snapError ? 'last measurement failed' : null,
  ].filter(Boolean).join(' · ') : null

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-3">
        <h1 className="text-xl sm:text-2xl font-bold text-neutral-900 dark:text-white">Costs</h1>
        <input
          type="month"
          value={month}
          onChange={e => e.target.value && setMonth(e.target.value)}
          className={`${CONTROL_CLS} text-base sm:text-[10px]`}
          aria-label="Month"
        />
        <button type="button" className={CONTROL_CLS} disabled={snapshot.isPending || running}
                onClick={() => snapshot.mutate()}>
          Measure storage
        </button>
        {state && <span className="text-[11px] tabular-nums text-neutral-500 dark:text-neutral-400">{state}</span>}
      </div>

      {error && !(error instanceof Forbidden) && (
        <p className="text-sm text-red-600 dark:text-red-400">
          {error instanceof LoadError ? error.message : "Costs didn't load."}
        </p>
      )}
      {snapshot.error && <p className="text-sm text-red-600 dark:text-red-400">{(snapshot.error as Error).message}</p>}
      {isLoading && <div className="flex justify-center py-12"><LoadingSpinner /></div>}

      {data && (
        <>
          <section className={CARD}>
            <div className={LABEL}>Unit economics: typical user, per month</div>
            <MetricSlab className="grid-cols-3">
              {GROUPS.map(g => (
                <Metric key={g.key} label={g.label} value={typicalValue(data.typical[g.key])}
                        sub={typicalSub(data.typical[g.key])} />
              ))}
            </MetricSlab>
            {GROUPS.some(g => data.typical[g.key].too_few) && (
              <div className="px-4 pb-2 text-[10px] text-neutral-400 dark:text-neutral-500">
                {GROUPS.filter(g => data.typical[g.key].too_few).map(g => (
                  <div key={g.key}>Estimate, {g.label}: {data.typical[g.key].doc_estimate}</div>
                ))}
              </div>
            )}
            <div className="overflow-x-auto">
              <table className={TABLE}>
                <thead>
                  <tr>
                    <th className={TH}>Median</th>
                    {GROUPS.map(g => <th key={g.key} className={THR}>{g.label}</th>)}
                  </tr>
                </thead>
                <tbody className={TBODY}>
                  {([['ai', 'AI'], ['storage', 'Storage'], ['external', 'Third-party APIs']] as const).map(([k, label]) => (
                    <tr key={k}>
                      <td className={TD}>{label}</td>
                      {GROUPS.map(g => <td key={g.key} className={TDR}>{usd(data.typical[g.key].median_breakdown?.[k])}</td>)}
                    </tr>
                  ))}
                  <tr>
                    <td className={`${TD} ${MUTED}`}>AI requests paid by us</td>
                    {GROUPS.map(g => (
                      <td key={g.key} className={`${TDR} ${MUTED}`}>{data.typical[g.key].median_breakdown?.ai_calls_server ?? '--'}</td>
                    ))}
                  </tr>
                </tbody>
              </table>
            </div>
          </section>

          <section className={CARD}>
            <div className={LABEL}>One-time, per genome import</div>
            <div className="px-4 pb-2 text-sm tabular-nums">
              {data.one_time.too_few
                ? <>too few imports <span className={MUTED}>· n = {data.one_time.n} · estimate {data.one_time.doc_estimate}</span></>
                : <>{usd(data.one_time.median_import_usd)} <span className={MUTED}>median · n = {data.one_time.n}</span></>}
            </div>
            {data.one_time.imports.length > 0 && (
              <div className="overflow-x-auto">
                <table className={TABLE}>
                  <thead>
                    <tr>
                      <th className={TH}>User</th>
                      <th className={TH}>Type</th>
                      <th className={THR}>Imports</th>
                      <th className={THR}>Processing</th>
                      <th className={THR}>DNA insights</th>
                      <th className={THR}>Total</th>
                    </tr>
                  </thead>
                  <tbody className={TBODY}>
                    {data.one_time.imports.map(i => (
                      <tr key={i.user_id}>
                        <td className={TD}>{i.user_id}</td>
                        <td className={TD}>{TYPE_LABELS[i.type] ?? i.type}</td>
                        <td className={TDR}>{i.imports}</td>
                        <td className={TDR}>{usd(i.compute_usd)}</td>
                        <td className={TDR}>{usdEst(i.insights_usd, i.insights_usd_estimated)}</td>
                        <td className={`${TDR} font-bold`}>{usd(i.total_usd)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>

          <section className={CARD}>
            <div className={LABEL}>Cash burn, per month</div>
            <div className={LEDGER}>
              {Object.entries(data.cash.fixed.items).map(([k, v]) => (
                <div key={k} className={LINE}>
                  <span className={MUTED}>{FIXED_LABELS[k] ?? k}</span>
                  <span>{v == null ? 'not set' : usd(v)}</span>
                </div>
              ))}
              <div className={LINE}>
                <span className={MUTED}>Metered API spend</span><span>{usd(data.cash.metered_usd)}</span>
              </div>
              <div className={`${LINE} font-bold border-t border-neutral-100 dark:border-neutral-800 pt-1`}>
                <span>Total{data.cash.fixed.not_set.length ? `, ${data.cash.fixed.not_set.length} not set` : ''}</span>
                <span>{usd(data.cash.known_total_usd)}</span>
              </div>
              <div className={LINE}>
                <span className={MUTED}>Per active user</span><span>{usd(data.cash.per_active_user_usd)}</span>
              </div>
            </div>
          </section>

          <section className={CARD}>
            <div className={LABEL}>AI by feature</div>
            <div className="overflow-x-auto">
              <table className={TABLE}>
                <thead>
                  <tr>
                    <th className={TH}>Feature</th>
                    <th className={THR}>Requests</th>
                    <th className={THR}>Paid by us</th>
                    <th className={THR}>Tokens in</th>
                    <th className={THR}>Tokens out</th>
                    <th className={THR}>Cost</th>
                  </tr>
                </thead>
                <tbody className={TBODY}>
                  {data.by_feature.map(f => (
                    <tr key={f.feature}>
                      <td className={TD}>
                        {FEATURE_LABELS[f.feature] ?? 'Other'}
                        {f.one_time ? <span className={MUTED}> · one-time</span> : null}
                      </td>
                      <td className={TDR}>{count(f.calls)}</td>
                      <td className={TDR}>{count(f.server_calls)}</td>
                      <td className={TDR}>{tokens(f.input_tokens)}</td>
                      <td className={TDR}>{tokens(f.output_tokens)}</td>
                      <td className={TDR}>{usdEst(f.measured_usd, f.estimated_usd)}</td>
                    </tr>
                  ))}
                  {data.by_feature.length === 0 && (
                    <tr><td className={`${TD} ${MUTED}`} colSpan={6}>No AI requests recorded this month.</td></tr>
                  )}
                </tbody>
              </table>
            </div>
            {data.reported_vs_tokens.reported_usd > 0 && (
              <div className={`px-4 py-2 text-[11px] tabular-nums ${MUTED}`}>
                Claude's reported cost {usd(data.reported_vs_tokens.reported_usd)}; the same requests at list
                price {usd(data.reported_vs_tokens.at_list_price_usd)}
              </div>
            )}
          </section>

          <section className={CARD}>
            <div className={LABEL}>People</div>
            <div className="overflow-x-auto">
              <table className={TABLE}>
                <thead>
                  <tr>
                    <th className={TH}>User</th>
                    <th className={TH}>Type</th>
                    <th className={THR}>AI requests</th>
                    <th className={THR}>Tokens</th>
                    <th className={THR}>AI</th>
                    <th className={THR}>Stored GB</th>
                    <th className={THR}>Storage</th>
                    <th className={THR}>Per month</th>
                  </tr>
                </thead>
                <tbody className={TBODY}>
                  {[...people, ...(data.shared ? [{ ...data.shared, type: 'shared' }] : [])].map(p => (
                    <tr key={p.user_id ?? 'shared'}>
                      <td className={TD}>{p.type === 'shared' ? 'Shared, no user' : p.user_id}</td>
                      <td className={TD}>{p.type === 'shared' ? '' : (TYPE_LABELS[p.type] ?? p.type)}</td>
                      <td className={TDR}>
                        {count(p.ai_calls_server)}
                        {p.ai_calls_own ? <span className={MUTED}> +{count(p.ai_calls_own)} own</span> : null}
                      </td>
                      <td className={TDR}>{tokens(p.ai_input_tokens + p.ai_output_tokens)}</td>
                      <td className={TDR}>{usdEst(p.ai_usd, p.ai_usd_estimated)}</td>
                      <td className={TDR}>{(p.db_gb + p.file_gb) ? (p.db_gb + p.file_gb).toFixed(2) : '--'}</td>
                      <td className={TDR}>{usd(p.storage_usd)}{p.storage_complete ? '' : <span className={MUTED}> · partial</span>}</td>
                      <td className={`${TDR} font-bold`}>{usdEst(p.measured_usd, p.estimated_usd)}</td>
                    </tr>
                  ))}
                  {people.length === 0 && (
                    <tr><td className={`${TD} ${MUTED}`} colSpan={8}>Nobody was active this month.</td></tr>
                  )}
                </tbody>
              </table>
            </div>
          </section>

          {data.flags.length > 0 && (
            <section className={CARD}>
              <div className={LABEL}>Flags</div>
              <ul className="px-4 pb-4 space-y-1 text-sm tabular-nums text-neutral-800 dark:text-neutral-100">
                {data.flags.map(f => <li key={f.key}>{f.text}</li>)}
              </ul>
            </section>
          )}

          <section className={CARD}>
            <div className={LABEL}>Definitions</div>
            <dl className="px-4 pb-4 space-y-2 text-sm leading-[1.75]">
              {Object.entries(data.definitions).map(([k, v]) => (
                <div key={k}>
                  <dt className="inline font-semibold text-neutral-900 dark:text-white">{DEFINITION_LABELS[k] ?? k}. </dt>
                  <dd className="inline text-neutral-700 dark:text-neutral-300">{v}</dd>
                </div>
              ))}
            </dl>
          </section>

          <section className={CARD}>
            <div className={LABEL}>Rates</div>
            <div className={LEDGER}>
              <div className={`${LINE} ${MUTED}`}><span>Prices</span><span>{day(data.rates.as_of)} · {data.rates.label}</span></div>
              {Object.entries(data.rates.ai_models).map(([m, p]) => (
                <div key={m} className={LINE}>
                  <span className={MUTED}>{m}{m === data.rates.ai_default_model ? ' (default)' : ''}</span>
                  <span>${p.input} in · ${p.output} out per M tokens</span>
                </div>
              ))}
              <div className={LINE}>
                <span className={MUTED}>Estimate for a request with no token counts</span>
                <span>{tokens(data.rates.ai_unmetered_call_tokens.input)} in · {tokens(data.rates.ai_unmetered_call_tokens.output)} out</span>
              </div>
              <div className={LINE}><span className={MUTED}>App machine</span><span>{rate(data.rates.machine_usd_per_month, 'per month')}</span></div>
              <div className={LINE}><span className={MUTED}>Volume storage</span><span>{rate(data.rates.volume_usd_per_gb_month, 'per GB-month')}</span></div>
              <div className={LINE}>
                <span className={MUTED}>Database storage</span>
                <span>{rate(data.rates.db_usd_per_gb_month, 'per GB-month')}{data.rates.db_replication_factor ? ` × ${data.rates.db_replication_factor} copies` : ''}</span>
              </div>
              <div className={LINE}>
                <span className={MUTED}>Used storage multiplier</span>
                <span>{data.rates.storage_effective_multiplier == null ? 'not set' : `× ${data.rates.storage_effective_multiplier}`}</span>
              </div>
            </div>
          </section>
        </>
      )}
    </div>
  )
}
