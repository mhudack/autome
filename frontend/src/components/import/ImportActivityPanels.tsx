import { useEffect, useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import { useUploadsOptional, type ClientUploadItem } from '../../contexts/UploadContext'
import {
  DOMAIN_LABEL,
  DOMAIN_ROUTE,
  isImportActive,
  type FoodPreviewSummary,
  type ImportJob,
  type ImportStage,
} from '../../lib/importsApi'
import { formatSize } from '../../lib/importDetect'
import { ACTION_PILL_CLS, togglePillCls } from '../common/controls'
import { SECONDARY_PILL_CLS } from '../common/EmptyState'
import { ModalDialog } from '../common/ModalDialog'
import { RunningDot, StateWord } from './ImportProgress'

const MICRO = 'text-[10px] uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500'
const KJ_PER_KCAL = 4.184
const ASK_UNIT_OVER_KCAL = 3500

function formatElapsed(isoStart: string | null, nowMs: number): string | null {
  if (!isoStart) return null
  const t = Date.parse(isoStart)
  if (Number.isNaN(t)) return null
  const secs = Math.max(0, Math.floor((nowMs - t) / 1000))
  if (secs < 60) return `${secs}s`
  const mins = Math.floor(secs / 60)
  const rem = secs % 60
  if (mins < 60) return `${mins}m ${rem}s`
  const hrs = Math.floor(mins / 60)
  return `${hrs}h ${mins % 60}m`
}

function StageGlyph({ status }: { status: ImportStage['status'] }) {
  if (status === 'completed') {
    return <span aria-hidden className="inline-block h-1.5 w-1.5 rounded-full bg-neutral-900 dark:bg-white shrink-0" />
  }
  if (status === 'running') {
    return <RunningDot />
  }
  if (status === 'failed') {
    return <span aria-hidden className="inline-block text-[10px] leading-none font-bold text-neutral-900 dark:text-white shrink-0">×</span>
  }
  if (status === 'skipped' || status === 'canceled') {
    return <span aria-hidden className="inline-block h-1.5 w-1.5 rounded-full bg-neutral-200 dark:bg-neutral-800 shrink-0" />
  }
  return <span aria-hidden className="inline-block h-1.5 w-1.5 rounded-full border border-neutral-300 dark:border-neutral-700 shrink-0" />
}

function ClientUploadCard({
  item,
  nowMs,
  onAbort,
  onDismiss,
}: {
  item: ClientUploadItem
  nowMs: number
  onAbort: () => void
  onDismiss: () => void
}) {
  const elapsed = formatElapsed(item.startedAt, nowMs)
  return (
    <div className="p-3.5 space-y-2">
      <div className="flex items-start justify-between gap-2">
        <div className="min-w-0">
          <div className="flex items-center gap-2">
            {item.status === 'uploading' && <RunningDot />}
            <span className={MICRO}>{DOMAIN_LABEL[item.domain]}</span>
            {elapsed && <span className={`${MICRO} tabular-nums`}>· {elapsed}</span>}
          </div>
          <p className="mt-0.5 text-xs font-medium text-neutral-900 dark:text-white truncate">
            {item.filename}
            {item.secondaryFilename ? ` + ${item.secondaryFilename}` : ''}
          </p>
        </div>
        {item.status === 'error' ? <StateWord state="failed" /> : (
          <span className="text-xs font-semibold tabular-nums text-neutral-900 dark:text-white shrink-0">
            {item.percent}%
          </span>
        )}
      </div>

      {item.status === 'uploading' ? (
        <>
          <progress
            className="import-progress-bar"
            max={100}
            value={item.percent}
            aria-label={`Uploading ${item.filename}`}
          />
          <div className="flex items-center justify-between gap-2 text-[11px] text-neutral-500 dark:text-neutral-400 tabular-nums">
            <span>Uploading · {formatSize(item.bytesSent)} of {formatSize(item.totalBytes)}</span>
            <button type="button" onClick={onAbort} className="underline decoration-dotted underline-offset-2 hover:text-neutral-900 dark:hover:text-white">
              Cancel
            </button>
          </div>
        </>
      ) : (
        <div className="space-y-2">
          <p role="alert" className="text-xs text-neutral-700 dark:text-neutral-300">{item.errorText}</p>
          <button type="button" onClick={onDismiss} className={SECONDARY_PILL_CLS}>Dismiss</button>
        </div>
      )}
    </div>
  )
}

function ServerJobCard({
  job,
  nowMs,
  expanded,
  onToggleExpand,
  onCancel,
  onRetry,
  onReviewFood,
  onNavigate,
}: {
  job: ImportJob
  nowMs: number
  expanded: boolean
  onToggleExpand: () => void
  onCancel: () => Promise<void> | void
  onRetry: () => Promise<void> | void
  onReviewFood: () => void
  onNavigate: () => void
}) {
  const [busy, setBusy] = useState(false)
  const [actionErr, setActionErr] = useState<string | null>(null)
  const active = isImportActive(job)
  const dest = DOMAIN_ROUTE[job.domain]
  const elapsed = active ? formatElapsed(job.started_at || job.created_at, nowMs) : null
  const activeStage = job.stages.find(s => s.status === 'running') ?? job.stages.find(s => s.key === job.current_stage)
  // Determinate progress comes from the currently running stage so stages without
  // row counts (qc, annotations, synthesis) render indeterminate rather than stuck at 100%.
  const hasDeterminate = active && activeStage != null && activeStage.total != null && activeStage.total > 0 && activeStage.current != null && activeStage.current >= 0
  const pct = hasDeterminate ? Math.min(100, Math.round(((activeStage!.current!) / (activeStage!.total!)) * 100)) : null
  const showEarlyOpenDna = (job.domain === 'genome' || job.domain === 'array') && Boolean(job.data_ready_at) && active

  const runAction = async (fn: () => Promise<void> | void) => {
    setBusy(true)
    setActionErr(null)
    try {
      await fn()
    } catch {
      setActionErr("Couldn't complete that action. Try again.")
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="p-3.5 space-y-2.5">
      <div className="flex items-start justify-between gap-2">
        <div className="min-w-0">
          <div className="flex items-center gap-2">
            {active && <RunningDot />}
            <span className={MICRO}>{DOMAIN_LABEL[job.domain]}</span>
            {elapsed && <span className={`${MICRO} tabular-nums`}>· {elapsed}</span>}
          </div>
          <p className="mt-0.5 text-xs font-medium text-neutral-900 dark:text-white truncate">
            {job.filename}
            {job.secondary_filename ? ` + ${job.secondary_filename}` : ''}
          </p>
        </div>
        {job.status === 'awaiting_confirmation' ? (
          <span className="text-[10px] font-semibold uppercase tracking-[0.14em] text-neutral-900 dark:text-white shrink-0">
            Review
          </span>
        ) : job.status === 'completed' ? (
          <StateWord state="imported" />
        ) : job.status === 'failed' ? (
          <StateWord state="failed" />
        ) : job.status === 'canceled' ? (
          <span className={`${MICRO} shrink-0`}>Canceled</span>
        ) : pct != null ? (
          <span className="text-xs font-semibold tabular-nums text-neutral-900 dark:text-white shrink-0">{pct}%</span>
        ) : (
          <StateWord state="running" />
        )}
      </div>

      {/* Current status line */}
      {(job.status_line || activeStage?.detail) && (
        <p className="text-xs text-neutral-600 dark:text-neutral-300 tabular-nums">
          {job.status === 'failed' ? job.status_line : (activeStage?.detail || job.status_line)}
        </p>
      )}

      {/* Native <progress> bar while queued/running (omits value when indeterminate) */}
      {(job.status === 'queued' || job.status === 'running') && (
        <progress
          className="import-progress-bar"
          max={100}
          value={pct ?? undefined}
          aria-label={`${DOMAIN_LABEL[job.domain]} progress`}
        />
      )}

      {/* Stage checklist (shown when expanded or active with stages) */}
      {job.stages.length > 0 && (expanded || active) && (
        <ol className="space-y-1 pt-0.5 border-t border-neutral-100 dark:border-neutral-900">
          {job.stages.map((st) => (
            <li key={st.key} className="flex items-center justify-between gap-2 text-[11px]">
              <span className="flex items-center gap-2 min-w-0">
                <StageGlyph status={st.status} />
                <span className={`truncate ${
                  st.status === 'running'
                    ? 'font-semibold text-neutral-900 dark:text-white'
                    : st.status === 'completed'
                      ? 'text-neutral-700 dark:text-neutral-300'
                      : st.status === 'failed'
                        ? 'font-semibold text-neutral-900 dark:text-white'
                        : 'text-neutral-400 dark:text-neutral-500'
                }`}>
                  {st.label}
                </span>
              </span>
              {st.status === 'skipped' && (
                <span className="text-[10px] text-neutral-400 dark:text-neutral-500 shrink-0">Skipped</span>
              )}
              {st.status === 'running' && st.total && st.total > 0 && st.current != null && (
                <span className="text-[10px] text-neutral-500 dark:text-neutral-400 tabular-nums shrink-0">
                  {st.current.toLocaleString('en-US')}/{st.total.toLocaleString('en-US')}
                </span>
              )}
            </li>
          ))}
        </ol>
      )}

      {/* Actions row */}
      <div className="flex flex-wrap items-center gap-2 pt-0.5">
        {job.status === 'awaiting_confirmation' && (
          <button type="button" onClick={onReviewFood} className={ACTION_PILL_CLS}>
            Review &amp; confirm
          </button>
        )}
        {showEarlyOpenDna && (
          <Link to="/dna" onClick={onNavigate} className={ACTION_PILL_CLS}>
            Open DNA
          </Link>
        )}
        {job.status === 'completed' && dest && (
          <Link to={dest.path} onClick={onNavigate} className={SECONDARY_PILL_CLS}>
            {dest.label}
          </Link>
        )}
        {job.status === 'failed' && job.can_retry && (
          <button type="button" disabled={busy} onClick={() => void runAction(onRetry)} className={ACTION_PILL_CLS}>
            {busy ? 'Retrying…' : 'Retry'}
          </button>
        )}
        {job.can_cancel && (
          <button type="button" disabled={busy} onClick={() => void runAction(onCancel)} className={SECONDARY_PILL_CLS}>
            {busy ? 'Canceling…' : 'Cancel'}
          </button>
        )}
        {!active && job.stages.length > 0 && (
          <button
            type="button"
            onClick={onToggleExpand}
            className="text-[10px] uppercase tracking-[0.14em] text-neutral-400 hover:text-neutral-900 dark:hover:text-white ml-auto"
          >
            {expanded ? 'Hide steps' : 'Steps'}
          </button>
        )}
      </div>
      {actionErr && <p role="alert" className="text-[11px] text-neutral-700 dark:text-neutral-200">{actionErr}</p>}
    </div>
  )
}

function FoodConfirmModal({
  job,
  onClose,
  onConfirm,
  onCancelJob,
}: {
  job: ImportJob
  onClose: () => void
  onConfirm: (payload: { choices: Record<string, 'skip' | 'alongside'>; energy_unit?: 'kcal' | 'kj' }) => Promise<void>
  onCancelJob: () => Promise<void>
}) {
  const p = (job.result_summary ?? {}) as FoodPreviewSummary
  const askUnit = p.energy_unit_source === 'default' && typeof p.median_day_kcal === 'number' && p.median_day_kcal > ASK_UNIT_OVER_KCAL
  const [unit, setUnit] = useState<'kcal' | 'kj' | null>(askUnit ? null : null)
  const [choices, setChoices] = useState<Record<string, 'skip' | 'alongside'>>({})
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState<string | null>(null)
  const conflicts = Array.isArray(p.conflicts) ? p.conflicts : []

  const submit = async () => {
    setBusy(true)
    setErr(null)
    try {
      const payload: { choices: Record<string, 'skip' | 'alongside'>; energy_unit?: 'kcal' | 'kj' } = {
        choices: Object.fromEntries(conflicts.map(c => [c.date, choices[c.date] ?? 'skip'])),
      }
      if (askUnit && unit) payload.energy_unit = unit
      await onConfirm(payload)
    } catch {
      setErr("Couldn't confirm this import. Try again.")
      setBusy(false)
    }
  }

  return (
    <ModalDialog onClose={onClose} mobileSheet ariaLabelledBy="food-confirm-title" className="sm:max-w-lg">
      <div className="bg-white dark:bg-black rounded-t-2xl sm:rounded-2xl border border-neutral-200 dark:border-neutral-800 p-5 space-y-4 max-h-[85dvh] overflow-y-auto">
        <div className="flex items-start justify-between gap-3">
          <div>
            <p className={MICRO}>Review food export</p>
            <h1 id="food-confirm-title" className="mt-1 text-base font-semibold text-neutral-900 dark:text-white">
              {p.vendor_label || 'Food log export'}
            </h1>
            <p className="mt-0.5 text-xs text-neutral-500 dark:text-neutral-400 tabular-nums">
              {[
                p.days != null ? `${p.days} ${p.days === 1 ? 'day' : 'days'}` : null,
                p.date_from && p.date_to ? `${p.date_from} – ${p.date_to}` : null,
                Array.isArray(p.granularity_label)
                  ? (p.granularity_label.length ? p.granularity_label.join(', ') : null)
                  : (p.granularity_label || null),
              ].filter(Boolean).join(' · ')}
            </p>
          </div>
          <button type="button" onClick={onClose} aria-label="Close" className={SECONDARY_PILL_CLS}>
            Close
          </button>
        </div>

        {askUnit && typeof p.median_day_kcal === 'number' && (
          <div className="rounded-xl border border-neutral-200 dark:border-neutral-800 p-3.5 space-y-2.5">
            <p className="text-xs text-neutral-700 dark:text-neutral-200 tabular-nums">
              The energy column has no unit and averages {Math.round(p.median_day_kcal).toLocaleString('en-US')} per day
              ({Math.round(p.median_day_kcal / KJ_PER_KCAL).toLocaleString('en-US')} if kJ). Which unit is this file in?
            </p>
            <div className="flex flex-wrap gap-2">
              <button type="button" onClick={() => setUnit('kj')} className={togglePillCls(unit === 'kj')}>
                Kilojoules (kJ)
              </button>
              <button type="button" onClick={() => setUnit('kcal')} className={togglePillCls(unit === 'kcal')}>
                Calories (kcal)
              </button>
            </div>
          </div>
        )}

        {conflicts.length > 0 && (
          <div className="space-y-2">
            {p.conflicts_message && (
              <p className="text-xs text-neutral-600 dark:text-neutral-300">{p.conflicts_message}</p>
            )}
            <div className="rounded-xl border border-neutral-200 dark:border-neutral-800 divide-y divide-neutral-100 dark:divide-neutral-900 max-h-48 overflow-y-auto">
              {conflicts.map(c => {
                const choice = choices[c.date] ?? 'skip'
                const shownFile = !askUnit && c.file_kcal != null
                  ? `${Math.round(c.file_kcal).toLocaleString('en-US')} kcal`
                  : unit === 'kj' && c.file_kcal != null
                    ? `${Math.round(c.file_kcal / KJ_PER_KCAL).toLocaleString('en-US')} kcal`
                    : unit === 'kcal' && c.file_kcal != null
                      ? `${Math.round(c.file_kcal).toLocaleString('en-US')} kcal`
                      : null
                return (
                  <div key={c.date} className="px-3 py-2 flex items-center justify-between gap-2 text-xs">
                    <div className="min-w-0 tabular-nums">
                      <div className="font-medium text-neutral-900 dark:text-white">{c.date}</div>
                      <div className="text-[11px] text-neutral-500 dark:text-neutral-400">
                        {[
                          c.existing_kcal != null ? `Existing ${Math.round(c.existing_kcal).toLocaleString('en-US')} kcal` : null,
                          shownFile ? `File ${shownFile}` : null,
                        ].filter(Boolean).join(' · ')}
                      </div>
                    </div>
                    <div className="flex items-center gap-1 shrink-0">
                      <button
                        type="button"
                        onClick={() => setChoices(prev => ({ ...prev, [c.date]: 'skip' }))}
                        className={togglePillCls(choice === 'skip')}
                      >
                        Skip
                      </button>
                      <button
                        type="button"
                        onClick={() => setChoices(prev => ({ ...prev, [c.date]: 'alongside' }))}
                        className={togglePillCls(choice === 'alongside')}
                      >
                        Keep both
                      </button>
                    </div>
                  </div>
                )
              })}
            </div>
          </div>
        )}

        {err && <p role="alert" className="text-xs text-neutral-700 dark:text-neutral-200">{err}</p>}

        <div className="flex flex-wrap items-center gap-2 pt-1">
          <button
            type="button"
            disabled={busy || (askUnit && !unit)}
            onClick={() => void submit()}
            className={ACTION_PILL_CLS}
          >
            {busy ? 'Importing…' : 'Confirm & import'}
          </button>
          <button
            type="button"
            disabled={busy}
            onClick={() => {
              setBusy(true)
              setErr(null)
              void onCancelJob()
                .then(() => onClose())
                .catch(() => { setErr("Couldn't cancel this import. Try again."); setBusy(false) })
            }}
            className={SECONDARY_PILL_CLS}
          >
            Cancel import
          </button>
        </div>
      </div>
    </ModalDialog>
  )
}

export function TrayBody({ onClose }: { onClose: () => void }) {
  const ctx = useUploadsOptional()
  const [expanded, setExpanded] = useState<Set<string>>(new Set())
  const [nowMs, setNowMs] = useState(() => Date.now())

  const hasActive = (ctx?.activeCount ?? 0) > 0
  useEffect(() => {
    if (!hasActive) return
    const id = setInterval(() => setNowMs(Date.now()), 1000)
    return () => clearInterval(id)
  }, [hasActive])

  if (!ctx) return null
  const recent = ctx.imports.slice(0, 8)
  const empty = ctx.clientUploads.length === 0 && recent.length === 0

  return (
    <div className="flex flex-col max-h-[75dvh] sm:max-h-[32rem]">
      <div className="px-4 py-3 border-b border-neutral-200 dark:border-neutral-800 flex items-center justify-between gap-2 shrink-0">
        <div className="flex items-center gap-2">
          {ctx.activeCount > 0 && (
          ctx.trayOpen
            ? <span className="inline-block w-2 h-2 rounded-full bg-current animate-pulse shrink-0" aria-hidden="true" />
            : <RunningDot />
        )}
          <span className="text-[11px] font-semibold uppercase tracking-[0.16em] text-neutral-900 dark:text-white">
            Imports
          </span>
          {ctx.activeCount > 0 && (
            <span className={`${MICRO} tabular-nums`}>({ctx.activeCount} active)</span>
          )}
        </div>
        <div className="flex items-center gap-2">
          <Link
            to="/upload"
            onClick={onClose}
            className="text-[11px] text-neutral-600 dark:text-neutral-300 underline decoration-dotted underline-offset-2 hover:text-neutral-900 dark:hover:text-white"
          >
            Add data
          </Link>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close imports tray"
            className="text-neutral-400 hover:text-neutral-900 dark:hover:text-white p-2 -mr-1.5"
          >
            <svg className="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true">
              <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={1.75} d="M6 18L18 6M6 6l12 12" />
            </svg>
          </button>
        </div>
      </div>

      <div aria-live="polite" className="overflow-y-auto divide-y divide-neutral-100 dark:divide-neutral-900">
        {empty ? (
          <div className="p-5 text-center space-y-2">
            <p className="text-xs text-neutral-500 dark:text-neutral-400">No recent imports.</p>
            <Link to="/upload" onClick={onClose} className={`${ACTION_PILL_CLS} inline-block`}>
              Upload a file
            </Link>
          </div>
        ) : (
          <>
            {ctx.clientUploads.map(item => (
              <ClientUploadCard
                key={item.id}
                item={item}
                nowMs={nowMs}
                onAbort={() => ctx.abortClientUpload(item.id)}
                onDismiss={() => ctx.dismissClientUpload(item.id)}
              />
            ))}
            {recent.map(job => (
              <ServerJobCard
                key={job.id}
                job={job}
                nowMs={nowMs}
                expanded={expanded.has(job.id) || ctx.focusedJobId === job.id}
                onToggleExpand={() => setExpanded(prev => {
                  const next = new Set(prev)
                  if (next.has(job.id)) next.delete(job.id)
                  else next.add(job.id)
                  return next
                })}
                onCancel={() => ctx.cancelServerJob(job.id)}
                onRetry={() => ctx.retryServerJob(job.id)}
                onReviewFood={() => { onClose(); ctx.openFoodReview(job.id) }}
                onNavigate={onClose}
              />
            ))}
          </>
        )}
      </div>
    </div>
  )
}

/**
 * Top-level overlay host rendered directly inside `Layout.tsx` (never inside a
 * `md:hidden` or `hidden md:flex` wrapper) so `<dialog>` modals for mobile
 * bottom sheet and Food Review & Confirm work reliably at every breakpoint.
 */
export function ImportOverlayPanels() {
  const ctx = useUploadsOptional()
  const [isMobileViewport, setIsMobileViewport] = useState(false)

  useEffect(() => {
    const mq = window.matchMedia('(max-width: 767px)')
    const sync = () => setIsMobileViewport(mq.matches)
    sync()
    mq.addEventListener('change', sync)
    return () => mq.removeEventListener('change', sync)
  }, [])

  const reviewJob = useMemo(
    () => (ctx?.reviewJobId
      ? ctx.imports.find(j => j.id === ctx.reviewJobId && j.status === 'awaiting_confirmation') ?? null
      : null),
    [ctx],
  )

  if (!ctx) return null

  return (
    <>
      {ctx.trayOpen && isMobileViewport && (
        <ModalDialog
          onClose={() => ctx.setTrayOpen(false)}
          mobileSheet
          closedby="any"
          ariaLabel="Imports activity"
        >
          <div className="bg-white dark:bg-black rounded-t-2xl border-t border-x border-neutral-200 dark:border-neutral-800 pb-[max(0.75rem,env(safe-area-inset-bottom))]">
            <div className="flex justify-center pt-2.5 pb-0.5 sm:hidden" aria-hidden="true">
              <div className="w-9 h-1 rounded-full bg-neutral-300 dark:bg-neutral-700" />
            </div>
            <TrayBody onClose={() => ctx.setTrayOpen(false)} />
          </div>
        </ModalDialog>
      )}

      {reviewJob && (
        <FoodConfirmModal
          job={reviewJob}
          onClose={() => ctx.openFoodReview(null)}
          onConfirm={(payload) => ctx.confirmFoodJob(reviewJob.id, payload)}
          onCancelJob={() => ctx.cancelServerJob(reviewJob.id)}
        />
      )}
    </>
  )
}
