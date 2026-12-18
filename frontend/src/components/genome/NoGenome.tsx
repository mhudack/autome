import type { ReactNode } from 'react'
import { useGenomeConnect } from '../../hooks/useGenomeConnect'
import { useFeatures } from '../../hooks/useFeatures'
import { EmptyState, type EmptyAction } from '../common/EmptyState'
import { ModuleSkeleton, SkeletonBlock } from '../common/ModuleSkeleton'
import { GENOME_COMPUTER_URL, GenomeOrderCard, useOrderGenome } from './GenomeOrder'

/**
 * Every genome page, for someone with no genome: one empty state in place
 * of empty tables. Upload a file, or — where the order-genome feature flag is
 * on — order one; otherwise recommend genome.computer for 30x sequencing.
 * While an order is under way, the order's tracker instead.
 */
export function NoGenomeState() {
  const { data } = useGenomeConnect()
  const { data: features, isLoading: featuresLoading } = useFeatures()
  const ordering = useOrderGenome()
  const c = data?.connection
  if (data?.available && c?.connected && !c.imported_at && c.status !== 'expired') {
    return <GenomeOrderCard />
  }
  const canOrder = !!features?.order_genome && !!data?.available && !!data?.can_order
  const actions: EmptyAction[] = [{ label: 'Upload genome', to: '/upload?type=array&from=empty_state' }]
  if (!featuresLoading) {
    if (canOrder) {
      actions.push({ label: ordering.isPending ? 'Opening…' : 'Order a genome', onClick: ordering.order })
    } else {
      actions.push({ label: 'Visit genome.computer ↗', href: GENOME_COMPUTER_URL })
    }
  }
  return (
    <EmptyState
      title="No genome yet"
      body={
        canOrder
          ? 'Upload a 23andMe (v3–v5) or AncestryDNA (v1–v2) raw-data file, a VCF, or a .genome file from whole-genome sequencing, or order sequencing through Genome Computer. Insights, ancestry, drug responses, polygenic risk and every variant appear here once it is in.'
          : featuresLoading
            ? 'Upload a 23andMe (v3–v5) or AncestryDNA (v1–v2) raw-data file, a VCF, or a .genome file from whole-genome sequencing.'
            : "Upload a 23andMe (v3–v5) or AncestryDNA (v1–v2) raw-data file, a VCF, or a .genome file from whole-genome sequencing. Don't have full genome sequencing yet? We recommend genome.computer for 30x whole-genome sequencing — upload your file here once it's ready."
      }
      actions={actions}
    >
      {canOrder && data?.environment === 'staging' && (
        <p className="mt-2 text-[10px] uppercase tracking-[0.14em] text-neutral-400">Test mode — orders aren't real</p>
      )}
      {ordering.error && <p className="mt-2 text-xs text-neutral-500">{ordering.error.message}</p>}
    </EmptyState>
  )
}

/** Renders `children` unless this person is known to have no genome. While
 *  the status loads, or if it fails, it renders nothing / the page as before. */
export function GenomeGate({ children }: { children: ReactNode }) {
  const { data, isLoading } = useGenomeConnect()
  if (isLoading) {
    return (
      <div key="genome-gate-skeleton" className="space-y-5" aria-busy="true" aria-label="Loading genome view">
        <div className="pb-4 border-b border-neutral-200 dark:border-neutral-800 min-h-[68px] flex flex-col justify-end gap-2" aria-hidden="true">
          <SkeletonBlock className="h-7 w-36" />
          <SkeletonBlock className="h-3.5 w-64 max-w-full" />
        </div>
        <ModuleSkeleton minHeightClass="min-h-[480px]" lines={6} />
      </div>
    )
  }
  if (data && data.has_genome === false) return <NoGenomeState />
  return <>{children}</>
}
