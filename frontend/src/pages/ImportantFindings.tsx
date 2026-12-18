import { useMemo } from 'react'
import { useSearchParams, Link } from 'react-router-dom'
import { useNarrow } from '../hooks/useNarrow'
import { useInfiniteImportantVariants } from '../hooks/useVariants'
import { SortableHeader, useTableState, sortData } from '../components/common/DataTable'
import { MagnitudeBadge } from '../components/variants/MagnitudeBadge'
import { ReputeBadge } from '../components/variants/ReputeBadge'
import { GenotypeDisplay } from '../components/variants/GenotypeDisplay'
import { NotableFindings } from '../components/variants/NotableFindings'
import { BrowserPage } from '../components/common/BrowserPage'
import { ACTION_PILL_CLS } from '../components/common/controls'
import type { Variant } from '../types'

export function ImportantFindings() {
  const narrow = useNarrow('md')
  const [searchParams] = useSearchParams()
  const repute = searchParams.get('repute') || undefined

  const { data, fetchNextPage, hasNextPage, isFetchingNextPage, isLoading, isError } =
    useInfiniteImportantVariants(2.0, repute)

  const allVariants = useMemo(() => data?.pages.flatMap((p) => p.data) ?? [], [data])
  const totalCount = data?.pages[0]?.total ?? 0

  const { sortKey, sortDirection, handleSort } = useTableState('magnitude', 'desc')

  const getValue = (item: Variant, key: string): string | number | null => {
    switch (key) {
      case 'chrom': return item.chrom
      case 'pos': return item.pos
      case 'rsid': return item.rsid
      case 'genotype': return item.genotype
      case 'magnitude': return item.magnitude
      case 'repute': return item.repute
      case 'summary': return item.summary
      default: return null
    }
  }

  const processedData = useMemo(
    () => sortData(allVariants, sortKey, sortDirection, getValue),
    [allVariants, sortKey, sortDirection]
  )

  if (isError) {
    return (
      <div className="text-center py-12 space-y-4">
        <h3 className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white">
          No DNA data
        </h3>
        <p className="text-neutral-600 dark:text-neutral-400 max-w-md mx-auto">
          Upload a VCF file to discover important genetic findings from SNPedia.
        </p>
        <Link
          to="/upload?type=genome&from=empty_state"
          className={`${ACTION_PILL_CLS} inline-block mt-4`}
        >
          Upload DNA File
        </Link>
      </div>
    )
  }

  const header = (
    <div className="flex items-center px-3 py-2 border-b border-neutral-100 dark:border-neutral-800 text-[10px] font-semibold text-neutral-400 dark:text-neutral-500 uppercase tracking-[0.12em]">
      {/* What the variant means comes first; the identifiers that let you look
          it up are filing information and sit at the end. */}
      <div className="flex-1 min-w-0 pr-3">Description</div>
      <div className="hidden sm:block w-20 shrink-0">
        <SortableHeader
          label="Repute"
          sortKey="repute"
          currentSort={sortKey}
          currentDirection={sortDirection}
          onSort={handleSort}
        />
      </div>
      <div className="w-14 shrink-0 text-right">
        <SortableHeader
          label="Mag"
          sortKey="magnitude"
          currentSort={sortKey}
          currentDirection={sortDirection}
          onSort={handleSort}
        />
      </div>
      <div className="hidden md:block w-56 shrink-0 pl-4">
        <SortableHeader
          label="rsID · Locus · Genotype"
          sortKey="rsid"
          currentSort={sortKey}
          currentDirection={sortDirection}
          onSort={handleSort}
        />
      </div>
    </div>
  )

  return (
    <>
      <NotableFindings />
      <BrowserPage
        title="Important Findings"
        total={totalCount}
        unit="variants"
        header={header}
        rows={processedData}
        rowKey={(v) => v.id}
        rowHeight={narrow ? 68 : 52}
        isLoading={isLoading}
        hasNextPage={!!hasNextPage}
        isFetchingNextPage={isFetchingNextPage}
        fetchNextPage={fetchNextPage}
        loaded={allVariants.length}
        emptyMessage="No important variants found."
        renderRow={(variant) => (
          <Link
            to={`/variant/${variant.rsid || variant.id}`}
            className="flex h-full items-center px-3 border-b border-neutral-100 dark:border-neutral-800 hover:bg-neutral-50 dark:hover:bg-neutral-900/60 transition-colors"
          >
            <div className="flex-1 min-w-0 pr-3">
              <div
                className="text-xs leading-snug text-neutral-700 dark:text-neutral-300 truncate"
                title={variant.summary || undefined}
              >
                {variant.summary || <span className="text-neutral-300 dark:text-neutral-700">—</span>}
              </div>
              <div className="md:hidden mt-0.5 flex items-center gap-1.5 text-[10px] tabular-nums text-neutral-400 dark:text-neutral-500 truncate">
                <span className="truncate">{variant.rsid || '—'}</span>
                <span className="text-neutral-300 dark:text-neutral-700">·</span>
                <GenotypeDisplay
                  genotype={variant.genotype}
                  refAllele={variant.ref}
                  alt={variant.alt}
                  zygosity={variant.zygosity}
                />
                {variant.repute && (
                  <span className="sm:hidden inline-flex items-center gap-1.5 shrink-0">
                    <span className="text-neutral-300 dark:text-neutral-700">·</span>
                    <ReputeBadge repute={variant.repute} size="sm" />
                  </span>
                )}
              </div>
            </div>
            <div className="hidden sm:block w-20 shrink-0">
              <ReputeBadge repute={variant.repute} size="sm" />
            </div>
            <div className="w-14 shrink-0 text-right">
              <MagnitudeBadge value={variant.magnitude} size="sm" source={variant.magnitude_source} />
            </div>
            {/* Filing information: what you'd use to look the variant up, not
                what it tells you. Quiet, tabular, one group. */}
            <div className="hidden md:block w-56 shrink-0 pl-4 text-[10px] tabular-nums text-neutral-400 dark:text-neutral-500 truncate">
              {variant.rsid || '—'}
              <span className="mx-1 text-neutral-300 dark:text-neutral-700">·</span>
              {variant.chrom?.replace('chr', '')}:{variant.pos?.toLocaleString('en-US')}
              <span className="mx-1 text-neutral-300 dark:text-neutral-700">·</span>
              <GenotypeDisplay
                genotype={variant.genotype}
                refAllele={variant.ref}
                alt={variant.alt}
                zygosity={variant.zygosity}
              />
            </div>
          </Link>
        )}
      />
    </>
  )
}
