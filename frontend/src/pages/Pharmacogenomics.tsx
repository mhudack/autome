import { useMemo } from 'react'
import { Link } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import { useInfinitePharmGKBVariants } from '../hooks/useVariants'
import { SortableHeader, useTableState, sortData } from '../components/common/DataTable'
import { GenotypeDisplay } from '../components/variants/GenotypeDisplay'
import { BrowserPage } from '../components/common/BrowserPage'
import { formatDay } from '../lib/datetime'
import { useNarrow } from '../hooks/useNarrow'
import { useBackHere } from '../hooks/useBackHere'
import { SOURCE_LABEL } from '../lib/dnaSources'
import type { BundleResponse, PharmGKBVariant } from '../types'

const DATE_OPTS: Intl.DateTimeFormatOptions = { month: 'short', day: 'numeric', year: 'numeric' }

// PharmCAT's CPIC diplotypes moved to /dna, under the Medications insights
// (HUD-367; components/genome/CpicDiplotypes.tsx). This tab keeps the
// bundle's own PGx calls and the PharmGKB browser.

/**
 * What the newest imported .genome bundle shipped with: the PGx calls and
 * polygenic scores its producer computed, dated by the bundle, so they can
 * be read against PharmCAT's calls on /dna and the PRS page.
 */
function BundleSection() {
  const { data } = useQuery<BundleResponse>({
    queryKey: ['genome', 'bundle'],
    queryFn: async () => {
      const r = await fetch('/api/genome/bundle', { credentials: 'include' })
      if (!r.ok) throw new Error(`bundle ${r.status}`)
      return r.json()
    },
    staleTime: 60 * 60 * 1000,
  })

  const b = data?.bundle
  if (!b) return null
  const pgx = Array.isArray(b.pgx_calls) ? b.pgx_calls : []
  const prs = Array.isArray(b.prs_scores) ? b.prs_scores : []
  if (pgx.length === 0 && prs.length === 0) return null

  const provenance = [
    b.filename,
    b.pipeline_version ? `pipeline ${b.pipeline_version}` : null,
    b.generated_at ? `generated ${formatDay(b.generated_at, DATE_OPTS)}` : null,
  ]
    .filter(Boolean)
    .join(' · ')

  return (
    <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 overflow-hidden mb-4">
      <div className="px-4 py-2.5 border-b border-neutral-100 dark:border-neutral-800 flex items-baseline justify-between gap-3 flex-wrap">
        <h2 className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white">
          From your .genome bundle
        </h2>
        <span className="text-[10px] uppercase tracking-[0.14em] tabular-nums text-neutral-500 dark:text-neutral-400 truncate max-w-full">
          {provenance}
        </span>
      </div>

      {pgx.length > 0 && (
        <>
          <div className="px-4 py-1.5 text-[10px] uppercase tracking-[0.12em] text-neutral-400 dark:text-neutral-500 border-b border-neutral-100 dark:border-neutral-800">
            PGx calls · {pgx.length}
            {pgx[0]?.caller && ` · ${pgx[0].caller}${pgx[0].caller_version ? ` ${pgx[0].caller_version}` : ''}`}
          </div>
          {pgx.map((c, i) => (
            <div
              key={`${c.gene_symbol ?? c.gene ?? i}-${i}`}
              className="flex items-baseline gap-3 px-4 py-2 border-b border-neutral-100 dark:border-neutral-800"
            >
              <span className="w-24 shrink-0 text-xs font-medium text-neutral-900 dark:text-white">
                {c.gene_symbol ?? c.gene ?? '—'}
              </span>
              <span className="w-44 shrink-0 text-xs tabular-nums text-neutral-700 dark:text-neutral-300 truncate">
                {c.diplotype ?? '—'}
              </span>
              {c.cpic_level && (
                <span className="w-20 shrink-0 text-[10px] uppercase tracking-[0.12em] text-neutral-400 dark:text-neutral-500">
                  CPIC {c.cpic_level}
                </span>
              )}
              <span className="flex-1 min-w-0 truncate text-xs text-neutral-500 dark:text-neutral-400">
                {[c.phenotype, c.affected_drugs?.length ? c.affected_drugs.join(', ') : null]
                  .filter(Boolean)
                  .join(' · ') || '—'}
              </span>
            </div>
          ))}
        </>
      )}

      {prs.length > 0 && (
        <>
          <div className="px-4 py-1.5 text-[10px] uppercase tracking-[0.12em] text-neutral-400 dark:text-neutral-500 border-b border-neutral-100 dark:border-neutral-800">
            Polygenic scores · {prs.length}
          </div>
          {prs.map((s, i) => (
            <div
              key={`${s.training_source ?? s.trait ?? i}-${i}`}
              className="flex items-baseline gap-3 px-4 py-2 border-b border-neutral-100 dark:border-neutral-800 last:border-b-0"
            >
              <span className="flex-1 min-w-0 truncate text-xs font-medium text-neutral-900 dark:text-white">
                {s.trait ?? '—'}
              </span>
              <span className="w-20 shrink-0 text-right text-xs tabular-nums text-neutral-900 dark:text-white">
                {s.percentile != null ? (
                  <>
                    {Math.round(s.percentile)}
                    <span className="ml-0.5 text-[10px] uppercase tracking-[0.12em] text-neutral-400">pct</span>
                  </>
                ) : (
                  '—'
                )}
              </span>
              <span className="w-56 shrink-0 text-right text-[10px] tabular-nums text-neutral-400 dark:text-neutral-500 truncate">
                {[
                  s.score_value != null ? `score ${s.score_value}` : null,
                  s.reference_population ? `vs ${s.reference_population}` : null,
                  s.training_source,
                ]
                  .filter(Boolean)
                  .join(' · ')}
              </span>
            </div>
          ))}
        </>
      )}
    </div>
  )
}

/** Row heights for the virtualized PharmGKB list: one line of columns from
 *  `lg`, and the stacked narrow row (three lines, the effect on two). */
const PGKB_ROW = 52
const PGKB_ROW_NARROW = 92

export function Pharmacogenomics() {
  const { data, fetchNextPage, hasNextPage, isFetchingNextPage, isLoading, isError, error } =
    useInfinitePharmGKBVariants()

  // `lg`, not `sm`: below 1024px the fixed columns leave Effect little or no
  // width (none at all from 640 to ~700px).
  const narrow = useNarrow('lg')
  const backHere = useBackHere(SOURCE_LABEL.drugs)
  const allRows = useMemo(() => data?.pages.flatMap((p) => p.data) ?? [], [data])
  const totalCount = data?.pages[0]?.total ?? 0

  const { sortKey, sortDirection, handleSort } = useTableState('evidence_level', 'asc')

  const getValue = (item: PharmGKBVariant, key: string): string | number | null => {
    switch (key) {
      case 'rsid': return item.rsid
      case 'gene': return item.gene
      case 'drug': return item.drug
      case 'category': return item.phenotype_category
      case 'evidence_level': return item.evidence_level
      case 'phenotype': return item.genotype_text || item.phenotype || item.summary
      default: return null
    }
  }

  const processedData = useMemo(
    () => sortData(allRows, sortKey, sortDirection, getValue),
    [allRows, sortKey, sortDirection]
  )

  if (isError) {
    return (
      <div className="text-center py-12 space-y-2">
        <h3 className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white">
          Pharmacogenomics
        </h3>
        <p className="text-sm text-red-600 dark:text-red-400">
          Failed to load drug interactions{error instanceof Error ? `: ${error.message}` : ''}.
        </p>
      </div>
    )
  }

  // Provenance and the legend for the Evidence column.
  const description = (
    <>
      PharmGKB clinical annotations for variants you carry. Evidence levels run from 1A
      (strongest) to 4 (preliminary).
    </>
  )

  // The columns add up to about 592px. Below `lg` the header is the sort
  // controls in one wrapping row, with no widths to align to, and each row
  // stacks (THEME.md "Density"); from `lg` up both are the columns.
  const header = (
    <div className="flex flex-wrap lg:flex-nowrap items-center gap-x-4 gap-y-1 lg:gap-x-0 px-3 py-2 border-b border-neutral-100 dark:border-neutral-800 text-[10px] font-semibold text-neutral-400 dark:text-neutral-500 uppercase tracking-[0.12em]">
      {/* Drug and gene are what you came for; the phenotype says what the
          interaction actually is; the rsID is filing information. */}
      <div className="lg:w-40 lg:shrink-0 lg:pr-3">
        <SortableHeader
          label="Drug"
          sortKey="drug"
          currentSort={sortKey}
          currentDirection={sortDirection}
          onSort={handleSort}
        />
      </div>
      <div className="lg:w-24 lg:shrink-0 lg:pr-3">
        <SortableHeader
          label="Gene"
          sortKey="gene"
          currentSort={sortKey}
          currentDirection={sortDirection}
          onSort={handleSort}
        />
      </div>
      <div className="hidden lg:block flex-1 min-w-0 pr-3">Effect</div>
      <div className="lg:w-24 lg:shrink-0">
        <SortableHeader
          label="Category"
          sortKey="category"
          currentSort={sortKey}
          currentDirection={sortDirection}
          onSort={handleSort}
        />
      </div>
      <div className="lg:w-20 lg:shrink-0 lg:text-right">
        <SortableHeader
          label="Evidence"
          sortKey="evidence_level"
          currentSort={sortKey}
          currentDirection={sortDirection}
          onSort={handleSort}
        />
      </div>
      <div className="lg:w-40 lg:shrink-0 lg:pl-4">
        <SortableHeader
          label="rsID · Genotype"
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
      <BundleSection />
      <BrowserPage
        title="Pharmacogenomics"
        total={totalCount}
        unit="drug interactions"
        description={description}
        header={header}
        rows={processedData}
        rowKey={(item, i) => `${item.id}-${i}`}
        isLoading={isLoading}
        hasNextPage={!!hasNextPage}
        isFetchingNextPage={isFetchingNextPage}
        fetchNextPage={fetchNextPage}
        loaded={allRows.length}
        emptyMessage="No drug interactions found."
        rowHeight={narrow ? PGKB_ROW_NARROW : PGKB_ROW}
        renderRow={(item) => {
          const effect = item.genotype_text || item.phenotype || item.summary
          const categoryCls = item.phenotype_category === 'Toxicity'
            ? 'text-red-600 dark:text-red-400'
            : item.phenotype_category === 'Efficacy'
            ? 'text-green-600 dark:text-green-400'
            : 'text-neutral-500 dark:text-neutral-400'
          // Evidence level is a confidence ramp, not a verdict — weight, not
          // hue, the same call MagnitudeBadge makes.
          const evidenceCls = item.evidence_level === '1A' || item.evidence_level === '1B'
            ? 'text-neutral-900 dark:text-white font-semibold'
            : item.evidence_level === '2A' || item.evidence_level === '2B'
            ? 'text-neutral-600 dark:text-neutral-300'
            : 'text-neutral-400 dark:text-neutral-500'
          const evidence = item.evidence_level ? `Level ${item.evidence_level}` : '—'
          const evidenceTitle = 'PharmGKB evidence level — how well established this association is'
          const filing = (
            <>
              {item.rsid || '—'}
              <span className="mx-1 text-neutral-300 dark:text-neutral-700">·</span>
              <span title={item.pharmgkb_genotype ? `PharmGKB writes this genotype ${item.pharmgkb_genotype}` : undefined}>
                <GenotypeDisplay
                  genotype={item.user_genotype || item.genotype}
                  refAllele={item.ref}
                  alt={item.alt}
                  zygosity={item.zygosity}
                />
              </span>
            </>
          )
          const rowCls = 'h-full px-3 border-b border-neutral-100 dark:border-neutral-800 hover:bg-neutral-50 dark:hover:bg-neutral-900/60 transition-colors'

          // Below `lg`: drug, gene and evidence; the effect on two lines; then
          // category and the filing line. Every column of the wide row, none
          // at zero width.
          if (narrow) {
            return (
              <Link to={`/variant/${item.rsid}`} state={backHere} className={`flex flex-col justify-center gap-0.5 ${rowCls}`}>
                <div className="flex items-baseline gap-3">
                  <span className="min-w-0 truncate text-xs font-medium text-neutral-900 dark:text-white" title={item.drug || undefined}>
                    {item.drug || '—'}
                  </span>
                  <span className="shrink-0 text-xs text-neutral-700 dark:text-neutral-300">{item.gene || '—'}</span>
                  <span className={`ml-auto shrink-0 text-xs tabular-nums ${evidenceCls}`} title={evidenceTitle}>{evidence}</span>
                </div>
                <div className="text-xs leading-snug text-neutral-600 dark:text-neutral-400 line-clamp-2">{effect || '—'}</div>
                <div className="flex items-baseline gap-2 min-w-0 text-[10px] tabular-nums text-neutral-400 dark:text-neutral-500">
                  {item.phenotype_category && (
                    <span className={`shrink-0 font-medium uppercase tracking-[0.1em] ${categoryCls}`}>{item.phenotype_category}</span>
                  )}
                  <span className="min-w-0 truncate">{filing}</span>
                </div>
              </Link>
            )
          }

          return (
            <Link to={`/variant/${item.rsid}`} state={backHere} className={`flex items-center ${rowCls}`}>
              <div
                className="w-40 shrink-0 pr-3 text-xs font-medium text-neutral-900 dark:text-white truncate"
                title={item.drug || undefined}
              >
                {item.drug || '—'}
              </div>
              <div className="w-24 shrink-0 pr-3 text-xs text-neutral-700 dark:text-neutral-300 truncate">
                {item.gene || '—'}
              </div>
              <div
                className="flex-1 min-w-0 pr-3 text-xs leading-snug text-neutral-600 dark:text-neutral-400 truncate"
                title={effect || undefined}
              >
                {/* PharmGKB's text for this genotype where it has one; else the
                    variant-level phenotype. */}
                {effect || '—'}
              </div>
              <div className={`w-24 shrink-0 text-xs font-medium uppercase tracking-[0.1em] truncate ${categoryCls}`}>
                {item.phenotype_category || ''}
              </div>
              <div className={`w-20 shrink-0 text-right text-xs tabular-nums ${evidenceCls}`} title={evidenceTitle}>
                {evidence}
              </div>
              {/* Filing information. */}
              <div className="w-40 shrink-0 pl-4 text-[10px] tabular-nums text-neutral-400 dark:text-neutral-500 truncate">
                {filing}
              </div>
            </Link>
          )
        }}
      />
    </>
  )
}
