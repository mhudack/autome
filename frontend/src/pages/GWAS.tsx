import { useMemo } from 'react'
import { Link } from 'react-router-dom'
import { useInfiniteGWASVariants } from '../hooks/useVariants'
import { SortableHeader, useTableState, sortData } from '../components/common/DataTable'
import { GenotypeDisplay } from '../components/variants/GenotypeDisplay'
import { BrowserPage } from '../components/common/BrowserPage'
import type { GWASVariant, EffectType, EffectDirection } from '../types'

const GWS_THRESHOLD = 5e-8

export function GWAS() {
  const { data, fetchNextPage, hasNextPage, isFetchingNextPage, isLoading, isError, error } =
    useInfiniteGWASVariants()

  const allRows = useMemo(() => data?.pages.flatMap((p) => p.data) ?? [], [data])
  const totalCount = data?.pages[0]?.total ?? 0

  const { sortKey, sortDirection, handleSort } = useTableState('p_value', 'asc')

  const getValue = (item: GWASVariant, key: string): string | number | null => {
    switch (key) {
      case 'rsid': return item.rsid
      case 'trait': return item.mapped_trait || item.trait
      case 'gene': return item.mapped_gene || item.gene
      case 'p_value': return item.p_value
      case 'or_beta': return item.or_beta
      case 'study': return item.pubmed_id || item.study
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
          GWAS Catalog
        </h3>
        <p className="text-sm text-red-600 dark:text-red-400">
          Failed to load trait associations{error instanceof Error ? `: ${error.message}` : ''}.
        </p>
      </div>
    )
  }

  // Provenance and the legend for the columns; nothing about what to make of them.
  const description = (
    <>
      Associations from the NHGRI-EBI GWAS Catalog whose risk allele you carry. P-values
      below 5e-8 are genome-wide significant. Effect is the reported odds ratio or beta.
    </>
  )

  const header = (
    <div className="flex items-center px-3 py-2 border-b border-neutral-100 dark:border-neutral-800 text-[10px] font-semibold text-neutral-400 dark:text-neutral-500 uppercase tracking-[0.12em]">
      {/* The trait is what the association says; the rsID and the study are how
          you'd go and look it up. */}
      <div className="flex-1 min-w-0 pr-3">
        <SortableHeader
          label="Trait / Disease"
          sortKey="trait"
          currentSort={sortKey}
          currentDirection={sortDirection}
          onSort={handleSort}
        />
      </div>
      <div className="w-24 shrink-0 pr-3">
        <SortableHeader
          label="Gene"
          sortKey="gene"
          currentSort={sortKey}
          currentDirection={sortDirection}
          onSort={handleSort}
        />
      </div>
      <div className="w-24 shrink-0 text-right">
        <SortableHeader
          label="P-value"
          sortKey="p_value"
          currentSort={sortKey}
          currentDirection={sortDirection}
          onSort={handleSort}
        />
      </div>
      <div className="w-24 shrink-0 text-right">
        <SortableHeader
          label="Effect"
          sortKey="or_beta"
          currentSort={sortKey}
          currentDirection={sortDirection}
          onSort={handleSort}
        />
      </div>
      <div className="w-56 shrink-0 pl-4">rsID · Genotype · Effect allele · Study</div>
    </div>
  )

  return (
    <BrowserPage
      title="GWAS Catalog"
      total={totalCount}
      unit="trait associations"
      description={description}
      header={header}
      rows={processedData}
      rowKey={(item, i) => `${item.id}-${i}`}
      isLoading={isLoading}
      hasNextPage={!!hasNextPage}
      isFetchingNextPage={isFetchingNextPage}
      fetchNextPage={fetchNextPage}
      loaded={allRows.length}
      emptyMessage="No trait associations found."
      renderRow={(item) => {
        const gws = item.p_value != null && item.p_value < GWS_THRESHOLD
        return (
          <div className="flex h-full items-center px-3 border-b border-neutral-100 dark:border-neutral-800 hover:bg-neutral-50 dark:hover:bg-neutral-900/60 transition-colors">
            <div
              className="flex-1 min-w-0 pr-3 text-xs leading-snug text-neutral-700 dark:text-neutral-300 truncate"
              title={item.mapped_trait || item.trait || undefined}
            >
              {item.trait || item.mapped_trait || '—'}
            </div>
            <div className="w-24 shrink-0 pr-3 text-xs text-neutral-700 dark:text-neutral-300 truncate">
              {item.mapped_gene || item.gene || '—'}
            </div>
            {/* Genome-wide significance is the one threshold that means something
                here, so it's the only thing carrying color — and the word under
                the figure says the same thing without it. */}
            <div
              className={`w-24 shrink-0 text-right text-xs tabular-nums leading-tight ${
                gws
                  ? 'text-green-600 dark:text-green-400 font-medium'
                  : 'text-neutral-500 dark:text-neutral-400'
              }`}
              title={
                item.p_value == null
                  ? 'No p-value reported'
                  : gws
                  ? 'Genome-wide significant (p < 5e-8)'
                  : 'Below genome-wide significance (p ≥ 5e-8)'
              }
            >
              <div>{formatPValue(item.p_value)}</div>
              {item.p_value != null && (
                <div className="text-[9px] uppercase tracking-[0.12em] font-normal text-neutral-400 dark:text-neutral-500">
                  {gws ? 'genome-wide' : 'p ≥ 5e-8'}
                </div>
              )}
            </div>
            {/* Effect size used to be red above 1 and green below, which reads as
                good/bad. Whether a higher odds ratio is bad depends on the trait,
                and for a beta the sign matters, not the 1. The catalog's own
                statistic type and direction are shown when the importer parsed them. */}
            <div
              className="w-24 shrink-0 text-right text-xs tabular-nums leading-tight text-neutral-500 dark:text-neutral-400"
              title={effectTitle(item)}
            >
              {item.or_beta != null ? (
                <>
                  <div>{effectText(item)}</div>
                  {item.effect_type === 'beta' && item.beta_unit && (
                    <div className="text-[9px] uppercase tracking-[0.12em] text-neutral-400 dark:text-neutral-500">
                      {item.beta_unit}
                    </div>
                  )}
                </>
              ) : (
                '—'
              )}
            </div>
            {/* Filing information. */}
            <div className="w-56 shrink-0 pl-4 text-[10px] tabular-nums text-neutral-400 dark:text-neutral-500 truncate">
              <Link to={`/variant/${item.rsid}`} className="hover:text-neutral-900 dark:hover:text-white">
                {item.rsid || '—'}
              </Link>
              <span className="mx-1 text-neutral-300 dark:text-neutral-700">·</span>
              {/* Letters, and how many copies of the reported risk allele; the
                  numeric call said nothing about which allele the effect belongs to. */}
              <GenotypeDisplay
                genotype={item.user_genotype || item.genotype}
                refAllele={item.ref}
                alt={item.alt}
                zygosity={item.zygosity}
              />
              <span className="mx-1 text-neutral-300 dark:text-neutral-700">·</span>
              <span title={riskTitle(item)}>{riskLabel(item)}</span>
              <span className="mx-1 text-neutral-300 dark:text-neutral-700">·</span>
              {item.pubmed_id ? (
                <a
                  href={`https://pubmed.ncbi.nlm.nih.gov/${item.pubmed_id}/`}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="hover:text-neutral-900 dark:hover:text-white"
                >
                  PMID {item.pubmed_id}
                </a>
              ) : (
                item.study || '—'
              )}
            </div>
          </div>
        )
      }}
    />
  )
}

function formatPValue(p: number | null): string {
  if (p === null || p === undefined) return '—'
  if (p < 1e-100) return '< 1e-100'
  if (p < 0.0001) return p.toExponential(2)
  return p.toFixed(6)
}

/** "OR " or "beta " when the importer parsed the statistic type from the
 *  catalog's CI text; nothing when it did not, since the column is then
 *  either and the header says so. */
export function effectLabel(type: EffectType | null | undefined): string {
  if (type === 'or') return 'OR '
  if (type === 'beta') return 'beta '
  return ''
}

export interface EffectFields {
  or_beta: number | null
  effect_type?: EffectType | null
  effect_direction?: EffectDirection | string | null
  odds_ratio?: number | null
  beta?: number | null
  beta_unit?: string | null
}

/** The typed statistic: "OR 1.08", a signed beta "β +0.038", or the raw
 *  number when the catalog gave no CI text to type it from. */
export function effectText(item: EffectFields): string {
  if (item.or_beta == null) return '—'
  if (item.effect_type === 'or') return `OR ${(item.odds_ratio ?? item.or_beta).toFixed(2)}`
  if (item.effect_type === 'beta') {
    if (item.beta != null) {
      const sign = item.beta > 0 ? '+' : item.beta < 0 ? '−' : ''
      return `β ${sign}${Math.abs(item.beta).toPrecision(3).replace(/\.?0+$/, '')}`
    }
    return `β ${item.or_beta.toPrecision(3).replace(/\.?0+$/, '')}`
  }
  return item.or_beta.toFixed(2)
}

export function effectTitle(item: EffectFields): string {
  if (item.or_beta == null) return 'No effect size reported'
  if (item.effect_type === 'or') {
    const dir = item.effect_direction ? `; the effect allele ${item.effect_direction}s risk` : ''
    return `Odds ratio per effect allele${dir}`
  }
  if (item.effect_type === 'beta') {
    const unit = item.beta_unit ? ` in ${item.beta_unit}` : ''
    if (item.beta == null) return `Beta per effect allele${unit}; the study did not report its direction`
    return `Beta per effect allele${unit}; ${item.beta < 0 ? 'lowers' : 'raises'} the trait`
  }
  return 'Effect size as the catalog reports it; whether it is an odds ratio or a beta was not stated'
}

function riskLabel(item: { risk_base?: string | null; risk_copies?: number | null; strand?: string | null }): string {
  if (!item.risk_base) return 'no effect allele reported'
  if (item.strand === 'ambiguous' || item.risk_copies === null || item.risk_copies === undefined) {
    return `${item.risk_base}×?`
  }
  return `${item.risk_base}×${item.risk_copies}`
}

function riskTitle(item: { strand?: string | null }): string {
  switch (item.strand) {
    case 'complement': return 'Effect allele reported on the other strand; shown as it reads on the reference strand'
    case 'ambiguous': return 'A/T or C/G site: the strand cannot be told from the alleles, so copies are not counted'
    case 'forward': return 'Copies of the effect allele carried'
    default: return 'The study reported no effect allele'
  }
}
