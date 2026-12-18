import { FindingCard } from '../genome/FindingCard'
import { TierBadge } from '../common/TierBadge'
import type { Reconciliation } from '../../lib/dnaInsights'

/**
 * Findings that point opposite ways on one biomarker, shown once (HUD-333):
 * both findings, the person's own lab result, which finding it agrees with,
 * and the one measurement that would settle it. Built server-side
 * (services/insight_reconcile.py); this only lays it out.
 */
function formatRange(low: number | null, high: number | null): string {
  if (low != null && high != null) return ` (range ${low}–${high})`
  if (high != null) return ` (range ≤ ${high})`
  if (low != null) return ` (range ≥ ${low})`
  return ''
}

export function ReconciledCard({ card }: { card: Reconciliation }) {
  return (
    <FindingCard label={`${card.label}: two findings`} aside="Reconciled">
      {card.findings.map((f) => (
        <div key={f.insight_id} className="px-4 sm:px-5 py-3 space-y-1" data-role={f.role}>
          <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-sm font-medium text-neutral-900 dark:text-white">
            <span>{f.title}</span>
            <TierBadge tier={f.evidence_tier} />
            <span className="text-[10px] uppercase tracking-[0.14em] font-normal text-neutral-500 dark:text-neutral-400">
              {f.confidence}
              {card.lab_agrees_with === f.insight_id ? ' · same direction as your lab' : ''}
            </span>
          </div>
          {f.summary && <p className="text-sm text-neutral-600 dark:text-neutral-300">{f.summary}</p>}
        </div>
      ))}
      {card.labs.length > 0 && (
        <div className="px-4 sm:px-5 py-3 space-y-0.5" data-part="labs">
          {card.labs.map((l) => (
            <p key={l.marker ?? ''} className="text-sm tabular-nums text-neutral-900 dark:text-white">
              {l.marker} {l.value} {l.unit}
              {formatRange(l.reference_low, l.reference_high)}
              {l.status ? `, ${l.status}` : ''}
              {l.date ? ` · ${l.date}` : ''}
            </p>
          ))}
        </div>
      )}
      <div className="px-4 sm:px-5 py-3 space-y-1">
        <p className="text-sm text-neutral-700 dark:text-neutral-200">{card.explanation}</p>
        <p className="text-sm text-neutral-900 dark:text-white">{card.next_step}</p>
        {card.see_clinician && <p className="text-sm text-neutral-700 dark:text-neutral-200">{card.see_clinician}</p>}
      </div>
    </FindingCard>
  )
}
