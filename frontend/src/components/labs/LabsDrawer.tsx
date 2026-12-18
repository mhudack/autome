import { useEffect, useRef, type ReactNode } from 'react'
import { Link } from 'react-router-dom'
import {
  flagLabel,
  formatResultValue,
  reportProvenanceLabels,
  useBloodTestReport,
  type BloodTestReport,
} from '../../hooks/useBloodTests'
import { formatRange } from '../charts/labRange'
import { formatDay } from '../../lib/datetime'
import { ReportProblem } from '../support/SupportKit'
import { LoadingSpinner } from '../common/LoadingSpinner'
import { CalmTrendChart } from './LabsVisuals'
import { isPointOutOfRange, type EnrichedBiomarker } from '../../lib/labsBrief'

/**
 * Native <dialog> slide-over drawer (modern-web-guidance compliant):
 * - Opened via showModal() with closedby="any" + pointer-coordinate fallback.
 * - Uses native top-layer, inert background, focus return, and CSS
 *   overscroll-behavior: contain (no body overflow mutation).
 */
export function LabsSlideOver({
  open,
  resetKey,
  onClose,
  headingId = 'labs-drawer-heading',
  children,
}: {
  open: boolean
  resetKey?: string | number
  onClose: () => void
  headingId?: string
  children: ReactNode
}) {
  const dialogRef = useRef<HTMLDialogElement>(null)

  useEffect(() => {
    const dialog = dialogRef.current
    if (!dialog) return
    if (open) {
      if (!dialog.open) dialog.showModal()
      dialog.scrollTop = 0
    } else if (dialog.open) {
      dialog.close()
    }
  }, [open, resetKey])

  // Pointer-bounds light-dismiss fallback when closedby="any" is unsupported (Safari).
  useEffect(() => {
    const dialog = dialogRef.current
    if (!dialog || 'closedBy' in HTMLDialogElement.prototype) return
    const outside = (e: PointerEvent) => {
      const r = dialog.getBoundingClientRect()
      return e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom
    }
    let pressedOutside = false
    const onDown = (e: PointerEvent) => {
      pressedOutside = outside(e)
    }
    const onUp = (e: PointerEvent) => {
      const wasOutside = pressedOutside
      pressedOutside = false
      if (wasOutside && outside(e)) dialog.close()
    }
    dialog.addEventListener('pointerdown', onDown)
    dialog.addEventListener('pointerup', onUp)
    return () => {
      dialog.removeEventListener('pointerdown', onDown)
      dialog.removeEventListener('pointerup', onUp)
    }
  }, [])

  return (
    <dialog
      ref={dialogRef}
      {...({ closedby: 'any' } as Record<string, string>)}
      aria-labelledby={headingId}
      onClose={() => {
        if (dialogRef.current) dialogRef.current.returnValue = ''
        onClose()
      }}
      className="fixed inset-y-0 right-0 left-auto !m-0 !ml-auto p-0 border-0 border-l border-neutral-200 dark:border-neutral-800 bg-white dark:bg-black text-neutral-900 dark:text-neutral-50 w-full max-w-[640px] h-[100dvh] max-h-[100dvh] overflow-y-auto overscroll-contain backdrop:bg-black/45 print:hidden"
    >
      {open ? (
        <div className="pl-[max(1.25rem,env(safe-area-inset-left,0px))] pr-[max(1.25rem,env(safe-area-inset-right,0px))] sm:px-8 pb-[calc(4rem+env(safe-area-inset-bottom,0px))]">
          {children}
        </div>
      ) : null}
    </dialog>
  )
}

export function BiomarkerDrawerBody({
  item,
  onClose,
  tracked,
  trackingPending,
  trackNote,
  onTrackAction,
}: {
  item: EnrichedBiomarker
  onClose: () => void
  tracked: boolean
  trackingPending: boolean
  trackNote?: string | null
  onTrackAction?: () => void
}) {
  const { trend, latest, range, unitDisplay } = item
  const latestRef = formatRange(latest.range_low, latest.range_high, latest.range_comparator)
  const headerRef = latestRef !== '—' ? latestRef : formatRange(range.low, range.high, range.comparator)
  const reversedPoints = [...trend.data_points].reverse()

  return (
    <div>
      <div className="sticky top-0 z-10 -mx-5 sm:-mx-8 px-5 sm:px-8 pt-[calc(0.75rem+env(safe-area-inset-top,0px))] sm:pt-[max(1.25rem,calc(0.75rem+env(safe-area-inset-top,0px)))] pb-3 mb-4 bg-white/95 dark:bg-black/95 backdrop-blur-sm border-b border-neutral-100 dark:border-neutral-800 flex items-center justify-between gap-3">
        <span className="text-[10px] font-medium uppercase tracking-[0.15em] text-neutral-500 dark:text-neutral-400 truncate">
          {item.category} · {item.role}
        </span>
        <button
          type="button"
          autoFocus
          onClick={onClose}
          className="shrink-0 inline-flex items-center justify-center min-h-[36px] sm:min-h-0 rounded-full border border-neutral-200 dark:border-neutral-800 px-3.5 py-1.5 sm:px-3 sm:py-1 text-[10px] uppercase tracking-[0.13em] text-neutral-700 dark:text-neutral-200 hover:border-neutral-900 dark:hover:border-white hover:text-neutral-900 dark:hover:text-white transition-colors"
        >
          Close ✕
        </button>
      </div>

      <h1
        id="labs-drawer-heading"
        className="font-body text-2xl sm:text-[26px] font-semibold tracking-tight leading-tight text-neutral-900 dark:text-white"
      >
        {trend.biomarker_name}
      </h1>

      <div className="mt-3 flex items-baseline gap-3 flex-wrap">
        <span
          className={`text-[32px] font-semibold tracking-tight tabular-nums leading-none ${
            item.isActiveFlag
              ? 'text-red-600 dark:text-red-400'
              : 'text-neutral-900 dark:text-white'
          }`}
        >
          {formatResultValue(latest.value)}
        </span>
        {unitDisplay && (
          <span className="text-xs text-neutral-500 dark:text-neutral-400">{unitDisplay}</span>
        )}
        {item.statusLabel && (
          <span
            className={`text-[10px] font-semibold uppercase tracking-[0.14em] ${
              item.isActiveFlag
                ? 'text-red-600 dark:text-red-400'
                : 'text-neutral-500 dark:text-neutral-400'
            }`}
          >
            {item.statusLabel}
          </span>
        )}
        <span className="ml-auto text-xs tabular-nums text-neutral-500 dark:text-neutral-400">
          {formatDay(latest.date, { month: 'short', day: 'numeric', year: 'numeric' })}
          {headerRef !== '—' ? ` · Ref ${headerRef}` : ''}
        </span>
      </div>

      <CalmTrendChart item={item} />

      <div className="mt-6">
        <h2 className="text-[10px] font-semibold uppercase tracking-[0.15em] text-neutral-500 dark:text-neutral-400 mb-2">
          What this is &amp; why you care
        </h2>
        <p className="prose-body text-[15px] text-neutral-700 dark:text-neutral-300">
          {item.whyCare}
          {item.medlineUrl && (
            <>
              {' '}
              <a
                href={item.medlineUrl}
                target="_blank"
                rel="noopener noreferrer"
                className="text-neutral-900 dark:text-white underline decoration-dotted underline-offset-2 hover:decoration-solid whitespace-nowrap"
              >
                MedlinePlus
              </a>
            </>
          )}
        </p>
      </div>

      <div className="mt-6">
        <h2 className="text-[10px] font-semibold uppercase tracking-[0.15em] text-neutral-500 dark:text-neutral-400 mb-2">
          What your result means
        </h2>
        <p className="prose-body text-[15.5px] text-neutral-900 dark:text-neutral-100">
          {item.meaning}
        </p>
      </div>

      {item.dna && (
        <div className="mt-6 rounded-xl bg-neutral-100/70 dark:bg-neutral-900/70 border-l-2 border-neutral-900 dark:border-neutral-100 px-4 py-3.5">
          <div className="flex items-baseline justify-between gap-2 flex-wrap mb-1.5">
            <span className="text-[10px] font-semibold uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
              From your DNA · {item.dna.label}
            </span>
            <Link
              to="/dna"
              className="text-[10px] uppercase tracking-[0.12em] text-neutral-500 dark:text-neutral-400 underline decoration-dotted underline-offset-2 hover:text-neutral-900 dark:hover:text-white hover:decoration-solid"
            >
              Open DNA
            </Link>
          </div>
          <p className="prose-body text-[15px] text-neutral-900 dark:text-neutral-100">
            {item.dna.text}
          </p>
        </div>
      )}

      {item.advice.length > 0 && (
        <div className="mt-6">
          <div className="flex items-baseline justify-between gap-3 mb-2 flex-wrap">
            <h2 className="text-[10px] font-semibold uppercase tracking-[0.15em] text-neutral-500 dark:text-neutral-400">
              What to do
            </h2>
            {onTrackAction && (
              <button
                type="button"
                disabled={trackingPending || tracked}
                onClick={onTrackAction}
                className="text-[10.5px] uppercase tracking-[0.13em] text-neutral-500 dark:text-neutral-400 underline decoration-dotted underline-offset-2 hover:text-neutral-900 dark:hover:text-white hover:decoration-solid disabled:opacity-60"
              >
                {tracked ? 'Tracked in Actions ✓' : trackingPending ? 'Adding…' : '+ Track in Actions'}
              </button>
            )}
          </div>
          <ul className="list-disc pl-5 space-y-2">
            {item.advice.map((line, idx) => (
              <li key={idx} className="prose-body text-[15px] text-neutral-900 dark:text-neutral-100">
                {line}
              </li>
            ))}
          </ul>
          {trackNote && (
            <p className="mt-2 text-xs text-neutral-500 dark:text-neutral-400">{trackNote}</p>
          )}
        </div>
      )}

      <div className="mt-7 pt-5 border-t border-neutral-100 dark:border-neutral-800">
        <h2 className="text-[10px] font-semibold uppercase tracking-[0.15em] text-neutral-500 dark:text-neutral-400 mb-2.5">
          Past readings ({reversedPoints.length})
        </h2>
        <div
          tabIndex={0}
          role="region"
          aria-label={`${trend.biomarker_name} past readings`}
          className="overflow-x-auto rounded-xl border border-neutral-200/70 dark:border-neutral-800"
        >
          <table className="w-full border-collapse text-xs">
            <thead className="bg-neutral-50 dark:bg-neutral-950">
              <tr className="border-b border-neutral-200/70 dark:border-neutral-800 text-[10px] uppercase tracking-[0.12em] text-neutral-500 dark:text-neutral-400">
                <th scope="col" className="text-left font-medium px-3 py-2">Date</th>
                <th scope="col" className="text-left font-medium px-3 py-2">Result</th>
                <th scope="col" className="text-left font-medium px-3 py-2">Range</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-neutral-100 dark:divide-neutral-800/80">
              {reversedPoints.map((pt, idx) => {
                const ptRef = formatRange(pt.range_low, pt.range_high, pt.range_comparator)
                const ownOut = isPointOutOfRange(pt).out
                const isLatestRow = idx === 0
                const ptCritical = Boolean(pt.critical) || (isLatestRow && item.isCritical)
                const ptFlag =
                  ptCritical ||
                  (ownOut && (item.priority !== 'explained' || pt.flag === 'L' || pt.flag === 'A'))
                const ptTag = ptCritical ? 'Critical' : pt.flag ? flagLabel(pt.flag) : null
                return (
                  <tr key={`${pt.date}-${idx}`}>
                    <th scope="row" className="text-left font-normal px-3 py-2 tabular-nums text-neutral-600 dark:text-neutral-400 whitespace-nowrap">
                      {formatDay(pt.date, { month: 'short', day: 'numeric', year: 'numeric' })}
                    </th>
                    <td
                      className={`px-3 py-2 tabular-nums whitespace-nowrap ${
                        ptFlag
                          ? 'text-red-600 dark:text-red-400 font-semibold'
                          : 'text-neutral-900 dark:text-neutral-100'
                      }`}
                    >
                      {formatResultValue(pt.value)}
                      {unitDisplay ? ` ${unitDisplay}` : ''}
                      {ptTag && (
                        <span className="ml-1.5 text-[10px] font-medium uppercase tracking-[0.1em]">
                          {ptTag}
                        </span>
                      )}
                    </td>
                    <td className="px-3 py-2 tabular-nums text-neutral-500 dark:text-neutral-400 whitespace-nowrap">
                      {ptRef}
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>

        <div className="mt-4">
          <ReportProblem
            table="blood_test_results"
            id={latest.result_id}
            label={`${trend.biomarker_name} on ${formatDay(latest.date, { month: 'short', day: 'numeric', year: 'numeric' })}`}
          />
        </div>
      </div>
    </div>
  )
}

export function ReportDrawerBody({
  report,
  onClose,
  onSelectBiomarker,
  hasTrend,
  onDelete,
  deleting,
}: {
  report: BloodTestReport
  onClose: () => void
  onSelectBiomarker: (biomarkerName: string) => void
  hasTrend?: (biomarkerName: string) => boolean
  onDelete: (reportId: number) => void
  deleting: boolean
}) {
  const { data, isLoading } = useBloodTestReport(report.id)
  const provenance = [report.lab_name, ...reportProvenanceLabels(report), report.filename]
    .filter(Boolean)
    .join(' · ')

  const allResults = data
    ? Object.entries(data.results_by_category).flatMap(([cat, rows]) =>
        rows.map((r) => ({ ...r, _cat: cat })),
      )
    : []

  return (
    <div>
      <div className="sticky top-0 z-10 -mx-5 sm:-mx-8 px-5 sm:px-8 pt-[calc(0.75rem+env(safe-area-inset-top,0px))] sm:pt-[max(1.25rem,calc(0.75rem+env(safe-area-inset-top,0px)))] pb-3 mb-4 bg-white/95 dark:bg-black/95 backdrop-blur-sm border-b border-neutral-100 dark:border-neutral-800 flex items-center justify-between gap-3">
        <span className="text-[10px] font-medium uppercase tracking-[0.15em] text-neutral-500 dark:text-neutral-400 truncate">
          Lab report · {report.biomarker_count} biomarkers
        </span>
        <button
          type="button"
          autoFocus
          onClick={onClose}
          className="shrink-0 inline-flex items-center justify-center min-h-[36px] sm:min-h-0 rounded-full border border-neutral-200 dark:border-neutral-800 px-3.5 py-1.5 sm:px-3 sm:py-1 text-[10px] uppercase tracking-[0.13em] text-neutral-700 dark:text-neutral-200 hover:border-neutral-900 dark:hover:border-white hover:text-neutral-900 dark:hover:text-white transition-colors"
        >
          Close ✕
        </button>
      </div>

      <h1
        id="labs-drawer-heading"
        className="font-body text-2xl font-semibold tracking-tight text-neutral-900 dark:text-white"
      >
        {formatDay(report.test_date, { month: 'long', day: 'numeric', year: 'numeric' })}
      </h1>
      {provenance && (
        <p className="mt-1.5 text-[11px] text-neutral-500 dark:text-neutral-400 break-words">
          {provenance}
        </p>
      )}

      <div className="mt-4 flex items-center justify-between gap-3 flex-wrap">
        <ReportProblem
          table="blood_test_reports"
          id={report.id}
          label={`Lab report from ${formatDay(report.test_date, { month: 'short', day: 'numeric', year: 'numeric' })}`}
        />
        <button
          type="button"
          disabled={deleting}
          onClick={() => onDelete(report.id)}
          className="px-3 py-1 rounded-full text-[10px] uppercase tracking-[0.12em] border border-neutral-200 dark:border-neutral-800 text-neutral-500 dark:text-neutral-400 hover:border-red-500 hover:text-red-600 dark:hover:text-red-400 transition-colors disabled:opacity-50"
        >
          {deleting ? 'Deleting…' : 'Delete report'}
        </button>
      </div>

      <div className="mt-6">
        <h2 className="text-[10px] font-semibold uppercase tracking-[0.15em] text-neutral-500 dark:text-neutral-400 mb-2.5">
          Recorded markers
        </h2>
        {isLoading ? (
          <div className="flex justify-center py-10">
            <LoadingSpinner />
          </div>
        ) : !allResults.length ? (
          <p className="text-xs text-neutral-500 dark:text-neutral-400">
            No results stored for this panel.
          </p>
        ) : (
          <div className="rounded-xl border border-neutral-200 dark:border-neutral-800 divide-y divide-neutral-100 dark:divide-neutral-800/80 overflow-hidden">
            {allResults.map((r) => {
              const clickable = hasTrend ? hasTrend(r.biomarker_name) : r.value != null
              const valueDisplay =
                r.value != null
                  ? `${formatResultValue(r.value, r.value_comparator)}${r.unit ? ` ${r.unit}` : ''}`
                  : (r.value_text || '—')
              const isFlagged = Boolean(r.flag || r.critical)
              const tag = r.critical ? 'Critical' : r.flag ? flagLabel(r.flag) : null

              const content = (
                <>
                  <span className="min-w-0 flex-1 truncate font-body text-[15px] font-medium text-neutral-900 dark:text-white">
                    {r.biomarker_name}
                  </span>
                  <span
                    className={`text-sm tabular-nums whitespace-nowrap ${
                      isFlagged
                        ? 'text-red-600 dark:text-red-400 font-semibold'
                        : 'text-neutral-900 dark:text-neutral-100'
                    }`}
                  >
                    {valueDisplay}
                    {tag && (
                      <span className="ml-1.5 text-[10px] font-medium uppercase tracking-[0.1em]">
                        {tag}
                      </span>
                    )}
                  </span>
                  {clickable && (
                    <span className="text-neutral-400 dark:text-neutral-600 text-xs" aria-hidden="true">
                      ›
                    </span>
                  )}
                </>
              )

              if (clickable) {
                return (
                  <button
                    key={r.id}
                    type="button"
                    onClick={() => onSelectBiomarker(r.biomarker_name)}
                    className="w-full px-4 py-3 text-left flex items-baseline justify-between gap-3 hover:bg-neutral-50 dark:hover:bg-neutral-900/60 transition-colors"
                  >
                    {content}
                  </button>
                )
              }

              return (
                <div
                  key={r.id}
                  className="w-full px-4 py-3 text-left flex items-baseline justify-between gap-3"
                >
                  {content}
                </div>
              )
            })}
          </div>
        )}
      </div>
    </div>
  )
}
