import { Fragment, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { useQuery } from '@tanstack/react-query'
import { ACTION_PILL_CLS, togglePillCls } from '../common/controls'
import { PHARMCAT_QUERY_KEY } from '../genome/CpicDiplotypes'
import { useSupplements } from '../../hooks/useSupplements'
import { ARRAY_ROW_LABEL } from '../../hooks/useGenomeSource'
import { CoverageLabel } from '../genome/CoverageLabel'
import { IS_NATIVE } from '../../lib/config'
import type { PharmCatGene, PharmCatRecommendation, PharmCatResponse } from '../../types'

/** Common brand names & everyday terms mapped to generic CPIC drug names so
 *  typing "Lipitor", "Plavix", "Prilosec", or "Advil" returns exact guidance. */
const DRUG_ALIASES: Record<string, string> = {
  lipitor: 'atorvastatin',
  zocor: 'simvastatin',
  crestor: 'rosuvastatin',
  pravachol: 'pravastatin',
  plavix: 'clopidogrel',
  prilosec: 'omeprazole',
  nexium: 'esomeprazole',
  prevacid: 'lansoprazole',
  protonix: 'pantoprazole',
  advil: 'ibuprofen',
  motrin: 'ibuprofen',
  aleve: 'naproxen',
  celebrex: 'celecoxib',
  mobic: 'meloxicam',
  coumadin: 'warfarin',
  lexapro: 'escitalopram',
  celexa: 'citalopram',
  zoloft: 'sertraline',
  prozac: 'fluoxetine',
  paxil: 'paroxetine',
  elavil: 'amitriptyline',
  tylenol3: 'codeine',
  ultram: 'tramadol',
  nolvadex: 'tamoxifen',
  imuran: 'azathioprine',
  prograf: 'tacrolimus',
  zyloprim: 'allopurinol',
  tegretol: 'carbamazepine',
  dilantin: 'phenytoin',
  zofran: 'ondansetron',
}

function lookupAlias(token: string): string | null {
  return Object.prototype.hasOwnProperty.call(DRUG_ALIASES, token) ? DRUG_ALIASES[token] : null
}

function escapeRegExp(s: string): string {
  return s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
}

/** A diplotype may break after its slash, never inside an allele name. */
function slashBreaks(s: string): ReactNode {
  return s.split('/').map((part, i) => (
    <Fragment key={i}>{i > 0 && <>/<wbr /></>}{part}</Fragment>
  ))
}

/** True only when every semicolon/pipe-delimited phenotype clause is explicitly
 *  Normal ("Normal Metabolizer", "Likely Normal Function") — never "Abnormal",
 *  "Indeterminate", or mixed calls like "Decreased Function; Normal Function". */
export function isPureNormalPhenotype(phenotype: string | null | undefined): boolean {
  const raw = (phenotype || '').trim()
  if (!raw) return false
  const parts = raw.split(/[;|]+/).map((p) => p.trim()).filter(Boolean)
  return parts.length > 0 && parts.every((p) => /^(?:likely\s+)?normal\b/i.test(p))
}

/** A called or ambiguous pharmacogene with a meaningful non-normal phenotype
 *  (excludes not_determined, not_callable, unknown, Indeterminate, and pure
 *  Normal calls; preserves mixed ambiguous calls like Decreased; Normal). */
export function isNonNormalGene(g: PharmCatGene): boolean {
  const status = (g.status || '').toLowerCase()
  if (status && status !== 'called' && status !== 'ambiguous') return false
  const pheno = (g.phenotype || '').trim()
  if (!pheno) return false
  if (/indeterminate/i.test(pheno)) return false
  return !isPureNormalPhenotype(pheno)
}

function recGeneSymbols(rec: PharmCatRecommendation): string[] {
  return (rec.genes || '')
    .split(/[,;/\s]+/)
    .map((p) => p.trim().toUpperCase())
    .filter(Boolean)
}

function recTouchesNonNormal(rec: PharmCatRecommendation, nonNormalSet: Set<string>): boolean {
  if (nonNormalSet.size === 0) return false
  return recGeneSymbols(rec).some((sym) => nonNormalSet.has(sym))
}

/** Expand a brand-name or generic drug query into canonical search tokens.
 *  Checks both the full query and individual word tokens so entries like
 *  "Lipitor 10mg" or "Advil PM" still resolve to atorvastatin / ibuprofen. */
export function resolveDrugQuery(raw: string): { display: string; effective: string; aliasOf: string | null } {
  const trimmed = raw.trim()
  const key = trimmed.toLowerCase().replace(/[^a-z0-9]/g, '')
  const direct = lookupAlias(key)
  if (direct) {
    return { display: trimmed, effective: direct, aliasOf: direct }
  }
  for (const tok of trimmed.toLowerCase().split(/[^a-z0-9]+/).filter(Boolean)) {
    const mapped = lookupAlias(tok)
    if (mapped) {
      return { display: trimmed, effective: mapped, aliasOf: mapped }
    }
  }
  return { display: trimmed, effective: trimmed, aliasOf: null }
}

/** Match active supplements/meds names against CPIC recommendations using
 *  whole-word boundaries (so "Choline" never matches "succinylcholine" and
 *  "Escitalopram" never matches "citalopram"). When `nonNormalGenes` is passed,
 *  only recommendations involving a non-normal gene are surfaced. */
export function matchActiveAgainstCpic(
  activeNames: string[],
  recommendations: PharmCatRecommendation[],
  nonNormalGenes?: PharmCatGene[],
): { item: string; rec: PharmCatRecommendation }[] {
  const nonNormalSet = nonNormalGenes
    ? new Set(nonNormalGenes.filter(isNonNormalGene).map((g) => g.gene.toUpperCase()))
    : null
  const hits: { item: string; rec: PharmCatRecommendation }[] = []
  const seen = new Set<string>()
  for (const rawName of activeNames) {
    const clean = rawName.trim()
    if (clean.length < 4) continue
    const { effective } = resolveDrugQuery(clean)
    const candidates = [effective.toLowerCase(), clean.toLowerCase()]
    for (const rec of recommendations) {
      if (nonNormalSet && !recTouchesNonNormal(rec, nonNormalSet)) continue
      const rawDrug = (rec.drug || '').trim().toLowerCase()
      if (!rawDrug) continue
      const drugTokens = rawDrug
        .split(/[,;/]+/)
        .map((p) => p.trim())
        .filter((p) => p.length >= 4)
      const matched = drugTokens.some((tok) => {
        const re = new RegExp(`\\b${escapeRegExp(tok)}\\b`, 'i')
        return candidates.some((c) => re.test(c))
      })
      if (matched) {
        const key = `${clean.toLowerCase()}|${rawDrug}|${rec.genes ?? ''}`
        if (seen.has(key)) continue
        seen.add(key)
        hits.push({ item: clean, rec })
      }
    }
  }
  return hits
}

const CLINICIAN_REC_LIMIT = 15

/**
 * Active-stack CPIC warning banner & printable 1-page Clinician PGx Summary.
 *
 * When `embedded` is true, it renders zero extra chrome when there are no
 * active-stack warnings and the clinician card is closed.
 */
export function DrugLookupCard({
  embedded = false,
  showClinicianCard: controlledClinicianCard,
  onClinicianCardChange,
}: {
  embedded?: boolean
  showClinicianCard?: boolean
  onClinicianCardChange?: (open: boolean) => void
} = {}) {
  const [localClinicianCard, setLocalClinicianCard] = useState(false)
  const onChangeRef = useRef(onClinicianCardChange)
  onChangeRef.current = onClinicianCardChange

  const showClinicianCard = controlledClinicianCard ?? localClinicianCard

  useEffect(() => () => {
    onChangeRef.current?.(false)
  }, [])

  const toggleClinicianCard = () => {
    const next = !showClinicianCard
    if (controlledClinicianCard === undefined) setLocalClinicianCard(next)
    onChangeRef.current?.(next)
  }

  const { data } = useQuery<PharmCatResponse>({
    queryKey: PHARMCAT_QUERY_KEY,
    queryFn: async () => {
      const r = await fetch('/api/genome/pharmcat', { credentials: 'include' })
      if (!r.ok) throw new Error(`pharmcat ${r.status}`)
      return r.json()
    },
    staleTime: 60 * 60 * 1000,
  })
  const { data: supplements } = useSupplements('current')

  const genes = useMemo(() => data?.genes ?? [], [data])
  const recommendations = useMemo(() => data?.recommendations ?? [], [data])
  const nonNormalGenes = useMemo(() => genes.filter(isNonNormalGene), [genes])
  const nonNormalSet = useMemo(() => new Set(nonNormalGenes.map((g) => g.gene.toUpperCase())), [nonNormalGenes])

  const activeMatches = useMemo(() => {
    const names = (supplements ?? []).map((s) => s.name).filter(Boolean)
    return matchActiveAgainstCpic(names, recommendations, nonNormalGenes)
  }, [supplements, recommendations, nonNormalGenes])

  const strongModerateRecs = useMemo(() => {
    const rank = (c?: string | null) => (c === 'Strong' ? 0 : c === 'Moderate' ? 1 : 2)
    return recommendations
      .filter((r) => (r.classification === 'Strong' || r.classification === 'Moderate') && recTouchesNonNormal(r, nonNormalSet))
      .sort((a, b) => rank(a.classification) - rank(b.classification) || (a.drug || '').localeCompare(b.drug || ''))
  }, [recommendations, nonNormalSet])

  if (!data || genes.length === 0) return null

  const showActiveBanner = activeMatches.length > 0

  // Embedded mode renders zero chrome when there are no active-stack warnings
  // and the clinician card is closed.
  if (embedded && !showActiveBanner && !showClinicianCard) {
    return null
  }

  return (
    <section
      data-module="drug-lookup"
      className={`bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 overflow-hidden ${showClinicianCard ? 'print:border-0 print:rounded-none' : 'print:hidden'}`}
    >
      {!embedded && (
        <div className="px-4 py-2.5 border-b border-neutral-100 dark:border-neutral-800 flex items-center justify-between gap-3 flex-wrap print:hidden">
          <div className="flex items-baseline gap-2.5 flex-wrap">
            <h2 className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white">
              Medication genetics
            </h2>
            <span className="text-[10px] uppercase tracking-[0.14em] tabular-nums text-neutral-500 dark:text-neutral-400">
              CPIC · {nonNormalGenes.length} non-normal {nonNormalGenes.length === 1 ? 'gene' : 'genes'}
            </span>
          </div>
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={toggleClinicianCard}
              aria-pressed={showClinicianCard}
              className={togglePillCls(showClinicianCard)}
            >
              Clinician PGx card
            </button>
          </div>
        </div>
      )}

      {showActiveBanner && (
        <div
          data-active-pgx-matches
          className={`px-4 py-3 ${showClinicianCard ? 'border-b border-neutral-100 dark:border-neutral-800' : ''} bg-neutral-50/70 dark:bg-neutral-950/70 space-y-2 print:hidden`}
        >
          <div className="text-[10px] uppercase tracking-[0.14em] font-medium tabular-nums text-amber-600 dark:text-amber-400">
            CPIC matches in your current stack · {activeMatches.length}
          </div>
          {activeMatches.map(({ item, rec }, i) => (
            <div key={`${item}-${rec.drug ?? ''}-${i}`} className="space-y-0.5">
              <div className="text-xs text-neutral-900 dark:text-white">
                <span className="font-semibold">{item}</span>
                {rec.genes && <span className="ml-1.5 text-neutral-500 dark:text-neutral-400">({rec.genes})</span>}
                {rec.classification && (
                  <span className="ml-2 text-[10px] uppercase tracking-[0.12em] text-neutral-500 dark:text-neutral-400">
                    CPIC · {rec.classification}
                  </span>
                )}
              </div>
              {rec.recommendation && (
                <p className="prose-body !max-w-none text-[15px] text-neutral-700 dark:text-neutral-300">
                  {rec.recommendation}
                </p>
              )}
              {rec.confirmation === 'array_unconfirmed' && (
                <CoverageLabel className="whitespace-normal">{rec.confirmation_label || ARRAY_ROW_LABEL}</CoverageLabel>
              )}
              {rec.coverage_note && (
                <CoverageLabel className="whitespace-normal">{rec.coverage_note}</CoverageLabel>
              )}
            </div>
          ))}
        </div>
      )}

      {showClinicianCard && (
        <article
          data-clinician-pgx-card
          className="print-sheet px-4 py-4 bg-neutral-50/70 dark:bg-neutral-950/70 space-y-4"
        >
          <div className="flex items-baseline justify-between gap-3 flex-wrap">
            <div>
              <h3 className="print-heading text-xs font-semibold uppercase tracking-[0.16em] text-neutral-900 dark:text-white">
                Clinician PGx summary
              </h3>
              <p className="mt-0.5 text-[11px] text-neutral-500 dark:text-neutral-400">
                Non-normal PharmCAT diplotypes and Strong/Moderate CPIC recommendations for clinician or pharmacist review.
              </p>
            </div>
            {!IS_NATIVE && (
              <button
                type="button"
                onClick={() => window.print()}
                className={`print:hidden ${ACTION_PILL_CLS}`}
              >
                Print 1-page card
              </button>
            )}
          </div>
          {nonNormalGenes.length > 0 ? (
            <div className="divide-y divide-neutral-200/80 dark:divide-neutral-800/80 border-t border-b border-neutral-200 dark:border-neutral-800">
              {nonNormalGenes.map((g) => (
                <div
                  key={g.gene}
                  className="print-keep py-2 flex flex-col sm:grid sm:grid-cols-[5.5rem_10rem_minmax(0,1fr)] print:grid print:grid-cols-[5.5rem_10rem_minmax(0,1fr)] gap-y-0.5 sm:gap-x-3 print:gap-x-3 text-xs items-baseline"
                >
                  <span className="font-semibold text-neutral-900 dark:text-white min-w-0 break-words">{g.gene}</span>
                  <span className="tabular-nums text-neutral-700 dark:text-neutral-300 min-w-0 break-words">
                    {g.diplotype ? slashBreaks(g.diplotype) : '—'}
                  </span>
                  <span className="text-neutral-600 dark:text-neutral-300 min-w-0 break-words">
                    {g.phenotype}
                    {g.confirmation === 'array_unconfirmed' && (
                      <CoverageLabel className="mt-0.5 whitespace-normal">
                        {g.confirmation_label || ARRAY_ROW_LABEL}
                      </CoverageLabel>
                    )}
                    {g.coverage_note && (
                      <CoverageLabel className="mt-0.5 whitespace-normal">{g.coverage_note}</CoverageLabel>
                    )}
                  </span>
                </div>
              ))}
            </div>
          ) : (
            <p className="text-xs text-neutral-500 dark:text-neutral-400">
              No non-normal CPIC diplotypes called on record.
            </p>
          )}
          {strongModerateRecs.length > 0 && (
            <div className="space-y-1.5">
              <div className="print-heading text-[10px] uppercase tracking-[0.14em] tabular-nums text-neutral-500 dark:text-neutral-400">
                Actionable drug guidance ({strongModerateRecs.length})
              </div>
              <ul className="space-y-2 text-xs text-neutral-700 dark:text-neutral-300">
                {strongModerateRecs.slice(0, CLINICIAN_REC_LIMIT).map((r, i) => (
                  <li key={`${r.drug ?? ''}-${i}`} className="print-keep space-y-0.5">
                    <div>
                      <span className="font-semibold text-neutral-900 dark:text-white">{r.drug}</span>
                      {r.genes && <span className="text-neutral-500 dark:text-neutral-400"> ({r.genes})</span>}
                      {r.classification && (
                        <span className="ml-1.5 text-[10px] uppercase tracking-[0.12em] text-neutral-500 dark:text-neutral-400">
                          · {r.classification}
                        </span>
                      )}
                      {r.recommendation && <span> — {r.recommendation}</span>}
                    </div>
                    {r.confirmation === 'array_unconfirmed' && (
                      <CoverageLabel className="whitespace-normal">{r.confirmation_label || ARRAY_ROW_LABEL}</CoverageLabel>
                    )}
                    {r.coverage_note && (
                      <CoverageLabel className="whitespace-normal">{r.coverage_note}</CoverageLabel>
                    )}
                  </li>
                ))}
              </ul>
              {strongModerateRecs.length > CLINICIAN_REC_LIMIT && (
                <p className="text-[11px] tabular-nums text-neutral-500 dark:text-neutral-400">
                  +{strongModerateRecs.length - CLINICIAN_REC_LIMIT} more CPIC recommendations — use global search or review full Medication genetics below.
                </p>
              )}
            </div>
          )}
          <p className="print-keep pt-2 border-t border-neutral-200/80 dark:border-neutral-800/80 text-[11px] leading-relaxed text-neutral-500 dark:text-neutral-400">
            Informational reference from published CPIC guidelines — Autome is not a medical provider and does not provide medical advice. Confirm results with clinical-grade testing and consult your prescribing physician before changing any medication.
          </p>
        </article>
      )}
      {!embedded && !showClinicianCard && (
        <div className="px-4 py-2 border-t border-neutral-100 dark:border-neutral-800 text-[11px] leading-relaxed text-neutral-500 dark:text-neutral-400 print:hidden">
          Published CPIC pharmacogenomic reference only — not medical advice. Never start, stop, or change a medication without consulting your physician.
        </div>
      )}
    </section>
  )
}
