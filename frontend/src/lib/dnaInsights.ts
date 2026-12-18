/**
 * The DNA insights data: its shape, the one query that reads it, and the
 * pure rules the page applies to it. Shared by the insights section and the
 * DNA page's coverage line (which carries the insights date), and free of
 * React so frontend/test_insight_row.py can run it in node.
 */

export interface InsightSource {
  rsid: string | null
  source: string
  detail: string | null
  tier?: string | null
  max_confidence?: string | null
  /** A call that needs clinical confirmation: a rare pathogenic call
   *  ("unconfirmed; needs clinical confirmation", call_quality.py) or an
   *  array genotype ("Array genotype · not clinically confirmed"). */
  confirmation?: string | null
  /** The call's quality grade and, when it was capped or demoted, why
   *  ("low confidence (in HLA, a low-mappability region)"). */
  call_quality?: { grade?: string | null; label?: string | null } | null
}

export interface LiveMeasurement {
  marker: string
  value: number
  unit?: string | null
  flag?: string | null
  date?: string | null
  newer_than_insight?: boolean
  path: string
}

export interface Insight {
  id: number
  summary?: string | null
  technical_detail?: string | null
  what_would_change?: string | null
  evidence_tier?: 'T1' | 'T2' | 'T3' | null
  tier_rule?: string | null
  min_depth?: number | null
  mean_depth?: number | null
  title: string
  verdict: string
  confidence: 'established' | 'likely' | 'preliminary'
  body: string
  action: string | null
  sources: InsightSource[]
  data_refs?: { label: string; path: string }[]
  live_measurements?: LiveMeasurement[]
  generated_at?: string | null
}

export interface Reconciliation {
  topic: string
  label: string
  findings: {
    insight_id: number
    title: string
    direction: 'high' | 'low'
    confidence: string
    evidence_tier: string
    summary: string | null
    role: 'stronger' | 'weaker' | 'equal'
  }[]
  labs: {
    marker: string | null
    value: number | null
    unit: string | null
    reference_low: number | null
    reference_high: number | null
    date: string | null
    status: string | null
  }[]
  lab_agrees_with: number | null
  explanation: string
  next_step: string
  see_clinician?: string | null
}

export interface InsightsResponse {
  /** Opposing findings on one biomarker, reconciled with the lab (HUD-333). */
  reconciliations?: Reconciliation[]
  status: string
  progress: number
  progress_message: string | null
  /** Why the run failed: cancelled | claude_signin_expired | failed. The
   *  server sends a code, never its error text (HUD-367). */
  error_code?: string | null
  started_at: string | null
  cancel_requested: boolean
  email_pending?: boolean
  generated_at: string | null
  domains: { domain: string; label: string; insights: Insight[] }[]
  gwas_tail: { associations: number; traits: number; excluded_traits?: number }
}

export interface TrackedHealthAction {
  id: number
  title: string
  detail?: string | null
  source?: string
  insight_title: string | null
  domain: string | null
  priority: 'high' | 'normal'
  status: 'open' | 'snoozed' | 'done' | 'dismissed' | string
}

export type DnaViewMode = 'domain' | 'priority'

import { INSIGHTS_QUERY_KEY, HEALTH_ACTIONS_QUERY_KEY } from './queryKeys'
export { INSIGHTS_QUERY_KEY, HEALTH_ACTIONS_QUERY_KEY }
export const REVIEWED_PREF_KEY = 'dna.reviewed_insights' as const
/** Insights only change on explicit regenerate, lab/genome import, or APOE
 *  preference change — all of which invalidate or reset INSIGHTS_QUERY_KEY. */
export const DNA_INSIGHTS_STALE_MS = 10 * 60_000

export async function fetchInsights(ctx?: { signal?: AbortSignal }): Promise<InsightsResponse> {
  const r = await fetch('/api/dna/insights', {
    credentials: 'include',
    signal: ctx?.signal,
  })
  if (!r.ok) throw new Error(`insights ${r.status}`)
  return r.json()
}

/** Deterministic 16-char lowercase hex hash of an insight title so reviewed
 *  state survives insight regenerations (where numeric row ids reset) and
 *  never stores raw medical/APOE strings in user_preferences. */
export function insightReviewKey(title: string): string {
  const norm = title.trim().toLowerCase().replace(/\s+/g, ' ')
  let h1 = 0x811c9dc5
  let h2 = 0x01000193
  for (let i = 0; i < norm.length; i++) {
    const c = norm.charCodeAt(i)
    h1 ^= c
    h1 = Math.imul(h1, 0x01000193)
    h2 ^= c ^ (i & 0xff)
    h2 = Math.imul(h2, 0x85ebca6b)
  }
  const hex1 = (h1 >>> 0).toString(16).padStart(8, '0')
  const hex2 = (h2 >>> 0).toString(16).padStart(8, '0')
  return `${hex1}${hex2}`
}

/** Short imperative action title derived from an insight so 1-click "+ Track
 *  action" creates a clean, readable row in health_actions (<= 140 chars). */
export function buildTrackedActionTitle(insight: Pick<Insight, 'title' | 'action'>): string {
  const raw = (insight.action || '').trim()
  if (!raw) return insight.title.trim().slice(0, 140)
  const firstSentence = raw.split(/(?<=[.!?])\s+/)[0].replace(/[.]+$/, '').trim()
  const base = firstSentence.length >= 12 && firstSentence.length <= 120
    ? firstSentence
    : `${insight.title.trim()}: ${raw}`
  return base.length > 140 ? `${base.slice(0, 137).trimEnd()}…` : base
}

/** Match an insight to an existing tracked health_action by insight_title or
 *  generated action title (open/snoozed prioritized over done). */
export function findTrackedAction(
  insight: Pick<Insight, 'title' | 'action'>,
  actions: TrackedHealthAction[],
): TrackedHealthAction | null {
  if (!actions.length) return null
  const titleKey = insight.title.trim().toLowerCase()
  const actionKey = buildTrackedActionTitle(insight).trim().toLowerCase()
  const rank = (s: string) => (s === 'open' ? 0 : s === 'snoozed' ? 1 : s === 'done' ? 2 : 3)
  let best: TrackedHealthAction | null = null
  for (const a of actions) {
    const matchInsight = (a.insight_title || '').trim().toLowerCase() === titleKey
    const matchAction = a.title.trim().toLowerCase() === actionKey
    if (!matchInsight && !matchAction) continue
    if (!best || rank(a.status) < rank(best.status)) best = a
  }
  return best
}

/** HUD-322: a call under 10 reads never supports a finding, and 10–14 is
 *  preliminary at most. Insights written before that gate still show what
 *  they rest on. */
export function depthWarning(minDepth: number): string | null {
  if (minDepth < 10) return 'low-confidence call, unconfirmed'
  if (minDepth < 15) return 'low depth, preliminary'
  return null
}

/**
 * The lines that qualify a verdict and so ride its collapsed row, beside
 * the depth caveat (HUD-367). Per cited call: its quality label and its
 * confirmation note, said once (a call-quality label already includes the
 * unconfirmed note when it applies, so a line contained in another of the
 * same call is dropped and the fuller one kept). Calls are never merged
 * with each other (HUD-373): when several are cited, each line is prefixed
 * with its call's rsID (or its source and position, when it has none), so the reader can tell
 * which call it limits, and two calls sharing a note each keep theirs.
 */
export function rowQualifiers(sources: InsightSource[] | null | undefined): string[] {
  const calls = sources ?? []
  const out: string[] = []
  calls.forEach((s, n) => {
    const lines: string[] = []
    for (const raw of [s?.call_quality?.label, s?.confirmation]) {
      if (typeof raw !== 'string') continue
      const line = raw.trim()
      if (!line || lines.some((o) => o.includes(line))) continue
      for (let i = lines.length - 1; i >= 0; i--) if (line.includes(lines[i])) lines.splice(i, 1)
      lines.push(line)
    }
    const src = (s?.source || '').trim()
    const name = (s?.rsid || '').trim() || (src ? `${src} call ${n + 1}` : `call ${n + 1}`)
    for (const l of lines) out.push(calls.length > 1 ? `${name}: ${l}` : l)
  })
  return out
}

/** No tier is read as the weakest, never the strongest. */
export const isT3 = (i: Pick<Insight, 'evidence_tier'>) => (i.evidence_tier ?? 'T3') === 'T3'

/** Postgres hands back a naive UTC timestamp; read it as one. */
export function formatServerDate(ts: string | null | undefined): string | null {
  if (!ts) return null
  const iso = ts.includes('T') ? ts : ts.replace(' ', 'T')
  const d = new Date(/[zZ]|[+-]\d\d:?\d\d$/.test(iso) ? iso : iso + 'Z')
  if (Number.isNaN(d.getTime())) return null
  return d.toLocaleDateString('en-US', { month: 'short', day: 'numeric', year: 'numeric' })
}

/** `?highlight=` as an insight id: a positive integer, else nothing. */
export function parseHighlight(param: string | null | undefined): number | null {
  if (param == null || !/^[1-9]\d{0,15}$/.test(param.trim())) return null
  const n = Number(param.trim())
  return Number.isSafeInteger(n) ? n : null
}

export interface VisibleDomain {
  domain: string
  label: string
  strong: Insight[]
  early: Insight[]
}

export interface VisibleInsights {
  domains: VisibleDomain[]
  /** Every early-research insight in the set, whatever is shown. */
  countT3: number
  /** Early-research insights the filters keep off the page right now. */
  hiddenEarly: number
  /** Reviewed insights hidden by the hideReviewed filter right now. */
  hiddenReviewed: number
  /** The highlighted insight, when the id names one in the set. */
  highlighted: Insight | null
}

/** Multi-token case-insensitive match over an insight's text, sources, and live labs. */
export function matchesInsightQuery(insight: Insight, query: string): boolean {
  const tokens = query.trim().toLowerCase().split(/\s+/).filter(Boolean)
  if (!tokens.length) return true
  const parts = [
    insight.title,
    insight.verdict,
    insight.summary ?? '',
    insight.body,
    insight.action ?? '',
    insight.technical_detail ?? '',
    ...(insight.sources ?? []).flatMap((s) => [s.rsid ?? '', s.source ?? '', s.detail ?? '']),
    ...(insight.live_measurements ?? []).map((m) => m.marker),
  ]
  const haystack = parts.join(' ').toLowerCase()
  return tokens.every((t) => haystack.includes(t))
}

export function hasLabLink(insight: Insight): boolean {
  if ((insight.live_measurements?.length ?? 0) > 0) return true
  return (insight.data_refs ?? []).some((r) => r.path.startsWith('/blood'))
}

export function hasFlaggedLiveLab(insight: Insight): boolean {
  return (insight.live_measurements ?? []).some((m) => Boolean(m.flag))
}

/** Insight IDs already represented in reconciliation cards. */
export function reconciledInsightIds(
  reconciliations: Reconciliation[] | null | undefined,
): Set<number> {
  return new Set(
    (reconciliations ?? []).flatMap((c) => c.findings.map((f) => f.insight_id)),
  )
}

/** Filter reconciliation cards consistently with the active domain, search
 *  query, and lab-linked facet pill. Every reconciled card carries a concrete
 *  next_step, so actionableOnly keeps matching cards. */
export function visibleReconciliations(
  data: Pick<InsightsResponse, 'domains' | 'reconciliations'> | null | undefined,
  {
    activeDomain = null,
    query = '',
    labLinkedOnly = false,
  }: {
    activeDomain?: string | null
    query?: string
    labLinkedOnly?: boolean
  } = {},
): Reconciliation[] {
  const cards = data?.reconciliations ?? []
  if (!cards.length) return []
  const byId = new Map<number, { domain: string; insight: Insight }>()
  for (const d of data?.domains ?? []) {
    for (const ins of d.insights) byId.set(ins.id, { domain: d.domain, insight: ins })
  }
  const tokens = query.trim().toLowerCase().split(/\s+/).filter(Boolean)
  return cards.filter((c) => {
    const members = c.findings
      .map((f) => byId.get(f.insight_id))
      .filter((m): m is { domain: string; insight: Insight } => Boolean(m))
    if (activeDomain && !members.some((m) => m.domain === activeDomain)) return false
    if (labLinkedOnly) {
      const hasLab = c.labs.length > 0 || members.some((m) => hasLabLink(m.insight))
      if (!hasLab) return false
    }
    if (tokens.length) {
      const cardBlob = [
        c.label,
        c.topic,
        c.explanation,
        c.next_step,
        c.see_clinician ?? '',
        ...c.findings.flatMap((f) => [f.title, f.summary ?? '']),
        ...c.labs.map((l) => l.marker ?? ''),
      ].join(' ').toLowerCase()
      const cardHit = tokens.every((t) => cardBlob.includes(t))
      const memberHit = members.some((m) => matchesInsightQuery(m.insight, query))
      if (!cardHit && !memberHit) return false
    }
    return true
  })
}

export function visibleInsights(
  data: Pick<InsightsResponse, 'domains'> | null | undefined,
  {
    activeDomain,
    strongOnly,
    highlightId,
    query = '',
    actionableOnly = false,
    labLinkedOnly = false,
    hideReviewed = false,
    reviewedKeys,
  }: {
    activeDomain: string | null
    strongOnly: boolean
    highlightId: number | null
    query?: string
    actionableOnly?: boolean
    labLinkedOnly?: boolean
    hideReviewed?: boolean
    reviewedKeys?: Set<string>
  },
): VisibleInsights {
  // A finding shown in a reconciliation card isn't also a row, unless a link
  // points at it.
  const inCard = new Set((data as Partial<InsightsResponse> | null | undefined)?.reconciliations
    ?.flatMap((c) => c.findings.map((f) => f.insight_id)) ?? [])
  const all = (data?.domains ?? [])
    .map((d) => ({ ...d, insights: d.insights.filter((i) => !inCard.has(i.id) || i.id === highlightId) }))
    .filter((d) => d.insights.length > 0)
  let highlighted: Insight | null = null
  let highlightDomain: string | null = null
  for (const d of all) {
    const hit = highlightId != null ? d.insights.find((i) => i.id === highlightId) : undefined
    if (hit) { highlighted = hit; highlightDomain = d.domain; break }
  }
  const passesExtra = (i: Insight) => {
    if (i.id === highlighted?.id) return true
    if (actionableOnly && !(i.action && i.action.trim())) return false
    if (labLinkedOnly && !hasLabLink(i)) return false
    if (query.trim() && !matchesInsightQuery(i, query)) return false
    return true
  }
  const countT3 = all.reduce((n, d) => n + d.insights.filter(isT3).length, 0)
  let hiddenEarly = 0
  let hiddenReviewed = 0
  const domains = all
    .filter((d) => !activeDomain || d.domain === activeDomain || d.domain === highlightDomain)
    .map((d) => {
      const matched = d.insights.filter(passesExtra)
      const afterReview = matched.filter((i) => {
        if (!hideReviewed || !reviewedKeys || i.id === highlighted?.id) return true
        if (reviewedKeys.has(insightReviewKey(i.title))) {
          if (!strongOnly || !isT3(i)) hiddenReviewed += 1
          return false
        }
        return true
      })
      const strong = afterReview.filter((i) => !isT3(i))
      const allEarly = afterReview.filter(isT3)
      const early = strongOnly ? allEarly.filter((i) => i.id === highlighted?.id) : allEarly
      if (strongOnly) hiddenEarly += allEarly.length - early.length
      return { domain: d.domain, label: d.label, strong, early }
    })
    .filter((d) => d.strong.length + d.early.length > 0)
  return { domains, countT3, hiddenEarly, hiddenReviewed, highlighted }
}

export interface PriorityGroup {
  key: 'needs-action' | 'monitor' | 'medications' | 'background' | 'reviewed'
  label: string
  description: string
  strong: { insight: Insight; domain: string; domainLabel: string }[]
  early: { insight: Insight; domain: string; domainLabel: string }[]
}

/**
 * Group visible insights by decision / actionability rather than organ system:
 *   1. Needs action — flagged live lab OR untracked/open concrete action
 *   2. Monitor with labs — linked to bloodwork without an immediate flag/action
 *   3. Medication cautions — Medications domain findings
 *   4. Background & traits — remaining findings (strong first, early research after)
 *   5. Reviewed — findings marked reviewed by the user (when not hidden)
 */
export function groupInsightsByPriority(
  visibleDomains: VisibleDomain[],
  {
    trackedByTitle,
    reviewedKeys,
    highlightId,
  }: {
    trackedByTitle?: Map<string, TrackedHealthAction>
    reviewedKeys?: Set<string>
    highlightId?: number | null
  } = {},
): PriorityGroup[] {
  const buckets: Record<PriorityGroup['key'], PriorityGroup> = {
    'needs-action': {
      key: 'needs-action',
      label: 'Needs action',
      description: 'Flagged live labs or open next steps',
      strong: [],
      early: [],
    },
    monitor: {
      key: 'monitor',
      label: 'Monitor with labs',
      description: 'Linked to your current blood panel',
      strong: [],
      early: [],
    },
    medications: {
      key: 'medications',
      label: 'Medication cautions',
      description: 'Drug metabolism and prescribing guidance',
      strong: [],
      early: [],
    },
    background: {
      key: 'background',
      label: 'Background & traits',
      description: 'Context, carrier status, and traits',
      strong: [],
      early: [],
    },
    reviewed: {
      key: 'reviewed',
      label: 'Reviewed',
      description: 'Already acknowledged',
      strong: [],
      early: [],
    },
  }

  for (const d of visibleDomains) {
    const pushItem = (ins: Insight, isEarly: boolean) => {
      const entry = { insight: ins, domain: d.domain, domainLabel: d.label }
      const isReviewed = Boolean(reviewedKeys?.has(insightReviewKey(ins.title))) && ins.id !== highlightId
      const tracked = trackedByTitle?.get(ins.title.trim().toLowerCase())
      const actionDone = tracked?.status === 'done'
      const hasAction = Boolean(ins.action && ins.action.trim()) && !actionDone

      let target: PriorityGroup['key']
      if (isReviewed) {
        target = 'reviewed'
      } else if (!isEarly && (hasFlaggedLiveLab(ins) || hasAction)) {
        target = 'needs-action'
      } else if (!isEarly && hasLabLink(ins)) {
        target = 'monitor'
      } else if (!isEarly && d.domain === 'medications') {
        target = 'medications'
      } else {
        target = 'background'
      }

      if (isEarly) buckets[target].early.push(entry)
      else buckets[target].strong.push(entry)
    }

    for (const ins of d.strong) pushItem(ins, false)
    for (const ins of d.early) pushItem(ins, true)
  }

  const order: PriorityGroup['key'][] = ['needs-action', 'monitor', 'medications', 'background', 'reviewed']
  return order
    .map((k) => buckets[k])
    .filter((g) => g.strong.length + g.early.length > 0)
}

/** The only domains the dashboard card leads with (HUD-328). An allow-list:
 *  a new domain slug stays off the dashboard until someone decides it reads
 *  as a trait. Brain & Nervous System is out: it holds neurodegenerative
 *  risk findings. */
const TRAIT_DOMAINS = new Set(['traits', 'nutrition-fitness', 'sleep'])

export interface BodyDnaSummary {
  total: number
  /** Findings per domain, in the server's order. */
  counts: { domain: string; label: string; count: number }[]
  /** Up to two findings to show, a trait with strong evidence first. */
  highlights: { id: number; domain: string; title: string; verdict: string }[]
}

/**
 * What the dashboard's Body DNA card shows (HUD-328), as a plain function so
 * its choices are tested in node (frontend/test_body_dna_card.py). Counts
 * cover every finding. Highlights are only strong evidence (T1/T2) of at
 * least "likely" confidence, in the trait domains, strongest first.
 */
export function bodyDnaSummary(data: Pick<InsightsResponse, 'domains'> | null | undefined): BodyDnaSummary {
  const domains = (data?.domains ?? []).filter((d) => d.insights.length > 0)
  const counts = domains.map((d) => ({ domain: d.domain, label: d.label, count: d.insights.length }))
  const rank = (i: Insight) => (i.evidence_tier === 'T1' ? 0 : 1) + (i.confidence === 'established' ? 0 : 2)
  const candidates = domains
    .filter((d) => TRAIT_DOMAINS.has(d.domain))
    .flatMap((d) => d.insights.filter((i) => !isT3(i) && i.confidence !== 'preliminary').map((i) => ({ d, i })))
  const highlights = candidates
    .map((c, n) => ({ c, n }))
    .sort((a, b) => rank(a.c.i) - rank(b.c.i) || a.n - b.n)
    .slice(0, 2)
    .map(({ c }) => ({ id: c.i.id, domain: c.d.domain, title: c.i.title, verdict: c.i.verdict }))
  return { total: counts.reduce((n, c) => n + c.count, 0), counts, highlights }
}
