import { useQuery } from '@tanstack/react-query'
import { TierBadge } from '../components/common/TierBadge'
import { useMemo } from 'react'
import { useSearchParams, Link } from 'react-router-dom'
import { useBackHere } from '../hooks/useBackHere'
import { useNarrow } from '../hooks/useNarrow'
import { SOURCE_LABEL } from '../lib/dnaSources'
import { useInfiniteClinicalVariants } from '../hooks/useVariants'
import { SortableHeader, useTableState, sortData } from '../components/common/DataTable'
import { GenotypeDisplay } from '../components/variants/GenotypeDisplay'
import { BrowserPage } from '../components/common/BrowserPage'
import type { Variant } from '../types'
import { CoverageLabel } from '../components/genome/CoverageLabel'
import { useGenomeSource, ARRAY_ROW_LABEL, UNCONFIRMED_HEADER } from '../hooks/useGenomeSource'
import { significanceHue } from '../components/genome/FindingCard'

interface UnconfirmedCall {
  rsid: string | null
  chrom: string
  pos: number
  genotype: string | null
  clinical_significance: string | null
  review_stars: number | null
  gene: string | null
  phenotype_list: string | null
  max_af: number | null
}

interface ClinvarCoverage {
  assay: 'array' | 'wgs' | null
  assayed: number | null
  total: number | null
  label: string | null
  unconfirmed_chip_calls: UnconfirmedCall[]
  unconfirmed_header: string | null
}

/** On a chip genome: how much of ClinVar the chip read, and the rare P/LP
 *  chip calls that need sequencing before they are findings (spec §4.6). */
function useClinvarCoverage(enabled: boolean) {
  return useQuery<ClinvarCoverage>({
    queryKey: ['genome', 'clinvar-coverage'],
    queryFn: async () => {
      const r = await fetch('/api/genome/clinvar-coverage', { credentials: 'include' })
      if (!r.ok) throw new Error(`clinvar-coverage ${r.status}`)
      return r.json()
    },
    enabled,
  })
}

/** Row heights for the virtualized ClinVar list: one line of columns from
 *  `lg`, and the stacked narrow row below `lg`. */
const CLINICAL_ROW = 52
const CLINICAL_ROW_NARROW = 92

export function ClinicalFindings() {
  const narrow = useNarrow('lg')
  const backHere = useBackHere(SOURCE_LABEL.clinical)
  const [searchParams] = useSearchParams()
  const significance = searchParams.get('significance') || undefined

  const { data, fetchNextPage, hasNextPage, isFetchingNextPage, isLoading, isError } =
    useInfiniteClinicalVariants(significance)
  const { isArray } = useGenomeSource()
  const { data: coverage } = useClinvarCoverage(isArray)

  const allVariants = useMemo(() => data?.pages.flatMap((p) => p.data) ?? [], [data])
  const totalCount = data?.pages[0]?.total ?? 0

  const { sortKey, sortDirection, handleSort } = useTableState()

  const getValue = (item: Variant, key: string): string | number | null => {
    switch (key) {
      case 'chrom': return item.chrom
      case 'pos': return item.pos
      case 'rsid': return item.rsid
      case 'genotype': return item.genotype
      case 'significance': return item.clinical_significance
      case 'evidence': return item.review_stars ?? -1
      case 'phenotype': return item.clinvar_phenotype
      case 'gene': return item.gene_symbol ?? null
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
          Upload a VCF file to see ClinVar clinical annotations.
        </p>
        <Link
          to="/upload?type=genome&from=empty_state"
          className="inline-block mt-4 px-3 py-1.5 rounded-full text-[11px] uppercase tracking-[0.14em] bg-neutral-900 dark:bg-white text-white dark:text-black hover:opacity-80 transition-opacity"
        >
          Upload DNA File
        </Link>
      </div>
    )
  }

  const header = (
    <div className="flex flex-wrap lg:flex-nowrap items-center gap-x-3 gap-y-1 px-3 py-2 border-b border-neutral-100 dark:border-neutral-800 text-[10px] font-semibold text-neutral-400 dark:text-neutral-500 uppercase tracking-[0.12em]">
      {/* The condition the variant is associated with comes first; the
          identifiers that let you look it up are filing information. */}
      <div className="hidden lg:block flex-1 min-w-0 pr-3">Gene · Condition</div>
      <div className="hidden lg:block lg:w-10 shrink-0">Tier</div>
      <div className="lg:w-32 shrink-0">
        <SortableHeader
          label="Significance"
          sortKey="significance"
          currentSort={sortKey}
          currentDirection={sortDirection}
          onSort={handleSort}
        />
      </div>
      {/* ClinVar's review status, as its own star scale. A Pathogenic with
          no assertion criteria and one reviewed by an expert panel are not
          the same finding, and the word alone hid that. */}
      <div className="lg:w-36 shrink-0 lg:pl-4">
        <SortableHeader
          label="Evidence"
          sortKey="evidence"
          currentSort={sortKey}
          currentDirection={sortDirection}
          onSort={handleSort}
        />
      </div>
      <div className="lg:w-56 shrink-0 lg:pl-4">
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
    {isArray && coverage?.label && <CoverageLabel className="mx-4 mt-2">{coverage.label}</CoverageLabel>}
    <BrowserPage
      title="Clinical Findings"
      total={totalCount}
      unit="variants"
      header={header}
      rows={processedData}
      rowKey={(v) => v.id}
      rowHeight={narrow ? CLINICAL_ROW_NARROW : CLINICAL_ROW}
      isLoading={isLoading}
      hasNextPage={!!hasNextPage}
      isFetchingNextPage={isFetchingNextPage}
      fetchNextPage={fetchNextPage}
      loaded={allVariants.length}
      emptyMessage={isArray && !significance && coverage?.label
        ? coverage.label
        : 'No clinical findings found.'}
      renderRow={(variant) => (
        <Link
          to={`/variant/${variant.rsid || variant.id}`}
          state={backHere}
          className={narrow
            ? 'flex flex-col justify-center gap-1 h-full px-3 py-2 border-b border-neutral-100 dark:border-neutral-800 hover:bg-neutral-50 dark:hover:bg-neutral-900/60 transition-colors'
            : 'flex h-full items-center px-3 border-b border-neutral-100 dark:border-neutral-800 hover:bg-neutral-50 dark:hover:bg-neutral-900/60 transition-colors'}
        >
          {narrow ? (
            <>
              <div className="flex items-baseline justify-between gap-2 min-w-0">
                <span className="text-xs leading-snug text-neutral-700 dark:text-neutral-300 truncate min-w-0">
                  {variant.gene_symbol && (
                    <>
                      <span className="font-medium text-neutral-900 dark:text-white">{variant.gene_symbol}</span>
                      <span className="mx-1 text-neutral-300 dark:text-neutral-700">·</span>
                    </>
                  )}
                  {formatPhenotype(variant.clinvar_phenotype)}
                </span>
                <TierBadge tier={variant.evidence_tier} rule={variant.tier_rule} />
              </div>
              <div className="flex items-baseline gap-2 min-w-0">
                <span
                  className={`text-[11px] font-medium uppercase tracking-[0.1em] truncate ${getSignificanceColor(
                    variant.clinical_significance
                  )}`}
                >
                  {formatSignificance(variant.clinical_significance)}
                </span>
                <span className="text-[10px] text-neutral-500 dark:text-neutral-400 truncate">
                  {formatEvidence(variant.review_stars, variant.review_status)}
                </span>
              </div>
              <div className="text-[10px] tabular-nums text-neutral-400 dark:text-neutral-500 truncate">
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
                {variant.confirmation === 'array' && (
                  <>
                    <span className="mx-1 text-neutral-300 dark:text-neutral-700">·</span>
                    <span className="uppercase tracking-[0.12em]">{variant.confirmation_label || ARRAY_ROW_LABEL}</span>
                  </>
                )}
              </div>
            </>
          ) : (
            <>
              <div
                className="flex-1 min-w-0 pr-3 text-xs leading-snug text-neutral-700 dark:text-neutral-300 truncate"
                title={[variant.gene_symbol, variant.clinvar_phenotype].filter(Boolean).join(' · ')}
              >
                {variant.gene_symbol && (
                  <>
                    <span className="font-medium text-neutral-900 dark:text-white">{variant.gene_symbol}</span>
                    <span className="mx-1 text-neutral-300 dark:text-neutral-700">·</span>
                  </>
                )}
                {formatPhenotype(variant.clinvar_phenotype)}
                {variant.confirmation === 'array' && (
                  <span className="block text-[10px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
                    {variant.confirmation_label || ARRAY_ROW_LABEL}
                  </span>
                )}
              </div>
              <div className="w-10 shrink-0">
                <TierBadge tier={variant.evidence_tier} rule={variant.tier_rule} />
              </div>
              <div
                className={`w-32 shrink-0 text-xs font-medium uppercase tracking-[0.1em] truncate ${getSignificanceColor(
                  variant.clinical_significance
                )}`}
              >
                {formatSignificance(variant.clinical_significance)}
              </div>
              <div
                className="w-36 shrink-0 pl-4 text-[10px] text-neutral-500 dark:text-neutral-400 truncate"
                title={[variant.review_status, variant.last_evaluated && `evaluated ${variant.last_evaluated}`]
                  .filter(Boolean)
                  .join(' · ')}
              >
                {formatEvidence(variant.review_stars, variant.review_status)}
              </div>
              {/* Filing information: what you'd use to look the variant up. */}
              <div className="w-56 shrink-0 pl-4 text-[10px] tabular-nums text-neutral-400 dark:text-neutral-500 truncate">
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
            </>
          )}
        </Link>
      )}
    />
    {isArray && <UnconfirmedChipCalls calls={coverage?.unconfirmed_chip_calls ?? []} />}
    </>
  )
}

/** Rare P/LP chip calls below ClinVar's 0.1% frequency gate: listed under
 *  their own header, in the ordinary list style, never red (THEME.md). */
function UnconfirmedChipCalls({ calls }: { calls: UnconfirmedCall[] }) {
  const backHere = useBackHere(SOURCE_LABEL.clinical)
  if (!calls.length) return null
  return (
    <div className="mx-4 my-4 rounded-2xl border border-neutral-200 dark:border-neutral-800 bg-white dark:bg-black">
      <p className="px-4 py-2.5 border-b border-neutral-100 dark:border-neutral-800 text-xs text-neutral-700 dark:text-neutral-300">
        {UNCONFIRMED_HEADER}
      </p>
      {calls.map((c) => (
        <Link
          key={`${c.chrom}:${c.pos}`}
          to={c.rsid ? `/variant/${c.rsid}` : '#'}
          state={backHere}
          className="flex items-baseline gap-3 px-4 py-2 border-b border-neutral-100 dark:border-neutral-800 last:border-b-0 text-xs hover:bg-neutral-50 dark:hover:bg-neutral-900/60"
        >
          <span className="w-20 shrink-0 font-medium text-neutral-900 dark:text-white">{c.gene || '—'}</span>
          <span className="flex-1 min-w-0 truncate text-neutral-600 dark:text-neutral-400">
            {formatPhenotype(c.phenotype_list)}
          </span>
          <span className="shrink-0 text-[10px] uppercase tracking-[0.1em] text-neutral-500 dark:text-neutral-400">
            {formatSignificance(c.clinical_significance)}
          </span>
          <span className="w-44 shrink-0 text-[10px] tabular-nums text-neutral-400 dark:text-neutral-500 truncate">
            {c.rsid || '—'} · {c.chrom.replace('chr', '')}:{c.pos.toLocaleString('en-US')} · {c.genotype}
          </span>
        </Link>
      ))}
    </div>
  )
}

/**
 * Significance is the one real verdict in the row, so it keeps its color — as
 * text, not as a filled block repeated down every row.
 */
function getSignificanceColor(significance: string | null): string {
  if (!significance) return 'text-neutral-400 dark:text-neutral-500'
  if (significance.toLowerCase().includes('conflict')) return 'text-neutral-500 dark:text-neutral-400'
  return significanceHue(significance) || 'text-neutral-400 dark:text-neutral-500'
}

function formatSignificance(significance: string | null): string {
  if (!significance) return 'Unknown'
  if (significance.length > 20) {
    if (significance.toLowerCase().includes('conflict')) return 'Conflicting'
    if (significance.toLowerCase().includes('uncertain')) return 'Uncertain'
    return significance.substring(0, 17) + '...'
  }
  return significance.replace(/_/g, ' ')
}

function formatPhenotype(phenotype: string | null): string {
  if (!phenotype) return '—'
  // Take the first phenotype when several are pipe-separated, skipping the
  // placeholders ClinVar uses when a submitter didn't name a condition.
  const first = phenotype.split('|')[0]
  if (first === 'not provided' || first === 'not specified') {
    const parts = phenotype.split('|')
    const meaningful = parts.find((p) => p !== 'not provided' && p !== 'not specified')
    return meaningful || first
  }
  return first
}

/** ClinVar's own scale: 0-4 stars. Zero is spelled out, because "no
 *  assertion criteria" is the fact the reader needs, not an empty cell. */
function formatEvidence(stars: number | null | undefined, status: string | null | undefined): string {
  if (stars === null || stars === undefined) return status ? status : '—'
  if (stars === 0) return 'no criteria'
  return '★'.repeat(stars) + (stars >= 3 ? ' expert' : stars === 2 ? ' multiple' : ' single')
}


