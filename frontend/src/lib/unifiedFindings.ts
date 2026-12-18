/**
 * Pure, React-free unification, inline folding, deduplication, sorting, and
 * filtering helpers for the consolidated `/insights` Findings feed (HUD-539).
 *
 * Kept separate from React components so Node/esbuild tests can directly verify
 * folding, deduplication, APOE-hidden/unknown key safety, sorting, and filter
 * invariants without DOM mocking.
 */

import type { CorrelationFinding } from '../hooks/useCorrelations'
import type { FindingsFilter } from './insightsNav'

export type FindingStateAction = 'pin' | 'unpin' | 'dismiss' | 'undismiss'

export interface LifeInsightEvidence {
  domain: string
  detail: string
}

export interface LifeInsightDataRef {
  key: string
  label: string
  path: string
}

export interface LifeInsight {
  id: number
  key?: string
  title: string
  verdict: string
  confidence: 'established' | 'likely' | 'preliminary'
  body: string
  action: string | null
  evidence: LifeInsightEvidence[]
  data_refs: LifeInsightDataRef[]
  correlation_keys?: string[]
  pinned?: boolean
  dismissed?: boolean
  generated_at: string | null
}

export interface LifeInsightDomain {
  slug: string
  label: string
  insights: LifeInsight[]
}

export interface LifeInsightsResponse {
  narrative: { content: string; generated_at: string } | null
  domains: LifeInsightDomain[]
  total: number
  dismissed_count?: number
  generated_at: string | null
  run: {
    status: 'none' | 'generating' | 'complete' | 'failed'
    progress: number
    message: string | null
    /** cancelled | claude_signin_expired | failed; never the server's text (HUD-367). */
    error_code?: string | null
    started_at: string | null
  }
}

export interface SynthesizedUnifiedFinding {
  kind: 'synthesized'
  uid: string
  stateKey: string | null
  domainSlug: string
  domainLabel: string
  order: number
  insight: LifeInsight
  backedCorrelations: CorrelationFinding[]
  pinned: boolean
  dismissed: boolean
}

export interface StatisticalUnifiedFinding {
  kind: 'statistical'
  uid: string
  stateKey: string
  order: number
  correlation: CorrelationFinding
  pinned: boolean
  dismissed: boolean
}

export type UnifiedFinding = SynthesizedUnifiedFinding | StatisticalUnifiedFinding

export type UnifiedFindingsCounts = Record<FindingsFilter, number>

/**
 * Merge synthesized `life_insights` and live statistical `correlations` into a
 * single ordered Findings list:
 *
 * 1. Build a `Map<string, CorrelationFinding>` keyed by `finding.key`.
 * 2. For each synthesized insight, resolve `insight.correlation_keys ?? []`
 *    against the map to embed live correlations inline and mark those keys as
 *    claimed. Unknown, out-of-window, dismissed, or APOE-hidden keys are
 *    silently ignored without leaking key identifiers.
 * 3. Emit remaining unclaimed correlations as standalone statistical items,
 *    preserving backend importance ranking.
 * 4. Sort pinned items first across BOTH synthesized and statistical findings,
 *    followed by unpinned synthesized findings (by domain/insight order) and
 *    then unpinned unclaimed statistical findings (preserving backend order).
 */
export function buildUnifiedFindings(
  domains: readonly LifeInsightDomain[] | null | undefined,
  correlations: readonly CorrelationFinding[] | null | undefined,
): UnifiedFinding[] {
  const corrList = correlations ?? []
  const corrByKey = new Map<string, CorrelationFinding>()
  for (const finding of corrList) {
    if (finding.key) {
      corrByKey.set(finding.key, finding)
    }
  }

  const claimedKeys = new Set<string>()
  const synthesized: SynthesizedUnifiedFinding[] = []
  let synthOrder = 0

  for (const domain of domains ?? []) {
    for (const insight of domain.insights ?? []) {
      const backedCorrelations: CorrelationFinding[] = []
      const seenForCard = new Set<string>()

      for (const rawKey of insight.correlation_keys ?? []) {
        if (!rawKey || seenForCard.has(rawKey)) continue
        const match = corrByKey.get(rawKey)
        if (!match) continue
        backedCorrelations.push(match)
        seenForCard.add(rawKey)
        claimedKeys.add(rawKey)
      }

      const trimmedKey = insight.key?.trim() || null
      synthesized.push({
        kind: 'synthesized',
        uid: `synthesized:${trimmedKey ?? String(insight.id)}`,
        stateKey: trimmedKey,
        domainSlug: domain.slug,
        domainLabel: domain.label,
        order: synthOrder++,
        insight,
        backedCorrelations,
        pinned: Boolean(insight.pinned),
        dismissed: Boolean(insight.dismissed),
      })
    }
  }

  const statistical: StatisticalUnifiedFinding[] = []
  let statOrder = 0
  for (const correlation of corrList) {
    if (claimedKeys.has(correlation.key)) continue
    statistical.push({
      kind: 'statistical',
      uid: `statistical:${correlation.key}`,
      stateKey: correlation.key,
      order: statOrder++,
      correlation,
      pinned: Boolean(correlation.pinned),
      dismissed: Boolean(correlation.dismissed),
    })
  }

  const pinnedSynthesized: UnifiedFinding[] = []
  const unpinnedSynthesized: UnifiedFinding[] = []
  for (const item of synthesized) {
    if (item.pinned) pinnedSynthesized.push(item)
    else unpinnedSynthesized.push(item)
  }

  const pinnedStatistical: UnifiedFinding[] = []
  const unpinnedStatistical: UnifiedFinding[] = []
  for (const item of statistical) {
    if (item.pinned) pinnedStatistical.push(item)
    else unpinnedStatistical.push(item)
  }

  return [
    ...pinnedSynthesized,
    ...pinnedStatistical,
    ...unpinnedSynthesized,
    ...unpinnedStatistical,
  ]
}

/** Check whether a unified finding belongs in the selected filter bucket. */
export function matchesFindingsFilter(
  item: UnifiedFinding,
  filter: FindingsFilter,
): boolean {
  switch (filter) {
    case 'all':
      return true
    case 'actionable':
      return item.kind === 'synthesized'
    case 'statistical':
      return (
        item.kind === 'statistical' ||
        (item.kind === 'synthesized' && item.backedCorrelations.length > 0)
      )
    case 'fast_moving':
      return item.kind === 'statistical'
        ? item.correlation.category === 'fast_moving'
        : item.backedCorrelations.some((c) => c.category === 'fast_moving')
    case 'labs_longitudinal':
      return item.kind === 'statistical'
        ? item.correlation.category === 'labs_longitudinal'
        : item.backedCorrelations.some((c) => c.category === 'labs_longitudinal')
    case 'genetics_clinical':
      return item.kind === 'statistical'
        ? item.correlation.category === 'genetics_clinical'
        : item.backedCorrelations.some((c) => c.category === 'genetics_clinical')
    case 'pinned':
      return item.pinned
  }
}

/** Compute per-filter badge counts across all unified findings in one pass. */
export function countFindingsByFilter(
  items: readonly UnifiedFinding[],
): UnifiedFindingsCounts {
  const counts: UnifiedFindingsCounts = {
    all: items.length,
    actionable: 0,
    statistical: 0,
    fast_moving: 0,
    labs_longitudinal: 0,
    genetics_clinical: 0,
    pinned: 0,
  }

  for (const item of items) {
    if (item.pinned) counts.pinned += 1

    if (item.kind === 'synthesized') {
      counts.actionable += 1
      if (item.backedCorrelations.length > 0) {
        counts.statistical += 1
        let hasFast = false
        let hasLabs = false
        let hasGenetics = false
        for (const c of item.backedCorrelations) {
          if (c.category === 'fast_moving') hasFast = true
          else if (c.category === 'labs_longitudinal') hasLabs = true
          else if (c.category === 'genetics_clinical') hasGenetics = true
        }
        if (hasFast) counts.fast_moving += 1
        if (hasLabs) counts.labs_longitudinal += 1
        if (hasGenetics) counts.genetics_clinical += 1
      }
    } else {
      counts.statistical += 1
      if (item.correlation.category === 'fast_moving') counts.fast_moving += 1
      else if (item.correlation.category === 'labs_longitudinal') counts.labs_longitudinal += 1
      else if (item.correlation.category === 'genetics_clinical') counts.genetics_clinical += 1
    }
  }

  return counts
}

/** Whether a unified finding includes any genetic correlation (standalone or folded). */
export function hasGeneticsCorrelation(item: UnifiedFinding): boolean {
  if (item.kind === 'statistical') {
    return item.correlation.category === 'genetics_clinical'
  }
  return item.backedCorrelations.some((c) => c.category === 'genetics_clinical')
}
