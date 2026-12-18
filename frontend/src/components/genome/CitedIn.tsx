import { Link } from 'react-router-dom'
import { FindingCard } from './FindingCard'
import { TierBadge } from '../common/TierBadge'
import { insightPath } from '../../lib/backLink'
import type { CitedInsight } from '../../types'

/**
 * "Cited in" on the variant page (HUD-367; THEME.md "Genetic findings"):
 * the insights that rest on this variant, by title and evidence tier only.
 * The verdict is the insight's to say, on /dna, so it is not restated here.
 * Each row opens that insight there, in its domain, highlighted. Nothing
 * when no insight cites the variant.
 */
export function CitedIn({ items }: { items: CitedInsight[] | null | undefined }) {
  if (!items?.length) return null
  return (
    <FindingCard label="Cited in" aside={items.length}>
      {items.map((ins) => (
        <Link
          key={ins.id}
          to={insightPath(ins.domain, ins.id)}
          className="flex items-baseline gap-3 px-4 sm:px-5 py-3 hover:bg-neutral-50 dark:hover:bg-neutral-900/60 transition-colors"
          data-row="cited-in"
        >
          <span className="flex-1 min-w-0 text-sm font-semibold text-neutral-900 dark:text-white">{ins.title}</span>
          <TierBadge tier={ins.evidence_tier} />
          <span aria-hidden="true" className="shrink-0 text-neutral-400 dark:text-neutral-500">›</span>
        </Link>
      ))}
    </FindingCard>
  )
}
