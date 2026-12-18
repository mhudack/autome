import { Link } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import { INSIGHTS_QUERY_KEY, bodyDnaSummary, fetchInsights } from '../../lib/dnaInsights'
import { useApoePreference } from '../../hooks/useApoePreference'
import { useGenomeConnect } from '../../hooks/useGenomeConnect'
import { GenesVsRealityCard } from './GenesVsRealityCard'

/** Dashboard card (HUD-328): the way into Body DNA once a genome is
 *  processed. Surfaces Genes vs. Reality alongside domain counts, quick links
 *  to Check a medication and the 1-page Doctor Summary, and up to two trait-led
 *  highlights. Until the APOE choice is made it names that choice as the first
 *  step and shows no findings; the server holds APOE-derived ones back once it
 *  is "hide". */
export function BodyDnaCard() {
  const genome = useGenomeConnect()
  const hasGenome = genome.data?.has_genome === true
  const apoe = useApoePreference()
  const insights = useQuery({ queryKey: INSIGHTS_QUERY_KEY, queryFn: fetchInsights, enabled: hasGenome && apoe.value !== 'ask' })

  if (!hasGenome || !apoe.value) return null
  const asking = apoe.value === 'ask'
  const summary = bodyDnaSummary(insights.data)

  return (
    <div className="space-y-4">
      {!asking && <GenesVsRealityCard compact limit={4} />}
      <section className="rounded-2xl border border-neutral-200 dark:border-neutral-800 bg-white dark:bg-black p-4 sm:p-5 space-y-3">
        <Link to="/dna" className="flex items-center justify-between gap-3 group">
          <h2 className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white">DNA</h2>
          <span className="text-sm text-neutral-500 dark:text-neutral-400 group-hover:text-neutral-900 dark:group-hover:text-white transition-colors">
            {asking ? 'APOE choice' : summary.total === 1 ? '1 finding' : summary.total > 1 ? `${summary.total} findings` : ''} →
          </span>
        </Link>
        {!asking && summary.total > 0 && (
          <>
            <p className="text-sm text-neutral-500 dark:text-neutral-400">
              {summary.counts.map((c) => `${c.label} ${c.count}`).join(' · ')}
            </p>
            {summary.highlights.map((h) => (
              <Link
                key={h.id}
                to={`/insights?tab=dna&domain=${encodeURIComponent(h.domain)}&highlight=${h.id}`}
                className="block text-[15px] prose-body text-neutral-700 dark:text-neutral-300 hover:text-neutral-900 dark:hover:text-white"
              >
                <span className="font-medium">{h.title}</span>
                {h.verdict ? ` · ${h.verdict}` : ''}
              </Link>
            ))}
          </>
        )}
        {!asking && (
          <div className="pt-2 border-t border-neutral-100 dark:border-neutral-800 flex flex-wrap gap-x-4 gap-y-1 text-[11px] uppercase tracking-[0.12em] text-neutral-500 dark:text-neutral-400">
            <Link to="/dna?tab=medications" className="underline decoration-dotted underline-offset-2 hover:text-neutral-900 dark:hover:text-white hover:decoration-solid">
              Check a medication →
            </Link>
            <Link to="/summary/doctor" className="underline decoration-dotted underline-offset-2 hover:text-neutral-900 dark:hover:text-white hover:decoration-solid">
              Doctor summary →
            </Link>
          </div>
        )}
      </section>
    </div>
  )
}
