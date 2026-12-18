import { useId } from 'react'
import { Link } from 'react-router-dom'
import { ModalDialog } from '../common/ModalDialog'
import { SECONDARY_PILL_CLS } from '../common/controls'
import { safeHref } from './GenomeLabsBriefCard'

export interface BriefExplanationMetric {
  label: string
  value: string
  note?: string
}

export interface BriefInsightExplanation {
  id: string
  category?: string
  title: string
  summary: string
  paragraphs: string[]
  metrics?: BriefExplanationMetric[]
  what_to_do?: string
  link?: { label: string; url: string }
}

export function BriefInsightDialog({
  explanation,
  onClose,
  disclaimer,
}: {
  explanation: BriefInsightExplanation
  onClose: () => void
  disclaimer?: string
}) {
  const titleId = useId()
  const safeLink = explanation.link ? safeHref(explanation.link.url) : null
  const metrics = Array.isArray(explanation.metrics)
    ? explanation.metrics.filter((m) => m && m.label && m.value)
    : []
  const paragraphs = Array.isArray(explanation.paragraphs)
    ? explanation.paragraphs.filter((p) => typeof p === 'string' && p.trim().length > 0)
    : []

  return (
    <ModalDialog
      onClose={onClose}
      mobileSheet
      ariaLabelledBy={titleId}
      className="sm:max-w-xl"
    >
      <div className="bg-white dark:bg-black rounded-t-2xl sm:rounded-2xl border border-neutral-200 dark:border-neutral-800 max-h-[88dvh] overflow-y-auto overscroll-contain">
        {/* Sticky header (includes subtle bottom-sheet grab handle on phones) */}
        <div className="sticky top-0 z-10 bg-white/95 dark:bg-black/95 backdrop-blur-sm border-b border-neutral-100 dark:border-neutral-800">
          <div className="sm:hidden flex justify-center pt-2.5" aria-hidden="true">
            <span className="h-1 w-9 rounded-full bg-neutral-300 dark:bg-neutral-700" />
          </div>
          <div className="px-5 py-3.5 sm:px-6 sm:py-4 flex items-start justify-between gap-3">
            <div className="min-w-0 space-y-1">
              {explanation.category && (
                <div className="text-[10px] font-semibold uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
                  {explanation.category}
                </div>
              )}
              <h1
                id={titleId}
                className="font-body text-lg sm:text-[20px] font-semibold tracking-tight text-neutral-900 dark:text-white leading-snug"
              >
                {explanation.title}
              </h1>
            </div>
            <button
              type="button"
              onClick={onClose}
              autoFocus
              className={`${SECONDARY_PILL_CLS} !min-h-[44px] sm:!min-h-0 shrink-0`}
            >
              Close
            </button>
          </div>
        </div>

        {/* Body */}
        <div className="px-5 py-5 sm:px-6 space-y-5 pb-[max(1.5rem,env(safe-area-inset-bottom))]">
          {explanation.summary && (
            <p className="prose-body !max-w-none text-[15px] font-medium text-neutral-900 dark:text-neutral-100">
              {explanation.summary}
            </p>
          )}

          {metrics.length > 0 && (
            <dl className="rounded-xl border border-neutral-200 dark:border-neutral-800 bg-neutral-50/60 dark:bg-neutral-950/70 divide-y divide-neutral-100 dark:divide-neutral-800/80">
              {metrics.map((m, idx) => (
                <div
                  key={`metric-${idx}`}
                  className="px-4 py-3 flex flex-col sm:flex-row sm:items-baseline sm:justify-between gap-1 sm:gap-4"
                >
                  <dt className="text-[11px] uppercase tracking-[0.12em] text-neutral-500 dark:text-neutral-400 shrink-0">
                    {m.label}
                  </dt>
                  <dd className="sm:text-right min-w-0">
                    <div className="text-[13px] font-semibold tabular-nums text-neutral-900 dark:text-white break-words">
                      {m.value}
                    </div>
                    {m.note && (
                      <div className="mt-0.5 prose-body !max-w-none text-[13px] text-neutral-500 dark:text-neutral-400">
                        {m.note}
                      </div>
                    )}
                  </dd>
                </div>
              ))}
            </dl>
          )}

          {paragraphs.length > 0 && (
            <div className="prose-body !max-w-none text-[15px] text-neutral-700 dark:text-neutral-300 space-y-3">
              {paragraphs.map((para, idx) => (
                <p key={`para-${idx}`}>{para}</p>
              ))}
            </div>
          )}

          {explanation.what_to_do && (
            <div className="rounded-xl border border-neutral-200 dark:border-neutral-800 px-4 py-3.5 space-y-1.5">
              <div className="text-[10px] font-semibold uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
                What to do
              </div>
              <p className="prose-body !max-w-none text-[15px] text-neutral-800 dark:text-neutral-200">
                {explanation.what_to_do}
              </p>
            </div>
          )}

          {safeLink && explanation.link?.label && (
            <div className="flex flex-wrap items-center gap-2 pt-1">
              {safeLink.kind === 'internal' ? (
                <Link
                  to={safeLink.href}
                  onClick={onClose}
                  className={`${SECONDARY_PILL_CLS} !min-h-[44px] sm:!min-h-0`}
                >
                  {explanation.link.label} →
                </Link>
              ) : (
                <a
                  href={safeLink.href}
                  target="_blank"
                  rel="noopener noreferrer"
                  className={`${SECONDARY_PILL_CLS} !min-h-[44px] sm:!min-h-0`}
                >
                  {explanation.link.label} ↗
                </a>
              )}
            </div>
          )}

          <p className="pt-3 border-t border-neutral-100 dark:border-neutral-800 prose-body !max-w-none text-[13px] text-neutral-500 dark:text-neutral-400">
            {disclaimer ??
              'For informational purposes only — not a medical diagnosis. Discuss genetic findings and lab results with your doctor before making health or medication decisions.'}
          </p>
        </div>
      </div>
    </ModalDialog>
  )
}
