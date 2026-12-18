import { useInfiniteTraitVariants } from '../hooks/useVariants'
import { VariantRow } from '../components/variants/VariantRow'
import { BrowserPage } from '../components/common/BrowserPage'
import { CoverageLabel } from '../components/genome/CoverageLabel'
import { useGenomeSource } from '../hooks/useGenomeSource'

export function Traits() {
  const { data, fetchNextPage, hasNextPage, isFetchingNextPage, isLoading, isError } =
    useInfiniteTraitVariants()

  const { isArray, chipLabel } = useGenomeSource()
  const rows = data?.pages.flatMap((p) => p.data) ?? []
  const totalCount = data?.pages[0]?.total ?? 0

  if (isError) {
    return (
      <div className="text-center py-12">
        <p className="text-red-600 dark:text-red-400">Failed to load traits.</p>
      </div>
    )
  }

  const header = (
    <div className="flex items-center px-3 py-2 border-b border-neutral-100 dark:border-neutral-800 text-[10px] font-semibold text-neutral-400 dark:text-neutral-500 uppercase tracking-[0.12em]">
      <div className="flex-1 min-w-0 pr-3">Description</div>
      <div className="w-20 shrink-0">Repute</div>
      <div className="w-14 shrink-0 text-right">Mag</div>
      <div className="w-56 shrink-0 pl-4">rsID · Locus · Genotype</div>
    </div>
  )

  const description = (
    <>
      SNPedia variants filed under observable traits: hair color, taste perception, earwax
      type and other physical characteristics.
      {isArray && (
        <CoverageLabel className="mt-1">{chipLabel} array genotypes</CoverageLabel>
      )}
    </>
  )

  return (
    <BrowserPage
      title="Physical Traits"
      total={totalCount}
      unit="variants"
      description={description}
      header={header}
      rows={rows}
      rowKey={(v) => v.id}
      isLoading={isLoading}
      hasNextPage={!!hasNextPage}
      isFetchingNextPage={isFetchingNextPage}
      fetchNextPage={fetchNextPage}
      emptyMessage={isArray
        ? `No trait variant calls at the positions the ${chipLabel} chip assayed.`
        : 'No trait variants found. Run the SNPedia annotation pipeline to populate trait data.'}
      renderRow={(variant) => <VariantRow variant={variant} />}
    />
  )
}
