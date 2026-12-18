import { Fragment, type ReactNode } from 'react'
import { useQuery } from '@tanstack/react-query'
import { ReportProblem } from '../support/SupportKit'
import { useOpenFeedback } from '../support/FeedbackProvider'
import { CONTROL_CLS } from '../common/controls'
import { formatDay } from '../../lib/datetime'
import { CoverageLabel } from './CoverageLabel'
import { ARRAY_ROW_LABEL } from '../../hooks/useGenomeSource'
import type { PharmCatResponse, PharmCatGene, PharmCatRecommendation } from '../../types'

const DATE_OPTS: Intl.DateTimeFormatOptions = { month: 'short', day: 'numeric', year: 'numeric' }

export const PHARMCAT_QUERY_KEY = ['genome', 'pharmcat'] as const

const CARD_CLS = 'bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 overflow-hidden'
const TITLE_CLS = 'text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white'

/** A diplotype may break after its slash, never inside an allele name:
 *  "Reference/Reference" split as "Reference/Refer|ence" at 375px. */
function slashBreaks(s: string): ReactNode {
  return s.split('/').map((part, i) => (
    <Fragment key={i}>{i > 0 && <>/<wbr /></>}{part}</Fragment>
  ))
}

const STATUS_LABEL: Record<string, string> = {
  called: 'called',
  ambiguous: 'ambiguous',
  unknown: 'unknown',
  not_callable: 'not callable',
}

/**
 * PharmCAT's star-allele calls: guideline-grade pharmacogenomics. A
 * diplotype ("SLCO1B1 *1/*15 — decreased function") is what CPIC dosing
 * guidance actually keys on. On /dna, directly under the Medications
 * insights (HUD-367); the PharmGKB browser and the bundle's PGx stay in
 * Browse → Drugs.
 *
 * Each gene carries PharmCAT's own call status, and where the imported
 * .genome bundle called the same gene, its diplotype sits beside PharmCAT's
 * with a marker when the two disagree — the disagreement is the fact worth
 * seeing, not either call alone.
 */
/** Filter CPIC genes and drug recommendations by a drug name, gene symbol,
 *  diplotype, or phenotype. Empty query returns every gene and no standalone
 *  drug rows (the full gene index stays intact by default). */
export function filterCpic(
  genes: PharmCatGene[],
  recommendations: PharmCatRecommendation[],
  query: string,
): { genes: PharmCatGene[]; recommendations: PharmCatRecommendation[] } {
  const q = query.trim().toLowerCase()
  if (!q) return { genes, recommendations: [] }

  const matchingRecs = recommendations.filter((r) =>
    (r.drug || '').toLowerCase().includes(q) ||
    (r.genes || '').toLowerCase().includes(q) ||
    (r.recommendation || '').toLowerCase().includes(q) ||
    (r.implications || '').toLowerCase().includes(q),
  )

  const recGenes = new Set<string>()
  for (const r of matchingRecs) {
    for (const part of (r.genes || '').split(/[,;/\s]+/)) {
      const sym = part.trim().toUpperCase()
      if (sym) recGenes.add(sym)
    }
  }

  const matchingGenes = genes.filter((g) =>
    g.gene.toLowerCase().includes(q) ||
    (g.diplotype || '').toLowerCase().includes(q) ||
    (g.phenotype || '').toLowerCase().includes(q) ||
    (g.genotype_label || '').toLowerCase().includes(q) ||
    recGenes.has(g.gene.toUpperCase()),
  )

  return { genes: matchingGenes, recommendations: matchingRecs }
}

export function CpicDiplotypes({ hideSearch: _hideSearch = false }: { hideSearch?: boolean } = {}) {
  void _hideSearch
  const { data, isError } = useQuery<PharmCatResponse>({
    queryKey: PHARMCAT_QUERY_KEY,
    queryFn: async () => {
      const r = await fetch('/api/genome/pharmcat', { credentials: 'include' })
      if (!r.ok) throw new Error(`pharmcat ${r.status}`)
      return r.json()
    },
  })

  const genes = data?.genes ?? []

  // A failed fetch is not "no calls": the route answers 200 with no genes
  // when there are none, so an error is an error.
  if (isError && !data) {
    return (
      <section className={CARD_CLS} data-module="cpic">
        <div className="px-4 py-2.5">
          <h2 className={TITLE_CLS}>Medication genetics</h2>
          <p className="mt-1 text-xs text-neutral-500 dark:text-neutral-400">CPIC diplotypes didn't load.</p>
        </div>
      </section>
    )
  }
  if (!data) return null
  const notCallable = data.not_callable ?? []
  if (genes.length === 0 && notCallable.length === 0) return null

  const provenance = [
    `${data.counts?.genes ?? genes.length} genes`,
    `${data.counts?.recommendations ?? 0} guidance entries`,
    'CPIC',
    'PharmCAT',
    data.input_source,
    data.generated_at ? formatDay(data.generated_at, DATE_OPTS) : null,
  ]
    .filter(Boolean)
    .join(' · ')

  const chip = !!data.coverage

  // Surface non-normal, ambiguous, unconfirmed, array-not-determined, or
  // disagreeing pharmacogenes immediately while tucking clean Normal
  // Metabolizer rows inside a native <details> disclosure (every row stays in
  // the DOM, visually quiet by default).
  const isCleanNormalRow = (g: PharmCatGene) => {
    const differs = !!g.bundle_diplotype && !!g.diplotype && g.bundle_diplotype !== g.diplotype
    const unconfirmedRef = (g.n_positions_missing ?? 0) > 0 && !g.missing_depth_ok
    const unconfirmedArray = g.confirmation === 'array_unconfirmed'
    const genotypeLabel = g.status !== 'not_determined' ? g.genotype_label || null : null
    const chipNotDetermined = chip && (g.gene === 'CYP2D6' || g.status === 'not_determined' || (!g.phenotype && !genotypeLabel))
    if (differs || unconfirmedRef || unconfirmedArray || chipNotDetermined) return false
    if (g.status && g.status !== 'called') return false
    const raw = (g.phenotype || '').trim()
    if (!raw) return false
    const parts = raw.split(/[;|]+/).map((p) => p.trim()).filter(Boolean)
    return parts.length > 0 && parts.every((p) => /^(?:likely\s+)?normal\b/i.test(p))
  }
  const notableGenes = genes.filter((g) => !isCleanNormalRow(g))
  const normalGenes = genes.filter(isCleanNormalRow)

  return (
    <section className={CARD_CLS} data-module="cpic">
      <div className="px-4 py-2.5 border-b border-neutral-100 dark:border-neutral-800 flex items-baseline justify-between gap-3 flex-wrap">
        <h2 className={TITLE_CLS}>Medication genetics</h2>
        <span className="text-[10px] uppercase tracking-[0.14em] tabular-nums text-neutral-500 dark:text-neutral-400">
          {provenance}
        </span>
      </div>
      {data.coverage && (
        <div className="px-4 py-2 border-b border-neutral-100 dark:border-neutral-800">
          <CoverageLabel>{data.coverage.label}</CoverageLabel>
        </div>
      )}
      {notableGenes.map((g) => (
        <CpicRow key={g.gene} gene={g} coverage={data.coverage?.per_gene?.[g.gene]?.label ?? null}
          chip={chip} />
      ))}
      {normalGenes.length > 0 && (
        <details className="group" data-cpic-normal-group>
          <summary className="list-none [&::-webkit-details-marker]:hidden cursor-pointer px-4 py-2.5 text-[11px] tabular-nums text-neutral-500 dark:text-neutral-400 hover:bg-neutral-50 dark:hover:bg-neutral-900/60 hover:text-neutral-900 dark:hover:text-white flex items-center justify-between gap-2">
            <span>
              {normalGenes.length} normal {normalGenes.length === 1 ? 'pharmacogene' : 'pharmacogenes'}
            </span>
            <span aria-hidden="true" className="text-neutral-400 dark:text-neutral-500 transition-transform group-open:rotate-90">▸</span>
          </summary>
          <div className="border-t border-neutral-100 dark:border-neutral-800">
            {normalGenes.map((g) => (
              <CpicRow key={g.gene} gene={g} coverage={data.coverage?.per_gene?.[g.gene]?.label ?? null}
                chip={chip} />
            ))}
          </div>
        </details>
      )}
      {notCallable.length > 0 && (
        <div className="px-4 py-2 border-t border-neutral-100 dark:border-neutral-800 text-[10px] leading-relaxed text-neutral-500 dark:text-neutral-400">
          <span className="uppercase tracking-[0.12em]">Not callable from this input</span>
          <span className="mx-1 text-neutral-300 dark:text-neutral-700">·</span>
          {notCallable.join(', ')}
          {data.coverage && notCallable.map((gene) => {
            // No gene column here, so the label is named for its gene.
            const label = data.coverage?.per_gene?.[gene]?.label
            return label ? <CoverageLabel key={gene} className="mt-1">{gene}: {label}</CoverageLabel> : null
          })}
        </div>
      )}
      <ReportACall genes={genes} />
    </section>
  )
}

/** The report link's reference for one gene's row, as ReportProblem files it. */
function callLabel(g: PharmCatGene) {
  return `${g.gene} gene result`
}

/**
 * Below `sm`, one "Report a problem with a call" at the card's foot in place
 * of the link on every row (twenty links on a phone screen): a native picker
 * of the genes, which opens the same report form ReportProblem does, filed
 * against that gene's `pharmcat_diplotypes` row. From `sm` each row keeps
 * its own link.
 */
/** The genes a report can be filed against: those with a row id. */
export function reportableCalls(genes: PharmCatGene[]) {
  return genes.filter((g) => g.id != null && Number.isInteger(g.id) && g.id > 0)
}

/** The picker's value (a row id) to the reference the report is filed
 *  against, or null for the placeholder or an id that isn't listed. */
export function callReference(genes: PharmCatGene[], value: string) {
  const g = reportableCalls(genes).find((x) => String(x.id) === value)
  return g ? { table: 'pharmcat_diplotypes', id: g.id as number, label: callLabel(g) } : null
}

function ReportACall({ genes }: { genes: PharmCatGene[] }) {
  const open = useOpenFeedback()
  const reportable = reportableCalls(genes)
  if (!reportable.length) return null
  return (
    <div className="sm:hidden px-4 py-2 border-t border-neutral-100 dark:border-neutral-800" data-report="cpic">
      <select
        aria-label="Report a problem with a call"
        className={`${CONTROL_CLS} max-w-full`}
        value=""
        onChange={(e) => {
          const reference = callReference(genes, e.target.value)
          if (reference) open({ entry: 'record', kind: 'problem', reference })
        }}
      >
        <option value="">Report a problem with a call</option>
        {reportable.map((g) => (
          <option key={g.gene} value={String(g.id)}>{g.gene}</option>
        ))}
      </select>
    </div>
  )
}

/**
 * One gene, one line: gene · diplotype · phenotype. Below `sm` that is three
 * grid columns with the phenotype wrapping in the last; the call status and
 * the ref-filled count sit under the phenotype, then the coverage labels
 * across the diplotype and phenotype columns; the report link is one picker
 * at the card's foot (ReportACall). From `sm` each row has its own link.
 * From `sm` the status and ref-filled count are columns of their own before
 * the phenotype (THEME.md "Density").
 */
function CpicRow({ gene: g, coverage = null, chip = false }: {
  gene: PharmCatGene; coverage?: string | null; chip?: boolean
}) {
  const bundle = g.bundle_diplotype
  const differs = !!bundle && !!g.diplotype && bundle !== g.diplotype
  // A single-variant gene (VKORC1) has no phenotype; when its site was
  // called the server sends the genotype, which stands in the phenotype
  // column (HUD-112).
  const genotypeLabel = g.status !== 'not_determined' ? g.genotype_label || null : null
  // From a chip: CYP2D6 always (copy number isn't read), and any gene the
  // server marks not determined or returns without a phenotype or genotype
  // (UGT1A1, whose *28 is a repeat). The phenotype column then says so, and
  // nothing else.
  const notDetermined = chip && (g.gene === 'CYP2D6' || g.status === 'not_determined' ||
    (!g.phenotype && !genotypeLabel))
  // A positive RYR1/CACNA1S call from a chip: the ClinVar chip-row label.
  const unconfirmed = g.confirmation === 'array_unconfirmed'
  const status = g.status && g.status !== 'not_determined' ? STATUS_LABEL[g.status] ?? g.status : null
  const refFilled = (g.n_positions_missing ?? 0) > 0
  return (
    <div className="grid grid-cols-[4.5rem_minmax(0,6.5rem)_minmax(0,1fr)] sm:grid-cols-[6rem_11rem_5rem_9rem_minmax(0,1fr)] items-baseline gap-x-3 px-4 py-2 border-b border-neutral-100 dark:border-neutral-800 last:border-b-0"
      data-row="cpic">
      <span className="col-start-1 row-start-1 min-w-0 break-words text-xs font-medium text-neutral-900 dark:text-white">{g.gene}</span>
      {/* The diplotype keeps its column and breaks only after a slash, never
          mid-word; from `sm` it truncates, with the full call in its title. */}
      <span className="col-start-2 row-start-1 row-span-2 min-w-0 break-words sm:truncate text-xs tabular-nums text-neutral-700 dark:text-neutral-300"
        title={g.diplotype || undefined}>
        {g.diplotype ? slashBreaks(g.diplotype) : '—'}
        {bundle && (
          <span
            className={`ml-2 text-[10px] ${
              differs
                ? 'font-medium text-neutral-900 dark:text-white'
                : 'text-neutral-400 dark:text-neutral-500'
            }`}
            title={
              differs
                ? `PharmCAT and the imported .genome bundle disagree: bundle called ${bundle}`
                : 'The imported .genome bundle called the same diplotype'
            }
          >
            {differs ? '≠ ' : '= '}bundle {bundle}
          </span>
        )}
      </span>
      {/* The phenotype is the verdict; non-normal function carries weight. */}
      <span
        className={`col-start-3 row-start-1 sm:col-start-5 min-w-0 break-words sm:truncate text-xs ${
          !notDetermined && g.phenotype && !/normal/i.test(g.phenotype)
            ? 'text-neutral-900 dark:text-white font-medium'
            : 'text-neutral-500 dark:text-neutral-400'
        }`}
      >
        {notDetermined ? 'Not determined' : g.phenotype ? g.phenotype : genotypeLabel ? (
          <span
            className="tabular-nums text-neutral-700 dark:text-neutral-300"
            title={g.gene === 'VKORC1'
              ? "VKORC1 c.-1639G>A, on the gene's strand; rs9923231 C/T on the genome's + strand"
              : undefined}
          >
            {genotypeLabel}
          </span>
        ) : '—'}
      </span>
      {/* The call's marks: under the phenotype on a phone, their own columns
          from `sm`. Never dropped at either width. */}
      {(status || refFilled) && (
        <span className="col-start-3 row-start-2 flex flex-wrap gap-x-2 mt-0.5 sm:mt-0 sm:contents" data-marks="cpic">
          {status && (
            <span
              className={`sm:col-start-3 sm:row-start-1 text-[10px] uppercase tracking-[0.12em] ${
                g.status === 'called'
                  ? 'text-neutral-400 dark:text-neutral-500'
                  : 'text-neutral-700 dark:text-neutral-300'
              }`}
              title={`PharmCAT call status: ${status}`}
            >
              {status}
            </span>
          )}
          {/* Positions the preprocessor filled as reference: confirmed only
              when the reads say they were covered. Unconfirmed, it is said in
              words, in ink, since a phone shows no tooltip: absence is not
              reference without depth. */}
          {refFilled && (
            <span
              data-mark="ref-filled"
              className={`sm:col-start-4 sm:row-start-1 text-[10px] tabular-nums ${
                g.missing_depth_ok ? 'text-neutral-400 dark:text-neutral-500' : 'font-medium text-neutral-900 dark:text-white'
              }`}
              title={
                g.missing_depth_ok
                  ? `${g.n_positions_missing} positions had no variant and were filled as reference; read depth ≥ 20 confirms all of them (min ${g.missing_min_depth}×)`
                  : `${g.n_positions_missing} positions had no variant and were filled as reference; no read depth confirms them, so the call is provisional`
              }
            >
              {g.missing_depth_ok
                ? `${g.n_positions_missing} ref-filled`
                : `${g.n_positions_missing} filled as reference, not confirmed by read depth`}
            </span>
          )}
        </span>
      )}
      {/* Labels and the report link: under the diplotype and phenotype on a
          phone, so "Report a problem with this" has room; under the
          phenotype from `sm`. */}
      <div className="col-start-2 col-span-2 row-start-3 sm:col-start-5 sm:col-span-1 sm:row-start-2 min-w-0">
        {unconfirmed && (
          <CoverageLabel className="mt-0.5 whitespace-normal">{g.confirmation_label || ARRAY_ROW_LABEL}</CoverageLabel>
        )}
        {coverage && <CoverageLabel className="mt-0.5 whitespace-normal">{coverage}</CoverageLabel>}
        {chip && !notDetermined && g.coverage_note && (
          <CoverageLabel className="mt-0.5 whitespace-normal">{g.coverage_note}</CoverageLabel>
        )}
        {chip && notDetermined && (g.variants_detected?.length ?? 0) > 0 && (
          <CoverageLabel className="mt-0.5 whitespace-normal">
            Detected: {g.variants_detected!.map((v) => `${v.rsid ?? `${v.chrom}:${v.pos}`} ${v.genotype}`).join(', ')}
          </CoverageLabel>
        )}
        <ReportProblem table="pharmcat_diplotypes" id={g.id} label={callLabel(g)} className="hidden sm:block mt-0.5" />
      </div>
    </div>
  )
}
