import type { ReactNode } from 'react'
import { useParams, useLocation, Link } from 'react-router-dom'
import { backState, backThen, pathHere, readBackLink } from '../lib/backLink'
import { ReportProblem } from '../components/support/SupportKit'
import { useVariantByRsid } from '../hooks/useVariants'
import { MagnitudeBadge } from '../components/variants/MagnitudeBadge'
import { ReputeBadge } from '../components/variants/ReputeBadge'
import { GenotypeDisplay } from '../components/variants/GenotypeDisplay'
import { LoadingSpinner } from '../components/common/LoadingSpinner'
import { Metric, MetricSlab } from '../components/common/Metric'
import { effectText, effectTitle } from './GWAS'
import { TierBadge } from '../components/common/TierBadge'
import { useQuery } from '@tanstack/react-query'
import type { PharmGKBAnnotation, VariantDetail as VariantDetailData } from '../types'
import { GenomeGate } from '../components/genome/NoGenome'
import { CoverageLabel } from '../components/genome/CoverageLabel'
import { FindingCard, FindingRow, FactList, Fact, OutLink, significanceHue } from '../components/genome/FindingCard'
import { useGenomeSource, ARRAY_ROW_LABEL, NO_CALL_CHIP, NOT_TESTED } from '../hooks/useGenomeSource'
import { ApiError } from '../services/api'
import { ApoeHidden } from '../components/genome/ApoeChoice'
import { CitedIn } from '../components/genome/CitedIn'

const GWS_THRESHOLD = 5e-8

/*
 * The variant page (HUD-232; THEME.md "Genetic findings"). One column at
 * reading width, in the order a reader needs it: which site, what you carry,
 * what each source says about it (ClinVar, then SNPedia, then drugs, then
 * traits), and the outbound references last. Every source is the same
 * FindingCard; the only hues on the page are the two verdicts, ClinVar
 * significance and SNPedia repute.
 */


/**
 * Population frequency, from the gnomAD cache (seeded via the API and filled
 * on first view). "1 in 14,000 people carry this" is the context every other
 * annotation on this page needs — and a red flag when a "pathogenic" claim
 * sits on a variant a third of the population carries.
 */
function FrequencyLine({ rsid }: { rsid: string }) {
  const { data } = useQuery({
    queryKey: ['variant', 'frequency', rsid],
    queryFn: async () => {
      const r = await fetch(`/api/variants/rsid/${rsid}/frequency`, { credentials: 'include' })
      if (!r.ok) throw new Error(`frequency ${r.status}`)
      return r.json()
    },
    staleTime: Infinity,
  })

  if (!data) return null
  if (!data.found || data.af == null) {
    return (
      <p className="text-[10px] uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500">
        Not in gnomAD — rarer than ~1 in 800,000, or not called there
      </p>
    )
  }

  const pct = data.af * 100
  const carriers =
    data.af > 0 && data.af < 0.01 ? ` · ~1 in ${Math.round(1 / data.af).toLocaleString('en-US')} people` : ''
  return (
    <p className="text-[10px] uppercase tracking-[0.14em] tabular-nums text-neutral-500 dark:text-neutral-400">
      gnomAD v4 · {pct >= 0.1 ? `${pct.toFixed(1)}%` : `${pct.toPrecision(2)}%`} of alleles{carriers}
      {data.nhomalt != null && ` · ${data.nhomalt.toLocaleString('en-US')} homozygotes`}
    </p>
  )
}

/** The symbol the header links: SNPedia's, else ClinVar's when it names one
 *  gene (ClinVar joins several as "A;B" or "A|B", which has no page). */
function linkedGene(v: { gene: string | null; clinvar_gene: string | null }): string | null {
  if (v.gene) return v.gene
  const c = v.clinvar_gene
  return c && !/[;|,]/.test(c) ? c : null
}

const LINK_CLS =
  'underline decoration-dotted underline-offset-2 hover:decoration-solid hover:text-neutral-900 dark:hover:text-white'

/** One drug-annotation row. Used for the carried genotype and, muted, for
 *  the other genotypes at the same site. Category and evidence level are
 *  filing information, so they are muted text: PharmGKB's green "1A" read
 *  as "good for you" rather than "well established". */
function PharmGKBRow({ ann, muted = false }: { ann: PharmGKBAnnotation; muted?: boolean }) {
  return (
    <FindingRow className={muted ? 'opacity-70' : ''}>
      <div className="flex items-baseline justify-between gap-3">
        <span className="text-sm font-semibold text-neutral-900 dark:text-white">{ann.drug || '-'}</span>
        <span className="flex items-baseline gap-1.5 shrink-0 text-[10px] uppercase tracking-[0.14em] tabular-nums text-neutral-500 dark:text-neutral-400">
          <TierBadge tier={ann.evidence_tier} rule={ann.tier_rule} />
          {ann.evidence_level && <span title="PharmGKB level of evidence">Level {ann.evidence_level}</span>}
        </span>
      </div>
      <p className="mt-0.5 text-[10px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
        {[ann.gene, ann.phenotype_category].filter(Boolean).join(' · ') || '-'}
      </p>
      <p className="prose-body mt-2 text-[15px] text-neutral-700 dark:text-neutral-300">
        {muted && ann.pharmgkb_genotype && (
          <span className="mr-2 text-xs text-neutral-500 dark:text-neutral-400">
            <GenotypeDisplay genotype={ann.pharmgkb_genotype} /> ·
          </span>
        )}
        {ann.genotype_text || ann.phenotype || ann.summary || '-'}
        {!muted && ann.genotype_text && ann.user_genotype && (
          <span className="ml-2 text-xs text-neutral-500 dark:text-neutral-400">
            for your <GenotypeDisplay genotype={ann.user_genotype} />
          </span>
        )}
      </p>
    </FindingRow>
  )
}

/** "homozygous reference" → "Homozygous reference" (CSS `capitalize` would
 *  capitalize every word). */
function sentenceCase(s: string | null | undefined): string {
  return s ? s.charAt(0).toUpperCase() + s.slice(1) : ''
}

const formatPValue = (p: number | null) => {
  if (p === null || p === undefined) return '-'
  if (p < 1e-100) return '< 1e-100'
  if (p < 0.0001) return p.toExponential(2)
  return p.toFixed(6)
}

/** Where the back link goes when the link that brought you here didn't say. */
const BACK_FALLBACK = { to: '/dna', label: 'DNA' }

/** The page's top: back link, the rsID, and the site. The same header
 *  stands over the not-tested and APOE-hidden states, so those read as
 *  this page rather than a different one. The back link goes where you
 *  came from (`location.state`, see lib/backLink), else to /dna. */
function VariantHeader({ rsid, children }: { rsid: string; children?: ReactNode }) {
  const { state } = useLocation()
  const back = readBackLink(state, BACK_FALLBACK)
  return (
    <header className="space-y-1.5">
      <Link
        to={back.to}
        state={backThen(state)}
        className="inline-block mb-2 text-[10px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400 hover:text-neutral-900 dark:hover:text-white"
      >
        ‹ {back.label}
      </Link>
      <h1 className="text-2xl sm:text-3xl font-bold tracking-tight text-neutral-900 dark:text-white break-all">{rsid}</h1>
      {children}
    </header>
  )
}

// For someone with no genome, the genome empty state instead.
export function VariantDetail() {
  return <GenomeGate><VariantDetailPage /></GenomeGate>
}

const PAGE_CLS = 'max-w-3xl mx-auto space-y-4 sm:space-y-5'

function VariantDetailPage() {
  const { rsid } = useParams<{ rsid: string }>()
  const { pathname, search, state: arrivedWith } = useLocation()
  const { data: variant, isLoading, isError, error } = useVariantByRsid(rsid)
  const { isArray, chipLabel } = useGenomeSource()

  if (isLoading) {
    return (
      <div className="flex justify-center items-center h-64">
        <LoadingSpinner size="lg" />
      </div>
    )
  }

  // On a chip genome, a well-formed rsID the lookup confirms absent (404) is
  // one the chip doesn't read — never "not found", never reference (spec
  // §4.4). A 500, a network failure or a malformed rsID is an error, not a
  // fact about the chip.
  const confirmedAbsent = isError && error instanceof ApiError && error.status === 404
    && /^rs\d+$/i.test(rsid || '')
  if (confirmedAbsent && isArray) {
    return (
      <div className={PAGE_CLS}>
        <VariantHeader rsid={rsid || ''}>
          <CoverageLabel>{NOT_TESTED}</CoverageLabel>
        </VariantHeader>
      </div>
    )
  }

  if (isError || !variant) {
    return (
      <div className={PAGE_CLS}>
        <VariantHeader rsid={rsid || ''}>
          <p className="text-sm text-neutral-700 dark:text-neutral-300">
            {isError && !(error instanceof ApiError && error.status === 404) ? 'Could not load variant' : 'Variant not found'}: {rsid}
          </p>
        </VariantHeader>
      </div>
    )
  }

  if (variant.hidden_by_preference) {
    // HUD-66: the same page whether or not there is a call at the site.
    return (
      <div className={PAGE_CLS}>
        <VariantHeader rsid={rsid || ''}>
          <ApoeHidden />
        </VariantHeader>
      </div>
    )
  }

  const otherGenotypes = variant.other_genotypes ?? []
  const noCall = variant.genotype === './.' || variant.zygosity === 'missing'
  const reference = variant.zygosity === 'homozygous_ref'
  const pharm = variant.pharmgkb_annotations ?? []
  const gwas = variant.gwas_annotations ?? []
  const categories = variant.categories ?? []
  const hasSnpedia = !!variant.summary || variant.magnitude != null || !!variant.repute || categories.length > 0
  const zygosity = sentenceCase(reference ? 'homozygous reference' : noCall ? 'no call' : variant.zygosity?.replace('_', ' '))
  const genotypeCells =
    1 + (variant.depth != null && variant.depth > 0 ? 1 : 0) + (variant.genotype_quality != null ? 1 : 0) + (variant.allele_freq != null ? 1 : 0)

  return (
    <div className={PAGE_CLS}>
      {/* Which site: rsID, then gene, locus and alleles on one line. */}
      <VariantHeader rsid={variant.rsid || `${variant.chrom}:${variant.pos}`}>
        <p className="text-sm tabular-nums text-neutral-600 dark:text-neutral-400">
          {/* The gene opens its page, which links back here. */}
          {linkedGene(variant) && (
            <>
              <Link
                to={`/dna/gene/${encodeURIComponent(linkedGene(variant)!)}`}
                state={backState(pathHere(pathname, search), variant.rsid || linkedGene(variant)!, arrivedWith)}
                className={`font-semibold text-neutral-900 dark:text-white ${LINK_CLS}`}
              >
                {linkedGene(variant)}
              </Link>
              <span className="text-neutral-400 dark:text-neutral-500"> · </span>
            </>
          )}
          {variant.chrom}:{variant.pos.toLocaleString('en-US')}
          <span className="text-neutral-400 dark:text-neutral-500"> · </span>
          ref {variant.ref}
          <span className="text-neutral-400 dark:text-neutral-500"> · </span>
          alt {variant.alt === '.' ? 'not reported' : variant.alt}
        </p>
        {variant.rsid && <FrequencyLine rsid={variant.rsid} />}
        {variant.assay === 'array' && (
          <CoverageLabel>
            {chipLabel ? `${chipLabel} array` : 'Array'} genotype
            {variant.strand_ambiguous ? ' · A/T or C/G site, read on the + strand' : ''}
          </CoverageLabel>
        )}
        <ReportProblem
          table="variants"
          id={variant.id}
          label={`Variant ${variant.rsid ?? `${variant.chrom}:${variant.pos}`}`}
          className="inline-block"
        />
      </VariantHeader>

      {/* What you carry: the call and how well it was read, as one slab. */}
      <FindingCard label="Your genotype">
        <MetricSlab className={`grid-cols-2 ${genotypeCells >= 4 ? 'sm:grid-cols-4' : genotypeCells === 3 ? 'sm:grid-cols-3' : ''} -mb-px -mr-px border-t-0 border-l-0`}>
          <Metric
            label="Genotype"
            value={
              noCall && isArray ? (
                <span className="text-sm font-normal text-neutral-500 dark:text-neutral-400">{NO_CALL_CHIP}</span>
              ) : (
                <GenotypeDisplay
                  genotype={variant.genotype}
                  refAllele={variant.ref}
                  alt={variant.alt === '.' ? null : variant.alt}
                  zygosity={variant.zygosity}
                />
              )
            }
            sub={zygosity}
          />
          {variant.depth != null && variant.depth > 0 && (
            <Metric label="Read depth" value={variant.depth} unit="x" />
          )}
          {variant.genotype_quality != null && <Metric label="Quality" value={variant.genotype_quality} />}
          {variant.allele_freq != null && (
            <Metric label="Allele frequency" value={(variant.allele_freq * 100).toFixed(1)} unit="%" />
          )}
        </MetricSlab>
        {/* HUD-322: a call too shallow or too uncertain to drive a finding
            is shown here, and only here, with what made it so. */}
        {variant.call_quality_label && (
          <CoverageLabel tone={variant.call_quality === 'excluded' ? 'ink' : 'muted'} className="mt-3 whitespace-normal">{variant.call_quality_label}</CoverageLabel>
        )}
      </FindingCard>

      {/* The insights that rest on this variant: titles and tiers, each
          opening its insight on /dna. */}
      <CitedIn items={variant.cited_in} />

      {/* ClinVar: the clinical verdict, its review, and what it concerns. */}
      {variant.clinical_significance && (
        <FindingCard
          label="ClinVar"
          aside={variant.clinvar_id ? (
            <OutLink href={`https://www.ncbi.nlm.nih.gov/clinvar/variation/${variant.clinvar_id}/`}>View on ClinVar</OutLink>
          ) : undefined}
        >
          <FindingRow className="space-y-4">
            <div className="space-y-1">
              <p
                className={`text-sm font-semibold uppercase tracking-[0.1em] ${
                  significanceHue(variant.clinical_significance) || 'text-neutral-900 dark:text-white'
                }`}
              >
                {variant.clinical_significance.replace(/_/g, ' ')}
              </p>
              {(variant.confirmation === 'array' || variant.confirmation === 'array_unconfirmed') && (
                <CoverageLabel>{variant.confirmation_label || ARRAY_ROW_LABEL}</CoverageLabel>
              )}
            </div>
            <FactList>
              {/* ClinVar's review status, once: stars, the status text, and the
                  date. Zero stars is said in words — "no assertion criteria" is
                  the fact, not an empty line. */}
              {(variant.review_status || variant.review_stars != null) && (
                <Fact label="Review status">
                  <TierBadge tier={variant.evidence_tier} rule={variant.tier_rule} className="mr-2 align-[2px]" />
                  {variant.review_stars ? '★'.repeat(variant.review_stars) + ' ' : ''}
                  {variant.review_status || (variant.review_stars === 0 ? 'no assertion criteria provided' : '')}
                  {variant.last_evaluated && (
                    <span className="text-neutral-500 dark:text-neutral-400"> · last evaluated {variant.last_evaluated}</span>
                  )}
                </Fact>
              )}
              {variant.clinvar_phenotype && (
                <Fact prose label="Associated conditions">
                  {variant.clinvar_phenotype.split('|').filter(p => p !== 'not provided' && p !== 'not specified').join(', ') || variant.clinvar_phenotype}
                </Fact>
              )}
              {variant.clinvar_gene && <Fact label="Gene">{variant.clinvar_gene}</Fact>}
            </FactList>
          </FindingRow>
        </FindingCard>
      )}

      {/* SNPedia: its summary, with repute (the verdict, in colour) and
          magnitude (how notable, by weight) beside the label. */}
      {hasSnpedia && (
        <FindingCard
          label="SNPedia"
          aside={
            <span className="flex items-baseline gap-2">
              <ReputeBadge repute={variant.repute} />
              <MagnitudeBadge value={variant.magnitude} source={variant.magnitude_source} />
            </span>
          }
        >
          {variant.summary && (
            <FindingRow>
              <p className="prose-body text-[17px] text-neutral-900 dark:text-white">{variant.summary}</p>
            </FindingRow>
          )}
          {categories.length > 0 && (
            <FindingRow className="py-3">
              <p className="text-[11px] leading-relaxed text-neutral-500 dark:text-neutral-400">
                <span className="mr-2 text-[10px] uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500">Categories</span>
                {categories.join(' · ')}
              </p>
            </FindingRow>
          )}
        </FindingCard>
      )}

      {/* PharmGKB: the annotations for the carried genotype, then, apart and
          muted, the ones at the same site for a genotype not carried. */}
      {(pharm.length > 0 || otherGenotypes.length > 0) && (
        <FindingCard
          label="Drug interactions"
          aside={<OutLink href={`https://www.pharmgkb.org/variant/${variant.rsid}`}>View on PharmGKB</OutLink>}
        >
          {pharm.length > 0 ? (
            pharm.map((ann, idx) => <PharmGKBRow key={idx} ann={ann} />)
          ) : (
            <FindingRow>
              <p className="text-sm text-neutral-500 dark:text-neutral-400">
                No PharmGKB annotation describes the genotype carried at this site.
              </p>
            </FindingRow>
          )}
          {otherGenotypes.length > 0 && (
            <>
              <FindingRow className="pt-4 pb-0">
                <h3 className="text-[10px] font-semibold uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
                  Other genotypes at this site · {otherGenotypes.length}
                </h3>
              </FindingRow>
              {otherGenotypes.map((ann, idx) => <PharmGKBRow key={idx} ann={ann} muted />)}
            </>
          )}
        </FindingCard>
      )}

      {/* GWAS Catalog: one row per association. */}
      {gwas.length > 0 && (
        <FindingCard
          label={`Trait associations · ${gwas.length}`}
          aside={<OutLink href={`https://www.ebi.ac.uk/gwas/variants/${variant.rsid}`}>View on GWAS Catalog</OutLink>}
        >
          {gwas.slice(0, 20).map((ann, idx) => <GwasRow key={idx} ann={ann} />)}
          {gwas.length > 20 && (
            <FindingRow className="py-2.5">
              <p className="text-[11px] text-neutral-500 dark:text-neutral-400">
                Showing 20 of {gwas.length} associations
              </p>
            </FindingRow>
          )}
        </FindingCard>
      )}

      {/* Outbound references: one row of ink links. */}
      <FindingCard label="External resources">
        <FindingRow>
          <p className="flex flex-wrap gap-x-5 gap-y-2 text-sm">
            <OutLink href={`https://www.snpedia.com/index.php/${variant.rsid}`}>SNPedia</OutLink>
            <OutLink href={`https://www.ncbi.nlm.nih.gov/snp/${variant.rsid}`}>dbSNP</OutLink>
            <OutLink href={`https://www.ncbi.nlm.nih.gov/clinvar/?term=${variant.rsid}`}>ClinVar</OutLink>
            <OutLink href={`https://www.pharmgkb.org/variant/${variant.rsid}`}>PharmGKB</OutLink>
            <OutLink href={`https://www.ebi.ac.uk/gwas/variants/${variant.rsid}`}>GWAS Catalog</OutLink>
            <OutLink href={`https://gnomad.broadinstitute.org/variant/${variant.rsid}?dataset=gnomad_r4`}>gnomAD</OutLink>
            <OutLink href={`https://www.ensembl.org/Homo_sapiens/Variation/Explore?v=${variant.rsid}`}>Ensembl</OutLink>
            <OutLink href={`https://www.genecards.org/cgi-bin/carddisp.pl?gene=${encodeURIComponent(variant.gene || variant.clinvar_gene || '')}&keywords=${variant.rsid}`}>GeneCards</OutLink>
          </p>
        </FindingRow>
      </FindingCard>
    </div>
  )
}

type GwasAnnotation = NonNullable<VariantDetailData['gwas_annotations']>[number]

/** One GWAS association: the trait leads; the statistics and the study are
 *  one muted line under it. Genome-wide significance is how sure, not
 *  whether it is good, so it is weight (ink, medium) rather than the green
 *  it used to be; the title says it in words on both sides. The effect is
 *  ink too: it was red above 1 and green below, which labeled a beta as an
 *  odds ratio by its value and called a higher number bad for every trait. */
function GwasRow({ ann }: { ann: GwasAnnotation }) {
  const gws = ann.p_value != null && ann.p_value < GWS_THRESHOLD
  const sep = <span className="mx-1.5 text-neutral-300 dark:text-neutral-700">·</span>
  return (
    <FindingRow>
      <div className="flex items-baseline gap-2">
        <TierBadge tier={ann.evidence_tier} rule={ann.tier_rule} className="relative -top-px" />
        <span className="text-sm font-semibold text-neutral-900 dark:text-white">{ann.trait || '-'}</span>
      </div>
      {ann.mapped_trait && ann.mapped_trait !== ann.trait && (
        <p className="mt-0.5 text-xs text-neutral-500 dark:text-neutral-400">{ann.mapped_trait}</p>
      )}
      {/* Which allele the effect belongs to, and whether you carry it. */}
      {ann.risk_base ? (
        <p className="mt-1 text-xs text-neutral-700 dark:text-neutral-300">
          effect allele {ann.risk_base}
          {ann.strand === 'ambiguous' || ann.risk_copies === null || ann.risk_copies === undefined
            ? ' · copies unknown (strand-ambiguous site)'
            : ` · ${ann.risk_copies} effect allele${ann.risk_copies === 1 ? '' : 's'}`}
        </p>
      ) : ann.risk_allele ? (
        <p className="mt-1 text-xs text-neutral-700 dark:text-neutral-300">reported allele {ann.risk_allele.split('-').pop()} fits neither strand</p>
      ) : null}
      <p className="mt-1.5 text-[11px] leading-relaxed tabular-nums text-neutral-500 dark:text-neutral-400">
        <span title={effectTitle(ann)}>
          {ann.or_beta != null ? (
            <>
              {effectText(ann)}
              {ann.effect_type === 'beta' && ann.beta_unit && <span className="ml-1">{ann.beta_unit}</span>}
            </>
          ) : '-'}
        </span>
        {sep}
        <span
          className={gws ? 'text-neutral-900 dark:text-white font-medium' : ''}
          title={
            ann.p_value == null
              ? 'No p-value reported'
              : gws
              ? 'Genome-wide significant (p < 5e-8)'
              : 'Below genome-wide significance (p ≥ 5e-8)'
          }
        >
          p {formatPValue(ann.p_value)}
        </span>
        {(ann.mapped_gene || ann.gene) && <>{sep}{ann.mapped_gene || ann.gene}</>}
        {sep}
        {ann.pubmed_id ? (
          <a
            href={`https://pubmed.ncbi.nlm.nih.gov/${ann.pubmed_id}/`}
            target="_blank"
            rel="noopener noreferrer"
            className={LINK_CLS}
          >
            PMID:{ann.pubmed_id}
          </a>
        ) : (
          <span>{ann.study || '-'}</span>
        )}
      </p>
    </FindingRow>
  )
}
