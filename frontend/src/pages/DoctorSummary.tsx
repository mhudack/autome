import { useState, type ReactNode } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Browser } from '@capacitor/browser'
import { api } from '../lib/api'
import { API_ORIGIN, IS_NATIVE } from '../lib/config'
import { useAuth } from '../contexts/AuthContext'
import { formatResultValue } from '../hooks/useBloodTests'
import { ACTION_PILL_CLS, togglePillCls } from '../components/common/controls'
import { SECONDARY_PILL_CLS } from '../components/common/EmptyState'
import { EmptyState } from '../components/common/EmptyState'
import { LoadingSpinner } from '../components/common/LoadingSpinner'
import {
  COPY, day, duration, flagWord, formatDoctorSummaryMarkdown, geneticStatusLabel, guidanceGroups,
  hasActivity, hasBaselineLabs, hasBloodPressure, hasGenetics, hasGlp1, hasImaging, hasPgx, isEmpty,
  period, rangeText, regimenDose, resultText, shortDay, sourceNames, symptomName,
  type DoctorSummary as Summary, type SummaryActivity, type SummaryAverage, type SummaryBloodPressure,
  type SummaryGeneticComparison, type SummaryGlp1, type SummaryImagingStudy, type SummaryLabMarker,
  type SummaryLabs, type SummaryMedications, type SummaryNote, type SummaryPgx, type SummaryPgxGene,
  type SummarySectionId, type SummarySupplement,
} from '../lib/doctorSummary'

/**
 * Printable health summary to take to a doctor (HUD-40 / v2). Opened from
 * Body → Doctor Summary or Health History; nothing is stored or shared.
 * Print / Save as PDF from the browser produces the sheet alone (THEME.md,
 * "Print"): the app's header and footer, this page's controls, and the dark
 * theme all drop away under `@media print`, and the name and date of birth
 * repeat at the foot of every printed page.
 */
export function DoctorSummary() {
  const { user } = useAuth()
  const [hiddenSections, setHiddenSections] = useState<Set<SummarySectionId>>(() => new Set())
  const [copied, setCopied] = useState(false)
  const { data, isLoading, isError, refetch } = useQuery<Summary>({
    queryKey: ['summary', 'doctor'],
    queryFn: () => api.get<Summary>('/api/summary/doctor'),
    staleTime: 60_000,
  })

  const toggleSection = (id: SummarySectionId) => {
    setHiddenSections((prev) => {
      const next = new Set(prev)
      if (next.has(id)) next.delete(id)
      else next.add(id)
      return next
    })
  }

  const handleCopy = async () => {
    if (!data) return
    const md = formatDoctorSummaryMarkdown(data, user?.name ?? null, hiddenSections)
    try {
      await navigator.clipboard.writeText(md)
      setCopied(true)
      window.setTimeout(() => setCopied(false), 1800)
    } catch {
      // Clipboard API unavailable in restricted contexts; ignore silently.
    }
  }

  const toggleItems: { id: SummarySectionId; label: string }[] = data ? [
    ...((data.questions?.length ?? 0) > 0 ? [{ id: 'questions' as const, label: COPY.questions }] : []),
    ...((data.labs?.latest_report || data.errors?.labs) ? [{ id: 'labs' as const, label: COPY.labs }] : []),
    ...(hasBaselineLabs(data.labs) ? [{ id: 'baseline_labs' as const, label: COPY.baselineLabs }] : []),
    ...((hasBloodPressure(data.blood_pressure) || data.errors?.blood_pressure) ? [{ id: 'blood_pressure' as const, label: COPY.bloodPressure }] : []),
    ...((hasImaging(data.imaging) || data.errors?.imaging) ? [{ id: 'imaging' as const, label: COPY.imaging }] : []),
    ...(((data.medications?.notes?.length ?? 0) > 0 || data.medications?.questionnaire || (data.allergies?.length ?? 0) > 0 || (data.supplements?.length ?? 0) > 0 || data.errors?.medications || data.errors?.allergies || data.errors?.supplements)
      ? [{ id: 'medications' as const, label: COPY.medsAndSuppsToggle }] : []),
    ...((hasPgx(data.pgx) || data.errors?.pgx) ? [{ id: 'pgx' as const, label: COPY.pgx }] : []),
    ...((hasGenetics(data.genetics) || data.errors?.genetics) ? [{ id: 'genetics' as const, label: COPY.genetics }] : []),
    ...((hasActivity(data.activity) || data.errors?.activity) ? [{ id: 'activity' as const, label: COPY.activity }] : []),
    ...((data.glp1 || data.errors?.glp1) ? [{ id: 'glp1' as const, label: COPY.glp1 }] : []),
  ] : []

  return (
    <div className="max-w-3xl mx-auto">
      <div className="mb-3 flex flex-wrap items-center justify-between gap-3 print:hidden">
        <h1 className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white">
          {COPY.pageTitle}
        </h1>
        {data && !isEmpty(data) && (
          <div className="flex items-center gap-2">
            <button type="button" className={SECONDARY_PILL_CLS} onClick={() => { void handleCopy() }}>
              {copied ? COPY.copied : COPY.copyMarkdown}
            </button>
            <PrintControl />
          </div>
        )}
      </div>

      {data && !isEmpty(data) && toggleItems.length > 1 && (
        <div className="mb-4 flex flex-wrap items-center gap-1.5 print:hidden" role="group" aria-label={COPY.includeLabel}>
          <span className="mr-1 text-[10px] uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500">
            {COPY.includeLabel}
          </span>
          {toggleItems.map((item) => {
            const active = !hiddenSections.has(item.id)
            return (
              <button
                key={item.id}
                type="button"
                aria-pressed={active}
                onClick={() => toggleSection(item.id)}
                className={togglePillCls(active)}
              >
                {item.label}
              </button>
            )
          })}
        </div>
      )}

      {isLoading && <div className="py-16 flex justify-center"><LoadingSpinner size="lg" /></div>}
      {isError && (
        <EmptyState title={COPY.loadFailed} actions={[{ label: COPY.retry, onClick: () => { void refetch() } }]} />
      )}
      {data && isEmpty(data) && (
        <EmptyState
          title={COPY.emptyTitle}
          body={COPY.emptyBody}
          actions={[{ label: COPY.addData, to: '/upload?from=summary' }, { label: COPY.healthHistory, to: '/health-history' }]}
        />
      )}
      {data && !isEmpty(data) && <Sheet s={data} name={user?.name ?? null} hidden={hiddenSections} />}
    </div>
  )
}

/** Print on the web. The iOS app's web view has no print, so there the
 *  page opens in the browser, whose share sheet prints; signing in there
 *  comes back to this page (lib/returnPath). */
function PrintControl() {
  if (IS_NATIVE) {
    return (
      <button
        type="button"
        className={ACTION_PILL_CLS}
        onClick={() => { void Browser.open({ url: `${API_ORIGIN}/summary/doctor` }) }}
      >
        {COPY.openInBrowser}
      </button>
    )
  }
  return (
    <button type="button" className={ACTION_PILL_CLS} onClick={() => window.print()}>
      {COPY.print}
    </button>
  )
}

function Sheet({ s, name, hidden }: { s: Summary; name: string | null; hidden: ReadonlySet<SummarySectionId> }) {
  const errors = s.errors ?? {}
  const dob = s.person?.date_of_birth
  const who = [name, dob ? `${COPY.born} ${day(dob)}` : null].filter(Boolean).join(' · ')
  const show = (id: SummarySectionId) => !hidden.has(id)
  const labsEmpty = !errors.labs && !s.labs?.latest_report
  const baselineEmpty = !hasBaselineLabs(s.labs)
  const bpEmpty = !errors.blood_pressure && !hasBloodPressure(s.blood_pressure)
  const imagingEmpty = !errors.imaging && !hasImaging(s.imaging)
  const pgxEmpty = !errors.pgx && !hasPgx(s.pgx)
  const geneticsEmpty = !errors.genetics && !hasGenetics(s.genetics)
  const activityEmpty = !errors.activity && !hasActivity(s.activity)
  return (
    <article className="print-sheet leading-snug bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-4 sm:p-6 text-neutral-900 dark:text-white">
      {/* The sheet is one table cell so that its <tfoot> — the name and date
          of birth — repeats at the foot of every printed page. Browsers
          repeat a table footer on each page; a fixed element they don't
          reliably repeat. On screen the footer row isn't drawn. */}
      <table className="w-full table-fixed border-collapse">
        <tfoot className="hidden print:table-footer-group">
          <tr>
            <td className="pt-3">
              <div className="flex justify-between gap-4 border-t border-neutral-200 pt-1.5 text-[10px] uppercase tracking-[0.14em] tabular-nums">
                <span>{who}</span>
                <span>{COPY.footerFrom} · {day(s.generated_on)}</span>
              </div>
            </td>
          </tr>
        </tfoot>
        <tbody>
          <tr>
            <td className="p-0 align-top">
      <div className="space-y-4">
      <header className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1 border-b border-neutral-200 dark:border-neutral-800 pb-2">
        <h2 className="text-base font-semibold">{COPY.sheetTitle}</h2>
        <p className="text-xs tabular-nums text-neutral-600 dark:text-neutral-300">
          {[who, `${COPY.prepared} ${day(s.generated_on)}`].filter(Boolean).join(' · ')}
        </p>
      </header>

      {show('questions') && (s.questions?.length ?? 0) > 0 && (
        <Section title={COPY.questions}>
          <ul className="list-disc pl-5 space-y-0.5 text-xs">
            {s.questions!.map((q) => <li key={q}>{q}</li>)}
          </ul>
        </Section>
      )}

      {/* An empty section says so on screen and is left off paper (M2). */}
      {show('labs') && (
        <Section title={COPY.labs} meta={labsEmpty ? undefined : COPY.labsLabel} className={labsEmpty ? 'print:hidden' : ''}>
          {errors.labs ? <Muted>{COPY.unavailable}</Muted> : <Labs labs={s.labs} />}
        </Section>
      )}

      {show('baseline_labs') && !baselineEmpty && (
        <Section title={COPY.baselineLabs} meta={COPY.baselineLabsMeta}>
          <BaselineLabs markers={s.labs!.baseline!} />
        </Section>
      )}

      {show('blood_pressure') && (!bpEmpty || errors.blood_pressure) && (
        <Section
          title={COPY.bloodPressure}
          meta={!bpEmpty && s.blood_pressure
            ? `${COPY.bloodPressureProtocol} · ${period(s.blood_pressure.start, s.blood_pressure.end)} · ${s.blood_pressure.sessions} ${s.blood_pressure.sessions === 1 ? COPY.bpSitting : COPY.bpSittings}`
            : undefined}
          className={bpEmpty ? 'print:hidden' : ''}
        >
          {errors.blood_pressure ? <Muted>{COPY.unavailable}</Muted> : <BloodPressure bp={s.blood_pressure} />}
        </Section>
      )}

      {show('imaging') && (!imagingEmpty || errors.imaging) && (
        <Section title={COPY.imaging} className={imagingEmpty ? 'print:hidden' : ''}>
          {errors.imaging ? <Muted>{COPY.unavailable}</Muted> : <Imaging list={s.imaging ?? []} />}
        </Section>
      )}

      {show('medications') && (
        <div className="grid gap-4 sm:grid-cols-5 print:grid-cols-5">
          <div className="sm:col-span-2 print:col-span-2 min-w-0 space-y-4">
            <Section title={COPY.medications}>
              {errors.medications ? <Muted>{COPY.unavailable}</Muted> : <Medications m={s.medications} />}
            </Section>
            <Section title={COPY.allergies}>
              {errors.allergies ? <Muted>{COPY.unavailable}</Muted> : <Notes notes={s.allergies ?? []} />}
            </Section>
          </div>
          <div className="sm:col-span-3 print:col-span-3 min-w-0">
            <Section title={COPY.supplements}>
              {errors.supplements ? <Muted>{COPY.unavailable}</Muted> : <Supplements list={s.supplements} />}
            </Section>
          </div>
        </div>
      )}

      {show('pgx') && (
        <Section title={COPY.pgx} meta={pgxEmpty ? undefined : s.pgx?.provenance ?? undefined} className={pgxEmpty ? 'print:hidden' : ''}>
          {errors.pgx ? <Muted>{COPY.unavailable}</Muted> : <Pgx pgx={s.pgx} />}
        </Section>
      )}

      {show('genetics') && (!geneticsEmpty || errors.genetics) && (
        <Section title={COPY.genetics} meta={geneticsEmpty ? undefined : COPY.geneticsMeta} className={geneticsEmpty ? 'print:hidden' : ''}>
          {errors.genetics ? <Muted>{COPY.unavailable}</Muted> : <Genetics list={s.genetics ?? []} />}
        </Section>
      )}

      {show('activity') && (
        <Section
          title={COPY.activity}
          meta={!activityEmpty && s.activity ? `${COPY.average} · ${period(s.activity.start, s.activity.end)} · ${s.activity.days} ${COPY.daysWord}` : undefined}
          className={activityEmpty ? 'print:hidden' : ''}
        >
          {errors.activity ? <Muted>{COPY.unavailable}</Muted> : <Activity a={s.activity} />}
        </Section>
      )}

      {show('glp1') && s.glp1 && (
        <Section title={COPY.glp1}>
          {errors.glp1 ? <Muted>{COPY.unavailable}</Muted> : <Glp1 g={s.glp1} />}
        </Section>
      )}
      {show('glp1') && !s.glp1 && errors.glp1 && (
        <Section title={COPY.glp1}><Muted>{COPY.unavailable}</Muted></Section>
      )}

      {/* On screen, one quiet line. On paper the table footer above
          replaces it, on every page. */}
      <footer className="print:hidden pt-3 border-t border-neutral-200 dark:border-neutral-800 text-[10px] uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500">
        {COPY.footerFrom}
      </footer>
      </div>
            </td>
          </tr>
        </tbody>
      </table>
    </article>
  )
}

function Section({ title, meta, className = '', children }: { title: string; meta?: string; className?: string; children: ReactNode }) {
  return (
    <section className={`min-w-0 ${className}`}>
      <div className="print-heading mb-1.5 flex flex-wrap items-baseline justify-between gap-x-3">
        <h3 className="text-xs font-semibold uppercase tracking-[0.18em]">{title}</h3>
        {meta && <span className="text-[10px] uppercase tracking-[0.14em] tabular-nums text-neutral-500 dark:text-neutral-400">{meta}</span>}
      </div>
      {children}
    </section>
  )
}

function Muted({ children }: { children: ReactNode }) {
  return <p className="text-xs text-neutral-500 dark:text-neutral-400">{children}</p>
}

function Micro({ children, className = '' }: { children: ReactNode; className?: string }) {
  return <span className={`block text-[10px] font-normal leading-snug text-neutral-500 dark:text-neutral-400 ${className}`}>{children}</span>
}

const TH = 'py-0.5 pr-3 text-left whitespace-nowrap font-normal text-[10px] uppercase tracking-[0.12em] text-neutral-500 dark:text-neutral-400'
const TD = 'py-0.5 pr-3 align-top'

function Labs({ labs }: { labs: SummaryLabs | null }) {
  if (!labs?.latest_report) return <Muted>{COPY.labsNoReports}</Muted>
  const r = labs.latest_report
  const line = [`${COPY.latestReport} ${day(r.date)}`, r.lab_name, `${r.markers} ${COPY.markers}`, `${r.flagged} ${COPY.flagged}`]
    .filter(Boolean).join(' · ')
  const more = Math.max(0, labs.flagged_total - labs.flagged.length)
  return (
    <>
      <p className="mb-1 text-[10px] uppercase tracking-[0.14em] tabular-nums text-neutral-500 dark:text-neutral-400">{line}</p>
      {labs.flagged.length === 0 ? <Muted>{COPY.labsNone}</Muted> : (
        <div className="overflow-x-auto">
          <table className="w-full min-w-[34rem] text-xs tabular-nums border-collapse">
            <thead>
              <tr className="border-b border-neutral-200 dark:border-neutral-800">
                <th className={TH}>{COPY.colMarker}</th>
                <th className={TH}>{COPY.colLatest}</th>
                <th className={TH}>{COPY.colFlag}</th>
                <th className={TH}>{COPY.colRange}</th>
                <th className={TH}>{COPY.colEarlier}</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-neutral-100 dark:divide-neutral-900">
              {labs.flagged.map((m) => {
                const [latest, ...earlier] = m.values
                if (!latest) return null
                return (
                  <tr key={m.name}>
                    <td className={`${TD} font-medium`}>{m.name}</td>
                    <td className={`${TD} whitespace-nowrap`}>
                      <span className="font-semibold">{resultText(latest, latest.unit ?? m.unit)}</span>
                      <span className="ml-2 text-[10px] text-neutral-500 dark:text-neutral-400">{shortDay(latest.date)}</span>
                    </td>
                    {/* Blood flags are semantic (THEME, colour policy); in
                        print the weight carries it. */}
                    <td className={`${TD} uppercase text-[10px] tracking-[0.12em] font-semibold text-red-600 dark:text-red-400`}>
                      {flagWord(latest.flag, latest.critical)}
                    </td>
                    <td className={`${TD} whitespace-nowrap`}>{rangeText(latest)}</td>
                    <td className={`${TD} text-neutral-600 dark:text-neutral-300`}>
                      {earlier.length === 0 ? '—' : earlier.map((v, i) => (
                        <span key={`${v.date}-${v.value}-${i}`} className="whitespace-nowrap">
                          {i > 0 && <span className="mx-1.5 text-neutral-300 dark:text-neutral-700">·</span>}
                          {/* A reading in another unit says which (D6). */}
                          {resultText(v, v.unit && v.unit !== m.unit ? v.unit : null)}{v.flag ? ` ${v.flag}` : ''}{' '}
                          <span className="text-[10px] text-neutral-500 dark:text-neutral-400">{shortDay(v.date)}</span>
                        </span>
                      ))}
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
      )}
      {more > 0 && <Muted>+{more} {COPY.labsMore}</Muted>}
    </>
  )
}

function BaselineLabs({ markers }: { markers: SummaryLabMarker[] }) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full min-w-[30rem] text-xs tabular-nums border-collapse">
        <thead>
          <tr className="border-b border-neutral-200 dark:border-neutral-800">
            <th className={TH}>{COPY.colMarker}</th>
            <th className={TH}>{COPY.colLatest}</th>
            <th className={TH}>{COPY.colRange}</th>
            <th className={TH}>{COPY.colEarlier}</th>
          </tr>
        </thead>
        <tbody className="divide-y divide-neutral-100 dark:divide-neutral-900">
          {markers.map((m) => {
            const [latest, prior] = m.values
            if (!latest) return null
            return (
              <tr key={m.name}>
                <td className={`${TD} font-medium`}>{m.name}</td>
                <td className={`${TD} whitespace-nowrap`}>
                  <span className="font-semibold">{resultText(latest, latest.unit ?? m.unit)}</span>
                  <span className="ml-2 text-[10px] text-neutral-500 dark:text-neutral-400">{shortDay(latest.date)}</span>
                </td>
                <td className={`${TD} whitespace-nowrap`}>{rangeText(latest)}</td>
                <td className={`${TD} whitespace-nowrap text-neutral-600 dark:text-neutral-300`}>
                  {prior ? (
                    <>
                      {resultText(prior, prior.unit && prior.unit !== m.unit ? prior.unit : null)}{prior.flag ? ` ${prior.flag}` : ''}{' '}
                      <span className="text-[10px] text-neutral-500 dark:text-neutral-400">{shortDay(prior.date)}</span>
                    </>
                  ) : '—'}
                </td>
              </tr>
            )
          })}
        </tbody>
      </table>
    </div>
  )
}

function BloodPressure({ bp }: { bp: SummaryBloodPressure | null | undefined }) {
  if (!bp || !hasBloodPressure(bp)) return <Muted>{COPY.bloodPressureNone}</Muted>
  const unitWord = bp.sessions === 1 ? COPY.bpSitting : COPY.bpSittings
  const colCls = bp.avg_heart_rate != null ? 'sm:grid-cols-3 print:grid-cols-3' : 'sm:grid-cols-2 print:grid-cols-2'
  return (
    <div className="print-keep space-y-2">
      <div className={`break-inside-avoid grid grid-cols-1 ${colCls} rounded-xl border border-neutral-200 dark:border-neutral-800 divide-y sm:divide-y-0 sm:divide-x print:divide-y-0 print:divide-x divide-neutral-100 dark:divide-neutral-800`}>
        <div className="px-2.5 py-2 min-w-0">
          <div className="text-[10px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">{COPY.bpAverage}</div>
          <div className="text-lg font-bold tabular-nums">
            {bp.avg_systolic}/{bp.avg_diastolic}
            <span className="ml-1 text-[10px] font-normal text-neutral-500 dark:text-neutral-400">mmHg</span>
          </div>
          <div className="text-[10px] leading-snug text-neutral-500 dark:text-neutral-400">
            {bp.sessions} {unitWord} ({bp.readings} {COPY.bpReadings}){bp.source ? ` · ${bp.source}` : ''}
          </div>
        </div>
        {bp.latest && (
          <div className="px-2.5 py-2 min-w-0">
            <div className="text-[10px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">{COPY.bpLatest}</div>
            <div className="text-lg font-bold tabular-nums">
              {bp.latest.systolic}/{bp.latest.diastolic}
              <span className="ml-1 text-[10px] font-normal text-neutral-500 dark:text-neutral-400">mmHg</span>
            </div>
            <div className="text-[10px] leading-snug text-neutral-500 dark:text-neutral-400">{day(bp.latest.date)}</div>
          </div>
        )}
        {bp.avg_heart_rate != null && (
          <div className="px-2.5 py-2 min-w-0">
            <div className="text-[10px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">{COPY.bpPulse}</div>
            <div className="text-lg font-bold tabular-nums">
              {bp.avg_heart_rate}
              <span className="ml-1 text-[10px] font-normal text-neutral-500 dark:text-neutral-400">bpm</span>
            </div>
            <div className="text-[10px] leading-snug text-neutral-500 dark:text-neutral-400">{bp.days} {COPY.daysWord}</div>
          </div>
        )}
      </div>
      {bp.recent.length > 1 && (
        <p className="text-[11px] tabular-nums text-neutral-600 dark:text-neutral-300">
          <span className="text-[10px] uppercase tracking-[0.12em] text-neutral-500 dark:text-neutral-400 mr-2">{COPY.bpRecent}</span>
          {bp.recent.map((r, i) => (
            <span key={`${r.date}-${i}`} className="whitespace-nowrap">
              {i > 0 && <span className="mx-1.5 text-neutral-300 dark:text-neutral-700">·</span>}
              {r.systolic}/{r.diastolic}{' '}
              <span className="text-[10px] text-neutral-500 dark:text-neutral-400">{shortDay(r.date)}</span>
            </span>
          ))}
        </p>
      )}
    </div>
  )
}

function Imaging({ list }: { list: SummaryImagingStudy[] }) {
  if (list.length === 0) return <Muted>{COPY.imagingNone}</Muted>
  return (
    <div className="overflow-x-auto">
      <table className="w-full min-w-[30rem] text-xs border-collapse">
        <thead>
          <tr className="border-b border-neutral-200 dark:border-neutral-800">
            <th className={`${TH} w-[15%]`}>{COPY.colDate}</th>
            <th className={`${TH} w-[24%]`}>{COPY.colStudy}</th>
            <th className={`${TH} w-[18%]`}>{COPY.colFacility}</th>
            <th className={TH}>{COPY.colImpression}</th>
          </tr>
        </thead>
        <tbody className="divide-y divide-neutral-100 dark:divide-neutral-900">
          {list.map((st, i) => {
            const title = [st.study_type, st.body_part || st.description].filter(Boolean).join(' ')
            return (
              <tr key={`${st.study_date}-${title}-${i}`}>
                <td className={`${TD} tabular-nums whitespace-nowrap text-neutral-600 dark:text-neutral-300`}>{shortDay(st.study_date)}</td>
                <td className={`${TD} font-medium`}>{title || '—'}</td>
                <td className={`${TD} text-neutral-600 dark:text-neutral-300`}>{st.facility_name || '—'}</td>
                <td className={`${TD} text-neutral-700 dark:text-neutral-300`}>{st.impression || '—'}</td>
              </tr>
            )
          })}
        </tbody>
      </table>
    </div>
  )
}

function Genetics({ list }: { list: SummaryGeneticComparison[] }) {
  return (
    <div className="space-y-1">
      <div className="overflow-x-auto">
        <table className="w-full min-w-[32rem] text-xs border-collapse">
          <thead>
            <tr className="border-b border-neutral-200 dark:border-neutral-800">
              <th className={`${TH} w-[24%]`}>{COPY.colArea}</th>
              <th className={`${TH} w-[24%]`}>{COPY.colPrior}</th>
              <th className={`${TH} w-[30%]`}>{COPY.colObserved}</th>
              <th className={TH}>{COPY.colStatus}</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-neutral-100 dark:divide-neutral-900">
            {list.map((row) => (
              <tr key={row.entry_key}>
                <td className={`${TD} font-medium`}>{row.label}</td>
                <td className={`${TD} tabular-nums text-neutral-700 dark:text-neutral-300`}>
                  {row.prior}
                  {row.note && <Micro>{row.note}</Micro>}
                </td>
                <td className={`${TD} tabular-nums text-neutral-700 dark:text-neutral-300`}>{row.observed}</td>
                <td className={`${TD} text-neutral-600 dark:text-neutral-300`}>{geneticStatusLabel(row.status)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p className="print-keep text-[10px] text-neutral-500 dark:text-neutral-400">{COPY.geneticsFootnote}</p>
    </div>
  )
}

function Notes({ notes }: { notes: SummaryNote[] }) {
  if (notes.length === 0) return <Muted>{COPY.noneRecorded}</Muted>
  return (
    <ul className="space-y-0.5 text-xs">
      {notes.map((n, i) => (
        <li key={`${n.title}-${i}`}>
          <span className="font-medium">{n.title || '—'}</span>
          {n.date && <span className="ml-2 text-[10px] tabular-nums text-neutral-500 dark:text-neutral-400">{day(n.date)}</span>}
          {n.detail && <span className="ml-2 text-neutral-600 dark:text-neutral-300">{n.detail}</span>}
        </li>
      ))}
    </ul>
  )
}

function Medications({ m }: { m: SummaryMedications | null }) {
  const notes = m?.notes ?? []
  const q = m?.questionnaire
  if (notes.length === 0 && !q) return <Muted>{COPY.noneRecorded}</Muted>
  return (
    <>
      {notes.length > 0 && <Notes notes={notes} />}
      {q && (
        <p className="mt-0.5 text-xs text-neutral-600 dark:text-neutral-300">
          <span className="uppercase tracking-[0.12em] text-[10px] text-neutral-500 dark:text-neutral-400">{COPY.questionnaire}</span>{' '}
          {[q.answer, q.details].filter(Boolean).join(' · ')}
        </p>
      )}
    </>
  )
}

function Supplements({ list }: { list: SummarySupplement[] | null }) {
  if (!list?.length) return <Muted>{COPY.noneRecorded}</Muted>
  return (
    <ul className="space-y-0.5 text-xs">
      {list.map((s) => {
        const doses = [s.morning_dose && `${s.morning_dose} ${COPY.morning}`, s.evening_dose && `${s.evening_dose} ${COPY.evening}`]
          .filter(Boolean).join(', ')
        const sub = [doses, s.brand, s.since ? `${COPY.since} ${day(s.since)}` : null].filter(Boolean).join(' · ')
        return (
          <li key={s.name}>
            <span className="font-medium">{s.name}</span>
            {s.kind && s.kind !== 'supplement' && (
              <span className="ml-1.5 text-[9px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
                {s.kind === 'prescription' ? 'Rx' : 'OTC'}
              </span>
            )}
            {sub && <span className="ml-2 tabular-nums text-neutral-600 dark:text-neutral-300">{sub}</span>}
          </li>
        )
      })}
    </ul>
  )
}

/** The phenotype cell: a single-variant gene's genotype where the
 *  phenotype would be (not weighted), else the phenotype, weighted when it
 *  isn't a normal one; then the chip and coverage lines under it. */
function Phenotype({ g }: { g: SummaryPgxGene }) {
  // The server's rule (every ambiguous candidate has to be normal), not a
  // second copy of it here.
  const weighted = !g.genotype_label && !!g.phenotype && g.normal_phenotype === false
  return (
    <>
      <span className={weighted ? 'font-semibold' : 'text-neutral-600 dark:text-neutral-300'}>
        {g.genotype_label || g.phenotype || '—'}
      </span>
      {g.genotype_label && g.strand_note && <Micro>{g.strand_note}</Micro>}
      {g.confirmation_label && <Micro className="text-neutral-900 dark:text-white">{g.confirmation_label}</Micro>}
      {g.coverage_label && <Micro>{g.coverage_label}</Micro>}
      {g.coverage_note && <Micro>{g.coverage_note}</Micro>}
    </>
  )
}

function Evidence({ g }: { g: SummaryPgxGene }) {
  return <>{g.confirmation_label ? COPY.unconfirmed : (g.evidence_tier || '—')}</>
}

function Guidance({ g }: { g: SummaryPgxGene }) {
  // A normal phenotype's guidance isn't listed, so its cell is left empty
  // rather than reading as "no guidance".
  if (g.normal_phenotype) return null
  if (g.guidance.length === 0) return <>—</>
  return (
    <>
      {guidanceGroups(g.guidance).map((grp) => (
        <span key={grp.key} className="block">
          <span className="text-neutral-900 dark:text-white">{grp.key}</span> {grp.drugs.join(', ')}
          {grp.confirmation && <Micro>{grp.confirmation}</Micro>}
        </span>
      ))}
    </>
  )
}

function Pgx({ pgx }: { pgx: SummaryPgx | null }) {
  if (!pgx || !hasPgx(pgx)) return <Muted>{COPY.pgxNone}</Muted>
  const genes = pgx.genes
  const notCallable = pgx.not_callable ?? []
  const notDetermined = pgx.not_determined ?? []
  return (
    <>
      {genes.length > 0 && (
        <>
          {/* A table from sm up and on paper; stacked rows on a phone (M6). */}
          <div className="print-keep-next hidden sm:block print:block overflow-x-auto">
          <table className="w-full text-xs border-collapse">
            <thead>
              <tr className="border-b border-neutral-200 dark:border-neutral-800">
                <th className={`${TH} w-[11%]`}>{COPY.colGene}</th>
                <th className={`${TH} w-[24%]`}>{COPY.colDiplotype}</th>
                <th className={`${TH} w-[26%]`}>{COPY.colPhenotype}</th>
                <th className={`${TH} w-[10%]`}>{COPY.colEvidence}</th>
                <th className={TH}>{COPY.colGuidance}</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-neutral-100 dark:divide-neutral-900">
              {genes.map((g, i) => (
                <tr key={g.gene} className={i === genes.length - 1 ? 'print-keep-next' : undefined}>
                  <td className={`${TD} font-medium whitespace-nowrap`}>{g.gene}</td>
                  <td className={`${TD} tabular-nums break-words`}>{g.diplotype || '—'}</td>
                  <td className={TD}><Phenotype g={g} /></td>
                  <td className={`${TD} tabular-nums`}><Evidence g={g} /></td>
                  <td className={`${TD} text-neutral-600 dark:text-neutral-300`}><Guidance g={g} /></td>
                </tr>
              ))}
            </tbody>
          </table>
          </div>
          <ul className="sm:hidden print:hidden divide-y divide-neutral-100 dark:divide-neutral-900 text-xs">
            {genes.map((g) => (
              <li key={g.gene} className="py-1.5">
                <div className="flex flex-wrap items-baseline gap-x-2">
                  <span className="font-medium">{g.gene}</span>
                  <span className="tabular-nums break-all">{g.diplotype || '—'}</span>
                  <span className="ml-auto tabular-nums text-[10px] text-neutral-500 dark:text-neutral-400"><Evidence g={g} /></span>
                </div>
                <div><Phenotype g={g} /></div>
                {g.guidance.length > 0 && <div className="mt-0.5 text-neutral-600 dark:text-neutral-300"><Guidance g={g} /></div>}
              </li>
            ))}
          </ul>
        </>
      )}
      <div className="print-keep mt-1 space-y-0.5 text-[10px] text-neutral-500 dark:text-neutral-400">
        {notCallable.length > 0 && <p>{COPY.notCallable}: {notCallable.join(', ')}</p>}
        {notDetermined.length > 0 && (
          <p>
            {COPY.notDetermined}: {notDetermined.map((d) => d.detected ? `${d.gene} (${COPY.detected}: ${d.detected})` : d.gene).join(', ')}
          </p>
        )}
        {genes.length > 0 && pgx.tier_key && <p>{pgx.tier_key}</p>}
        {pgx.guidance_unlisted > 0 && <p>+{pgx.guidance_unlisted} {COPY.unlisted}</p>}
        {genes.length > 0 && <p>{COPY.guidelineText}</p>}
      </div>
    </>
  )
}

function Activity({ a }: { a: SummaryActivity | null }) {
  if (!a || !hasActivity(a)) return <Muted>{COPY.activityNone}</Muted>
  const sub = (x: SummaryAverage, extra?: string | null) =>
    [extra, `${x.days} ${COPY.of} ${a.days} ${COPY.daysWord}`, sourceNames(x.sources)].filter(Boolean).join(' · ')
  const rhrDef = (d?: string | null) => d === 'lowest_overnight' ? COPY.lowestOvernight : d === 'daytime_estimate' ? COPY.daytimeEstimate : null
  const cells: { label: string; value: string; unit?: string; sub: string }[] = []
  if (a.sleep_seconds) cells.push({ label: COPY.sleep, value: duration(a.sleep_seconds.value), sub: sub(a.sleep_seconds) })
  if (a.resting_heart_rate) cells.push({ label: COPY.restingHr, value: String(Math.round(a.resting_heart_rate.value)), unit: 'bpm', sub: sub(a.resting_heart_rate, rhrDef(a.resting_heart_rate.definition)) })
  if (a.hrv) cells.push({ label: COPY.hrv, value: String(Math.round(a.hrv.value)), unit: 'ms', sub: sub(a.hrv, a.hrv.measure ? a.hrv.measure.toUpperCase() : null) })
  if (a.steps) cells.push({ label: COPY.steps, value: Math.round(a.steps.value).toLocaleString('en-US'), unit: COPY.perDay, sub: sub(a.steps) })
  return (
    <div className="break-inside-avoid grid grid-cols-2 sm:grid-cols-4 print:grid-cols-4 rounded-xl border border-neutral-200 dark:border-neutral-800 divide-x divide-neutral-100 dark:divide-neutral-800">
      {cells.map((c) => (
        <div key={c.label} className="px-2.5 py-2 min-w-0">
          <div className="text-[10px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">{c.label}</div>
          <div className="text-lg font-bold tabular-nums">
            {c.value}{c.unit && <span className="ml-1 text-[10px] font-normal text-neutral-500 dark:text-neutral-400">{c.unit}</span>}
          </div>
          <div className="text-[10px] leading-snug text-neutral-500 dark:text-neutral-400">{c.sub}</div>
        </div>
      ))}
    </div>
  )
}

function Glp1({ g }: { g: SummaryGlp1 }) {
  if (!hasGlp1(g)) return <Muted>{COPY.glp1None}</Muted>
  const periods = g.periods.filter((p) => p.weight_change || p.weight_start)
  const hb = g.hba1c
  const hbText = (x: { date: string; value: number; unit: string | null } | null) =>
    x ? `${formatResultValue(x.value, null)}${x.unit ? ` ${x.unit}` : ''} · ${shortDay(x.date)}` : '—'
  return (
    <div className="space-y-2">
      <div className="print-keep-next overflow-x-auto">
        <h4 className="mb-0.5 text-[10px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">{COPY.glp1Past}</h4>
        <table className="w-full min-w-[28rem] text-xs tabular-nums border-collapse">
          <thead>
            <tr className="border-b border-neutral-200 dark:border-neutral-800">
              <th className={TH}>{COPY.colRegimen}</th>
              <th className={TH}>{COPY.colDose}</th>
              <th className={TH}>{COPY.colDates}</th>
              <th className={TH}>{COPY.colDoses}</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-neutral-100 dark:divide-neutral-900">
            {g.regimens.map((r, i) => (
              <tr key={`${r.started_on}-${i}`}>
                <td className={`${TD} font-medium`}>
                  {r.label}{r.compounded ? ` · ${COPY.compounded}` : ''}
                  {!r.ended_on && <Micro>{COPY.glp1Current}</Micro>}
                </td>
                <td className={`${TD} whitespace-nowrap`}>{regimenDose(r)}</td>
                <td className={`${TD} whitespace-nowrap`}>{shortDay(r.started_on)} – {r.ended_on ? shortDay(r.ended_on) : COPY.present}</td>
                <td className={TD}>
                  {r.doses_taken} {COPY.taken}{r.doses_missed > 0 ? ` · ${r.doses_missed} ${COPY.missed}` : ''}
                  {r.last_dose && <Micro>{COPY.lastDose} {shortDay(r.last_dose)}</Micro>}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      {periods.length > 0 && (
        <div className="print-keep overflow-x-auto">
          <h4 className="mb-0.5 text-[10px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">{COPY.glp1Period}</h4>
          <table className="w-full min-w-[28rem] text-xs tabular-nums border-collapse">
            <thead>
              <tr className="border-b border-neutral-200 dark:border-neutral-800">
                <th className={TH}>{COPY.colRegimen}</th>
                <th className={TH}>{COPY.colWeight}</th>
                <th className={TH}>{COPY.colChange}</th>
                <th className={TH}>{COPY.colFat}</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-neutral-100 dark:divide-neutral-900">
              {periods.map((p, i) => (
                <tr key={`${p.started_on}-${i}`}>
                  <td className={`${TD} font-medium`}>{p.label}<Micro>{shortDay(p.started_on)} – {p.ended_on ? shortDay(p.ended_on) : COPY.present}</Micro></td>
                  <td className={`${TD} whitespace-nowrap`}>
                    {p.weight_start} → {p.weight_end}
                    <Micro>{shortDay(p.weight_from)} – {shortDay(p.weight_to)} · {p.source}</Micro>
                  </td>
                  <td className={`${TD} whitespace-nowrap font-semibold`}>{p.weight_change}</td>
                  <td className={`${TD} whitespace-nowrap`}>
                    {p.fat_mass_change ?? '—'}
                    {p.fat_share_pct != null && <Micro>{p.fat_share_pct}% {COPY.fatShare}</Micro>}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {g.symptoms && (
        <div className="print-keep">
          <h4 className="mb-0.5 text-[10px] uppercase tracking-[0.14em] tabular-nums text-neutral-500 dark:text-neutral-400">
            {COPY.glp1Symptoms} · {period(g.symptoms.start, g.symptoms.end)} · {g.symptoms.days_logged} {COPY.daysLogged}
          </h4>
          {g.symptoms.items.length === 0 ? <Muted>{COPY.noSideEffects}</Muted> : (
            <table className="w-full text-xs tabular-nums border-collapse">
              <thead>
                <tr className="border-b border-neutral-200 dark:border-neutral-800">
                  <th className={TH}>{COPY.colSymptom}</th>
                  <th className={TH}>{COPY.colDaysLogged}</th>
                  <th className={TH}>{COPY.colWorst}</th>
                  <th className={TH}>{COPY.colLast}</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-neutral-100 dark:divide-neutral-900">
                {g.symptoms.items.map((x) => (
                  <tr key={x.symptom}>
                    <td className={`${TD} font-medium`}>{symptomName(x.symptom)}</td>
                    <td className={TD}>{x.days}</td>
                    <td className={TD}>{x.worst}</td>
                    <td className={TD}>{shortDay(x.last)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
      )}

      {hb && (
        <div className="print-keep text-xs tabular-nums">
          <h4 className="mb-0.5 text-[10px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
            {COPY.glp1Hba1c} · {hb.source}
          </h4>
          <p>
            <span className="text-neutral-500 dark:text-neutral-400">{COPY.beforeFirstDose}</span> {hbText(hb.before)}
            <span className="mx-2 text-neutral-300 dark:text-neutral-700">·</span>
            <span className="text-neutral-500 dark:text-neutral-400">{COPY.afterFirstDose}</span> {hbText(hb.after)}
            <Micro>{COPY.firstDose} {shortDay(hb.first_dose)}</Micro>
          </p>
        </div>
      )}
    </div>
  )
}

export default DoctorSummary
