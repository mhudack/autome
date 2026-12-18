import { Link } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import type { PriorPhenotypeEntry, PriorPhenotypeResponse } from '../../types'
import { TierBadge } from './TierBadge'
import { useUnits } from '../../hooks/useUnits'
import { formatBodyWeight, type BodyWeightUnit } from '../../lib/units'
import { DNA_INSIGHTS_STALE_MS } from '../../lib/dnaInsights'
import { PRIOR_PHENOTYPE_QUERY_KEY, fetchPriorPhenotype } from '../../lib/dnaPrefetch'

/** An observed reading with its unit; a body weight the server sends in kg
 *  is shown in the person's unit (HUD-425). Any other unit as sent. */
function observed(v: { value: number | string; unit?: string | null }, wu: BodyWeightUnit): string {
  if (v.unit === 'kg' && typeof v.value === 'number') return formatBodyWeight(v.value, wu)
  return `${v.value}${v.unit ? ` ${v.unit}` : ''}`
}

/** Every genetic prior evaluated against the measurements it predicts. */
export function usePriorPhenotype() {
  return useQuery<PriorPhenotypeResponse>({
    queryKey: PRIOR_PHENOTYPE_QUERY_KEY,
    queryFn: fetchPriorPhenotype,
    staleTime: DNA_INSIGHTS_STALE_MS,
  })
}

const STATUS_LABEL: Record<PriorPhenotypeEntry['status'], string> = {
  concordant: 'concordant',
  'discordant-high': 'discordant · monitor',
  'discordant-low': 'discordant · not the genes',
  'insufficient-data': 'not evaluable',
}

/**
 * The genetic prior beside an observed measure: percentile and tier for a
 * score, genotype and depth for a variant site, and the stage's verdict.
 * Weight, not hue: a discordance is ink, concordance and gaps are muted.
 */
export function PriorLine({ entry, showObserved = false }: { entry: PriorPhenotypeEntry; showObserved?: boolean }) {
  const wu = useUnits().body_weight
  const prs = entry.prior_value?.prs
  const pgx = entry.prior_value?.pgx
  const sites = entry.prior_value?.sites
  const strong = entry.status.startsWith('discordant')
  return (
    <div className="mt-2 text-[11px] leading-snug text-neutral-600 dark:text-neutral-400" title={entry.rule ?? undefined}>
      <span className="text-neutral-400 dark:text-neutral-500 uppercase tracking-[0.12em] text-[9px] mr-1.5">genetic prior</span>
      <TierBadge tier={entry.prior_tier} className="mr-1.5" />
      {entry.prior_available ? (
        <>
          {pgx && (
            <Link to="/dna?tab=medications" className="hover:text-neutral-900 dark:hover:text-white">
              {pgx.gene} {pgx.diplotype}{pgx.phenotype ? ` · ${pgx.phenotype}` : ''}
            </Link>
          )}
          {prs && (
            <Link to="/dna?tab=scores" className="hover:text-neutral-900 dark:hover:text-white">
              {pgx ? ' · ' : ''}
              {entry.prior_label} · {Math.round(prs.percentile)}th percentile
            </Link>
          )}
          {sites && sites.length > 0 && (
            <span>
              {pgx || prs ? ' · ' : ''}
              {sites.map((s, i) => (
                <span key={s.rsid}>
                  {i > 0 && ', '}
                  <Link to={`/variant/${encodeURIComponent(s.rsid)}`} className="hover:text-neutral-900 dark:hover:text-white">
                    {s.name ?? s.rsid}
                  </Link>{' '}
                  {s.alleles ?? (s.status === 'hom_ref' ? 'reference' : s.copies === 2 ? '2 copies' : s.copies === 1 ? '1 copy' : 'not called')}
                  {s.depth != null ? ` ${s.depth}×` : ''}
                </span>
              ))}
            </span>
          )}
        </>
      ) : (
        <span>
          {entry.prior_label}: no genetic prior available
          {entry.prior_value?.note ? ` (${entry.prior_value.note})` : ''}
        </span>
      )}
      <span className="mx-1 text-neutral-300 dark:text-neutral-700">·</span>
      <span className={strong ? 'font-semibold text-neutral-900 dark:text-white' : ''}>{STATUS_LABEL[entry.status]}</span>
      {showObserved && entry.latest_observed && Object.keys(entry.latest_observed).length > 0 && (
        <span>
          <span className="mx-1 text-neutral-300 dark:text-neutral-700">·</span>
          {Object.entries(entry.latest_observed)
            .map(([k, v]) => `${k} ${observed(v, wu)} (${v.date})`)
            .join(', ')}
        </span>
      )}
    </div>
  )
}
