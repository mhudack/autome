import { useEffect } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { InsightsSection } from './Insights'
import { GenomeGate } from '../genome/NoGenome'
import { ApoeChoice } from '../genome/ApoeChoice'
import { GenomeOrderCard } from '../genome/GenomeOrder'
import { prefetchDnaInsights } from '../../lib/dnaPrefetch'

/**
 * DNA Insights tab mounted inside `/insights?tab=dna`.
 * Wraps the clinical DNA standouts, Genes vs. Reality, and body-system
 * directory inside `<GenomeGate>` so users without a genome see the
 * standard upload/order empty state gracefully, while users who haven't
 * made their APOE choice yet can make it right here.
 *
 * Kicks off `dna/insights`, `prior-phenotype`, `genome/qc`, and `preferences`
 * in parallel on mount so `<GenomeGate>` and `<GenesVsRealityCard>` never
 * stack sequential network waterfalls (HUD-546).
 */
export default function DnaInsightsTab() {
  const queryClient = useQueryClient()
  useEffect(() => {
    prefetchDnaInsights(queryClient, { eager: true })
  }, [queryClient])

  return (
    <GenomeGate>
      <div className="space-y-5">
        <div className="print:hidden">
          <ApoeChoice />
        </div>
        <GenomeOrderCard />
        <InsightsSection />
      </div>
    </GenomeGate>
  )
}
