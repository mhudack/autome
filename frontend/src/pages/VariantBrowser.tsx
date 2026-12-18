import { useState, useCallback, useMemo } from 'react'
import { Link } from 'react-router-dom'
import { useBackHere } from '../hooks/useBackHere'
import { useNarrow } from '../hooks/useNarrow'
import { SOURCE_LABEL } from '../lib/dnaSources'
import { useInfiniteVariants } from '../hooks/useVariants'
import { SortableHeader, useTableState } from '../components/common/DataTable'
import { MagnitudeBadge } from '../components/variants/MagnitudeBadge'
import { ReputeBadge } from '../components/variants/ReputeBadge'
import { GenotypeDisplay } from '../components/variants/GenotypeDisplay'
import { BrowserPage } from '../components/common/BrowserPage'
import { ACTION_PILL_CLS } from '../components/common/controls'
import type { VariantFilters } from '../services/api'

export function VariantBrowser() {
  const narrow = useNarrow('md')
  const backHere = useBackHere(SOURCE_LABEL.browse)
  const [serverFilters, setServerFilters] = useState<Omit<VariantFilters, 'page'>>({
    page_size: 100,
    sort_by: 'magnitude',
    sort_order: 'desc',
    // Default to annotated. Unannotated variants are the overwhelming majority
    // — 5M rows with nothing to say about them — so an unfiltered browser opens
    // on noise. The dropdown showed "Annotated" by default before this, while
    // the query wasn't actually filtering; the control now tells the truth.
    has_annotation: true,
  })

  const { sortKey, sortDirection, handleSort } = useTableState()

  const { data, fetchNextPage, hasNextPage, isFetchingNextPage, isLoading, isError } =
    useInfiniteVariants(serverFilters)

  const allVariants = useMemo(() => data?.pages.flatMap((page) => page.data) ?? [], [data])
  const totalCount = data?.pages[0]?.total ?? 0

  // Sorting is server-side, so a sort change has to reach the query too.
  const handleSortChange = useCallback(
    (key: string) => {
      handleSort(key)
      const serverSortKey = key === 'chrom' || key === 'pos' ? 'chrom_pos' : key
      const newDirection = sortKey === key && sortDirection === 'desc' ? 'asc' : 'desc'
      setServerFilters((prev) => ({
        ...prev,
        sort_by: serverSortKey,
        sort_order: newDirection,
      }))
    },
    [handleSort, sortKey, sortDirection]
  )

  if (isError) {
    return (
      <div className="text-center py-12 space-y-4">
        <h3 className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white">
          No DNA data
        </h3>
        <p className="text-neutral-600 dark:text-neutral-400 max-w-md mx-auto">
          Upload a VCF file to analyze your genetic variants and explore SNPedia annotations.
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
      <div className="hidden sm:block w-20 shrink-0">Repute</div>
      <div className="w-14 shrink-0 text-right">
        <SortableHeader
          label="Mag"
          sortKey="magnitude"
          currentSort={sortKey}
          currentDirection={sortDirection}
          onSort={handleSortChange}
        />
      </div>
      <div className="hidden md:block w-56 shrink-0 pl-4">
        <SortableHeader
          label="rsID · Locus · Genotype"
          sortKey="rsid"
          currentSort={sortKey}
          currentDirection={sortDirection}
          onSort={handleSortChange}
        />
      </div>
    </div>
  )

  return (
    <BrowserPage
      title="SNPedia"
      total={totalCount}
      unit="variants"
      header={header}
      rows={allVariants}
      rowKey={(v) => v.id}
      rowHeight={narrow ? 68 : 52}
      isLoading={isLoading}
      hasNextPage={!!hasNextPage}
      isFetchingNextPage={isFetchingNextPage}
      fetchNextPage={fetchNextPage}
      loaded={allVariants.length}
      emptyMessage="No annotated variants found."
      renderRow={(variant) => (
        <Link
          to={`/variant/${variant.rsid || variant.id}`}
          state={backHere}
          className="flex h-full items-center px-3 border-b border-neutral-100 dark:border-neutral-800 hover:bg-neutral-50 dark:hover:bg-neutral-900/60 transition-colors"
        >
          <div className="flex-1 min-w-0 pr-3">
            <div className="text-xs leading-snug text-neutral-700 dark:text-neutral-300 truncate">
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
  )
}
