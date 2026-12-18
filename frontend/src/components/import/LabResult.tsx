import { Link } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import { formatDay } from '../../lib/datetime'
import {
  useBloodTestReport, reportProvenanceLabels, markerCountLine, formatResultValue, flagLabel,
  type BloodTestResult, type BloodTestUploadResult,
} from '../../hooks/useBloodTests'
import { DroppedMarkers } from '../common/DroppedMarkers'
import { SECONDARY_PILL_CLS } from '../common/EmptyState'
import { resultAction } from '../../lib/importEvents'
import { NextStepButton } from '../onboarding/NextStepButton'

/**
 * A lab report just read (HUD-21, HUD-78): the result is the screen. The lab
 * and date, provenance, the count line, PhenoAge when the markers are there,
 * then what's outside the lab's range. Shared by Add data and the setup module.
 *
 * The primary action is Open in Blood tests (no "Ask
 * your AI" on this card or anywhere in the import flow).
 *
 * `compact` (the hub) keeps "Everything else" in a closed <details>.
 */

interface PhenoAge {
  available: boolean
  /** The newest marker date PhenoAge used: it takes each input's latest
   *  result across every report, not only this one. */
  as_of_date?: string | null
  missing?: string[]
  phenoage?: number
  chronological_age?: number
}

/** PhenoAge's inputs by the canonical id the API reports a missing one under
 *  (gap_engine's biological_age panel), plus the formula's own keys, which
 *  older servers sent. An id not listed shows with its underscores as spaces. */
const MARKER_LABELS: Record<string, string> = {
  albumin: 'albumin', creatinine: 'creatinine', glucose: 'glucose',
  c_reactive_protein: 'CRP', hs_crp: 'CRP', crp: 'CRP',
  lymphocyte_percent: 'lymphocyte %', lymphocyte_pct: 'lymphocyte %',
  mcv: 'MCV', rdw: 'RDW', alkaline_phosphatase: 'ALP', alp: 'ALP',
  white_blood_cell_count: 'white cell count', wbc: 'white cell count',
}

/** Not a marker: the upload response adds it to `phenoage_missing` when the
 *  person has no date of birth, and it gets its own line, not the list. */
const DOB = 'date_of_birth'

function markerLabel(id: string): string {
  return MARKER_LABELS[id] ?? id.replace(/_/g, ' ')
}

function fmtValue(r: BloodTestResult): string {
  const v = r.value != null ? formatResultValue(r.value, r.value_comparator) : (r.value_text ?? '')
  return [v, r.unit].filter(Boolean).join(' ')
}

function fmtRange(r: BloodTestResult): string | null {
  if (r.range_text) return r.range_text
  if (r.range_low != null && r.range_high != null) return `${formatResultValue(r.range_low)}–${formatResultValue(r.range_high)}`
  if (r.range_low != null) return `>${formatResultValue(r.range_low)}`
  if (r.range_high != null) return `<${formatResultValue(r.range_high)}`
  return null
}

export const DAY_OPTS: Intl.DateTimeFormatOptions = { month: 'short', day: 'numeric', year: 'numeric' }

/** Where a report lives: Blood tests, scrolled to it. */
export function reportLink(id: number | null | undefined): string {
  return id ? `/blood?report=${id}` : '/blood'
}

export function LabResult({ result, onAnother, compact = false }: {
  result: BloodTestUploadResult; onAnother: () => void; compact?: boolean
}) {
  const { data } = useBloodTestReport(result.report_id)
  const pheno = useQuery({
    queryKey: ['phenoage'],
    queryFn: async () => {
      const r = await fetch('/api/health/phenoage', { credentials: 'include' })
      if (!r.ok) throw new Error(`phenoage ${r.status}`)
      return r.json() as Promise<PhenoAge>
    },
  })

  const all = data ? Object.values(data.results_by_category).flat() : []
  const flagged = all.filter(r => r.flag != null)
  const rest = all.filter(r => r.flag == null)
  const flaggedCount = result.flagged_count ?? flagged.length
  // The server's count when it sends one; counted here only when it sent no
  // flagged_count either, so the two figures always come from one source (HUD-81).
  const abnormalCount = result.abnormal_count
    ?? (result.flagged_count == null ? flagged.filter(r => r.flag === 'A').length : null)
  // Same rule for the lab's critical marks (HUD-95).
  const criticalCount = result.critical_count
    ?? (result.flagged_count == null ? all.filter(r => r.critical === true).length : null)
  const total = data?.total_biomarkers ?? result.biomarkers_count
  const p = pheno.data
  // The count line below already says how many weren't read.
  const labels = reportProvenanceLabels(result, data?.report && { ...data.report, unread_count: null })
  const missingMarkers = (p?.missing ?? []).filter(m => m !== DOB)
  const needsDob = (result.phenoage_missing ?? []).includes(DOB)

  return (
    <div className="space-y-5">
      <div>
        <h3 className="text-base font-semibold text-neutral-900 dark:text-white">
          {[result.lab_name, formatDay(result.test_date, DAY_OPTS)].filter(Boolean).join(' · ')}
        </h3>
        {labels.length > 0 && (
          <p className="mt-0.5 text-[10px] uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500">
            {labels.join(' · ')}
          </p>
        )}
        <p className="mt-0.5 text-sm text-neutral-600 dark:text-neutral-300 tabular-nums">
          {markerCountLine(total, result.dropped_count, flaggedCount, abnormalCount, criticalCount)}
        </p>
        <DroppedMarkers names={result.dropped_names} className="mt-1" />
        {p?.available && p.phenoage != null && (
          <p className="mt-2 text-sm text-neutral-900 dark:text-white tabular-nums">
            Biological age (PhenoAge), from your latest results
            {p.as_of_date ? ` as of ${formatDay(p.as_of_date, DAY_OPTS)}` : ''}: {Math.round(p.phenoage)}
            {p.chronological_age != null && <> · calendar age {Math.round(p.chronological_age)}</>}
          </p>
        )}
        {p && !p.available && missingMarkers.length > 0 && (
          <p className="mt-2 text-xs text-neutral-500">
            Biological age needs albumin, creatinine, glucose, CRP, lymphocyte %, MCV, RDW, ALP and white cell count.
            Your latest results are missing {[...new Set(missingMarkers.map(markerLabel))].join(', ')}.
          </p>
        )}
        {needsDob && !(p?.available && p.phenoage != null) && (
          <p className="mt-2 text-xs text-neutral-500">
            Biological age also needs your date of birth. Add it in{' '}
            <Link to="/health-history" className="text-neutral-900 dark:text-white underline decoration-dotted underline-offset-2 hover:decoration-solid">Health History</Link>.
          </p>
        )}
      </div>

      <div className="flex flex-wrap items-center gap-2">
        <NextStepButton prefer="ai" hint="Ask your AI about this report." />
        <Link to={reportLink(result.report_id)} className={SECONDARY_PILL_CLS}
          onClick={() => resultAction('lab_pdf', 'open_data')}>Open in Labs</Link>
        <button type="button" onClick={() => { resultAction('lab_pdf', 'another'); onAnother() }} className={SECONDARY_PILL_CLS}>
          Upload another report
        </button>
      </div>

      {flagged.length > 0 && <MarkerList title="Outside the lab's range" rows={flagged} />}
      {rest.length > 0 && (compact ? (
        <details>
          <summary className="cursor-pointer text-[10px] font-medium uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500 hover:text-neutral-900 dark:hover:text-white">
            Everything else ({rest.length})
          </summary>
          <MarkerList rows={rest} />
        </details>
      ) : <MarkerList title="Everything else" rows={rest} />)}
    </div>
  )
}

/** "Already imported" for a lab report: the server matched it to a stored
 *  report (the same file, or the same lab, collection date and markers),
 *  and `report_id` is that report. */
export function LabDuplicate({ result }: { result: BloodTestUploadResult }) {
  const { data } = useBloodTestReport(result.report_id)
  const lab = result.lab_name ?? data?.report?.lab_name ?? null
  const date = result.test_date ?? data?.report?.test_date ?? null
  return (
    <div>
      <p className="text-[10px] uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500">Already imported</p>
      {(lab || date) && (
        <p className="mt-1 text-sm text-neutral-700 dark:text-neutral-200 tabular-nums">
          {[lab, date ? formatDay(date, DAY_OPTS) : null].filter(Boolean).join(' · ')}
        </p>
      )}
      <div className="mt-3 flex flex-wrap items-center gap-2">
        <NextStepButton prefer="ai" hint="Ask your AI about this report." />
        <Link to={reportLink(result.report_id)} className={SECONDARY_PILL_CLS}
          onClick={() => resultAction('lab_pdf', 'open_data')}>Open in Labs</Link>
      </div>
    </div>
  )
}

function MarkerList({ title, rows }: { title?: string; rows: BloodTestResult[] }) {
  return (
    <section>
      {title && <h4 className="text-[10px] font-medium uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500">{title}</h4>}
      <ul className="mt-1 divide-y divide-neutral-100 dark:divide-neutral-800">
        {rows.map(r => {
          const range = fmtRange(r)
          return (
            <li key={r.id} className="py-2 flex flex-wrap items-baseline justify-between gap-x-3 gap-y-0.5 text-sm">
              <span className="min-w-[9rem] flex-1">
                <span className="block text-neutral-900 dark:text-white">{r.biomarker_name}</span>
                {r.critical && (
                  <span className="block text-[10px] uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500">Marked critical by the lab</span>
                )}
              </span>
              <span className="shrink-0 tabular-nums text-neutral-600 dark:text-neutral-300">
                {fmtValue(r)}
                {r.flag && <span className="ml-1 font-semibold text-neutral-900 dark:text-white">· {flagLabel(r.flag)}</span>}
                {range && <span className="ml-1 text-xs text-neutral-400">(range {range})</span>}
              </span>
            </li>
          )
        })}
      </ul>
    </section>
  )
}
