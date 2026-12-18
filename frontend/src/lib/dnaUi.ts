/** Shared formatting and signal classification helpers for DNA views. */
import type { Insight, Reconciliation } from './dnaInsights'
import { isT3 } from './dnaInsights'

// ── Shared formatting ────────────────────────────────────────────────────────

export function titleCase(s: string | null | undefined): string {
  if (!s) return ''
  return s.charAt(0).toUpperCase() + s.slice(1)
}

export function ordinalPct(n: number): string {
  const r = Math.round(n)
  const mod100 = r % 100
  if (mod100 >= 11 && mod100 <= 13) return `${r}th`
  return `${r}${({ 1: 'st', 2: 'nd', 3: 'rd' } as Record<number, string>)[r % 10] ?? 'th'}`
}

export function formatStarAllele(raw: string | null | undefined): string {
  if (!raw) return 'Uncalled'
  const m = raw.match(/^(rs\d+)\s+\w+\s+\(([^)]+)\)\/\1\s+\w+\s+\(([^)]+)\)$/i)
  if (m) return `${m[2]}/${m[3]} (${m[1]})`
  return raw
}

export function cleanClinicalRecText(raw: string | null | undefined): string {
  if (!raw) return ''
  return String(raw)
    .replace(/&quot;/g, '"')
    .replace(/&amp;/g, '&')
    .replace(/&lt;/g, '<')
    .replace(/&gt;/g, '>')
    .replace(/<sup>(.*?)<\/sup>/gi, '^$1')
    .replace(/<\/li>\s*<li>/gi, ' · ')
    .replace(/<[^>]+>/g, ' ')
    .replace(/\s+/g, ' ')
    .trim()
}

// ── Standout & Signal Ranking (Clinical Brief Band 1) ────────────────────────

export interface InsightSignal {
  key: 'red' | 'amber' | 'pine' | 'blue' | 'neutral' | 'muted'
  label: string
  rank: number
}

export interface TaggedInsight extends Insight {
  domain: string
  domainLabel: string
}

function hasFlaggedLab(ins: Insight): boolean {
  return (ins.live_measurements ?? []).some((m) => Boolean(m.flag))
}

function hasAction(ins: Insight): boolean {
  return Boolean((ins.action ?? '').trim())
}

function isExtremePercentileText(ins: Insight): boolean {
  const v = `${ins.verdict ?? ''} ${ins.summary ?? ''}`.toLowerCase()
  return (
    v.includes('nine in ten') ||
    v.includes('five in six') ||
    v.includes('strong genetic tilt')
  )
}

function isHighSignalText(ins: Insight): boolean {
  const v = `${ins.verdict ?? ''} ${ins.summary ?? ''}`.toLowerCase()
  return (
    v.includes('above range') ||
    v.includes('below range') ||
    v.includes('nine in ten') ||
    v.includes('strong genetic tilt') ||
    v.includes('family history') ||
    v.includes('mother had') ||
    v.includes('father had') ||
    v.includes('five in six') ||
    v.includes('much higher') ||
    v.includes('repeat test') ||
    v.includes('poor metabolizer') ||
    v.includes('decreased function')
  )
}

export function classifyInsightSignal(ins: Insight): InsightSignal {
  const strong = !isT3(ins)
  if (hasFlaggedLab(ins) && strong) return { key: 'red', label: 'Lab flagged', rank: 100 }
  if (isExtremePercentileText(ins) && strong) return { key: 'amber', label: 'High genetic tilt', rank: 96 }
  if (ins.confidence === 'established') return { key: 'pine', label: 'Established', rank: 92 }
  if (isHighSignalText(ins) && strong) return { key: 'amber', label: 'Notable', rank: 84 }
  if (hasFlaggedLab(ins)) return { key: 'red', label: 'Lab flagged', rank: 78 }
  if (ins.confidence === 'likely' && strong) return { key: 'amber', label: 'Notable', rank: 72 }
  if (hasAction(ins) && strong && (ins.live_measurements ?? []).length > 0) {
    return { key: 'blue', label: 'Lab-linked', rank: 55 }
  }
  if (hasAction(ins) && strong) return { key: 'neutral', label: 'Watch', rank: 40 }
  if (strong) return { key: 'neutral', label: 'Baseline', rank: 20 }
  return { key: 'muted', label: 'Early research', rank: 5 }
}

export function rankInsightSignal(ins: Insight): number {
  const strong = !isT3(ins)
  let s = classifyInsightSignal(ins).rank
  if (hasFlaggedLab(ins) && strong) s += 16
  if (isExtremePercentileText(ins) && strong) s += 26
  if (hasAction(ins)) s += 10
  if ((ins.live_measurements ?? []).length > 0) s += 6
  if (ins.confidence === 'established') s += 18
  if (ins.confidence === 'likely' && strong) s += 10
  if (isHighSignalText(ins)) s += 14
  if (!strong) s -= 25
  return s
}

/** Collapse overlapping clinical sub-topics (e.g. Stroke / Ischemic stroke /
 *  Stroke-related artery blockage, or Bilirubin / Bilirubin and bile-acid) so
 *  the executive Clinical Brief surfaces genuinely diverse standouts. */
export function topicClusterKey(title: string): string {
  const t = title.toLowerCase()
  if (t.includes('stroke')) return 'stroke'
  if (t.includes('bilirubin')) return 'bilirubin'
  if (t.includes('iron')) return 'iron'
  if (t.includes('coronary') || t.includes('heart attack')) return 'cad'
  if (t.includes('ldl') || t.includes('hdl') || t.includes('cholesterol')) return 'lipids'
  if (t.includes('alzheimer') || t.includes('apoe')) return 'alzheimer'
  if (t.includes('liver')) return 'liver'
  if (t.includes('blood in') && t.includes('urine')) return 'hematuria'
  return t.replace(/[^a-z]/g, '').slice(0, 14)
}

export function pickStandoutInsights(
  domains: { domain: string; label: string; insights: Insight[] }[],
  reconciliations: Reconciliation[] = [],
  limit = 7,
): TaggedInsight[] {
  const recTopics = new Set(reconciliations.map((r) => r.topic.toLowerCase()))
  const flat: TaggedInsight[] = domains.flatMap((d) =>
    d.insights.map((i) => ({ ...i, domain: d.domain, domainLabel: d.label })),
  )
  const sorted = [...flat].sort((a, b) => rankInsightSignal(b) - rankInsightSignal(a))
  const picked: TaggedInsight[] = []
  const seen = new Set<string>()
  for (const ins of sorted) {
    const key = topicClusterKey(ins.title)
    if (seen.has(key)) continue
    if (recTopics.has(key)) continue
    if (key === 'liver' && !isExtremePercentileText(ins) && seen.has('bilirubin')) continue
    seen.add(key)
    picked.push(ins)
    if (picked.length >= limit) break
  }
  return picked
}

// ── Drug-First Plain-English Medication Profiles ─────────────────────────────
