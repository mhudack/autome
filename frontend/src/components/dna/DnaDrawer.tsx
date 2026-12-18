import { useEffect, useRef, type ReactNode } from 'react'
import { Link } from 'react-router-dom'
import type { ApoeResponse, PriorPhenotypeEntry } from '../../types'
import { CoverageLabel, NotTested } from '../genome/CoverageLabel'
import { NO_CALL_CHIP } from '../../hooks/useGenomeSource'
import { APOE_SETTINGS_PATH } from '../../hooks/useApoePreference'
import type { Insight, Reconciliation, TrackedHealthAction } from '../../lib/dnaInsights'
import {
  classifyInsightSignal,
  formatStarAllele,
  titleCase,
} from '../../lib/dnaUi'
import type { MedicationProfile } from '../../lib/dnaMedBrief'
import { buildGvrBrief } from '../../lib/dnaGvrBrief'
import type { RealityRow } from './GenesVsRealityCard'
import { formatResultValue } from '../../hooks/useBloodTests'
import { formatDay } from '../../lib/datetime'

import { tonePillCls } from './tonePill'
export { tonePillCls }

/** Accessible native `<dialog>` slide-over reading drawer shared across all DNA views. */
export function DnaSlideOver({
  open,
  onClose,
  headingId = 'dna-drawer-heading',
  children,
}: {
  open: boolean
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
  }, [open])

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
        <div className="pl-[max(1.25rem,env(safe-area-inset-left,0px))] pr-[max(1.25rem,env(safe-area-inset-right,0px))] sm:px-7 pb-[calc(4rem+env(safe-area-inset-bottom,0px))]">
          {children}
        </div>
      ) : null}
    </dialog>
  )
}

export function DrawerHeaderBar({
  left,
  onClose,
  backLabel,
  onBack,
}: {
  left: ReactNode
  onClose: () => void
  backLabel?: string | null
  onBack?: () => void
}) {
  return (
    <div className="sticky top-0 z-10 -mx-5 sm:-mx-7 px-5 sm:px-7 pt-[calc(0.75rem+env(safe-area-inset-top,0px))] sm:pt-[max(1.25rem,calc(0.75rem+env(safe-area-inset-top,0px)))] pb-3 bg-white/95 dark:bg-black/95 backdrop-blur-sm border-b border-neutral-100 dark:border-neutral-800 flex items-center justify-between gap-3 flex-wrap">
      <div className="flex items-center gap-2 flex-wrap min-w-0">
        {backLabel && onBack && (
          <button
            type="button"
            onClick={onBack}
            className="text-[11px] uppercase tracking-[0.12em] text-neutral-500 dark:text-neutral-400 hover:text-neutral-900 dark:hover:text-white underline decoration-dotted underline-offset-2"
          >
            ← {backLabel}
          </button>
        )}
        {left}
      </div>
      <button
        type="button"
        autoFocus
        onClick={onClose}
        className="shrink-0 inline-flex items-center justify-center min-h-[36px] sm:min-h-0 rounded-full border border-neutral-200 dark:border-neutral-800 px-3.5 py-1.5 sm:px-3 sm:py-1 text-[10px] uppercase tracking-[0.14em] text-neutral-700 dark:text-neutral-200 hover:border-neutral-900 dark:hover:border-white transition-colors"
      >
        Close ✕
      </button>
    </div>
  )
}

// ── 1. Insight Reader Drawer Body ────────────────────────────────────────────

export function InsightDrawerBody({
  insight,
  domainLabel,
  onClose,
  backLabel,
  onBack,
  trackedAction,
  onTrackAction,
  trackingPending,
  onCompleteAction,
  completingPending,
  reviewed,
  onToggleReviewed,
}: {
  insight: Insight
  domainLabel: string
  onClose: () => void
  backLabel?: string | null
  onBack?: () => void
  trackedAction?: TrackedHealthAction | null
  onTrackAction?: (i: Insight) => void
  trackingPending?: boolean
  onCompleteAction?: (actionId: number) => void
  completingPending?: boolean
  reviewed?: boolean
  onToggleReviewed?: (i: Insight) => void
}) {
  const sig = classifyInsightSignal(insight)
  const labs = insight.live_measurements ?? []
  const sources = insight.sources ?? []
  const paragraphs = String(insight.body || '')
    .split(/\n\n+/)
    .map((p) => p.trim())
    .filter(Boolean)

  const verdictBorder =
    sig.key === 'red'
      ? 'border-l-red-500 dark:border-l-red-400'
      : sig.key === 'amber'
        ? 'border-l-amber-500 dark:border-l-amber-400'
        : sig.key === 'pine'
          ? 'border-l-emerald-700 dark:border-l-emerald-400'
          : 'border-l-neutral-400 dark:border-l-neutral-600'

  return (
    <div className="space-y-5">
      <DrawerHeaderBar
        backLabel={backLabel}
        onBack={onBack}
        onClose={onClose}
        left={
          <>
            <span className="text-[10px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
              {domainLabel}
            </span>
            <span className={tonePillCls(sig.key)}>{sig.label}</span>
            <span className={tonePillCls('neutral')}>
              {insight.evidence_tier || 'T1'} · {insight.confidence}
            </span>
          </>
        }
      />

      <h2
        id="dna-drawer-heading"
        className="font-body text-2xl font-bold leading-snug tracking-tight text-neutral-900 dark:text-white"
      >
        {insight.title}
      </h2>

      {insight.verdict && (
        <div
          className={`rounded-xl border border-neutral-200 dark:border-neutral-800 border-l-[3px] ${verdictBorder} bg-neutral-50/70 dark:bg-neutral-950/70 px-4 py-3 text-[15px] prose-body text-neutral-900 dark:text-white`}
        >
          {insight.verdict}
        </div>
      )}

      {labs.length > 0 && (
        <div>
          <div className="text-[10px] font-semibold uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400 mb-2">
            Your latest measurements
          </div>
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
            {labs.map((m, idx) => (
              <Link
                key={`${m.marker}-${idx}`}
                to={m.path || '/blood'}
                className={`block rounded-xl border p-3 transition-colors hover:border-neutral-900 dark:hover:border-white ${
                  m.flag
                    ? 'border-red-200 dark:border-red-900/60 bg-red-50/50 dark:bg-red-950/20'
                    : 'border-neutral-200 dark:border-neutral-800 bg-neutral-50/60 dark:bg-neutral-950/60'
                }`}
              >
                <div
                  className={`text-[10px] font-semibold uppercase tracking-[0.12em] ${
                    m.flag ? 'text-red-700 dark:text-red-400' : 'text-neutral-500 dark:text-neutral-400'
                  }`}
                >
                  {m.marker}
                  {m.flag ? ` · ${m.flag}` : ''}
                </div>
                <div className="mt-1 text-lg font-semibold tabular-nums text-neutral-900 dark:text-white">
                  {formatResultValue(m.value)}{' '}
                  {m.unit && <span className="text-xs font-normal text-neutral-500 dark:text-neutral-400">{m.unit}</span>}
                </div>
                {m.date && (
                  <div className="mt-0.5 text-[11px] tabular-nums text-neutral-500 dark:text-neutral-400">
                    {formatDay(m.date)}
                  </div>
                )}
              </Link>
            ))}
          </div>
        </div>
      )}

      {insight.action && (
        <div className="rounded-xl border border-emerald-200 dark:border-emerald-900/60 bg-emerald-50/50 dark:bg-emerald-950/20 p-4 space-y-3">
          <div className="text-[10px] font-semibold uppercase tracking-[0.14em] text-emerald-800 dark:text-emerald-300">
            Suggested action
          </div>
          <p className="prose-body text-[15px] text-neutral-900 dark:text-white">{insight.action}</p>
          <div className="flex items-center gap-2 flex-wrap pt-1">
            {trackedAction ? (
              trackedAction.status === 'done' ? (
                <span className={tonePillCls('pine')}>Action completed</span>
              ) : (
                onCompleteAction && (
                  <button
                    type="button"
                    disabled={completingPending}
                    onClick={() => onCompleteAction(trackedAction.id)}
                    className="rounded-full border border-neutral-900 dark:border-white px-3 py-1 text-[10px] uppercase tracking-[0.12em] text-neutral-900 dark:text-white hover:bg-neutral-900 hover:text-white dark:hover:bg-white dark:hover:text-black transition-colors disabled:opacity-50"
                  >
                    {completingPending ? 'Saving…' : 'Mark action done'}
                  </button>
                )
              )
            ) : (
              onTrackAction && (
                <button
                  type="button"
                  disabled={trackingPending}
                  onClick={() => onTrackAction(insight)}
                  className="rounded-full bg-neutral-900 dark:bg-white text-white dark:text-black px-3 py-1 text-[10px] uppercase tracking-[0.12em] font-semibold hover:opacity-90 transition-opacity disabled:opacity-50"
                >
                  {trackingPending ? 'Adding…' : '+ Track action'}
                </button>
              )
            )}
            {onToggleReviewed && (
              <button
                type="button"
                onClick={() => onToggleReviewed(insight)}
                className="rounded-full border border-neutral-200 dark:border-neutral-800 px-3 py-1 text-[10px] uppercase tracking-[0.12em] text-neutral-600 dark:text-neutral-300 hover:border-neutral-900 dark:hover:border-white transition-colors"
              >
                {reviewed ? 'Reviewed ✓' : 'Mark reviewed'}
              </button>
            )}
          </div>
        </div>
      )}

      <div>
        <div className="text-[10px] font-semibold uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400 mb-2">
          What this means
        </div>
        <div className="space-y-3">
          {paragraphs.length > 0 ? (
            paragraphs.map((p, idx) => (
              <p key={idx} className="prose-body text-[15px] text-neutral-700 dark:text-neutral-300">
                {p}
              </p>
            ))
          ) : (
            <p className="prose-body text-[15px] text-neutral-700 dark:text-neutral-300">
              {insight.summary || insight.verdict}
            </p>
          )}
        </div>
      </div>

      {insight.what_would_change && (
        <div className="pt-4 border-t border-neutral-100 dark:border-neutral-800">
          <div className="text-[10px] font-semibold uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400 mb-1.5">
            What would change this
          </div>
          <p className="prose-body text-[14px] text-neutral-600 dark:text-neutral-400">
            {insight.what_would_change}
          </p>
        </div>
      )}

      {(insight.technical_detail || sources.length > 0) && (
        <details className="pt-4 border-t border-neutral-100 dark:border-neutral-800">
          <summary className="cursor-pointer text-[10px] font-semibold uppercase tracking-[0.14em] text-neutral-600 dark:text-neutral-400">
            Technical detail &amp; citations ({sources.length})
          </summary>
          {insight.technical_detail && (
            <p className="mt-3 prose-body text-[13.5px] text-neutral-600 dark:text-neutral-400">
              {insight.technical_detail}
            </p>
          )}
          {sources.length > 0 && (
            <div className="mt-3 flex flex-wrap gap-1.5">
              {sources.slice(0, 14).map((s, idx) =>
                s.rsid ? (
                  <Link
                    key={`${s.rsid}-${idx}`}
                    to={`/variant/${encodeURIComponent(s.rsid)}`}
                    className={`${tonePillCls('neutral')} hover:border-neutral-900 dark:hover:border-white`}
                  >
                    {s.rsid}
                    {s.detail ? ` · ${s.detail}` : ''}
                  </Link>
                ) : (
                  <span key={idx} className={tonePillCls('neutral')}>
                    {s.source}
                    {s.detail ? ` · ${s.detail}` : ''}
                  </span>
                ),
              )}
            </div>
          )}
        </details>
      )}
    </div>
  )
}

// ── 2. Reconciliation Drawer Body ────────────────────────────────────────────

export function ReconciliationDrawerBody({
  rec,
  onClose,
}: {
  rec: Reconciliation
  onClose: () => void
}) {
  return (
    <div className="space-y-5">
      <DrawerHeaderBar
        onClose={onClose}
        left={
          <>
            <span className="text-[10px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
              Reconciled finding
            </span>
            <span className={tonePillCls('amber')}>Genes vs. Labs</span>
          </>
        }
      />

      <h2 id="dna-drawer-heading" className="font-body text-2xl font-bold tracking-tight text-neutral-900 dark:text-white">
        {rec.label || rec.topic} — Conflicting signals reconciled
      </h2>

      <div className="rounded-xl border border-neutral-200 dark:border-neutral-800 border-l-[3px] border-l-amber-500 dark:border-l-amber-400 bg-neutral-50/70 dark:bg-neutral-950/70 px-4 py-3 text-[15px] prose-body text-neutral-900 dark:text-white">
        {rec.explanation}
      </div>

      {rec.labs.length > 0 && (
        <div>
          <div className="text-[10px] font-semibold uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400 mb-2">
            Decisive lab markers
          </div>
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
            {rec.labs.map((l, idx) => {
              const flagged = l.status === 'high' || l.status === 'low'
              return (
                <div
                  key={`${l.marker}-${idx}`}
                  className={`rounded-xl border p-3 ${
                    flagged
                      ? 'border-red-200 dark:border-red-900/60 bg-red-50/50 dark:bg-red-950/20'
                      : 'border-neutral-200 dark:border-neutral-800 bg-neutral-50/60 dark:bg-neutral-950/60'
                  }`}
                >
                  <div
                    className={`text-[10px] font-semibold uppercase tracking-[0.12em] ${
                      flagged ? 'text-red-700 dark:text-red-400' : 'text-neutral-500 dark:text-neutral-400'
                    }`}
                  >
                    {l.marker}
                    {l.status ? ` · ${l.status}` : ''}
                  </div>
                  <div className="mt-1 text-lg font-semibold tabular-nums text-neutral-900 dark:text-white">
                    {l.value != null ? formatResultValue(l.value) : '—'}{' '}
                    {l.unit && <span className="text-xs font-normal text-neutral-500">{l.unit}</span>}
                  </div>
                  <div className="mt-0.5 text-[11px] tabular-nums text-neutral-500 dark:text-neutral-400">
                    {l.reference_low != null && l.reference_high != null ? `Ref ${l.reference_low}–${l.reference_high}` : ''}
                    {l.date ? ` · ${formatDay(l.date)}` : ''}
                  </div>
                </div>
              )
            })}
          </div>
        </div>
      )}

      {rec.next_step && (
        <div className="rounded-xl border border-emerald-200 dark:border-emerald-900/60 bg-emerald-50/50 dark:bg-emerald-950/20 p-4">
          <div className="text-[10px] font-semibold uppercase tracking-[0.14em] text-emerald-800 dark:text-emerald-300 mb-1.5">
            Suggested next step
          </div>
          <p className="prose-body text-[15px] text-neutral-900 dark:text-white">{rec.next_step}</p>
        </div>
      )}

      {rec.findings.length > 0 && (
        <div>
          <div className="text-[10px] font-semibold uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400 mb-2">
            Underlying genetic findings
          </div>
          <div className="rounded-xl border border-neutral-200 dark:border-neutral-800 divide-y divide-neutral-100 dark:divide-neutral-800">
            {rec.findings.map((f) => (
              <div key={f.insight_id} className="p-3.5">
                <div className="flex items-center gap-2 flex-wrap">
                  <span className="font-semibold text-[15px] text-neutral-900 dark:text-white">{f.title}</span>
                  <span className={tonePillCls('neutral')}>{f.direction}</span>
                </div>
                {f.summary && (
                  <p className="mt-1 prose-body text-[14px] text-neutral-600 dark:text-neutral-400">{f.summary}</p>
                )}
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  )
}

// ── 3. Body System Drawer Body ───────────────────────────────────────────────

export function BodySystemDrawerBody({
  domainLabel,
  strong,
  early,
  onSelectInsight,
  onClose,
}: {
  domainLabel: string
  strong: Insight[]
  early: Insight[]
  onSelectInsight: (ins: Insight) => void
  onClose: () => void
}) {
  return (
    <div className="space-y-5">
      <DrawerHeaderBar
        onClose={onClose}
        left={
          <span className="text-[10px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
            Body system · {strong.length} notable, {early.length} early research
          </span>
        }
      />
      <h2 id="dna-drawer-heading" className="font-body text-2xl font-bold tracking-tight text-neutral-900 dark:text-white">
        {domainLabel}
      </h2>

      {strong.length > 0 && (
        <div className="rounded-2xl border border-neutral-200 dark:border-neutral-800 divide-y divide-neutral-100 dark:divide-neutral-800 overflow-hidden">
          {strong.map((ins) => {
            const sig = classifyInsightSignal(ins)
            return (
              <button
                key={ins.id}
                type="button"
                onClick={() => onSelectInsight(ins)}
                className="w-full text-left px-4 py-3.5 hover:bg-neutral-50 dark:hover:bg-neutral-950 transition-colors flex items-baseline justify-between gap-3"
              >
                <div className="min-w-0 flex-1">
                  <div className="font-body font-semibold text-[15px] text-neutral-900 dark:text-white">{ins.title}</div>
                  <div className="mt-0.5 prose-body text-[13.5px] text-neutral-500 dark:text-neutral-400">
                    {ins.verdict || ins.summary}
                  </div>
                </div>
                <span className={tonePillCls(sig.key)}>{sig.label}</span>
              </button>
            )
          })}
        </div>
      )}

      {early.length > 0 && (
        <details className="pt-2">
          <summary className="cursor-pointer text-[10px] font-semibold uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
            Early research findings ({early.length}) — small studies, may not hold up
          </summary>
          <div className="mt-3 rounded-2xl border border-neutral-200 dark:border-neutral-800 divide-y divide-neutral-100 dark:divide-neutral-800 overflow-hidden">
            {early.map((ins) => (
              <button
                key={ins.id}
                type="button"
                onClick={() => onSelectInsight(ins)}
                className="w-full text-left px-4 py-3 hover:bg-neutral-50 dark:hover:bg-neutral-950 transition-colors flex items-baseline justify-between gap-3"
              >
                <div className="min-w-0 flex-1">
                  <div className="font-medium text-[14px] text-neutral-800 dark:text-neutral-200">{ins.title}</div>
                  <div className="mt-0.5 prose-body text-[13px] text-neutral-500 dark:text-neutral-400">
                    {ins.verdict || ins.summary}
                  </div>
                </div>
                <span className="text-xs text-neutral-400">›</span>
              </button>
            ))}
          </div>
        </details>
      )}
    </div>
  )
}

// ── 4. Genes vs. Reality Brief Drawer Body ───────────────────────────────────

export function GvrDrawerBody({
  row,
  onClose,
}: {
  row: RealityRow
  onClose: () => void
}) {
  const entry: PriorPhenotypeEntry = row.entry
  const brief = buildGvrBrief(entry, row.bucket, row.statusLabel)
  const latestEntries = Object.entries(entry.latest_observed ?? {})

  const borderTone =
    row.bucket === 'confirmed-high'
      ? 'border-l-red-500 dark:border-l-red-400'
      : row.bucket === 'actionable-med' || row.bucket === 'not-the-genes'
        ? 'border-l-amber-500 dark:border-l-amber-400'
        : row.bucket === 'explains-lab' || row.bucket === 'outperforming' || row.bucket === 'baseline'
          ? 'border-l-emerald-700 dark:border-l-emerald-400'
          : 'border-l-neutral-400 dark:border-l-neutral-600'

  const pillTone =
    row.bucket === 'confirmed-high'
      ? 'red'
      : row.bucket === 'actionable-med' || row.bucket === 'not-the-genes'
        ? 'amber'
        : row.bucket === 'explains-lab' || row.bucket === 'outperforming' || row.bucket === 'baseline'
          ? 'pine'
          : 'neutral'

  return (
    <div className="space-y-5">
      <DrawerHeaderBar
        onClose={onClose}
        left={
          <>
            <span className="text-[10px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
              Genes vs. Reality
            </span>
            <span className={tonePillCls(pillTone)}>{row.statusLabel}</span>
            <span className={tonePillCls('neutral')}>{row.priorSummary}</span>
          </>
        }
      />

      <h2 id="dna-drawer-heading" className="font-body text-2xl font-bold tracking-tight text-neutral-900 dark:text-white">
        {entry.prior_label || entry.entry_key}
      </h2>

      <div
        className={`rounded-xl border border-neutral-200 dark:border-neutral-800 border-l-[3px] ${borderTone} bg-neutral-50/70 dark:bg-neutral-950/70 px-4 py-3 text-[15px] font-medium prose-body text-neutral-900 dark:text-white`}
      >
        {brief.headline}
      </div>

      <div>
        <div className="text-[10px] font-semibold uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400 mb-1.5">
          How your genes and labs line up
        </div>
        <p className="prose-body text-[15px] text-neutral-700 dark:text-neutral-300">{brief.verdictDetail}</p>
      </div>

      {latestEntries.length > 0 && (
        <div>
          <div className="text-[10px] font-semibold uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400 mb-2">
            Your latest measurements
          </div>
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
            {latestEntries.map(([marker, v]) => {
              const flagged =
                (v.high != null && v.value > v.high) || (v.low != null && v.value < v.low)
              return (
                <div
                  key={marker}
                  className={`rounded-xl border p-3 ${
                    flagged && !v.context_only
                      ? 'border-red-200 dark:border-red-900/60 bg-red-50/50 dark:bg-red-950/20'
                      : 'border-neutral-200 dark:border-neutral-800 bg-neutral-50/60 dark:bg-neutral-950/60'
                  }`}
                >
                  <div
                    className={`text-[10px] font-semibold uppercase tracking-[0.12em] ${
                      flagged && !v.context_only
                        ? 'text-red-700 dark:text-red-400'
                        : 'text-neutral-500 dark:text-neutral-400'
                    }`}
                  >
                    {marker}
                    {v.context_only ? ' · context' : flagged ? ' · out of range' : ' · in range'}
                  </div>
                  <div className="mt-1 text-lg font-semibold tabular-nums text-neutral-900 dark:text-white">
                    {formatResultValue(v.value)}{' '}
                    {v.unit && <span className="text-xs font-normal text-neutral-500">{v.unit}</span>}
                  </div>
                  <div className="mt-0.5 text-[11px] tabular-nums text-neutral-500 dark:text-neutral-400">
                    {v.date ? formatDay(v.date) : ''}
                    {v.high != null ? ` · ref ${v.low != null ? `${v.low}–${v.high}` : `< ${v.high}`}` : ''}
                  </div>
                </div>
              )
            })}
          </div>
        </div>
      )}

      <div className="rounded-xl border border-emerald-200 dark:border-emerald-900/60 bg-emerald-50/50 dark:bg-emerald-950/20 p-4">
        <div className="text-[10px] font-semibold uppercase tracking-[0.14em] text-emerald-800 dark:text-emerald-300 mb-2">
          Instructions &amp; next steps
        </div>
        <ul className="list-disc pl-4 space-y-2">
          {brief.advice.map((tip, idx) => (
            <li key={idx} className="prose-body text-[14.5px] text-neutral-900 dark:text-white">
              {tip}
            </li>
          ))}
        </ul>
      </div>

      <div>
        <div className="text-[10px] font-semibold uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400 mb-1.5">
          What this marker actually measures
        </div>
        <p className="prose-body text-[14.5px] text-neutral-600 dark:text-neutral-400">{brief.whatItMeasures}</p>
      </div>

      {brief.history.length > 1 && (
        <details open className="pt-4 border-t border-neutral-100 dark:border-neutral-800">
          <summary className="cursor-pointer text-[10px] font-semibold uppercase tracking-[0.14em] text-neutral-600 dark:text-neutral-400">
            Recorded measurement history ({brief.history.length} readings)
          </summary>
          <div className="mt-3 rounded-xl border border-neutral-200 dark:border-neutral-800 overflow-x-auto">
            <table className="w-full text-xs">
              <thead>
                <tr className="bg-neutral-50 dark:bg-neutral-950 border-b border-neutral-200 dark:border-neutral-800 text-[10px] uppercase tracking-[0.12em] text-neutral-500 dark:text-neutral-400">
                  <th className="text-left px-3 py-2">Date</th>
                  <th className="text-left px-3 py-2">Marker</th>
                  <th className="text-left px-3 py-2">Value</th>
                  <th className="text-left px-3 py-2">Ref</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-neutral-100 dark:divide-neutral-800">
                {brief.history.slice(0, 14).map((h, idx) => (
                  <tr key={`${h.date}-${h.marker}-${idx}`}>
                    <td className="px-3 py-2 tabular-nums text-neutral-500 dark:text-neutral-400">{h.date}</td>
                    <td className="px-3 py-2 font-medium text-neutral-900 dark:text-white">{h.marker}</td>
                    <td
                      className={`px-3 py-2 tabular-nums font-semibold ${
                        h.flagged ? 'text-red-600 dark:text-red-400' : 'text-neutral-900 dark:text-white'
                      }`}
                    >
                      {formatResultValue(h.value)} {h.unit}
                    </td>
                    <td className="px-3 py-2 tabular-nums text-neutral-500 dark:text-neutral-400">{h.ref}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </details>
      )}

      {(row.observedPath || row.actionPath) && (
        <div className="pt-3 border-t border-neutral-100 dark:border-neutral-800 flex items-center gap-4 flex-wrap text-xs">
          {row.observedPath && (
            <Link
              to={row.observedPath}
              onClick={onClose}
              className="underline decoration-dotted underline-offset-2 text-neutral-700 dark:text-neutral-300 hover:text-neutral-900 dark:hover:text-white hover:decoration-solid"
            >
              Open full lab trend →
            </Link>
          )}
          {row.actionPath && row.actionLabel && (
            <Link
              to={row.actionPath}
              onClick={onClose}
              className="underline decoration-dotted underline-offset-2 text-neutral-700 dark:text-neutral-300 hover:text-neutral-900 dark:hover:text-white hover:decoration-solid"
            >
              {row.actionLabel}
            </Link>
          )}
        </div>
      )}

      <p className="text-[11px] leading-relaxed text-neutral-500 dark:text-neutral-400">
        Informational reference only — not a medical diagnosis or medical advice. Always review genetic findings and lab results with your physician.
      </p>
    </div>
  )
}

// ── 5. Drug-First Medication Profile Drawer Body ─────────────────────────────

export function MedicationProfileDrawerBody({
  profile,
  onClose,
}: {
  profile: MedicationProfile
  onClose: () => void
}) {
  return (
    <div className="space-y-5">
      <DrawerHeaderBar
        onClose={onClose}
        left={
          <>
            <span className="text-[10px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
              Medication profile
            </span>
            <span className={tonePillCls(profile.tone)}>{profile.severity}</span>
          </>
        }
      />

      <h2 id="dna-drawer-heading" className="font-body text-2xl font-bold tracking-tight text-neutral-900 dark:text-white">
        {profile.drugHeadline}
      </h2>

      <div
        className={`rounded-xl border border-neutral-200 dark:border-neutral-800 border-l-[3px] ${
          profile.priority ? 'border-l-amber-500 dark:border-l-amber-400' : 'border-l-neutral-400 dark:border-l-neutral-600'
        } bg-neutral-50/70 dark:bg-neutral-950/70 px-4 py-3 text-[14.5px] prose-body text-neutral-900 dark:text-white`}
      >
        {profile.specificDrugs}
      </div>

      <div className="rounded-xl border border-emerald-200 dark:border-emerald-900/60 bg-emerald-50/50 dark:bg-emerald-950/20 p-4">
        <div className="text-[10px] font-semibold uppercase tracking-[0.14em] text-emerald-800 dark:text-emerald-300 mb-1.5">
          What to tell your doctor or pharmacist
        </div>
        <p className="prose-body text-[15px] text-neutral-900 dark:text-white">“{profile.tellDoctor}”</p>
      </div>

      <div>
        <div className="text-[10px] font-semibold uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400 mb-1.5">
          What this means in plain English
        </div>
        <p className="prose-body text-[15px] text-neutral-700 dark:text-neutral-300">{profile.plainEnglish}</p>
      </div>

      {profile.recommendations.length > 0 && (
        <div>
          <div className="text-[10px] font-semibold uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400 mb-2">
            Official CPIC / FDA drug-by-drug guidance ({profile.recommendations.length})
          </div>
          <div className="rounded-xl border border-neutral-200 dark:border-neutral-800 divide-y divide-neutral-100 dark:divide-neutral-800">
            {profile.recommendations.slice(0, 12).map((r, idx) => (
              <div key={`${r.drug}-${idx}`} className="p-3.5 space-y-1">
                <div className="flex items-baseline justify-between gap-2 flex-wrap">
                  <span className="font-semibold text-[15px] text-neutral-900 dark:text-white">
                    {titleCase(r.drug)}
                  </span>
                  <span className={tonePillCls('neutral')}>
                    {r.source}
                    {r.classification ? ` · ${r.classification}` : ''}
                  </span>
                </div>
                <p className="prose-body text-[14px] text-neutral-700 dark:text-neutral-300">{r.recommendation}</p>
                {r.implications && (
                  <p className="prose-body text-[12.5px] text-neutral-500 dark:text-neutral-400">{r.implications}</p>
                )}
              </div>
            ))}
          </div>
        </div>
      )}

      <details className="pt-4 border-t border-neutral-100 dark:border-neutral-800">
        <summary className="cursor-pointer text-[10px] font-semibold uppercase tracking-[0.14em] text-neutral-600 dark:text-neutral-400">
          Underlying genetic calls ({profile.genes.length})
        </summary>
        <div className="mt-3 rounded-xl border border-neutral-200 dark:border-neutral-800 divide-y divide-neutral-100 dark:divide-neutral-800">
          {profile.genes.map((g) => (
            <div key={g.gene} className="px-3.5 py-2.5 flex items-baseline justify-between gap-3 flex-wrap text-xs">
              <span>
                <strong className="text-neutral-900 dark:text-white">{g.gene}</strong>{' '}
                <span className="text-neutral-500 dark:text-neutral-400 ml-1">
                  {formatStarAllele(g.diplotype)}
                </span>
              </span>
              <span className="text-neutral-700 dark:text-neutral-300">
                {g.phenotype || 'Variant detected'}
                {g.missing_min_depth != null ? ` · min depth ${g.missing_min_depth}×` : ''}
              </span>
            </div>
          ))}
        </div>
      </details>
    </div>
  )
}

export function apoeCardMeta(diplotype: string | null | undefined): {
  label: string
  tone: 'pine' | 'amber' | 'red' | 'neutral'
  summary: string
} {
  if (!diplotype) {
    return {
      label: 'Not determined',
      tone: 'neutral',
      summary: 'Your APOE diplotype could not be called from the available sites.',
    }
  }
  const norm = diplotype.toLowerCase().replace(/ε/g, 'e')
  const e4Matches = norm.match(/e4/g)
  if (e4Matches && e4Matches.length >= 2) {
    return {
      label: 'Two ε4 copies',
      tone: 'red',
      summary: 'Two ε4 copies — higher lifetime Alzheimer’s risk and stronger LDL response to saturated fat; cardiovascular risk factors matter extra.',
    }
  }
  if (e4Matches && e4Matches.length === 1) {
    return {
      label: 'One ε4 copy',
      tone: 'amber',
      summary: 'One ε4 copy — moderately higher late-onset Alzheimer’s risk and lipid sensitivity; vascular health, sleep, and exercise are key levers.',
    }
  }
  if (norm.includes('e2')) {
    return {
      label: 'Protective',
      tone: 'pine',
      summary: 'Carries an ε2 copy — generally associated with lower lifetime Alzheimer’s risk compared to the typical ε3/ε3 baseline.',
    }
  }
  return {
    label: 'Typical',
    tone: 'pine',
    summary: 'Two standard ε3 copies — typical baseline for Alzheimer’s risk and lipid metabolism, carried by roughly half of people.',
  }
}

/** Slide-over drawer for full APOE site calls (rs429358 & rs7412), read depth,
 *  chip coverage, and preference settings link. */
export function ApoeDrawerBody({
  data,
  onClose,
}: {
  data: ApoeResponse
  onClose: () => void
}) {
  const sites = Object.entries(data.sites ?? {})
  const chip = data.genome?.source === 'array'
  const missing = sites.filter(([, s]) => s.status === 'not_assayed').map(([r]) => r)
  const chipLine = !chip
    ? null
    : data.state === 'called'
      ? 'rs429358 and rs7412 assayed'
      : missing.length
        ? `${missing.join(' and ')} not assayed; APOE not determined`
        : null
  const meta = apoeCardMeta(data.status === 'called' ? data.diplotype : null)

  return (
    <div className="space-y-6">
      <DrawerHeaderBar
        left={
          <>
            <span className="text-[10px] font-semibold uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
              Brain &amp; Nervous System
            </span>
            <span className={tonePillCls(meta.tone)}>{meta.label}</span>
          </>
        }
        onClose={onClose}
      />

      <div>
        <h2
          id="dna-drawer-heading"
          className="font-body text-[24px] font-bold tracking-tight text-neutral-900 dark:text-white leading-tight"
        >
          APOE {data.status === 'called' && data.diplotype ? data.diplotype : '— not determined'}
        </h2>
        <div
          className={`mt-3 rounded-xl border-l-[3px] px-4 py-3.5 font-body text-[15.5px] font-medium leading-relaxed ${
            meta.tone === 'red'
              ? 'border-l-red-600 bg-red-50/70 dark:bg-red-950/30 text-neutral-900 dark:text-white'
              : meta.tone === 'amber'
                ? 'border-l-amber-500 bg-amber-50/70 dark:bg-amber-950/30 text-neutral-900 dark:text-white'
                : meta.tone === 'pine'
                  ? 'border-l-emerald-700 bg-emerald-50/60 dark:bg-emerald-950/30 text-neutral-900 dark:text-white'
                  : 'border-l-neutral-400 bg-neutral-50 dark:bg-neutral-950 text-neutral-900 dark:text-white'
          }`}
        >
          {meta.summary}
        </div>
      </div>

      {sites.length > 0 && (
        <div>
          <div className="text-[10px] font-semibold uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400 mb-2">
            Defining sites (GRCh38)
          </div>
          <div className="rounded-xl border border-neutral-200 dark:border-neutral-800 divide-y divide-neutral-100 dark:divide-neutral-800 overflow-hidden">
            {sites.map(([rsid, s]) => {
              const slot =
                chip && s.status === 'not_assayed' ? (
                  <NotTested />
                ) : s.genotype != null ? (
                  s.genotype
                ) : chip && s.status !== 'no_call' ? null : (
                  'no call'
                )
              return (
                <div key={rsid} className="px-4 py-3 flex items-baseline justify-between gap-3 flex-wrap text-xs tabular-nums">
                  <div>
                    <Link
                      to={`/variant/${encodeURIComponent(rsid)}`}
                      className="font-semibold text-neutral-900 dark:text-white underline decoration-dotted underline-offset-2 hover:decoration-solid"
                    >
                      {rsid}
                    </Link>
                    <span className="ml-2 text-neutral-500 dark:text-neutral-400">
                      {s.chrom}:{s.pos?.toLocaleString('en-US')}
                    </span>
                  </div>
                  <div className="text-neutral-700 dark:text-neutral-300">
                    {slot}
                    {!chip && (
                      <span className="ml-2 text-neutral-500 dark:text-neutral-400">
                        · {s.depth != null ? `${s.depth}×` : 'depth unknown'}
                      </span>
                    )}
                    {chip && s.status === 'no_call' && (
                      <span className="block text-neutral-500 dark:text-neutral-400">{NO_CALL_CHIP}</span>
                    )}
                  </div>
                </div>
              )
            })}
          </div>
          {chipLine && <CoverageLabel className="mt-2">{chipLine}</CoverageLabel>}
          {data.note && !chipLine && (
            <p className="mt-2 text-xs text-neutral-500 dark:text-neutral-400">{data.note}</p>
          )}
        </div>
      )}

      <div className="pt-4 border-t border-neutral-100 dark:border-neutral-800 flex items-center justify-between gap-3 flex-wrap text-xs text-neutral-500 dark:text-neutral-400">
        <span>You can show or hide APOE at any time.</span>
        <Link
          to={APOE_SETTINGS_PATH}
          className="underline decoration-dotted underline-offset-2 hover:text-neutral-900 dark:hover:text-white hover:decoration-solid"
        >
          Settings → Genome
        </Link>
      </div>
    </div>
  )
}
