import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { useBloodTestSummary } from '../hooks/useBloodTests'
import { useGenomeSource } from '../hooks/useGenomeSource'
import { useWorkoutSummary } from '../hooks/useWorkouts'
import { useImagingSummary } from '../hooks/useImaging'
import { useOuraAuthStatus, useOuraSync, useOuraSyncStatus } from '../hooks/useOura'
import { useWithingsAuthStatus, useWithingsSync, useWithingsSyncStatus } from '../hooks/useWithings'
import { useRenphoStatus } from '../hooks/useRenpho'
import { usePelotonAuthStatus } from '../hooks/usePeloton'
import { useAppleHealthStatus } from '../hooks/useAppleHealth'
import { answersOf, useOnboarding } from '../lib/onboarding'
import { IS_NATIVE } from '../lib/config'
import { isAppleHealthConnected } from '../lib/healthVitals'
import { formatDay } from '../lib/datetime'
import {
  detectFile, formatSize, isAmbiguousRadiologyPdf, ROW_OF_TYPE, TYPE_OF_ROW, ROW_NOUN, UNKNOWN_FILE_TEXT,
  ENABLED_ROWS, rowOrder, type Detected, type RowKey,
} from '../lib/importDetect'
import { entryOf, fileChosen, hubViewed, importCanceled, importConfirmed } from '../lib/importEvents'
import { useUploadsOptional } from '../contexts/UploadContext'
import { DOMAIN_LABEL, type ImportDomain } from '../lib/importsApi'
import { ConnectNotice } from '../components/devices/ConnectNotice'
import { ACTION_PILL_CLS, togglePillCls } from '../components/common/controls'
import { SECONDARY_PILL_CLS } from '../components/common/EmptyState'
import { DropTarget, ChooseFile } from '../components/import/DropTarget'
import { LabImport } from '../components/import/LabImport'
import { GenomeImport, arrayLabel } from '../components/import/GenomeImport'
import { StrongImport } from '../components/import/StrongImport'
import { RenphoCsvImport } from '../components/import/RenphoCsvImport'
import { Connections } from '../components/import/Connections'
import { ImportHistory, useImportHistory } from '../components/import/ImportHistory'
import { RunningDot } from '../components/import/ImportProgress'
import { FoodImport } from '../components/import/FoodImport'
import { useFoodImports } from '../hooks/useFoodImport'
import { useUploadJobs, isRunning, statusLine, type UploadJob } from '../hooks/useUploadJobs'
import { DAY_OPTS } from '../components/import/LabResult'
import type { Incoming } from '../components/import/rows'

/**
 * Add data (HUD-78 / HUD-513 / HUD-516): streamlined Imports v2 hub.
 *
 * Universal multi-file dropzone auto-starts safe additive uploads (including
 * multi-PDF lab batches, food exports, Strong CSV, DICOM zips, and read depth)
 * directly through `UploadProvider` so progress lives in the Global Activity
 * Tray and survives navigation. Prompts only for destructive replacements,
 * ambiguous radiology PDFs, row mismatches, or pairing dropped DICOM zip + PDF.
 */

type FileRow = Exclude<RowKey, 'imaging'>

const ROWS: Record<RowKey, { title: string; help: string; domains: ImportDomain[] }> = {
  lab: { title: 'Lab report', help: 'PDF from Quest, Labcorp, Function Health, MyChart, the NHS or a private lab.', domains: ['lab'] },
  nutrition: { title: 'Food log export', help: 'MyFitnessPal, Cronometer or MacroFactor.', domains: ['food'] },
  array: { title: '23andMe or AncestryDNA', help: 'Raw-data download, .zip or .txt.', domains: ['array'] },
  genome: { title: 'Whole genome', help: 'VCF, .genome bundle, or read depth (.bed.gz / .tsv).', domains: ['genome', 'depth'] },
  workouts: { title: 'Strong workouts', help: 'CSV export from the Strong app.', domains: ['workouts'] },
  imaging: { title: 'Imaging', help: 'CT, MRI or X-ray: DICOM zip, radiology report PDF, or both together.', domains: ['imaging'] },
}

const LEGACY_TAB: Record<string, RowKey> = { blood: 'lab', workouts: 'workouts' }

const FORMATS = 'Lab PDFs · 23andMe · AncestryDNA · VCF · .genome · Read depth · Food exports · Strong CSV · Imaging DICOM/PDF'

const ACCEPT_ALL = '.pdf,.txt,.zip,.gz,.vcf,.genome,.tar,.tgz,.csv,.xlsx,.tsv,.bed,.depth,application/pdf,text/plain,text/csv,application/zip,application/gzip'

type PendingPrompt =
  | {
      kind: 'single'
      at: RowKey | 'hub'
      file: File
      detected: Detected
      target: RowKey
      domain: ImportDomain
      mismatch: string | null
      line: string | null
      replaces: boolean
    }
  | {
      kind: 'ambiguous_pdf'
      at: RowKey | 'hub'
      file: File
    }
  | {
      kind: 'pair_imaging'
      at: RowKey | 'hub'
      dicomFile: File
      pdfFile: File
    }

interface Notice { at: RowKey | 'hub'; text: string }

const MICRO = 'text-[10px] uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500'

function domainFor(detected: Detected, target: RowKey): ImportDomain {
  if (detected.type === 'read_depth') return 'depth'
  if (detected.type === 'imaging_dicom' || target === 'imaging') return 'imaging'
  if (target === 'lab') return 'lab'
  if (target === 'nutrition') return 'food'
  if (target === 'array') return 'array'
  if (target === 'workouts') return 'workouts'
  return 'genome'
}

function ImagingInlineRow({
  onDispatch,
}: {
  onDispatch: (dicom: File | null, pdf: File | null, studyType: string) => void
}) {
  const [studyType, setStudyType] = useState<string>('')
  const [dicom, setDicom] = useState<File | null>(null)
  const [pdf, setPdf] = useState<File | null>(null)

  const canSend = Boolean(dicom || pdf)
  const send = () => {
    if (!canSend) return
    onDispatch(dicom, pdf, studyType)
    setDicom(null)
    setPdf(null)
  }

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center gap-1.5">
        {([
          ['', 'Auto-detect'],
          ['ct', 'CT'],
          ['mri', 'MRI'],
          ['xray', 'X-Ray'],
        ] as const).map(([val, label]) => (
          <button
            key={val || 'auto'}
            type="button"
            onClick={() => setStudyType(val)}
            className={togglePillCls(studyType === val)}
          >
            {label}
          </button>
        ))}
      </div>
      <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
        <div className="rounded-xl border border-neutral-200 dark:border-neutral-800 p-3 space-y-2">
          <p className={MICRO}>DICOM archive (.zip)</p>
          {dicom ? (
            <div className="flex items-center justify-between gap-2 text-xs">
              <span className="truncate text-neutral-900 dark:text-white">{dicom.name}</span>
              <button type="button" onClick={() => setDicom(null)} className="text-neutral-400 hover:text-neutral-900 dark:hover:text-white shrink-0">
                Remove
              </button>
            </div>
          ) : (
            <ChooseFile accept=".zip,application/zip" label="Choose DICOM zip" onFiles={(f) => setDicom(f[0] ?? null)} />
          )}
        </div>
        <div className="rounded-xl border border-neutral-200 dark:border-neutral-800 p-3 space-y-2">
          <p className={MICRO}>Radiology report (.pdf)</p>
          {pdf ? (
            <div className="flex items-center justify-between gap-2 text-xs">
              <span className="truncate text-neutral-900 dark:text-white">{pdf.name}</span>
              <button type="button" onClick={() => setPdf(null)} className="text-neutral-400 hover:text-neutral-900 dark:hover:text-white shrink-0">
                Remove
              </button>
            </div>
          ) : (
            <ChooseFile accept=".pdf,application/pdf" label="Choose report PDF" onFiles={(f) => setPdf(f[0] ?? null)} />
          )}
        </div>
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <button type="button" disabled={!canSend} onClick={send} className={ACTION_PILL_CLS}>
          {dicom && pdf ? 'Import paired study' : 'Import study'}
        </button>
        <Link to="/imaging" className={SECONDARY_PILL_CLS}>Open Imaging</Link>
      </div>
    </div>
  )
}

export function AddData() {
  const [params, setParams] = useSearchParams()
  const uploads = useUploadsOptional()
  const onboarding = useOnboarding()
  const labs = useBloodTestSummary()
  const genome = useGenomeSource()
  const workouts = useWorkoutSummary()
  const imaging = useImagingSummary()
  const ouraAuth = useOuraAuthStatus()
  const withingsAuth = useWithingsAuthStatus()
  const renphoAuth = useRenphoStatus()
  const pelotonAuth = usePelotonAuthStatus()
  const appleStatus = useAppleHealthStatus()
  const ouraSync = useOuraSyncStatus()
  const withingsSync = useWithingsSyncStatus()
  const ouraSyncNow = useOuraSync()
  const withingsSyncNow = useWithingsSync()

  const order = useMemo(() => rowOrder(answersOf(onboarding.data)), [onboarding.data])

  // ?type / legacy ?tab / from=, read once and tidied out of the URL.
  const initial = useRef<{ type: RowKey | null; entry: ReturnType<typeof entryOf> } | null>(null)
  if (initial.current === null) {
    const t = params.get('type') as RowKey | null
    const tab = params.get('tab')
    const type = t && ENABLED_ROWS.has(t) ? t : tab && LEGACY_TAB[tab] ? LEGACY_TAB[tab] : null
    initial.current = { type, entry: entryOf(params.get('from')) }
  }
  useEffect(() => {
    if (!params.has('from') && !params.has('tab')) return
    const next = new URLSearchParams(params)
    next.delete('from')
    next.delete('tab')
    if (initial.current?.type) next.set('type', initial.current.type)
    setParams(next, { replace: true })
  }, [params, setParams])

  const [open, setOpen] = useState<Set<RowKey>>(() => new Set(initial.current?.type ? [initial.current.type] : []))
  const [renphoCsvOpen, setRenphoCsvOpen] = useState(() => params.get('import') === 'renpho')
  const renphoCsvRef = useRef<HTMLDivElement | null>(null)
  useEffect(() => {
    if (params.get('import') !== 'renpho') return
    setRenphoCsvOpen(true)
    const frame = requestAnimationFrame(() => renphoCsvRef.current?.scrollIntoView({ block: 'start' }))
    return () => cancelAnimationFrame(frame)
  }, [params])
  const [pending, setPending] = useState<PendingPrompt | null>(null)
  const [notice, setNotice] = useState<Notice | null>(null)
  const [incoming, setIncoming] = useState<Partial<Record<FileRow, Incoming>>>({})
  const [strongReplace, setStrongReplace] = useState(false)
  const [pageDrag, setPageDrag] = useState(false)
  const seq = useRef(0)
  const [opened, setOpened] = useState<Set<RowKey>>(new Set())
  useEffect(() => {
    setOpened(prev => { let changed = false; const n = new Set(prev); open.forEach(k => { if (!n.has(k)) { n.add(k); changed = true } }); return changed ? n : prev })
  }, [open])
  const rowRefs = useRef<Partial<Record<RowKey, HTMLDivElement | null>>>({})

  // What each row holds, for its second line and the page's state line.
  const lab = labs.data?.total_reports ? labs.data : null
  const sources = genome.data?.sources ?? []
  const arrayRow = sources.find(s => s.kind === 'array' && !s.superseded_at) ?? null
  const wgsRow = sources.find(s => s.kind !== 'array' && s.is_primary) ?? null
  const strongCount = workouts.data?.strong_workouts ?? 0
  const imagingCount = imaging.data?.total_studies ?? 0
  const foodImports = useFoodImports()
  const uploadJobs = useUploadJobs()
  const runningByRow = useMemo(() => {
    const out: Partial<Record<RowKey, UploadJob>> = {}
    const list = Array.isArray(uploadJobs.data) ? uploadJobs.data : []
    for (const j of list) {
      if (!isRunning(j)) continue
      const row: RowKey | null = j.job_type === 'array' ? 'array'
        : (j.job_type === 'genome' || j.job_type === 'vcf') ? 'genome'
        : null
      if (row && !out[row]) out[row] = j
    }
    return out
  }, [uploadJobs.data])

  const lastFood = foodImports.data?.imports?.[0] ?? null
  const stateLine: Partial<Record<RowKey, string>> = {
    ...(lab ? { lab: `${lab.total_reports} ${lab.total_reports === 1 ? 'report' : 'reports'} · latest ${formatDay(lab.last_test, DAY_OPTS)}` } : {}),
    ...(lastFood ? { nutrition: [lastFood.vendor_label, lastFood.date_from && lastFood.date_to
      ? `${formatDay(lastFood.date_from, DAY_OPTS)} – ${formatDay(lastFood.date_to, DAY_OPTS)}` : null].filter(Boolean).join(' · ') } : {}),
    ...(arrayRow ? { array: [arrayLabel(arrayRow), arrayRow.imported_at ? formatDay(arrayRow.imported_at, DAY_OPTS) : null].filter(Boolean).join(' · ') } : {}),
    ...(wgsRow ? { genome: ['Whole genome', wgsRow.imported_at ? formatDay(wgsRow.imported_at, DAY_OPTS) : null].filter(Boolean).join(' · ') } : {}),
    ...(strongCount > 0 ? { workouts: `${strongCount.toLocaleString('en-US')} ${strongCount === 1 ? 'workout' : 'workouts'}` } : {}),
    ...(imagingCount > 0 ? { imaging: `${imagingCount.toLocaleString('en-US')} ${imagingCount === 1 ? 'study' : 'studies'}` } : {}),
  }
  const filled = Object.keys(stateLine).length
  const [appleHealth, setAppleHealth] = useState(false)
  useEffect(() => {
    if (!IS_NATIVE) return
    void isAppleHealthConnected().then(setAppleHealth).catch(() => setAppleHealth(false))
  }, [])
  const appleConnected = Boolean((appleStatus.data?.connected && (!IS_NATIVE || appleHealth)) || (IS_NATIVE && appleHealth))
  const connected =
    (ouraAuth.data?.connected ? 1 : 0) +
    (withingsAuth.data?.connected ? 1 : 0) +
    (renphoAuth.data?.connected ? 1 : 0) +
    (pelotonAuth.data?.connected ? 1 : 0) +
    (appleConnected ? 1 : 0)
  const history = useImportHistory()
  const lastImport = history.entries.filter(e => e.when?.startsWith('Imported')).map(e => e.sortKey).sort().pop() ?? null
  const loaded = !labs.isLoading && !genome.isLoading && !workouts.isLoading && !onboarding.isLoading && !history.loading
  const hasAny = filled > 0 || history.entries.length > 0

  const viewed = useRef(false)
  useEffect(() => {
    if (viewed.current || !loaded) return
    viewed.current = true
    const t = initial.current?.type
    hubViewed(initial.current!.entry, t ? (t === 'imaging' ? 'imaging' : TYPE_OF_ROW[t]) : 'none', hasAny)
  }, [loaded, hasAny])

  /** What importing into `row` would replace or say first. */
  const replacing = useCallback((row: RowKey, detectedType?: Detected['type']): { line: string | null; replaces: boolean } => {
    if (detectedType === 'read_depth') {
      return { line: null, replaces: false }
    }
    if (row === 'genome' && (wgsRow || arrayRow || genome.data?.primary)) {
      return { line: 'Replaces your current genome.', replaces: true }
    }
    if (row === 'array') {
      if (genome.hasWgs) return { line: 'Stored for comparison. Your whole genome stays primary.', replaces: false }
      if (arrayRow) {
        const when = arrayRow.imported_at ? ` imported ${formatDay(arrayRow.imported_at, DAY_OPTS)}` : ''
        return { line: `Replaces the ${arrayLabel(arrayRow)} file${when}.`, replaces: true }
      }
    }
    if (row === 'workouts' && strongReplace && strongCount > 0) {
      return { line: `Deletes your ${strongCount.toLocaleString('en-US')} Strong workouts first.`, replaces: true }
    }
    return { line: null, replaces: false }
  }, [wgsRow, arrayRow, genome.data?.primary, genome.hasWgs, strongReplace, strongCount])

  const openRow = (row: RowKey) => setOpen(s => new Set(s).add(row))

  /** Enqueue one upload through the app-level UploadProvider (falls back to inline row if absent). */
  const dispatchV2 = useCallback((
    file: File,
    domain: ImportDomain,
    opts?: { options?: Record<string, unknown>; secondaryFile?: File; fallbackRow?: FileRow; detected?: Detected },
  ) => {
    if (uploads) {
      void uploads.startUpload({
        file,
        domain,
        options: opts?.options,
        secondaryFile: opts?.secondaryFile,
      })
      return
    }
    if (opts?.fallbackRow && opts.detected) {
      openRow(opts.fallbackRow)
      setIncoming(m => ({ ...m, [opts.fallbackRow!]: { id: ++seq.current, file, detected: opts.detected!, replace: Boolean(opts.options?.replace) } }))
    }
  }, [uploads])

  /** Every file drop or pick — supports multi-file batches, pairing DICOM+PDF, and smart confirmation. */
  const intake = async (files: File[], method: 'drop' | 'picker', surface: 'hub' | 'row', row?: RowKey) => {
    const at: RowKey | 'hub' = row ?? 'hub'
    setNotice(null)
    setPending(null)
    if (!files.length) return

    const detectedList = await Promise.all(files.map(async file => ({ file, detected: await detectFile(file) })))

    // Multi-file drop handling
    if (detectedList.length > 1) {
      // Special case: exactly 1 DICOM zip + 1 PDF -> offer to pair as one imaging study!
      if (detectedList.length === 2) {
        const dicomItem = detectedList.find(x => x.detected.type === 'imaging_dicom' || x.file.name.toLowerCase().endsWith('.zip'))
        const pdfItem = detectedList.find(x => x.detected.type === 'lab_pdf' || x.file.name.toLowerCase().endsWith('.pdf'))
        if (dicomItem && pdfItem && dicomItem !== pdfItem && (dicomItem.detected.type === 'imaging_dicom' || row === 'imaging')) {
          setPending({ kind: 'pair_imaging', at, dicomFile: dicomItem.file, pdfFile: pdfItem.file })
          return
        }
      }

      // Safe additive batch (e.g. multiple lab PDFs, multiple food exports, multiple imaging files)
      const unknownFiles: File[] = []
      const safeBatch: { file: File; detected: Detected; domain: ImportDomain; target: RowKey }[] = []
      let needsSinglePrompt = false

      for (const { file, detected } of detectedList) {
        if (detected.type === 'unknown') {
          unknownFiles.push(file)
          continue
        }
        const target = ROW_OF_TYPE[detected.type]
        const { replaces } = replacing(target, detected.type)
        if (replaces) {
          needsSinglePrompt = true
          break
        }
        const effectiveDomain = (surface === 'hub' && detected.type === 'lab_pdf' && isAmbiguousRadiologyPdf(file.name))
          ? 'imaging'
          : domainFor(detected, target)
        safeBatch.push({ file, detected, domain: effectiveDomain, target })
      }

      if (needsSinglePrompt) {
        setNotice({ at, text: 'Files that replace existing data must be imported one at a time.' })
        return
      }
      if (!safeBatch.length) {
        setNotice({ at, text: UNKNOWN_FILE_TEXT })
        return
      }
      for (const item of safeBatch) {
        fileChosen(item.detected.type, method, surface, true)
        dispatchV2(item.file, item.domain, {
          options: item.domain === 'workouts' && strongReplace ? { clear_existing: true } : undefined,
        })
      }
      if (unknownFiles.length > 0) {
        setNotice({
          at,
          text: `Queued ${safeBatch.length} ${safeBatch.length === 1 ? 'file' : 'files'}; skipped ${unknownFiles.length} unsupported ${unknownFiles.length === 1 ? 'file' : 'files'}.`,
        })
      }
      return
    }

    // Single-file handling
    const { file, detected } = detectedList[0]
    const known = detected.type !== 'unknown'
    const matched = row
      ? (!known || ROW_OF_TYPE[detected.type as Exclude<Detected['type'], 'unknown'>] === row || (row === 'imaging' && detected.type === 'lab_pdf'))
      : known
    fileChosen(detected.type, method, surface, row ? matched : known)

    if (!row && !known) {
      setNotice({ at, text: UNKNOWN_FILE_TEXT })
      return
    }

    const target: RowKey = row && matched
      ? row
      : known
        ? ROW_OF_TYPE[detected.type as Exclude<Detected['type'], 'unknown'>]
        : (row ?? 'lab')

    if (!ENABLED_ROWS.has(target)) {
      setNotice({ at, text: UNKNOWN_FILE_TEXT })
      return
    }

    // Ambiguous radiology PDF dropped on the universal hub -> ask Lab vs Imaging.
    if (surface === 'hub' && detected.type === 'lab_pdf' && isAmbiguousRadiologyPdf(file.name)) {
      setPending({ kind: 'ambiguous_pdf', at, file })
      return
    }

    const domain = domainFor(detected, target)
    const { line, replaces } = replacing(target, detected.type)
    const mismatch = row && !matched && row !== 'imaging'
      ? `This is ${detected.noun ?? 'a different kind of file'}, not ${ROW_NOUN[row as FileRow]}.`
      : null

    // Auto-start all safe additive uploads immediately (including multi-step food exports,
    // which pause server-side for review & confirm in the tray). Prompt ONLY for
    // destructive replacements or row mismatches.
    if (!replaces && !mismatch) {
      dispatchV2(file, domain, {
        options: domain === 'workouts' && strongReplace ? { clear_existing: true } : undefined,
        fallbackRow: target !== 'imaging' ? target : undefined,
        detected,
      })
      return
    }

    setPending({ kind: 'single', at, file, detected, target, domain, mismatch, line, replaces })
    if (row) openRow(row)
  }

  const confirmSingle = () => {
    if (!pending || pending.kind !== 'single') return
    const evtType = pending.detected.type === 'unknown'
      ? (pending.target === 'imaging' ? 'imaging_dicom' : TYPE_OF_ROW[pending.target])
      : pending.detected.type
    importConfirmed(evtType, pending.replaces)
    dispatchV2(pending.file, pending.domain, {
      options: pending.domain === 'workouts' && strongReplace ? { clear_existing: true } : undefined,
      fallbackRow: pending.target !== 'imaging' ? pending.target : undefined,
      detected: pending.detected,
    })
    setPending(null)
  }

  const cancelPending = () => {
    if (pending?.kind === 'single') {
      const evtType = pending.detected.type === 'unknown'
        ? (pending.target === 'imaging' ? 'imaging_dicom' : TYPE_OF_ROW[pending.target])
        : pending.detected.type
      importCanceled(evtType, 'confirm')
    }
    setPending(null)
  }

  // A file dropped anywhere on the page goes to the hub; one dropped on a target stops there.
  const intakeRef = useRef(intake)
  intakeRef.current = intake
  useEffect(() => {
    let clear: ReturnType<typeof setTimeout> | undefined
    const isFiles = (e: DragEvent) => Array.from(e.dataTransfer?.types ?? []).includes('Files')
    const over = (e: DragEvent) => {
      if (!isFiles(e)) return
      e.preventDefault()
      setPageDrag(true)
      clearTimeout(clear)
      clear = setTimeout(() => setPageDrag(false), 150)
    }
    const drop = (e: DragEvent) => {
      if (!isFiles(e)) return
      e.preventDefault()
      setPageDrag(false)
      const files = Array.from(e.dataTransfer?.files ?? [])
      if (files.length) void intakeRef.current(files, 'drop', 'hub')
    }
    window.addEventListener('dragover', over)
    window.addEventListener('drop', drop)
    return () => { window.removeEventListener('dragover', over); window.removeEventListener('drop', drop); clearTimeout(clear) }
  }, [])

  const confirmCard = (p: PendingPrompt) => {
    if (p.kind === 'ambiguous_pdf') {
      return (
        <div className="rounded-xl border border-neutral-200 dark:border-neutral-800 p-4 space-y-2.5">
          <p className={MICRO}>Choose report type</p>
          <p className="text-sm font-semibold text-neutral-900 dark:text-white">
            Is this a lab panel or an imaging radiology report?
          </p>
          <p className="text-[11px] text-neutral-500 dark:text-neutral-400 break-all">
            {p.file.name} · {formatSize(p.file.size)}
          </p>
          <div className="flex flex-wrap gap-2 pt-1">
            <button
              type="button"
              className={ACTION_PILL_CLS}
              onClick={() => { dispatchV2(p.file, 'imaging'); setPending(null) }}
            >
              Imaging report
            </button>
            <button
              type="button"
              className={SECONDARY_PILL_CLS}
              onClick={() => { dispatchV2(p.file, 'lab'); setPending(null) }}
            >
              Lab report
            </button>
            <button type="button" className={SECONDARY_PILL_CLS} onClick={cancelPending}>Cancel</button>
          </div>
        </div>
      )
    }

    if (p.kind === 'pair_imaging') {
      return (
        <div className="rounded-xl border border-neutral-200 dark:border-neutral-800 p-4 space-y-2.5">
          <p className={MICRO}>DICOM + PDF dropped together</p>
          <p className="text-sm font-semibold text-neutral-900 dark:text-white">
            Pair as one imaging study?
          </p>
          <p className="text-[11px] text-neutral-500 dark:text-neutral-400 break-all">
            {p.dicomFile.name} ({formatSize(p.dicomFile.size)}) + {p.pdfFile.name} ({formatSize(p.pdfFile.size)})
          </p>
          <div className="flex flex-wrap gap-2 pt-1">
            <button
              type="button"
              className={ACTION_PILL_CLS}
              onClick={() => {
                dispatchV2(p.dicomFile, 'imaging', { secondaryFile: p.pdfFile })
                setPending(null)
              }}
            >
              Import as paired study
            </button>
            <button
              type="button"
              className={SECONDARY_PILL_CLS}
              onClick={() => {
                dispatchV2(p.dicomFile, 'imaging')
                const pdfDomain: ImportDomain = (p.at === 'imaging' || isAmbiguousRadiologyPdf(p.pdfFile.name)) ? 'imaging' : 'lab'
                dispatchV2(p.pdfFile, pdfDomain)
                setPending(null)
              }}
            >
              Import separately
            </button>
            <button type="button" className={SECONDARY_PILL_CLS} onClick={cancelPending}>Cancel</button>
          </div>
        </div>
      )
    }

    const isGenome = p.target === 'genome' || p.target === 'array'
    return (
      <div className="rounded-xl border border-neutral-200 dark:border-neutral-800 p-4">
        <p className={MICRO}>Confirm import</p>
        {p.mismatch ? (
          <p className="mt-1 text-sm text-neutral-900 dark:text-white">{p.mismatch}</p>
        ) : (
          <p className="mt-1 text-sm font-semibold text-neutral-900 dark:text-white tabular-nums">
            {[p.detected.label ?? DOMAIN_LABEL[p.domain], formatSize(p.file.size)].join(' · ')}
          </p>
        )}
        <p className="mt-0.5 text-[11px] text-neutral-500 dark:text-neutral-400 break-all">{p.file.name}</p>
        {p.line && <p className="mt-2 text-xs text-neutral-700 dark:text-neutral-200">{p.line}</p>}
        {IS_NATIVE && isGenome && (
          <p className="mt-1 text-xs text-neutral-700 dark:text-neutral-200">Keep this screen open until the upload finishes.</p>
        )}
        <div className="mt-3 flex flex-wrap gap-2">
          <button type="button" className={ACTION_PILL_CLS} onClick={confirmSingle}>
            {p.mismatch ? `Import as ${p.detected.label ?? ROWS[p.target].title}`
              : p.target === 'workouts' && p.replaces ? 'Replace and import'
              : p.replaces ? 'Replace and import' : 'Import'}
          </button>
          <ChooseFile accept={IS_NATIVE ? undefined : ACCEPT_ALL}
            onFiles={(f, m) => { cancelPending(); void intake(f, m, p.at === 'hub' ? 'hub' : 'row', p.at === 'hub' ? undefined : p.at) }} />
          <button type="button" className={SECONDARY_PILL_CLS} onClick={cancelPending}>Cancel</button>
        </div>
      </div>
    )
  }

  const noticeLine = (at: RowKey | 'hub') => notice?.at === at
    ? <p role="alert" className="mt-3 text-sm text-neutral-700 dark:text-neutral-200">{notice.text}</p> : null

  const rowBody = (key: RowKey): ReactNode => {
    const onFiles = (files: File[], method: 'drop' | 'picker') => void intake(files, method, 'row', key)
    switch (key) {
      case 'lab': return <LabImport incoming={incoming.lab} onFiles={onFiles} compact />
      case 'nutrition': return <FoodImport incoming={incoming.nutrition} onFiles={onFiles} />
      case 'array': return <GenomeImport kind="array" incoming={incoming.array} onFiles={onFiles} />
      case 'genome': return <GenomeImport kind="genome" incoming={incoming.genome} onFiles={onFiles} />
      case 'workouts': return <StrongImport incoming={incoming.workouts} onFiles={onFiles} replace={strongReplace} onReplace={setStrongReplace} />
      case 'imaging': return (
        <ImagingInlineRow
          onDispatch={(dicom, pdf, studyType) => {
            const opts = studyType ? { study_type: studyType } : undefined
            if (dicom && pdf) dispatchV2(dicom, 'imaging', { secondaryFile: pdf, options: opts })
            else if (dicom) dispatchV2(dicom, 'imaging', { options: opts })
            else if (pdf) dispatchV2(pdf, 'imaging', { options: opts })
          }}
        />
      )
      default: return null
    }
  }

  return (
    <div className="max-w-3xl mx-auto space-y-6">
      <ConnectNotice device="oura" sync={ouraSync.data} onSyncNow={() => ouraSyncNow.mutate(undefined)} />
      <ConnectNotice device="withings" sync={withingsSync.data} onSyncNow={() => withingsSyncNow.mutate(undefined)} />

      <div className="flex items-baseline justify-between gap-x-4 gap-y-1 flex-wrap">
        <h1 className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white">Add data</h1>
        {loaded && (
          <span className={`${MICRO} tabular-nums`}>
            {filled + connected === 0 ? 'No imports yet'
              : [`${filled + connected} ${filled + connected === 1 ? 'source' : 'sources'}`,
                lastImport ? `last import ${formatDay(lastImport, DAY_OPTS)}` : null].filter(Boolean).join(' · ')}
          </span>
        )}
      </div>

      <section className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-4">
        {pending?.at === 'hub' ? confirmCard(pending) : (
          <DropTarget layout="row" pill="Choose files" title="Drop files here, or" hint={FORMATS}
            accept={ACCEPT_ALL} multiple forceOver={pageDrag}
            onFiles={(files, method) => void intake(files, method, 'hub')} />
        )}
        {noticeLine('hub')}
      </section>

      <section className="space-y-2">
        <h2 className={MICRO}>Sources</h2>
        <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 divide-y divide-neutral-100 dark:divide-neutral-900">
          {order.map(key => {
            const r = ROWS[key]
            const isOpen = open.has(key)
            const v2Active = uploads?.activeForDomain(r.domains)
            const runningJob = runningByRow[key]
            const hasV2Running = Boolean(v2Active && v2Active.total > 0)
            const firstV2Client = v2Active?.client[0]
            const firstV2Server = v2Active?.server[0]
            const v2Line = firstV2Client
              ? `Uploading · ${firstV2Client.percent}%`
              : firstV2Server
                ? [
                    firstV2Server.status === 'awaiting_confirmation' ? 'Review & confirm' : 'Importing',
                    firstV2Server.stages.find(s => s.status === 'running')?.detail || firstV2Server.status_line,
                  ].filter(Boolean).join(' · ')
                : null
            const legacyLine = runningJob ? ['Importing', statusLine(runningJob)].filter(Boolean).join(' · ') : null
            const activeIndicator = hasV2Running || Boolean(runningJob && !isOpen)
            const line = v2Line ?? legacyLine ?? stateLine[key] ?? r.help

            return (
              <div key={key} ref={el => { rowRefs.current[key] = el }} id={`add-${key}`}>
                <div className="px-4 py-3.5 flex items-center justify-between gap-3 min-h-[52px]">
                  <button type="button" aria-expanded={isOpen}
                    onClick={() => setOpen(s => { const n = new Set(s); if (n.has(key)) n.delete(key); else n.add(key); return n })}
                    className="flex-1 min-w-0 text-left">
                    <div className="flex items-center gap-2 text-sm font-semibold text-neutral-900 dark:text-white">
                      {activeIndicator && <RunningDot />}
                      <span>{r.title}</span>
                    </div>
                    <div className="mt-0.5 text-xs text-neutral-500 dark:text-neutral-400 tabular-nums truncate">{line}</div>
                  </button>
                  <div className="flex items-center gap-2 shrink-0">
                    {firstV2Server?.status === 'awaiting_confirmation' && uploads && (
                      <button type="button" onClick={() => uploads.openFoodReview(firstV2Server.id)} className={ACTION_PILL_CLS}>
                        Review
                      </button>
                    )}
                    {hasV2Running && firstV2Server?.status !== 'awaiting_confirmation' && uploads && (
                      <button type="button" onClick={() => uploads.openTray(firstV2Server?.id ?? firstV2Client?.id)} className={SECONDARY_PILL_CLS}>
                        Progress
                      </button>
                    )}
                    <button type="button" aria-expanded={isOpen}
                      onClick={() => setOpen(s => { const n = new Set(s); if (n.has(key)) n.delete(key); else n.add(key); return n })}
                      className={`${SECONDARY_PILL_CLS} hidden sm:inline-block`}>
                      {isOpen ? 'Close' : 'Options'}
                    </button>
                    <button type="button" aria-label={isOpen ? `Close ${r.title}` : `Open ${r.title}`}
                      onClick={() => setOpen(s => { const n = new Set(s); if (n.has(key)) n.delete(key); else n.add(key); return n })}
                      className={`sm:hidden w-8 h-8 flex items-center justify-center text-neutral-400 transition-transform ${isOpen ? 'rotate-90' : ''}`}>
                      ›
                    </button>
                  </div>
                </div>
                {(isOpen || opened.has(key)) && (
                  <div className={isOpen ? 'px-4 pb-4' : 'hidden'}>
                    {pending?.at === key && confirmCard(pending)}
                    {noticeLine(key)}
                    <div className={pending?.at === key ? 'hidden' : ''}>{rowBody(key)}</div>
                  </div>
                )}
              </div>
            )
          })}
          <div id="add-renpho-csv" ref={renphoCsvRef} className="scroll-mt-24">
            <div className="px-4 py-3.5 flex items-center justify-between gap-3 min-h-[52px]">
              <button
                type="button"
                aria-expanded={renphoCsvOpen}
                onClick={() => setRenphoCsvOpen((v) => !v)}
                className="flex-1 min-w-0 text-left"
              >
                <div className="text-sm font-semibold text-neutral-900 dark:text-white">
                  RENPHO scale export
                </div>
                <div className="mt-0.5 text-xs text-neutral-500 dark:text-neutral-400 truncate">
                  CSV history exported from RENPHO Health.
                </div>
              </button>
              <div className="flex items-center gap-2 shrink-0">
                <button
                  type="button"
                  aria-expanded={renphoCsvOpen}
                  onClick={() => setRenphoCsvOpen((v) => !v)}
                  className={`${SECONDARY_PILL_CLS} hidden sm:inline-block`}
                >
                  {renphoCsvOpen ? 'Close' : 'Options'}
                </button>
                <button
                  type="button"
                  aria-label={renphoCsvOpen ? 'Close RENPHO scale export' : 'Open RENPHO scale export'}
                  onClick={() => setRenphoCsvOpen((v) => !v)}
                  className={`sm:hidden w-8 h-8 flex items-center justify-center text-neutral-400 transition-transform ${renphoCsvOpen ? 'rotate-90' : ''}`}
                >
                  ›
                </button>
              </div>
            </div>
            {renphoCsvOpen && (
              <div className="px-4 pb-4">
                <RenphoCsvImport />
              </div>
            )}
          </div>
          <div id="add-body-comp-scans" className="px-4 py-3.5 flex items-center justify-between gap-3 min-h-[52px]">
            <div className="min-w-0">
              <div className="text-sm font-semibold text-neutral-900 dark:text-white">
                Body composition scans
              </div>
              <div className="mt-0.5 text-xs text-neutral-500 dark:text-neutral-400 truncate">
                InBody result sheet (PDF or photo) or DEXA report PDF.
              </div>
            </div>
            <Link to="/scales#scans" className={`${SECONDARY_PILL_CLS} shrink-0`}>
              Upload
            </Link>
          </div>
        </div>
      </section>

      <Connections />

      <ImportHistory entries={history.entries} />
    </div>
  )
}
