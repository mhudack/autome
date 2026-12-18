import { usePriorPhenotype } from '../common/PriorPhenotype'
import type { PrsContextItem, PrsContextResponse, PrsResponse, PrsScore, HaplogroupsResponse, Haplogroup } from '../../types'
import { useMemo, useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import { useGenomeSource } from '../../hooks/useGenomeSource'
import { ordinalPct } from '../../lib/dnaUi'
import {
  analyzePrsClusterContext,
  buildPrsClusterIndex,
  explainPrsTrait,
  formatPrsSource,
  isBehavioralOrSurveyTrait,
  isSexInapplicableTrait,
} from '../../lib/dnaPrsBrief'
import { DnaSlideOver, tonePillCls } from '../dna/DnaDrawer'
import { PrsDrawerBody } from '../dna/PrsDrawerBody'

/**
 * The genome-level sections of the DNA pages: polygenic risk scores and the
 * two deep lineages. The file is named for the karyotype map that used to
 * live here; the map is gone and these are what remained.
 */

// ── Polygenic risk scores ────────────────────────────────────────────────────

function usePrs() {
  return useQuery({
    queryKey: ['genome', 'prs'],
    queryFn: async (): Promise<PrsResponse> => {
      const r = await fetch('/api/genome/prs', { credentials: 'include' })
      if (!r.ok) throw new Error(`prs ${r.status}`)
      return r.json()
    },
    staleTime: 60 * 60 * 1000,
  })
}

function usePrsContext() {
  return useQuery({
    queryKey: ['genome', 'prs', 'context'],
    queryFn: async (): Promise<PrsContextResponse> => {
      const r = await fetch('/api/genome/prs/context', { credentials: 'include' })
      if (!r.ok) throw new Error(`prs context ${r.status}`)
      return r.json()
    },
    staleTime: 60 * 60 * 1000,
  })
}

const SUPERPOP: Record<string, string> = {
  EUR: 'European',
  AFR: 'African',
  EAS: 'East Asian',
  SAS: 'South Asian',
  AMR: 'admixed American',
  CSA: 'Central and South Asian',
  MID: 'Middle Eastern',
}

function hasPercentile(s: PrsScore): boolean {
  return s.calibrated && s.percentile != null
}

const TIER_RANK: Record<string, number> = { T1: 0, T2: 1, T3: 2 }

/**
 * Which of a trait's scores leads its card: one with a percentile first,
 * then the stronger evidence, then the larger source study, then more
 * variants read. The rest follow in the same order.
 */
function byStrength(a: PrsScore, b: PrsScore): number {
  return (
    Number(hasPercentile(b)) - Number(hasPercentile(a)) ||
    (TIER_RANK[a.evidence_tier ?? ''] ?? 3) - (TIER_RANK[b.evidence_tier ?? ''] ?? 3) ||
    (b.n_gwas ?? 0) - (a.n_gwas ?? 0) ||
    (b.n_resolved ?? b.n_used ?? 0) - (a.n_resolved ?? a.n_used ?? 0) ||
    a.pgs_id.localeCompare(b.pgs_id)
  )
}

interface TraitGroup {
  key: string
  trait: string
  description: string | null
  scores: PrsScore[]
}

/** One group per ontology term; a score with no term groups by its label. */
function groupByTrait(scores: PrsScore[]): TraitGroup[] {
  const groups = new Map<string, PrsScore[]>()
  for (const s of scores) {
    const key = s.trait_efo || s.trait.toLowerCase()
    groups.set(key, [...(groups.get(key) ?? []), s])
  }
  return [...groups.entries()]
    .map(([key, members]) => {
      const sorted = members.toSorted(byStrength)
      return {
        key,
        trait: sorted[0].trait,
        description: sorted.find((s) => s.trait_description)?.trait_description ?? null,
        scores: sorted,
      }
    })
    .sort((a, b) => a.trait.localeCompare(b.trait))
}

/**
 * Sort grouped traits either by notability (elevated clinical context first,
 * then distance from the 50th percentile with higher percentiles favored on a
 * tie, then evidence strength; uncalibrated last) or alphabetically.
 */
export type PrsSortMode = 'notable' | 'alpha'

export function sortTraitGroups(
  groups: TraitGroup[],
  mode: PrsSortMode,
  contextItems?: Record<string, PrsContextItem>,
): TraitGroup[] {
  if (mode === 'alpha') {
    return groups.toSorted((a, b) => a.trait.localeCompare(b.trait))
  }
  return groups.toSorted((a, b) => {
    const la = a.scores[0]
    const lb = b.scores[0]
    const ca = Number(Boolean(contextItems?.[la.pgs_id]))
    const cb = Number(Boolean(contextItems?.[lb.pgs_id]))
    if (cb !== ca) return cb - ca

    const ha = Number(hasPercentile(la))
    const hb = Number(hasPercentile(lb))
    if (hb !== ha) return hb - ha
    if (!ha && !hb) return a.trait.localeCompare(b.trait)

    const pa = la.percentile!
    const pb = lb.percentile!
    const da = Math.abs(pa - 50)
    const db = Math.abs(pb - 50)
    if (db !== da) return db - da
    if (pb !== pa) return pb - pa

    const ta = TIER_RANK[la.evidence_tier ?? ''] ?? 3
    const tb = TIER_RANK[lb.evidence_tier ?? ''] ?? 3
    if (ta !== tb) return ta - tb
    return a.trait.localeCompare(b.trait)
  })
}

/**
 * Every score for the trait on one 0–100 track: the lead as a tall ink
 * mark, the others as short grey ticks, and a quiet hairline at the 50th
 * percentile so position reads at a glance.
 */
function PercentileTrack({ lead, others }: { lead: PrsScore; others: PrsScore[] }) {
  const at = (p: number) => `${Math.min(100, Math.max(0, p))}%`
  return (
    <div className="relative h-3 mt-2">
      <div className="absolute inset-x-0 top-1/2 h-px bg-neutral-200 dark:bg-neutral-800" />
      <div
        aria-hidden="true"
        className="absolute top-[3px] h-1.5 w-px bg-neutral-300 dark:bg-neutral-700"
        style={{ left: '50%' }}
      />
      {others.filter(hasPercentile).map((s) => (
        <div
          key={s.pgs_id}
          className="absolute top-[2px] h-2 w-px bg-neutral-400 dark:bg-neutral-500"
          style={{ left: at(s.percentile!) }}
        />
      ))}
      {hasPercentile(lead) && (
        <div
          className="absolute top-0 h-3 w-[3px] -ml-px rounded-full bg-neutral-900 dark:bg-white"
          style={{ left: at(lead.percentile!) }}
        />
      )}
    </div>
  )
}

/**
 * Polygenic scores with plain-English titles, explicit directionality,
 * Health & Biomarkers focus, and a slide-over explainer drawer for every score.
 */
export function PolygenicRiskSection() {
  const { data, isLoading, isError, error } = usePrs()
  const { data: priorData } = usePriorPhenotype()
  const { data: ctxData } = usePrsContext()
  const { data: genomeSrc } = useGenomeSource()
  const { data: haplogroups } = useHaplogroups()
  const [searchParams, setSearchParams] = useSearchParams()
  const [showSexSpecific, setShowSexSpecific] = useState(false)

  const sexInferred =
    genomeSrc?.primary?.sex_inferred ??
    (haplogroups?.paternal?.haplogroup ? 'XY' : null)

  const priorByPgsId = useMemo(() => {
    const map = new Map<string, NonNullable<typeof priorData>['entries']>()
    for (const e of priorData?.entries ?? []) {
      const id = e.prior_value?.prs?.pgs_id
      if (!id) continue
      const arr = map.get(id)
      if (arr) arr.push(e)
      else map.set(id, [e])
    }
    return map
  }, [priorData])

  const priorFor = (g: TraitGroup) => {
    const matches: NonNullable<typeof priorData>['entries'] = []
    for (const s of g.scores) {
      const hit = priorByPgsId.get(s.pgs_id)
      if (hit) matches.push(...hit)
    }
    return matches
  }

  const scores = useMemo(() => (data?.scores ?? []).filter((s) => !s.superseded_by), [data])
  const groups = useMemo(() => groupByTrait(scores), [scores])

  const scoreParam = searchParams.get('score')
  const selectedGroup = useMemo(
    () =>
      scoreParam
        ? groups.find((g) => g.scores.some((s) => s.pgs_id === scoreParam)) ?? null
        : null,
    [groups, scoreParam],
  )

  const openScoreById = (pgsId: string) => {
    const next = new URLSearchParams(searchParams)
    next.set('tab', 'scores')
    next.set('score', pgsId)
    setSearchParams(next)
  }

  const openScoreDrawer = (g: TraitGroup) => {
    const leadId = g.scores[0]?.pgs_id
    if (!leadId) return
    openScoreById(leadId)
  }

  const closeScoreDrawer = () => {
    if (!searchParams.has('score')) return
    const next = new URLSearchParams(searchParams)
    next.delete('score')
    setSearchParams(next, { replace: true })
  }

  const eligibleGroups = useMemo(
    () =>
      showSexSpecific
        ? groups
        : groups.filter((g) => !isSexInapplicableTrait(g.trait, sexInferred)),
    [groups, showSexSpecific, sexInferred],
  )
  const hiddenSexCount = groups.length - eligibleGroups.length

  const selectedScore = useMemo(
    () =>
      selectedGroup
        ? selectedGroup.scores.find((s) => s.pgs_id === scoreParam) ?? selectedGroup.scores[0]
        : null,
    [selectedGroup, scoreParam],
  )

  const explanationByKey = useMemo(() => {
    const map = new Map<string, ReturnType<typeof explainPrsTrait>>()
    for (const g of eligibleGroups) {
      if (g.scores[0]) map.set(g.key, explainPrsTrait(g.scores[0], g.scores))
    }
    return map
  }, [eligibleGroups])

  const clusterIndex = useMemo(
    () => buildPrsClusterIndex(eligibleGroups, explanationByKey),
    [eligibleGroups, explanationByKey],
  )

  const selectedClusterInfo = useMemo(
    () =>
      selectedGroup && selectedScore
        ? analyzePrsClusterContext(selectedScore, selectedGroup.scores, eligibleGroups, selectedGroup.key, clusterIndex)
        : null,
    [selectedGroup, selectedScore, eligibleGroups, clusterIndex],
  )

  const healthGroups = useMemo(
    () => eligibleGroups.filter((g) => !isBehavioralOrSurveyTrait(g.scores[0])),
    [eligibleGroups],
  )

  const shown = useMemo(
    () => sortTraitGroups(healthGroups, 'notable', ctxData?.items),
    [healthGroups, ctxData?.items],
  )

  if (isLoading) return null

  const failure = isError
    ? error instanceof Error
      ? error.message
      : 'request failed'
    : data?.error || null

  if (!data && !failure) return null

  return (
    <div className="space-y-4">
      {failure && <p className="text-xs text-neutral-500 dark:text-neutral-400">Not computed: {failure}</p>}

      {data?.portability_caveat && (
        <p className="text-xs text-neutral-500 dark:text-neutral-400">{data.portability_caveat}</p>
      )}

      {groups.length > 0 && (
        <div>
          <h2 className="font-body text-[20px] font-bold tracking-tight text-neutral-900 dark:text-white">
            Health &amp; trait scores
          </h2>
          <p className="mt-0.5 font-body text-[14px] text-neutral-500 dark:text-neutral-400">
            Every score shows what it measures and which direction your percentile points. Tap any row for the full breakdown.
          </p>
        </div>
      )}

      {shown.length > 0 && (
        <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 divide-y divide-neutral-100 dark:divide-neutral-800 overflow-hidden">
          {shown.map((g) => {
            const [lead, ...others] = g.scores
            const exp = explanationByKey.get(g.key) ?? explainPrsTrait(lead, g.scores)
            const p = hasPercentile(lead) ? Math.round(lead.percentile!) : null
            const showCatalogSub = exp.displayName.toLowerCase() !== g.trait.toLowerCase()
            const prior = priorFor(g)
            const ctx = ctxData?.items?.[lead.pgs_id]
            const clusterInfo = analyzePrsClusterContext(lead, g.scores, eligibleGroups, g.key, clusterIndex)
            const nVars = lead.n_used || lead.n_resolved || lead.n_score_variants || 0
            const studyMeta = lead.publication?.first_author
              ? `${lead.publication.first_author}${lead.publication.year ? ` (${lead.publication.year})` : ''}`
              : lead.publication?.year
                ? `${lead.publication.year}`
                : null
            const barCls =
              exp.dirTone === 'pine'
                ? 'bg-emerald-800 dark:bg-emerald-400'
                : p != null && p >= 95
                  ? 'bg-red-600 dark:bg-red-400'
                  : p != null && p >= 85
                    ? 'bg-amber-600 dark:bg-amber-400'
                    : p != null && p <= 15
                      ? 'bg-emerald-800 dark:bg-emerald-400'
                      : 'bg-neutral-900 dark:bg-white'
            const hasCrossRefs = others.length > 0 || clusterInfo.relatedScores.length > 0
            return (
              <div
                key={g.key}
                data-prs-card={lead.pgs_id}
                className="cv-auto hover:bg-neutral-50/80 dark:hover:bg-neutral-950/80 transition-colors"
              >
                <button
                  type="button"
                  onClick={() => openScoreDrawer(g)}
                  className="w-full text-left px-4 sm:px-5 py-3.5 grid grid-cols-1 md:grid-cols-[minmax(0,1fr)_150px_58px] gap-3 md:gap-4 items-center"
                >
                  <div className="min-w-0">
                    <div className="flex items-center gap-2 flex-wrap">
                      <span className="font-body font-semibold text-[15px] text-neutral-900 dark:text-white">
                        {exp.displayName}
                      </span>
                      <span className={tonePillCls(exp.dirTone)}>{exp.dirLabel}</span>
                      {ctx && <span className={tonePillCls('amber')}>Clinical context</span>}
                      {clusterInfo.isWideSpread && clusterInfo.minPct != null && clusterInfo.maxPct != null && (
                        <span className={tonePillCls('amber')}>
                          Wide spread · {ordinalPct(clusterInfo.minPct)}–{ordinalPct(clusterInfo.maxPct)}
                        </span>
                      )}
                    </div>
                    <p className="mt-1 font-body text-[13.5px] leading-snug text-neutral-500 dark:text-neutral-400">
                      {exp.oneLiner}
                    </p>
                    <div className="mt-1.5 flex items-center gap-2 flex-wrap">
                      <span className="text-[10px] uppercase tracking-[0.12em] tabular-nums text-neutral-400 dark:text-neutral-500">
                        {lead.pgs_id}
                        {lead.source ? ` · ${formatPrsSource(lead.source)}` : ''}
                        {nVars > 0 ? ` · ${nVars.toLocaleString('en-US')} variants` : ''}
                        {studyMeta ? ` · ${studyMeta}` : ''}
                        {showCatalogSub ? ` · catalog: “${g.trait}”` : ''}
                        {others.length > 0 ? ` · +${others.length} model${others.length === 1 ? '' : 's'}` : ''}
                      </span>
                      {prior.length > 0 && (
                        <span className={`${tonePillCls('pine')} !py-0 !px-2`}>Linked to your labs</span>
                      )}
                      <span className="text-[11px] text-neutral-400 dark:text-neutral-500">Full explanation →</span>
                    </div>
                  </div>
                  <div>
                    {p != null ? (
                      <div className="relative h-1.5 rounded-full bg-neutral-100 dark:bg-neutral-900 border border-neutral-200/80 dark:border-neutral-800 overflow-hidden">
                        <div className={`h-full rounded-full ${barCls}`} style={{ width: `${Math.min(100, Math.max(2, p))}%` }} />
                      </div>
                    ) : (
                      <PercentileTrack lead={lead} others={others} />
                    )}
                  </div>
                  <div className="md:text-right text-[14px] font-bold tabular-nums text-neutral-900 dark:text-white">
                    {p != null ? ordinalPct(p) : '—'}
                  </div>
                </button>
                {hasCrossRefs && (
                  <div
                    data-prs-crossref={lead.pgs_id}
                    className="px-4 sm:px-5 pb-3 -mt-1 space-y-1.5"
                  >
                    <div className="flex items-center gap-1.5 flex-wrap text-[11px]">
                      <span className="text-[10px] font-semibold uppercase tracking-[0.12em] text-neutral-400 dark:text-neutral-500">
                        {clusterInfo.relatedScores.length > 0 && clusterInfo.cluster
                          ? `Related (${clusterInfo.cluster.label}):`
                          : 'Other models:'}
                      </span>
                      {others.slice(0, 3).map((sib) => (
                        <button
                          key={sib.pgs_id}
                          type="button"
                          onClick={() => openScoreById(sib.pgs_id)}
                          className="inline-flex items-center gap-1 rounded-full border border-neutral-200 dark:border-neutral-800 bg-neutral-50 dark:bg-neutral-950 px-2.5 py-0.5 text-[10.5px] tabular-nums text-neutral-700 dark:text-neutral-300 hover:border-neutral-900 dark:hover:border-white transition-colors"
                        >
                          <span>{sib.pgs_id}</span>
                          <span className="text-neutral-400 dark:text-neutral-500">·</span>
                          <span className="font-semibold text-neutral-900 dark:text-white">
                            {hasPercentile(sib) ? ordinalPct(sib.percentile!) : 'uncal.'}
                          </span>
                        </button>
                      ))}
                      {clusterInfo.relatedScores.slice(0, 4).map((rel) => (
                        <button
                          key={rel.groupKey}
                          type="button"
                          onClick={() => openScoreById(rel.score.pgs_id)}
                          className="inline-flex items-center gap-1 rounded-full border border-neutral-200 dark:border-neutral-800 bg-neutral-50 dark:bg-neutral-950 px-2.5 py-0.5 text-[10.5px] tabular-nums text-neutral-700 dark:text-neutral-300 hover:border-neutral-900 dark:hover:border-white transition-colors"
                        >
                          <span className="truncate max-w-[200px]">{rel.displayName}</span>
                          <span className="text-neutral-400 dark:text-neutral-500">({rel.score.pgs_id})</span>
                          <span className="font-semibold text-neutral-900 dark:text-white">
                            {hasPercentile(rel.score) ? ordinalPct(rel.score.percentile!) : 'uncal.'}
                          </span>
                        </button>
                      ))}
                      {clusterInfo.relatedScores.length > 4 && (
                        <button
                          type="button"
                          onClick={() => openScoreDrawer(g)}
                          className="text-[10.5px] text-neutral-500 dark:text-neutral-400 underline decoration-dotted underline-offset-2 hover:text-neutral-900 dark:hover:text-white"
                        >
                          +{clusterInfo.relatedScores.length - 4} more
                        </button>
                      )}
                    </div>
                    {clusterInfo.isWideSpread && clusterInfo.minPct != null && clusterInfo.maxPct != null && (
                      <p className="font-body text-[12.5px] leading-snug text-amber-800 dark:text-amber-300">
                        Related models span {ordinalPct(clusterInfo.minPct)}–{ordinalPct(clusterInfo.maxPct)} across different cohorts and phenotype definitions — overlapping PRS scores cannot be averaged, so wide spread signals high individual uncertainty.
                      </p>
                    )}
                  </div>
                )}
              </div>
            )
          })}
        </div>
      )}

      {shown.length === 0 && groups.length > 0 && (
        <p className="text-xs text-neutral-500 dark:text-neutral-400">No scores match.</p>
      )}

      {(hiddenSexCount > 0 || showSexSpecific) && (
        <div className="flex justify-end">
          <button
            type="button"
            onClick={() => setShowSexSpecific((v) => !v)}
            className="text-[11px] text-neutral-500 dark:text-neutral-400 underline decoration-dotted underline-offset-2 hover:text-neutral-900 dark:hover:text-white hover:decoration-solid"
          >
            {showSexSpecific
              ? 'Hide sex-specific catalog traits'
              : `Show ${hiddenSexCount} sex-specific catalog trait${hiddenSexCount === 1 ? '' : 's'}`}
          </button>
        </div>
      )}

      {data?.disclaimer && <p className="text-[11px] text-neutral-400 dark:text-neutral-500">{data.disclaimer}</p>}

      <DnaSlideOver open={selectedGroup !== null} onClose={closeScoreDrawer}>
        {selectedGroup && selectedScore && (
          <PrsDrawerBody
            score={selectedScore}
            siblings={selectedGroup.scores}
            relatedScores={selectedClusterInfo?.relatedScores ?? []}
            cluster={selectedClusterInfo?.cluster ?? null}
            onSelectScore={openScoreById}
            onClose={closeScoreDrawer}
          />
        )}
      </DnaSlideOver>
    </div>
  )
}

/** The reference population in words, for the page header. */
export function usePrsReference(): string | null {
  const { data } = usePrs()
  const a = data?.ancestry
  if (!a) return null
  const name = SUPERPOP[a.superpopulation] ?? a.superpopulation
  return a.confident ? `Compared with people of ${name} ancestry` : `Compared with people of ${name} ancestry, a low-confidence match`
}

// ── Deep ancestry ────────────────────────────────────────────────────────────

/**
 * Deep ancestry: the maternal line read from mitochondrial DNA (Haplogrep3)
 * and the paternal line from chrY (yhaplo, expressed in modern SNP-form
 * nomenclature — YCC longhand like "R1a1a1b1a1a1a1" churns with every tree
 * revision and reads like a serial number, so it's the secondary line).
 *
 * The blurbs are curated per haplogroup prefix and deliberately stay at
 * "deep time" resolution — thousands of years, continental scale. Anything
 * finer than that oversells what a haplogroup can say about a person. A
 * called haplogroup with no curated note gets its name and nothing else.
 */
const LINEAGE_NOTES: {
  prefix: string
  lineage: 'maternal' | 'paternal'
  badge: string
  headline: string
  note: string
}[] = [
  {
    prefix: 'HV1b2',
    lineage: 'maternal',
    badge: 'Ashkenazi Jewish founder · mtDNA',
    headline: 'Northern Mesopotamia → Ashkenazi Jewish diaspora (~2,000 yrs ago)',
    note: 'HV1b2 is a rare lineage best known as one of the founding maternal lines of ' +
          'Ashkenazi Jews — a minor founder alongside the four major ones that together ' +
          'account for roughly half of Ashkenazi maternal ancestry. Ashkenazi HV1b2 ' +
          'coalesces only ~2,000 years ago and nests inside a Near Eastern HV1b cluster ' +
          'roughly 18,000 years old, consistent with a post-exilic northern Mesopotamian ' +
          'origin — related lineages persist in populations ancestral to Armenians and ' +
          'Assyrians. In short: a maternal line that left the Near East around the Roman ' +
          'era and has been carried in the Ashkenazi population since.',
  },
  {
    prefix: 'HV',
    lineage: 'maternal',
    badge: 'West Eurasian · mtDNA',
    headline: 'West Asia / Near East (~20,000+ yrs ago)',
    note: 'HV arose in West Asia around the Last Glacial Maximum, roughly 20,000+ years ' +
          'ago, and is the parent lineage of H and V — the most common maternal lineages ' +
          'in Europe today. The HV1 branch stayed concentrated around the Near East, ' +
          'Caucasus and Arabia while its daughters spread west.',
  },
  {
    prefix: 'R-Y2905',
    lineage: 'paternal',
    badge: 'Polish West Slavic · chrY',
    headline: 'Lechitic West Slavic branch — Poland (~2,300 yrs ago)',
    note: 'R-Y2905 is a young, geographically specific branch: it sits deep inside ' +
          'R1a-L260, the "West Slavic" lineage, on the Polish branch sometimes called ' +
          'Lechitic after the tribes ancestral to Poland. The branch formed only about ' +
          '2,300 years ago, with all living carriers sharing a common paternal ancestor ' +
          'around 1,900 years ago, and today it is most common in Poland. Further back it ' +
          'joins the broader R1a story — the Bronze Age steppe expansions of ~5,000 years ' +
          'ago that reshaped the ancestry of Europe. In short: a paternal line that has ' +
          'been in or around Poland for roughly two millennia.',
  },
  {
    prefix: 'R1a',
    lineage: 'paternal',
    badge: 'Eurasian Steppe · chrY',
    headline: 'Bronze Age steppe expansion (~5,000 yrs ago)',
    note: 'R1a is one of the most widespread paternal lineages in Eurasia, strongly ' +
          'associated with the Bronze Age steppe expansions of roughly 5,000 years ago ' +
          '(Corded Ware and related cultures) that reshaped the ancestry of Europe, ' +
          'Central and South Asia — the same movements linked to the spread of ' +
          'Indo-European languages. The terminal marker names the specific branch of ' +
          'that expansion this line descends from.',
  },
  {
    prefix: 'R-',
    lineage: 'paternal',
    badge: 'Eurasian · chrY',
    headline: 'Broad Eurasian paternal macro-lineage (~5,000+ yrs ago)',
    note: 'R is one of the most widespread paternal macro-lineages in Eurasia; its major ' +
          'branches are strongly associated with the Bronze Age steppe expansions of ' +
          'roughly 5,000 years ago that reshaped the ancestry of Europe and South Asia.',
  },
]

function lineageInfo(lineage: 'maternal' | 'paternal', haplogroup: string, longform?: string | null) {
  return LINEAGE_NOTES
    .toSorted((a, b) => b.prefix.length - a.prefix.length)
    .find(
      (n) =>
        n.lineage === lineage &&
        (haplogroup.startsWith(n.prefix) || (longform || '').startsWith(n.prefix)),
    )
}

export function useHaplogroups() {
  return useQuery({
    queryKey: ['genome', 'haplogroups'],
    queryFn: async (): Promise<HaplogroupsResponse> => {
      const r = await fetch('/api/genome/haplogroups', { credentials: 'include' })
      if (!r.ok) throw new Error(`haplogroups ${r.status}`)
      return r.json()
    },
  })
}

/**
 * The YCC longhand for a paternal call. The API now sends it as `long_form`;
 * older rows stored it in `quality`, which is otherwise a number, so a
 * `quality` with letters in it is read the same way.
 */
export function longForm(hg: Haplogroup | null | undefined): string | undefined {
  if (!hg) return undefined
  if (hg.long_form) return hg.long_form
  if (typeof hg.quality === 'string' && /[A-Za-z]/.test(hg.quality)) return hg.quality
  return undefined
}

export function DeepAncestrySection() {
  const { data } = useHaplogroups()

  if (!data || (!data.maternal && !data.paternal)) return null

  const lines: {
    key: 'maternal' | 'paternal'
    title: string
    channel: string
    what: string
    hg: string
    sub?: string
    method?: string | null
  }[] = []
  if (data.maternal) {
    const q = Number(data.maternal.quality)
    const parts = [
      q ? `match quality ${q.toFixed(2)}` : null,
      data.maternal.n_informative ? `${data.maternal.n_informative.toLocaleString('en-US')} informative mtDNA sites` : null,
    ].filter(Boolean)
    lines.push({
      key: 'maternal',
      title: 'Maternal line',
      channel: 'mtDNA',
      what: 'Mitochondrial DNA passes strictly from mother to child unchanged, tracing your mother’s mother’s mothers across thousands of years.',
      hg: data.maternal.haplogroup,
      sub: parts.join(' · ') || undefined,
      method: data.maternal.method,
    })
  }
  if (data.paternal) {
    const lf = longForm(data.paternal)
    const parts = [
      lf ? `YCC ${lf}` : null,
      data.paternal.n_sites_lifted ? `${data.paternal.n_sites_lifted.toLocaleString('en-US')} sites lifted` : null,
    ].filter(Boolean)
    lines.push({
      key: 'paternal',
      title: 'Paternal line',
      channel: 'Y chromosome',
      what: 'The Y chromosome passes strictly from father to son, tracing your father’s father’s fathers across thousands of years.',
      hg: data.paternal.haplogroup,
      sub: parts.join(' · ') || undefined,
      method: data.paternal.method,
    })
  }

  return (
    <div className="space-y-3.5">
      <div>
        <h2 className="font-body text-[20px] font-bold tracking-tight text-neutral-900 dark:text-white">
          Deep lineages &amp; whole-genome placement
        </h2>
        <p className="mt-0.5 font-body text-[14px] text-neutral-500 dark:text-neutral-400">
          Two deep single-line ancestors (maternal mtDNA &amp; paternal Y chromosome) plus your whole-genome placement across world reference populations.
        </p>
      </div>
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-4 sm:gap-5">
        {lines.map((l) => {
          const info = lineageInfo(l.key, l.hg, l.key === 'paternal' ? longForm(data.paternal) : undefined)
          const accentTop =
            l.key === 'maternal'
              ? 'border-t-[3px] border-t-emerald-800 dark:border-t-emerald-400'
              : 'border-t-[3px] border-t-neutral-900 dark:border-t-white'
          return (
            <div
              key={l.key}
              className={`bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 ${accentTop} p-5 sm:p-6 flex flex-col gap-2.5`}
            >
              <div className="flex items-center justify-between gap-2 flex-wrap">
                <span className="text-[10px] font-semibold uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
                  {l.title} · {l.channel}
                </span>
                {info?.badge && (
                  <span className={tonePillCls(l.key === 'maternal' ? 'pine' : 'neutral')}>
                    {info.badge}
                  </span>
                )}
              </div>
              <div className="text-[28px] font-bold tracking-tight tabular-nums leading-tight text-neutral-900 dark:text-white">
                {l.hg}
              </div>
              {info?.headline && (
                <div className="font-body text-[16px] font-semibold text-neutral-900 dark:text-white leading-snug">
                  {info.headline}
                </div>
              )}
              <p className="prose-body text-[14.5px] text-neutral-700 dark:text-neutral-300">
                {info?.note ?? l.what}
              </p>
              <div className="mt-auto pt-3 border-t border-neutral-100 dark:border-neutral-800 text-[10px] uppercase tracking-[0.12em] tabular-nums text-neutral-400 dark:text-neutral-500">
                {[l.method, l.sub].filter(Boolean).join(' · ') || 'Deep-time lineage'}
              </div>
            </div>
          )
        })}
      </div>
    </div>
  )
}
