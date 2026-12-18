import { useEffect, useRef, useState, type ReactNode } from 'react'
import { Link } from 'react-router-dom'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useGenomeSource, type GenomeSourceRow } from '../../hooks/useGenomeSource'
import { useGenomeConnect } from '../../hooks/useGenomeConnect'
import { useFeatures } from '../../hooks/useFeatures'
import { useUploadJobs, isRunning, statusLine, type UploadJob } from '../../hooks/useUploadJobs'
import { uploadGenomeInPieces, UploadAborted } from '../../lib/importUpload'
import { genomeFailureText, genomeJobFailureText, ARRAY_TOO_LARGE_TEXT } from '../../lib/importErrors'
import { importCanceled, resultAction } from '../../lib/importEvents'
import { formatDay } from '../../lib/datetime'
import { track } from '../../lib/analytics'
import { IS_NATIVE } from '../../lib/config'
import { CoverageLabel } from '../genome/CoverageLabel'
import { ApoeChoice } from '../genome/ApoeChoice'
import { GenomeComputerRecommendation } from '../genome/GenomeOrder'
import { SECONDARY_PILL_CLS } from '../common/EmptyState'
import { DropTarget, ChooseFile } from './DropTarget'
import { ImportProgress, NotImported } from './ImportProgress'
import { EmailNotice } from './EmailNotice'
import { DAY_OPTS } from './LabResult'
import type { Incoming, OnFiles } from './rows'
import { NextStepButton } from '../onboarding/NextStepButton'

/**
 * The two genome rows (HUD-78 §2.4): 23andMe or AncestryDNA, and Whole
 * genome. Both go up in pieces and become a server job; the row shows the
 * upload, then the job's status line and figures, then what was stored.
 * The whole-genome row also holds Genotype QC and Read depth, closed.
 */

export type GenomeRowKind = 'array' | 'genome'

const ARRAY_MAX_BYTES = 64 * 1024 * 1024
const JOB_TYPES: Record<GenomeRowKind, string[]> = { array: ['array'], genome: ['vcf', 'genome'] }

export const ARRAY_HELP =
  '23andMe: Settings → 23andMe data → Download raw data. AncestryDNA: Settings → DNA → Download DNA data. ' +
  'Upload the .zip, or the .txt inside it.'
export const GENOME_HELP = 'VCF (.vcf, .vcf.gz) or a .genome file from genome.computer.'

// The picker matches on a file's last suffix, so ".tar.gz" in this list never
// enables anything — "sample.genome.tar.gz" needs ".gz". The server checks the
// full name and the content; this only decides what the picker lets through.
export const GENOME_ACCEPT: Record<GenomeRowKind, string> = {
  array: '.txt,.zip,.gz,text/plain,application/zip,application/gzip',
  genome: '.vcf,.gz,.genome,.tar,.tgz,.zip,application/gzip,application/x-gzip,application/x-tar,application/zip',
}

const VENDOR: Record<string, string> = { '23andme': '23andMe', ancestry: 'AncestryDNA' }
const CHIP: Record<string, string> = { v3: 'v3', v4: 'v4', v5: 'v5', ancestry_v1: 'v1', ancestry_v2: 'v2' }

/** "23andMe v5", from a genome_sources row. */
export function arrayLabel(row: GenomeSourceRow): string {
  const chip = row.chip ? CHIP[row.chip] : null
  return `${VENDOR[row.vendor ?? ''] ?? 'Genotyping chip'}${chip ? ` ${chip}` : ''}`
}

/** The result card of a completed 23andMe / AncestryDNA import: what was
 *  read and what became of it, from the import's genome_sources row. */
export function ArrayResult({ row }: { row: GenomeSourceRow }) {
  const c = row.counts || {}
  const cov = row.coverage || {}
  const n = (v: unknown) => (typeof v === 'number' ? v.toLocaleString('en-US') : '—')
  const rows: [string, string][] = [
    ['sites read', n(c.rows)],
    ['lifted to GRCh38', n(c.lifted)],
    ['not lifted', n(c.unlifted)],
    ['no-calls', n(c.no_call)],
    ['call rate', typeof cov.call_rate === 'number' ? `${(cov.call_rate * 100).toFixed(1)}%` : '—'],
    ['sex check', row.sex_inferred ?? 'not determined'],
  ]
  if (!row.is_primary && row.concordance) {
    const r = row.concordance
    rows.push(['concordance with your whole genome',
      typeof r.rate === 'number'
        ? `${(r.rate * 100).toFixed(1)}% at ${n(r.sites)} shared sites${r.sample_mismatch ? ' · sample mismatch' : ''}`
        : 'no shared sites'])
  }
  return (
    <div>
      <p className="text-sm font-semibold text-neutral-900 dark:text-white">{arrayLabel(row)} · GRCh37 → GRCh38</p>
      {!row.is_primary && <CoverageLabel className="mt-0.5">Stored for comparison</CoverageLabel>}
      <dl className="mt-2 grid grid-cols-[auto_1fr] gap-x-4 gap-y-0.5 text-xs">
        {rows.map(([k, v]) => (
          <div key={k} className="contents">
            <dt className="text-neutral-500 dark:text-neutral-400">{k}</dt>
            <dd className="tabular-nums text-neutral-900 dark:text-white">{v}</dd>
          </div>
        ))}
      </dl>
    </div>
  )
}

export interface QcReport {
  status: 'pass' | 'warn' | 'fail' | 'none'
  failures: string[]
  warnings: string[]
  sample_name?: string | null
  caller?: string | null
  caller_version?: string | null
  build?: string | null
  n_variants?: number | null
  n_snv?: number | null
  n_indel?: number | null
  titv?: number | null
  het_hom?: number | null
  call_rate?: number | null
  depth_mean?: number | null
  depth_median?: number | null
  depth_source?: string | null
  fraction_ge_20x?: number | null
  contamination_source?: string | null
  sex_inferred?: string | null
  sex_profile?: string | null
  concordance?: number | null
  concordance_note?: string | null
  created_at?: string | null
}

export function useGenomeQc() {
  return useQuery<QcReport>({
    queryKey: ['genome', 'qc'],
    queryFn: async () => {
      const r = await fetch('/api/genome/qc', { credentials: 'include' })
      if (!r.ok) throw new Error(`qc ${r.status}`)
      return r.json()
    },
  })
}

function QcFailureBox({ failures }: { failures: string[] }) {
  if (!failures.length) return null
  return (
    <div className="mt-3 rounded-xl border border-neutral-900 dark:border-white p-3 text-sm text-neutral-900 dark:text-white">
      QC failed; annotation, scoring and insights were not run on this genome.
      <ul className="mt-1 list-disc pl-5 text-xs">{failures.map((f) => <li key={f}>{f}</li>)}</ul>
    </div>
  )
}

/** The latest genotype QC report: what the file was, what the genome
 *  measures as, and whether the pipeline was allowed to run on it. */
function QcDetails() {
  const { data } = useGenomeQc()
  // /upload?type=genome#genotype-qc (Insights' "See the report.") opens it.
  const ref = useRef<HTMLDetailsElement>(null)
  // Read at first render: tidying ?from= out of the URL drops the hash.
  const [linked] = useState(() => window.location.hash === '#genotype-qc')
  const shown = !!data && data.status !== 'none'
  useEffect(() => {
    if (!linked || !shown || !ref.current) return
    ref.current.open = true
    ref.current.scrollIntoView({ block: 'start', behavior: 'smooth' })
  }, [linked, shown])
  if (!data || data.status === 'none') return null
  const rows: [string, string][] = [
    ['sample', [data.sample_name, data.caller && `${data.caller} ${data.caller_version ?? ''}`.trim()].filter(Boolean).join(' · ') || '—'],
    ['build', data.build ?? '—'],
    ['variants', data.n_variants != null ? `${data.n_variants.toLocaleString('en-US')} (${data.n_snv?.toLocaleString('en-US')} SNV, ${data.n_indel?.toLocaleString('en-US')} indel)` : '—'],
    ['Ti/Tv · het/hom', `${data.titv ?? '—'} · ${data.het_hom ?? '—'}`],
    ['call rate', data.call_rate != null ? data.call_rate.toFixed(4) : '—'],
    ['depth', data.depth_mean != null ? `mean ${data.depth_mean}×, median ${data.depth_median}× (${data.depth_source})` : '—'],
    ['≥20× at asserted sites', data.fraction_ge_20x != null ? `${Math.round(data.fraction_ge_20x * 100)}%` : 'no depth on record'],
    ['contamination', data.contamination_source ?? '—'],
    ['sex check', `genome ${data.sex_inferred ?? 'ambiguous'} · profile ${data.sex_profile ?? 'not recorded'}`],
    ['concordance', data.concordance != null ? `${(data.concordance * 100).toFixed(2)}% (${data.concordance_note})` : data.concordance_note ?? '—'],
  ]
  return (
    <details ref={ref} id="genotype-qc" className="pt-3 border-t border-neutral-100 dark:border-neutral-800">
      <summary className={SUMMARY_CLS}>
        Genotype QC <span className={data.status === 'fail' ? 'font-semibold text-neutral-900 dark:text-white' : ''}>· {data.status}</span>
      </summary>
      <QcFailureBox failures={data.failures} />
      {data.warnings.length > 0 && (
        <ul className="mt-3 list-disc pl-5 text-xs text-neutral-500 dark:text-neutral-400">{data.warnings.map((w) => <li key={w}>{w}</li>)}</ul>
      )}
      <dl className="mt-3 grid grid-cols-[minmax(0,9rem)_minmax(0,1fr)] gap-x-3 gap-y-1 text-xs">
        {rows.map(([k, v]) => (
          <div key={k} className="contents">
            <dt className="text-neutral-500 dark:text-neutral-400">{k}</dt>
            <dd className="text-neutral-800 dark:text-neutral-200 tabular-nums break-words">{v}</dd>
          </div>
        ))}
      </dl>
    </details>
  )
}

const SUMMARY_CLS = 'cursor-pointer text-[10px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400 hover:text-neutral-900 dark:hover:text-white'

function DepthDetails() {
  const queryClient = useQueryClient()
  const { data: qc } = useGenomeQc()
  // Open while the genome has no depth on record: that is when it's needed.
  const noDepth = !!qc && qc.status !== 'none' && qc.fraction_ge_20x == null
  const [result, setResult] = useState<{ sites_read: number; sites_stored: number; apoe: string | null } | null>(null)
  const mutation = useMutation({
    mutationFn: async (file: File) => {
      const form = new FormData()
      form.append('file', file)
      const r = await fetch('/api/upload/depth', { method: 'POST', body: form, credentials: 'include' })
      if (!r.ok) {
        const body = await r.json().catch(() => null)
        throw Object.assign(new Error('depth'), {
          status: r.status, code: typeof body?.code === 'string' ? body.code : null,
          detail: typeof body?.detail === 'string' ? body.detail : null,
        })
      }
      return r.json()
    },
    onSuccess: (data) => {
      setResult(data)
      queryClient.invalidateQueries({ queryKey: ['genome'] })
      queryClient.invalidateQueries({ queryKey: ['dna'] })
    },
  })
  return (
    <details key={noDepth ? 'open' : 'closed'} open={noDepth} className="pt-3 border-t border-neutral-100 dark:border-neutral-800">
      <summary className={SUMMARY_CLS}>Read depth (gVCF or CRAM/BAM)</summary>
      <p className="prose-body mt-3 text-[13px] text-neutral-500 dark:text-neutral-400">
        gVCF: a .genome bundle converted from a gVCF carries its reference blocks, and uploading the bundle stores the depth at these sites.
        CRAM or BAM: run samtools depth on these sites and upload the result here.
      </p>
      <pre className="mt-3 overflow-x-auto rounded-xl border border-neutral-200 dark:border-neutral-800 p-3 text-[11px] text-neutral-700 dark:text-neutral-300">
{`curl -o sites.bed ${window.location.origin}/api/genome/assertion-sites.bed
samtools depth -a -b sites.bed --reference hg38.fa SAMPLE.cram > depth.tsv`}
      </pre>
      <div className="mt-3">
        {mutation.isPending ? (
          <ImportProgress title="Loading depth and recalling APOE…" />
        ) : (
          <DropTarget onFiles={(f) => mutation.mutate(f[0])} accept=".tsv,.txt,.bed,.gz,.depth"
            title="Drop depth.tsv here, or choose a file"
            hint="samtools depth output, or a mosdepth regions .bed.gz made with --by sites.bed" />
        )}
      </div>
      {mutation.isError && (
        <div className="mt-3"><NotImported text={genomeFailureText(mutation.error, 'genome')} /></div>
      )}
      {result && (
        <p className="mt-3 text-sm text-neutral-900 dark:text-white tabular-nums">
          {result.sites_stored.toLocaleString('en-US')} sites stored of {result.sites_read.toLocaleString('en-US')} read
          {result.apoe ? ` · APOE ${result.apoe}` : ''}
        </p>
      )}
    </details>
  )
}

type Phase =
  | { kind: 'idle' }
  | { kind: 'uploading'; percent: number }
  | { kind: 'watching'; jobId: string; startedAt: number }
  | { kind: 'duplicate'; jobId: string }
  | { kind: 'error'; text: string }

function OpenDna({ type }: { type: 'genome_array' | 'genome_wgs' }) {
  return <Link to="/dna" className={SECONDARY_PILL_CLS} onClick={() => resultAction(type, 'open_data')}>Open DNA</Link>
}

export function GenomeImport({ kind, incoming, onFiles, details = true }: {
  kind: GenomeRowKind
  incoming?: Incoming | null
  onFiles?: OnFiles
  /** Genotype QC and Read depth under the whole-genome row; off in first run. */
  details?: boolean
}) {
  const qc = useQueryClient()
  const [phase, setPhase] = useState<Phase>({ kind: 'idle' })
  const { data: jobs, isError: jobsError, dataUpdatedAt: jobsUpdatedAt, refetch: refetchJobs } = useUploadJobs(
    phase.kind === 'watching' ? phase.jobId : null,
  )
  const { data: source, hasWgs, isLoading: sourceLoading } = useGenomeSource()
  const connect = useGenomeConnect()
  const { data: features, isLoading: featuresLoading } = useFeatures()
  const qcReport = useGenomeQc()
  const c = connect.data?.connection
  const orderUnderWay = !!(connect.data?.available && c?.connected && !c.imported_at && c.status !== 'expired')
  const canOrder = !!features?.order_genome && !!connect.data?.available && !!connect.data?.can_order
  const showWgsRec = (
    !sourceLoading && !!source && !hasWgs
    && !connect.isLoading && !featuresLoading
    && !orderUnderWay && !canOrder
  )
  const abort = useRef<AbortController | null>(null)
  const type = kind === 'array' ? 'genome_array' : 'genome_wgs'
  const mine = (jobs ?? []).filter(j => JOB_TYPES[kind].includes(j.job_type))
  const active = mine.find(isRunning)

  const start = async (file: File) => {
    if (kind === 'array' && file.size > ARRAY_MAX_BYTES) {
      setPhase({ kind: 'error', text: ARRAY_TOO_LARGE_TEXT })
      return
    }
    const n = file.name.toLowerCase()
    const fileKind = n.endsWith('.vcf') || n.endsWith('.vcf.gz') ? 'vcf'
      : kind === 'array' ? (n.endsWith('.zip') ? 'zip' : 'array') : 'genome_bundle'
    const src = kind === 'array' ? 'array' : 'vcf'
    track('genome_import_started', { kind: fileKind, source: src })
    const ctrl = new AbortController()
    abort.current = ctrl
    setPhase({ kind: 'uploading', percent: 0 })
    try {
      const r = await uploadGenomeInPieces(file, (percent) => setPhase({ kind: 'uploading', percent }), ctrl.signal)
      track('genome_import_uploaded', { kind: fileKind, source: src, duplicate: !!r?.duplicate })
      setPhase(r?.duplicate ? { kind: 'duplicate', jobId: r.job_id } : { kind: 'watching', jobId: r.job_id, startedAt: Date.now() })
      qc.invalidateQueries({ queryKey: ['uploadJobs'] })
      qc.invalidateQueries({ queryKey: ['genomeSource'] })
    } catch (err) {
      if (err instanceof UploadAborted) { setPhase({ kind: 'idle' }); return }
      setPhase({ kind: 'error', text: genomeFailureText(err, kind) })
    } finally {
      abort.current = null
    }
  }

  useEffect(() => {
    if (incoming) void start(incoming.file)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [incoming?.id])

  // Once the job this row started ends, what it stored comes from the
  // genome source and QC report. If the server reclassified the file to the
  // other row (e.g. a .zip bundle started from the array row) or a fresh
  // fetch after /finish no longer contains the job (cancelled), release
  // watching so this row doesn't wedge on "Starting import…" (HUD-512).
  const watchedAny = phase.kind === 'watching' ? (jobs ?? []).find(j => j.id === phase.jobId) : undefined
  const watched = phase.kind === 'watching' ? mine.find(j => j.id === phase.jobId) : undefined
  const watchedDone = watched?.status === 'completed'
  useEffect(() => {
    if (phase.kind !== 'watching') return
    if (watchedAny && !JOB_TYPES[kind].includes(watchedAny.job_type)) {
      setPhase({ kind: 'idle' })
      return
    }
    if (!jobsError && jobs !== undefined && jobsUpdatedAt > phase.startedAt && !watchedAny) {
      setPhase({ kind: 'idle' })
    }
  }, [phase, kind, watchedAny, jobsError, jobs, jobsUpdatedAt])
  useEffect(() => {
    if (!watchedDone) return
    for (const k of [['genomeSource'], ['genome'], ['genome-connect'], ['dna'], ['onboarding']]) qc.invalidateQueries({ queryKey: k })
  }, [watchedDone, qc])

  const choose: OnFiles = (files, method) => (onFiles ? onFiles(files, method) : void start(files[0]))
  const reset = () => setPhase({ kind: 'idle' })
  const another = <ChooseFile onFiles={choose} accept={GENOME_ACCEPT[kind]} />

  let body: ReactNode
  if (phase.kind === 'uploading') {
    body = (
      <ImportProgress title="Uploading" percent={phase.percent} figure={`${phase.percent}%`}
        note={IS_NATIVE ? 'Keep this screen open until the upload finishes.' : undefined}
        onCancel={() => { importCanceled(type, 'uploading'); abort.current?.abort() }} />
    )
  } else if (active) {
    body = <JobProgress job={active} kind={kind} />
  } else if (phase.kind === 'watching' && watched?.status === 'failed') {
    body = <NotImported text={genomeJobFailureText(watched.error_code, kind, watched.status_line)}>{another}</NotImported>
  } else if (phase.kind === 'watching' && watchedDone) {
    const row = (source?.sources ?? []).find(s => s.job_id === watched!.id)
    body = (
      <div className="space-y-3">
        {kind === 'array'
          ? (row ? <ArrayResult row={row} /> : <p className="text-sm font-semibold text-neutral-900 dark:text-white">Imported</p>)
          : <GenomeResult qc={qcReport.data} />}
        {/* After the import completes: the APOE choice, until it is made (HUD-66). */}
        <ApoeChoice />
        <div className="flex flex-wrap items-center gap-2">
          <NextStepButton />
          <OpenDna type={type} />
          <button type="button" className={SECONDARY_PILL_CLS} onClick={() => { resultAction(type, 'another'); reset() }}>Import another file</button>
        </div>
      </div>
    )
  } else if (phase.kind === 'watching') {
    body = (
      <ImportProgress
        title={kind === 'array' ? 'Importing raw data' : 'Importing whole genome'}
        status={jobsError ? 'Upload received; could not refresh live status.' : 'Starting import…'}
        note={<>You can leave this page. The import keeps running.<EmailNotice className="mt-1" /></>}
        onCancel={jobsError ? () => void refetchJobs() : undefined}
        cancelLabel={jobsError ? 'Retry status' : undefined}
      />
    )
  } else if (phase.kind === 'duplicate') {
    const row = (source?.sources ?? []).find(s => s.job_id === phase.jobId)
    const job = (jobs ?? []).find(j => j.id === phase.jobId)
    const label = row ? arrayLabel(row) : kind === 'genome' ? 'Whole genome' : null
    const when = row?.imported_at ?? job?.completed_at ?? job?.created_at ?? null
    body = (
      <div>
        <p className="text-[10px] uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500">Already imported</p>
        {(label || when) && (
          <p className="mt-1 text-sm text-neutral-700 dark:text-neutral-200 tabular-nums">
            {[label, when ? formatDay(when, DAY_OPTS) : null].filter(Boolean).join(' · ')}
          </p>
        )}
        <div className="mt-3 flex flex-wrap gap-2"><OpenDna type={type} />{another}</div>
      </div>
    )
  } else if (phase.kind === 'error') {
    body = <NotImported text={phase.text}>{another}</NotImported>
  } else {
    body = (
      <div className="space-y-3">
        <DropTarget onFiles={choose} accept={GENOME_ACCEPT[kind]}
          title="Drop a file here, or choose a file" hint={kind === 'array' ? ARRAY_HELP : GENOME_HELP} />
        {showWgsRec && (
          <GenomeComputerRecommendation bordered />
        )}
      </div>
    )
  }

  return (
    <div className="space-y-4">
      {body}
      {kind === 'genome' && details && (<><QcDetails /><DepthDetails /></>)}
    </div>
  )
}

function JobProgress({ job, kind }: { job: UploadJob; kind: GenomeRowKind }) {
  return (
    <ImportProgress
      title={kind === 'array' ? 'Importing raw data' : 'Importing whole genome'}
      status={statusLine(job)}
      current={job.progress_current}
      total={job.progress_total}
      note={<>You can leave this page. The import keeps running.<EmailNotice className="mt-1" /></>}
    />
  )
}

function GenomeResult({ qc }: { qc: QcReport | undefined }) {
  const n = qc?.n_variants
  return (
    <div>
      <p className="text-sm font-semibold text-neutral-900 dark:text-white tabular-nums">
        Whole genome{n != null ? ` · ${n.toLocaleString('en-US')} variants` : ''}
      </p>
      {qc && qc.status !== 'none' && (
        <CoverageLabel tone={qc.status === 'fail' ? 'ink' : 'muted'} className="mt-0.5">QC {qc.status}</CoverageLabel>
      )}
      {qc && <QcFailureBox failures={qc.failures} />}
    </div>
  )
}
