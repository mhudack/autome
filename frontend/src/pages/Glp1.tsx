import { useEffect, useMemo, useState } from 'react'
import { Navigate, useLocation } from 'react-router-dom'
import { ACTION_PILL_CLS, FIELD_CLS, togglePillCls } from '../components/common/controls'
import { SECONDARY_PILL_CLS } from '../components/common/EmptyState'
import { LoadingSpinner } from '../components/common/LoadingSpinner'
import { Switch } from '../components/common/Switch'
import { DoseForm, RegimenForm } from '../components/glp1/Glp1Forms'
import { Glp1Charts, PeriodTable } from '../components/glp1/Glp1Charts'
import { Glp1Labs } from '../components/glp1/Glp1Labs'
import { Glp1DoseGrid } from '../components/glp1/Glp1DoseGrid'
import { SiteMap } from '../components/glp1/Glp1Sites'
import { useGlp1Overview } from '../components/glp1/Glp1Card'
import { LevelCurveBand, LevelStripBand } from '../components/glp1/Glp1Levels'
import { shiftDay } from '../hooks/useToday'
import {
  useDeleteDose,
  useDeleteRegimen,
  useEndRegimen,
  useGlp1DoseGrid,
  useGlp1Levels,
  useGlp1Series,
  useSaveContext,
  useSaveSymptoms,
  type Glp1State,
  type Glp1Symptom,
} from '../hooks/useGlp1'
import { formatTimeInZone } from '../lib/datetime'
import { ApiRequestError } from '../lib/api'
import {
  ABOUT_LINE,
  PREGNANCY_LINE,
  SEVERITY_LABELS,
  SYMPTOMS,
  dueLabel,
  errorSentence,
  formatMg,
  isCustomDrug,
  isOpen,
  lastDoseLabel,
  promptLines,
  regimenTitle,
  shortDate,
  siteLabel,
  sortDoses,
  type Glp1Dose,
  type Glp1Drug,
  type Glp1NextDose,
  type Glp1Regimen,
} from '../lib/glp1'

/*
 * /glp1 (HUD-140). Medicines and doses, side effects, the medical context
 * that changes what to tell a clinician, and the person's own food, body and
 * heart-rate data with each dose change marked on it.
 *
 * Off means absent: no page (this redirects home), no nav item, no card.
 * Nothing here sends an analytics event, and the path itself is never
 * recorded (lib/analytics drops /glp1).
 */

const CARD = 'bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-3 sm:p-4'
const TITLE = 'text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white'
const MICRO = 'text-[10px] uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500'
// A quiet text action with a real tap area: the padding is the target, and
// the negative margin keeps the word where it would sit without it.
const QUIET_BTN = 'inline-flex items-center min-h-[32px] px-2 -mx-2 rounded-lg text-[10px] uppercase tracking-[0.12em] text-neutral-500 dark:text-neutral-400 hover:text-neutral-900 dark:hover:text-white transition-colors'
const LINK = 'underline decoration-dotted underline-offset-2 hover:decoration-solid'

const RANGES = [
  { id: 30, label: '30D' },
  { id: 90, label: '90D' },
  { id: 365, label: '1Y' },
] as const

function codeOf(e: unknown): string | null {
  return e instanceof ApiRequestError ? e.code : null
}

/** The label on DailyMed, as the server gives it. None for "other". */
function prescribingLink(reg: Glp1Regimen, drug: Glp1Drug | undefined): string | null {
  if (isCustomDrug(drug) || reg.drug_id === 'other') return null
  const url = reg.prescribing_info_url ?? drug?.prescribing_info_url ?? null
  return url && /^https:\/\//.test(url) ? url : null
}

export default function Glp1() {
  const { enabled, state, catalog, today, view } = useGlp1Overview()
  const location = useLocation()
  const wantsAdd = !!(location.state as { add?: boolean } | null)?.add

  if (enabled === false || (state.isSuccess && state.data === null)
      || (catalog.isSuccess && catalog.data === null)) return <Navigate to="/" replace />
  if (enabled === undefined || view.kind === 'loading' || (catalog.isPending && enabled)) {
    return <div className="flex justify-center py-16"><LoadingSpinner /></div>
  }
  // A medicine list that failed to load is a failure, not an empty catalog.
  if (view.kind === 'error' || catalog.isError || !state.data) {
    return (
      <div className="max-w-3xl mx-auto">
        <h1 className={TITLE}>GLP-1</h1>
        <p className="mt-4 text-sm text-neutral-500 dark:text-neutral-400">
          Couldn't load GLP-1 doses.{' '}
          <button type="button" className={`${LINK} text-neutral-900 dark:text-white`} onClick={() => { void state.refetch(); void catalog.refetch() }}>Retry</button>
        </p>
      </div>
    )
  }

  return <Glp1Page data={state.data} drugs={catalog.data?.drugs ?? []} today={today} startAdding={wantsAdd} />
}

function Glp1Page({
  data,
  drugs,
  today,
  startAdding,
}: {
  data: Glp1State
  drugs: Glp1Drug[]
  today: string
  startAdding: boolean
}) {
  const open = data.regimens.filter(isOpen)
  const ended = data.regimens.filter(r => !isOpen(r)).sort((a, b) => (b.ended_on ?? '').localeCompare(a.ended_on ?? ''))
  const prompts = promptLines(data.prompts)
  const doses = useMemo(() => sortDoses(data.doses), [data.doses])

  return (
    <div className="max-w-3xl mx-auto space-y-4 sm:space-y-6">
      <h1 className={TITLE}>GLP-1</h1>

      {/* What was logged calls for a clinician: said once, in ink, at the
          top. Static text, and only here — never the dashboard, MCP or email. */}
      {prompts.length > 0 && (
        <section className={`${CARD} space-y-2`} aria-label="Prompts">
          {prompts.map(p => (
            <p key={p} className="text-sm font-semibold leading-relaxed text-neutral-900 dark:text-white">{p}</p>
          ))}
        </section>
      )}

      <MedicineModule open={open} ended={ended} next={data.next_doses} doses={doses} drugs={drugs} today={today} startAdding={startAdding} />

      {(open.length > 0 || doses.length > 0) && <DosesModule open={open} all={data.regimens} doses={doses} drugs={drugs} today={today} />}

      {data.regimens.some(r => r.route === 'injection') && <SitesModule doses={data.doses} today={today} />}

      <SymptomsModule logged={data.symptoms} today={today} />

      <ContextModule ctx={data.context} today={today} />

      {data.regimens.length > 0 && <ViewsModule regimens={data.regimens} drugs={drugs} today={today} />}

      <p className="px-1 text-[11px] text-neutral-400 dark:text-neutral-500">{ABOUT_LINE}</p>
    </div>
  )
}

// ─── Medicine ─────────────────────────────────────────────────────────────

function MedicineModule({
  open,
  ended,
  next,
  doses,
  drugs,
  today,
  startAdding,
}: {
  open: Glp1Regimen[]
  ended: Glp1Regimen[]
  next: Glp1NextDose[]
  doses: Glp1Dose[]
  drugs: Glp1Drug[]
  today: string
  startAdding: boolean
}) {
  const [adding, setAdding] = useState(startAdding && open.length === 0)
  const [changing, setChanging] = useState<Glp1Regimen | null>(null)
  const [confirm, setConfirm] = useState<{ id: number; kind: 'stop' | 'delete' } | null>(null)
  const end = useEndRegimen()
  const del = useDeleteRegimen()

  const links = open
    .map(r => ({ r, href: prescribingLink(r, drugs.find(d => d.id === r.drug_id)) }))
    .filter((x): x is { r: Glp1Regimen; href: string } => !!x.href)

  return (
    <section className={CARD} id="medicine">
      <div className="flex items-center justify-between gap-3 mb-3">
        <span className={TITLE}>Medicine</span>
        {!adding && !changing && (open.length > 0
          ? <button type="button" className={SECONDARY_PILL_CLS} onClick={() => setAdding(true)}>New medicine</button>
          : null)}
      </div>

      {adding ? (
        <RegimenForm drugs={drugs} onDone={() => setAdding(false)} onCancel={() => setAdding(false)} />
      ) : changing ? (
        <RegimenForm drugs={drugs} replaces={changing} onDone={() => setChanging(null)} onCancel={() => setChanging(null)} />
      ) : open.length === 0 ? (
        <div>
          <div className="text-sm font-semibold text-neutral-900 dark:text-white">No medicine added</div>
          <button type="button" className={`${ACTION_PILL_CLS} mt-3`} onClick={() => setAdding(true)}>New medicine</button>
        </div>
      ) : (
        <ul className="divide-y divide-neutral-100 dark:divide-neutral-800">
          {open.map(r => {
            const nd = next.find(n => n.regimen_id === r.id)
            const last = nd?.last_dose ?? null
            const hasDoses = r.has_doses === true || doses.some(d => d.regimen_id === r.id)
            const due = dueLabel(nd, today)
            const warnings = (r.warnings ?? []).map(w => w?.message).filter((m): m is string => !!m)
            const pending = confirm?.id === r.id ? confirm.kind : null
            return (
              <li key={r.id} className="py-3 first:pt-0 last:pb-0">
                <div className="flex items-start justify-between gap-3">
                  <div className="min-w-0">
                    <div className="text-sm font-semibold text-neutral-900 dark:text-white tabular-nums">{regimenTitle(r, drugs)}</div>
                    <div className="mt-0.5 text-xs text-neutral-500 dark:text-neutral-400 tabular-nums">
                      {[scheduleText(r), `since ${shortDate(r.started_on, today)}`].join(' · ')}
                    </div>
                    {last && <div className="mt-0.5 text-xs text-neutral-500 dark:text-neutral-400 tabular-nums">{lastDoseLabel(last, today)}</div>}
                    {warnings.map(w => <div key={w} className="mt-0.5 text-[11px] text-neutral-500 dark:text-neutral-400">{w}</div>)}
                    {r.missed_dose && (
                      <details className="mt-1">
                        <summary className="text-[11px] text-neutral-500 dark:text-neutral-400 cursor-pointer">
                          Missed dose{r.label_region ? ` (${r.label_region} label)` : ''}
                        </summary>
                        <p className="prose-body mt-0.5 text-[13px] text-neutral-600 dark:text-neutral-300">{r.missed_dose}</p>
                      </details>
                    )}
                  </div>
                  {due && (
                    <div className="shrink-0 text-right">
                      <div className={MICRO}>Next dose</div>
                      <div className="text-sm font-bold tabular-nums text-neutral-900 dark:text-white">{due}</div>
                    </div>
                  )}
                </div>
                {pending ? (
                  <div className="mt-2 flex flex-wrap items-center gap-2 text-xs">
                    <span className="text-neutral-900 dark:text-white">{pending === 'stop' ? `Stop ${regimenTitle(r, drugs)} today?` : 'Delete this medicine?'}</span>
                    <button type="button" className={`${SECONDARY_PILL_CLS} hover:border-red-600 hover:text-red-600 dark:hover:border-red-400 dark:hover:text-red-400`}
                      disabled={end.isPending || del.isPending}
                      onClick={async () => {
                        try {
                          if (pending === 'stop') await end.mutateAsync({ id: r.id, ended_on: today })
                          else await del.mutateAsync(r.id)
                          setConfirm(null)
                        } catch { /* shown below */ }
                      }}>
                      {pending === 'stop' ? 'Stop' : 'Delete'}
                    </button>
                    <button type="button" className={SECONDARY_PILL_CLS} onClick={() => setConfirm(null)}>Keep</button>
                    {(end.isError || del.isError) && <span className="basis-full text-red-600 dark:text-red-400">{errorSentence(codeOf(end.error ?? del.error))}</span>}
                  </div>
                ) : (
                  <div className="mt-2 flex flex-wrap gap-x-4 gap-y-1">
                    <button type="button" className={QUIET_BTN} onClick={() => setChanging(r)}>Change dose</button>
                    <button type="button" className={QUIET_BTN} onClick={() => setConfirm({ id: r.id, kind: 'stop' })}>Stop</button>
                    {!hasDoses && <button type="button" className={QUIET_BTN} onClick={() => setConfirm({ id: r.id, kind: 'delete' })}>Delete</button>}
                  </div>
                )}
              </li>
            )
          })}
        </ul>
      )}

      {/* The pregnancy line is fixed text beside the label link: no switch,
          nothing stored (privacy counsel). */}
      {open.length > 0 && !adding && !changing && (
        <p className="mt-4 pt-3 border-t border-neutral-100 dark:border-neutral-800 text-xs leading-relaxed text-neutral-600 dark:text-neutral-300">
          {links.map(({ r, href }, i) => (
            <span key={r.id}>
              {i > 0 && ' · '}
              <a href={href} target="_blank" rel="noopener noreferrer" className={`${LINK} text-neutral-900 dark:text-white`}>
                Prescribing information{links.length > 1 ? ` (${regimenTitle(r, drugs)})` : ''}
              </a>
            </span>
          ))}
          {links.length > 0 && ' · '}
          {PREGNANCY_LINE}
        </p>
      )}

      {ended.length > 0 && !adding && !changing && (
        <details className="mt-4 pt-3 border-t border-neutral-100 dark:border-neutral-800">
          <summary className={`${MICRO} cursor-pointer`}>Earlier</summary>
          <ul className="mt-2 space-y-1">
            {ended.map(r => (
              <li key={r.id} className="flex items-baseline justify-between gap-3 text-xs tabular-nums">
                <span className="text-neutral-700 dark:text-neutral-300">{regimenTitle(r, drugs)}</span>
                <span className="text-neutral-400 dark:text-neutral-500">{shortDate(r.started_on, today)} – {shortDate(r.ended_on!, today)}</span>
              </li>
            ))}
          </ul>
        </details>
      )}
    </section>
  )
}

function scheduleText(r: Glp1Regimen): string {
  if (r.schedule === 'daily') return 'Daily'
  if (r.schedule === 'every_n_days') return r.interval_days ? `Every ${r.interval_days} days` : 'Every N days'
  const days = ['Mondays', 'Tuesdays', 'Wednesdays', 'Thursdays', 'Fridays', 'Saturdays', 'Sundays']
  return r.weekday != null && days[r.weekday] ? `Weekly, ${days[r.weekday]}` : 'Weekly'
}

// ─── Doses ────────────────────────────────────────────────────────────────

function DosesModule({
  open,
  all,
  doses,
  drugs,
  today,
}: {
  open: Glp1Regimen[]
  all: Glp1Regimen[]
  doses: Glp1Dose[]
  drugs: Glp1Drug[]
  today: string
}) {
  const [logging, setLogging] = useState(false)
  const [showAll, setShowAll] = useState(false)
  const [confirmId, setConfirmId] = useState<number | null>(null)
  const del = useDeleteDose()
  const byId = new Map(all.map(r => [r.id, r]))
  const shown = showAll ? doses : doses.slice(0, 10)

  return (
    <section className={CARD}>
      <div className="flex items-center justify-between gap-3 mb-3">
        <span className={TITLE}>Doses</span>
        {!logging && open.length > 0 && <button type="button" className={ACTION_PILL_CLS} onClick={() => setLogging(true)}>Log dose</button>}
      </div>
      {logging && (
        <div className="mb-4 pb-4 border-b border-neutral-100 dark:border-neutral-800">
          <DoseForm regimens={all} drugs={drugs} onDone={() => setLogging(false)} onCancel={() => setLogging(false)} />
        </div>
      )}
      {doses.length === 0 ? (
        !logging && <p className="text-sm text-neutral-500 dark:text-neutral-400">No doses logged.</p>
      ) : (
        <ul className="divide-y divide-neutral-100 dark:divide-neutral-800">
          {shown.map(d => {
            const r = byId.get(d.regimen_id)
            const missed = d.status === 'missed'
            return (
              <li key={d.id} className="py-2 first:pt-0">
                <div className="flex items-baseline justify-between gap-3">
                  <span className="text-sm text-neutral-900 dark:text-white tabular-nums">
                    {shortDate(d.local_date, today)}
                    {!missed && d.taken_at && (
                      <span className="ml-2 text-xs text-neutral-500 dark:text-neutral-400">{formatTimeInZone(d.taken_at, d.tz)}</span>
                    )}
                  </span>
                  <span className={`text-xs tabular-nums ${missed ? 'font-semibold text-neutral-900 dark:text-white uppercase tracking-[0.12em] text-[10px]' : 'text-neutral-900 dark:text-white'}`}>
                    {missed ? 'Missed' : `${formatMg(d.dose_mg)} mg`}
                  </span>
                </div>
                <div className="mt-0.5 flex items-baseline justify-between gap-3 text-[11px] text-neutral-500 dark:text-neutral-400">
                  <span className="min-w-0 break-words">
                    {[
                      r ? regimenTitle(r, drugs) : null,
                      d.status === 'late' ? 'Late' : null,
                      d.site ? siteLabel(d.site) : null,
                    ].filter(Boolean).join(' · ')}
                  </span>
                  {confirmId === d.id ? (
                    <span className="shrink-0 flex items-center gap-3">
                      <button type="button" className={`${QUIET_BTN} hover:text-red-600 dark:hover:text-red-400`} disabled={del.isPending}
                        onClick={async () => { try { await del.mutateAsync(d.id); setConfirmId(null) } catch { /* below */ } }}>
                        Delete
                      </button>
                      <button type="button" className={QUIET_BTN} onClick={() => setConfirmId(null)}>Keep</button>
                    </span>
                  ) : (
                    <button type="button" className={`${QUIET_BTN} shrink-0`} onClick={() => setConfirmId(d.id)}>Delete</button>
                  )}
                </div>
                {/* Typed by the person: rendered as text, never markup. */}
                {d.note && <p className="prose-body mt-0.5 text-[13px] text-neutral-600 dark:text-neutral-300 whitespace-pre-wrap break-words">{d.note}</p>}
              </li>
            )
          })}
        </ul>
      )}
      {del.isError && <p className="mt-2 text-xs text-red-600 dark:text-red-400">Couldn't delete. Try again.</p>}
      {doses.length > 10 && (
        <button type="button" className={`${QUIET_BTN} mt-3`} onClick={() => setShowAll(v => !v)}>
          {showAll ? 'Show fewer' : `Show all ${doses.length}`}
        </button>
      )}
    </section>
  )
}

// ─── Sites ────────────────────────────────────────────────────────────────

/** Every logged site on a body map, fading with age; sites the map doesn't
 *  know are listed. Never ranked or highlighted: where to inject next is not
 *  ours to suggest. */
function SitesModule({ doses, today }: { doses: Glp1Dose[]; today: string }) {
  return (
    <section className={CARD}>
      <div className={`${TITLE} mb-3`}>Injection sites</div>
      <SiteMap doses={doses} today={today} />
    </section>
  )
}

// ─── Side effects ─────────────────────────────────────────────────────────

function SymptomsModule({ logged, today }: { logged: Glp1Symptom[]; today: string }) {
  const defs = SYMPTOMS
  const [day, setDay] = useState(today)
  const onDay = useMemo(() => {
    const m: Record<string, number> = {}
    for (const s of logged) if (s.local_date === day) m[s.symptom] = s.severity
    return m
  }, [logged, day])
  const [values, setValues] = useState<Record<string, number>>(onDay)
  const [saved, setSaved] = useState(false)
  useEffect(() => { setValues(onDay); setSaved(false) }, [onDay])
  const save = useSaveSymptoms()
  const recent = useMemoRecent(logged, defs)
  const dirty = Object.keys(values).some(k => values[k] !== onDay[k])

  return (
    <section className={CARD}>
      <div className="flex items-center justify-between gap-3 mb-3">
        <span className={TITLE}>Side effects</span>
        {/* Locked while there are unsaved picks, so changing the day can't
            silently drop them. */}
        <input type="date" value={day} max={today} onChange={e => setDay(e.target.value || today)}
          disabled={dirty} aria-label="Day"
          className={`${FIELD_CLS} text-base sm:text-xs py-1 disabled:opacity-40`} />
      </div>
      <ul className="divide-y divide-neutral-100 dark:divide-neutral-800">
        {defs.map(def => {
          const v = values[def.id]
          return (
            <li key={def.id} className="py-2 first:pt-0 flex flex-col sm:flex-row sm:items-center sm:justify-between gap-1.5">
              <span className="text-sm text-neutral-900 dark:text-white">{def.label}</span>
              <div className="flex flex-wrap gap-1.5" role="radiogroup" aria-label={def.label}>
                {def.binary ? (
                  // Yes/no: stored as 3 when it happened, 0 when it didn't.
                  (['No', 'Yes'] as const).map((l, i) => {
                    const sev = i === 1 ? 3 : 0
                    return (
                      <button key={l} type="button" role="radio" aria-checked={v === sev}
                        className={togglePillCls(v === sev)} onClick={() => { setValues(x => ({ ...x, [def.id]: sev })); setSaved(false) }}>
                        {l}
                      </button>
                    )
                  })
                ) : SEVERITY_LABELS.map((l, sev) => (
                  <button key={l} type="button" role="radio" aria-checked={v === sev}
                    className={togglePillCls(v === sev)} onClick={() => { setValues(x => ({ ...x, [def.id]: sev })); setSaved(false) }}>
                    {l}
                  </button>
                ))}
              </div>
            </li>
          )
        })}
      </ul>
      <div className="mt-3 flex items-center gap-3">
        <button type="button" className={`${ACTION_PILL_CLS} disabled:opacity-40`} disabled={!dirty || save.isPending}
          onClick={async () => {
            try { await save.mutateAsync({ date: day, symptoms: values }); setSaved(true) } catch { /* below */ }
          }}>
          {save.isPending ? 'Saving' : 'Save'}
        </button>
        {dirty && (
          <button type="button" className={QUIET_BTN} onClick={() => setValues(onDay)}>Discard</button>
        )}
        {saved && !dirty && <span className={MICRO}>Saved</span>}
        {save.isError && <span className="text-xs text-red-600 dark:text-red-400">Couldn't save. Try again.</span>}
      </div>
      {recent.length > 0 && (
        <ul className="mt-4 pt-3 border-t border-neutral-100 dark:border-neutral-800 space-y-1">
          {recent.map(r => (
            <li key={r.day} className="text-xs text-neutral-600 dark:text-neutral-300">
              <button type="button" className="tabular-nums text-neutral-900 dark:text-white mr-2 disabled:opacity-40" disabled={dirty} onClick={() => setDay(r.day)}>{shortDate(r.day, today)}</button>
              {r.text}
            </li>
          ))}
        </ul>
      )}
    </section>
  )
}

/** The last 14 days with anything above None, newest first. */
function useMemoRecent(logged: Glp1Symptom[], defs: typeof SYMPTOMS) {
  return useMemo(() => {
    const label = new Map(defs.map(d => [d.id, d]))
    const days = new Map<string, string[]>()
    for (const s of logged) {
      if (!s.severity) continue
      const d = label.get(s.symptom)
      if (!d) continue
      const text = d.binary ? d.label : `${d.label} ${SEVERITY_LABELS[s.severity]?.toLowerCase() ?? ''}`.trim()
      days.set(s.local_date, [...(days.get(s.local_date) ?? []), text])
    }
    return [...days.entries()]
      .sort((a, b) => b[0].localeCompare(a[0]))
      .slice(0, 14)
      .map(([day, items]) => ({ day, text: items.join(', ') }))
  }, [logged, defs])
}

// ─── Medical context ──────────────────────────────────────────────────────

function ContextModule({ ctx, today }: { ctx: { insulin_or_sulfonylurea?: boolean | null; procedure_date?: string | null } | null; today: string }) {
  const save = useSaveContext()
  const insulin = !!ctx?.insulin_or_sulfonylurea
  const procedureDate = ctx?.procedure_date ?? null
  const [procOn, setProcOn] = useState(!!procedureDate)
  const [date, setDate] = useState(procedureDate ?? '')
  useEffect(() => { setProcOn(!!procedureDate); setDate(procedureDate ?? '') }, [procedureDate])

  const put = (next: { insulin_or_sulfonylurea: boolean; procedure_date: string | null }) => save.mutate(next)

  return (
    <section className={`${CARD} space-y-4`}>
      <div className={TITLE}>Medical context</div>
      <div className="flex items-start justify-between gap-4">
        <span className="text-sm font-semibold text-neutral-900 dark:text-white">Taking insulin or a sulfonylurea</span>
        <Switch checked={insulin} disabled={save.isPending} label="Taking insulin or a sulfonylurea"
          onChange={on => put({ insulin_or_sulfonylurea: on, procedure_date: procedureDate })} />
      </div>
      <div>
        <div className="flex items-start justify-between gap-4">
          <span className="text-sm font-semibold text-neutral-900 dark:text-white">Procedure with sedation</span>
          <Switch checked={procOn} disabled={save.isPending} label="Procedure with sedation"
            onChange={on => {
              setProcOn(on)
              // Off deletes the row; on waits for a date.
              if (!on) { setDate(''); put({ insulin_or_sulfonylurea: insulin, procedure_date: null }) }
            }} />
        </div>
        {procOn && (
          <label className="mt-2 flex items-center gap-2">
            <span className={MICRO}>Date</span>
            <input type="date" value={date} min={today}
              onChange={e => {
                setDate(e.target.value)
                if (e.target.value) put({ insulin_or_sulfonylurea: insulin, procedure_date: e.target.value })
              }}
              className={`${FIELD_CLS} text-base sm:text-sm py-1`} />
          </label>
        )}
      </div>
      {save.isError && <p className="text-xs text-red-600 dark:text-red-400">Couldn't save. Try again.</p>}
    </section>
  )
}

// ─── The views ────────────────────────────────────────────────────────────

function ViewsModule({ regimens, drugs, today }: { regimens: Glp1Regimen[]; drugs: Glp1Drug[]; today: string }) {
  const [days, setDays] = useState<number>(90)
  const from = shiftDay(today, -(days - 1))
  const series = useGlp1Series(true, from, today)
  const levels = useGlp1Levels(true, from, today)
  const grid = useGlp1DoseGrid(true, from, today)

  return (
    <div className="space-y-4 sm:space-y-6">
      <div className="flex items-center justify-end gap-2">
        {RANGES.map(r => (
          <button key={r.id} type="button" className={togglePillCls(days === r.id)} onClick={() => setDays(r.id)}>{r.label}</button>
        ))}
      </div>
      {series.isPending ? (
        <div className="flex justify-center py-8"><LoadingSpinner size="sm" /></div>
      ) : series.isError || !series.data ? (
        <p className="px-1 text-sm text-neutral-500 dark:text-neutral-400">
          Couldn't load the charts.{' '}
          <button type="button" className={`${LINK} text-neutral-900 dark:text-white`} onClick={() => void series.refetch()}>Retry</button>
        </p>
      ) : (
        <>
          {levels.data && (levels.data.curves.length > 0 || levels.data.strips.length > 0) && (
            <section className={`${CARD} space-y-4`}>
              <div className={TITLE}>Estimated level</div>
              {levels.data.curves.map(c => <LevelCurveBand key={c.drug_id + c.label} curve={c} />)}
              {levels.data.strips.map(x => <LevelStripBand key={x.drug_id + x.label} strip={x} />)}
            </section>
          )}
          <Glp1Charts series={series.data} regimens={regimens} drugs={drugs} today={today} />
          {series.data.periods.length > 0 && (
            <section className={CARD}>
              <div className={`${TITLE} mb-3`}>By dose</div>
              <PeriodTable periods={series.data.periods} regimens={regimens} drugs={drugs} today={today} />
            </section>
          )}
          {grid.data && <Glp1DoseGrid grid={grid.data} />}
          <Glp1Labs series={series.data} today={today} />
        </>
      )}
    </div>
  )
}
