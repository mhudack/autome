import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { api } from '../../lib/api'
import { uploadFailureText } from '../../hooks/useBloodTests'
import { Link } from 'react-router-dom'
import { useBloodTestReports } from '../../hooks/useBloodTests'
import { useGenomeSource } from '../../hooks/useGenomeSource'
import { useUploadJobs, isRunning, statusLine, GENOME_JOB_TYPES } from '../../hooks/useUploadJobs'
import { useWorkoutSummary } from '../../hooks/useWorkouts'
import { useFoodImports } from '../../hooks/useFoodImport'
import { useUploadsOptional } from '../../contexts/UploadContext'
import { DOMAIN_LABEL, DOMAIN_ROUTE, isImportActive, type ImportDomain, type ImportJob } from '../../lib/importsApi'
import { formatDay } from '../../lib/datetime'
import { genomeJobFailureText } from '../../lib/importErrors'
import { ACTION_PILL_CLS } from '../common/controls'
import { SECONDARY_PILL_CLS } from '../common/EmptyState'
import { CoverageLabel } from '../genome/CoverageLabel'
import { StateWord, type ImportState } from './ImportProgress'
import { arrayLabel } from './GenomeImport'
import { DAY_OPTS, reportLink } from './LabResult'

/**
 * Unified import history (HUD-513/HUD-516): powered primarily by `GET /api/imports`
 * (every v2 `import_jobs` row across all 6 domains) merged with historical records
 * from pre-v2 uploads (lab reports, food imports, Strong workouts, legacy upload_jobs).
 */

type Tag = 'Lab' | 'Genome' | 'Food' | 'Workouts' | 'Imaging' | 'Depth'

const DOMAIN_TAG: Record<ImportDomain, Tag> = {
  genome: 'Genome',
  array: 'Genome',
  lab: 'Lab',
  food: 'Food',
  workouts: 'Workouts',
  imaging: 'Imaging',
  depth: 'Depth',
}

export interface HistoryEntry {
  key: string
  tag: Tag
  subject: string
  /** "Imported Aug 15, 2026", or a range where there is no import date. */
  when: string | null
  /** For ordering: an ISO date or instant. */
  sortKey: string
  state: ImportState
  to: string
  /** A failure's fixed sentence, or a running job's status line. */
  line?: string | null
  /** Underlying v2 ImportJob when from `import_jobs` (enables Retry/Review/Progress). */
  v2Job?: ImportJob
}

const imported = (d: string | null | undefined) => (d ? `Imported ${formatDay(d, DAY_OPTS)}` : null)

function v2State(job: ImportJob): ImportState {
  if (isImportActive(job)) return 'running'
  if (job.status === 'failed' || job.status === 'canceled') return 'failed'
  const summary = job.result_summary
  if (summary && summary.duplicate === true) return 'duplicate'
  if (summary && summary.partial === true) return 'partial'
  return 'imported'
}

export function useImportHistory(): { entries: HistoryEntry[]; loading: boolean } {
  const uploads = useUploadsOptional()
  const jobs = useUploadJobs()
  const reports = useBloodTestReports()
  const genome = useGenomeSource()
  const workouts = useWorkoutSummary()
  const food = useFoodImports()
  const labFailures = useLabFailures()
  const entries: HistoryEntry[] = []

  const seenLegacyUploadIds = new Set<string>()
  const seenLabReportIds = new Set<number>()
  const seenFoodImportIds = new Set<number>()

  // 1. Unified v2 `import_jobs` rows from GET /api/imports
  for (const j of uploads?.imports ?? []) {
    if (j.source !== 'import_jobs') {
      if (j.legacy_id) seenLegacyUploadIds.add(j.legacy_id)
      continue
    }
    const summary = j.result_summary ?? {}
    if (j.domain === 'lab' && typeof summary.report_id === 'number') {
      seenLabReportIds.add(summary.report_id)
    }
    if (j.domain === 'food' && typeof summary.import_id === 'number') {
      seenFoodImportIds.add(summary.import_id)
    }
    const active = isImportActive(j)
    const activeStage = j.stages.find(s => s.status === 'running')
    const subject = j.filename
      ? `${DOMAIN_LABEL[j.domain]} · ${j.filename}`
      : DOMAIN_LABEL[j.domain]
    const dest = DOMAIN_ROUTE[j.domain]
    const to = j.domain === 'lab' && typeof summary.report_id === 'number'
      ? reportLink(summary.report_id)
      : dest.path

    entries.push({
      key: `v2-${j.id}`,
      tag: DOMAIN_TAG[j.domain],
      subject,
      when: active ? null : j.status === 'failed' || j.status === 'canceled'
        ? formatDay(j.created_at ?? '', DAY_OPTS)
        : imported(j.completed_at ?? j.created_at),
      sortKey: j.completed_at ?? j.created_at ?? '',
      state: v2State(j),
      to,
      line: active ? (activeStage?.detail || j.status_line) : j.status_line,
      v2Job: j,
    })
  }

  // 2. Legacy `upload_jobs` (pre-v2 genome / array imports)
  const byJob = new Map((genome.data?.sources ?? []).filter(s => s.job_id).map(s => [s.job_id!, s]))
  for (const j of jobs.data ?? []) {
    if (!GENOME_JOB_TYPES.has(j.job_type)) continue
    const kind = j.job_type === 'array' ? 'array' : 'genome'
    const row = byJob.get(j.id)
    const running = isRunning(j)
    const failed = j.status === 'failed'
    const subject = row ? (row.kind === 'array' ? arrayLabel(row) : 'Whole genome')
      : failed ? j.filename : kind === 'array' ? 'Raw data' : 'Whole genome'
    entries.push({
      key: `job-${j.id}`, tag: 'Genome', subject,
      when: running ? null : failed ? formatDay(j.created_at, DAY_OPTS) : imported(j.completed_at ?? j.created_at),
      sortKey: j.completed_at ?? j.created_at,
      state: running ? 'running' : failed ? 'failed' : 'imported',
      to: '/dna',
      line: running ? statusLine(j) : failed ? genomeJobFailureText(j.error_code, kind, j.status_line) : null,
    })
  }
  for (const r of reports.data?.reports ?? []) {
    if (seenLabReportIds.has(r.id)) continue
    entries.push({
      key: `lab-${r.id}`, tag: 'Lab',
      subject: [r.lab_name, formatDay(r.test_date, DAY_OPTS)].filter(Boolean).join(' · '),
      when: imported(r.created_at),
      sortKey: r.created_at ?? r.test_date,
      state: (r.unread_count ?? 0) > 0 ? 'partial' : 'imported',
      to: reportLink(r.id),
    })
  }
  // Refused lab uploads (the server keeps the code and the date, never the
  // file's name): Not imported, with the fixed sentence for the code.
  for (const f of labFailures.data?.failures ?? []) {
    entries.push({
      key: `lab-failed-${f.id}`, tag: 'Lab', subject: 'Lab report',
      when: formatDay(f.created_at, DAY_OPTS), sortKey: f.created_at, state: 'failed',
      to: '/upload?type=lab', line: uploadFailureText({ code: f.error_code }),
    })
  }
  const w = workouts.data
  if (w && w.strong_workouts > 0 && !entries.some(e => e.tag === 'Workouts' && e.state === 'imported')) {
    entries.push({
      key: 'strong', tag: 'Workouts',
      subject: `Strong · ${w.strong_workouts.toLocaleString('en-US')} ${w.strong_workouts === 1 ? 'workout' : 'workouts'}`,
      when: null,
      sortKey: w.last_workout ?? '',
      state: 'imported',
      to: '/workouts',
    })
  }
  for (const f of food.data?.imports ?? []) {
    if (seenFoodImportIds.has(f.id)) continue
    const invalid = Object.entries(f.skipped ?? {}).some(([k, n]) => k.startsWith('invalid') && n > 0)
    entries.push({
      key: `food-${f.id}`, tag: 'Food',
      subject: `${f.vendor_label} · ${f.days_imported.toLocaleString('en-US')} ${f.days_imported === 1 ? 'day' : 'days'}`,
      when: imported(f.imported_at),
      sortKey: f.imported_at ?? f.date_to ?? '',
      state: invalid ? 'partial' : 'imported',
      to: f.date_to ? `/food?date=${f.date_to}` : '/food',
    })
  }
  entries.sort((a, b) => (a.state === 'running' ? -1 : b.state === 'running' ? 1 : b.sortKey.localeCompare(a.sortKey)))
  return {
    entries,
    loading: Boolean(uploads?.isLoading) || jobs.isLoading || reports.isLoading || genome.isLoading || workouts.isLoading,
  }
}

export function useLabFailures() {
  return useQuery({
    queryKey: ['blood-test-failures'],
    queryFn: () => api.get<{ failures: { id: number; error_code: string; created_at: string }[] }>('/api/upload/blood-test/failures'),
    retry: false,
  })
}

const SHOWN = 10

export function ImportHistory({ entries }: { entries: HistoryEntry[] }) {
  const uploads = useUploadsOptional()
  const [all, setAll] = useState(false)
  const [retryErr, setRetryErr] = useState<{ id: string; text: string } | null>(null)
  if (!entries.length) return null
  const shown = all ? entries : entries.slice(0, SHOWN)
  return (
    <section className="space-y-2">
      <h2 className="text-[10px] uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500">History</h2>
      <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 divide-y divide-neutral-100 dark:divide-neutral-900">
        {shown.map(e => {
          const j = e.v2Job
          const showAction = Boolean(
            uploads && j && (
              j.status === 'awaiting_confirmation'
              || (j.status === 'failed' && j.can_retry)
              || isImportActive(j)
            ),
          )
          return (
            <div key={e.key} className="px-4 py-3 hover:bg-neutral-50 dark:hover:bg-neutral-950 min-h-[44px]">
              <Link to={e.to} className="block">
                <div className="grid grid-cols-[minmax(0,1fr)] sm:grid-cols-[5rem_minmax(0,1fr)_9.5rem_7.5rem_1rem] gap-x-3 gap-y-0.5 items-baseline">
                  <span className="text-[10px] uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500">
                    {e.tag}<span className="sm:hidden"> · <StateWord state={e.state} /></span>
                  </span>
                  <span className="min-w-0 truncate text-sm text-neutral-900 dark:text-white tabular-nums">{e.subject}</span>
                  <span className="text-xs text-neutral-500 dark:text-neutral-400 tabular-nums">{e.when}</span>
                  <StateWord state={e.state} className="hidden sm:inline" />
                  <span aria-hidden className="hidden sm:inline text-neutral-400">›</span>
                </div>
                {e.line && (
                  e.state === 'running'
                    ? <CoverageLabel className="mt-1 sm:ml-[calc(5rem+0.75rem)]">{e.line}</CoverageLabel>
                    : <p className="mt-1 text-xs text-neutral-600 dark:text-neutral-300 sm:ml-[calc(5rem+0.75rem)]">{e.line}</p>
                )}
              </Link>
              {showAction && j && uploads && (
                <div className="mt-2 sm:ml-[calc(5rem+0.75rem)] flex flex-wrap gap-2">
                  {j.status === 'awaiting_confirmation' && (
                    <button type="button" onClick={() => uploads.openFoodReview(j.id)} className={ACTION_PILL_CLS}>
                      Review &amp; confirm
                    </button>
                  )}
                  {j.status === 'failed' && j.can_retry && (
                    <button
                      type="button"
                      onClick={() => {
                        setRetryErr(null)
                        void uploads.retryServerJob(j.id).catch(() => {
                          setRetryErr({ id: j.id, text: "Couldn't retry this import. Try uploading the file again." })
                        })
                      }}
                      className={ACTION_PILL_CLS}
                    >
                      Retry
                    </button>
                  )}
                  {isImportActive(j) && j.status !== 'awaiting_confirmation' && (
                    <button type="button" onClick={() => uploads.openTray(j.id)} className={SECONDARY_PILL_CLS}>
                      View progress
                    </button>
                  )}
                </div>
              )}
              {retryErr && j && retryErr.id === j.id && (
                <p role="alert" className="mt-1.5 text-xs text-neutral-700 dark:text-neutral-200 sm:ml-[calc(5rem+0.75rem)]">
                  {retryErr.text}
                </p>
              )}
            </div>
          )
        })}
      </div>
      {entries.length > SHOWN && !all && (
        <button type="button" onClick={() => setAll(true)}
          className="text-xs text-neutral-900 dark:text-white underline decoration-dotted underline-offset-2 hover:decoration-solid">
          Show all {entries.length}
        </button>
      )}
    </section>
  )
}
