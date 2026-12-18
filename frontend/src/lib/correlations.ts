/**
 * Pure, React-free formatting, filtering, and chart-geometry helpers for
 * Correlations (`/insights?tab=correlations` and Dashboard CorrelationsCard).
 *
 * Kept separate from React components so Node tests (frontend/test_correlations_page.py)
 * can execute them directly via esbuild without mocking React or the DOM.
 */

import type {
  CorrelationFinding,
  CorrelationRangeStatus,
  CorrelationTone,
} from '../hooks/useCorrelations'

export function toneTextClass(tone: CorrelationTone): string {
  if (tone === 'good') return 'text-green-600 dark:text-green-400'
  if (tone === 'bad') return 'text-red-600 dark:text-red-400'
  return 'text-neutral-700 dark:text-neutral-300'
}

export function rangeStatusTextClass(
  status: CorrelationRangeStatus | null | undefined,
  tone: CorrelationTone,
): string {
  if (status === 'in_range') return 'text-green-600 dark:text-green-400'
  if ((status === 'high' || status === 'low') && tone === 'bad') {
    return 'text-red-600 dark:text-red-400'
  }
  return 'text-neutral-600 dark:text-neutral-400'
}

export function statusBadgeLabel(status: CorrelationFinding['status']): string | null {
  if (status === 'new') return 'New'
  if (status === 'reversed') return 'Reversed'
  if (status === 'strengthened') return 'Stronger'
  return null
}

/** Avoid repeating status badge text when freshness_label already includes it (e.g. "New · Nov 18"). */
export function shouldShowStatusBadge(
  badge: string | null,
  freshnessLabel: string | null | undefined,
): boolean {
  if (!badge) return false
  if (!freshnessLabel) return true
  return !freshnessLabel.toLowerCase().includes(badge.toLowerCase())
}

export function formatSampleMeta(
  finding: Pick<CorrelationFinding, 'method' | 'sample_size'>,
): string {
  if (finding.method === 'gene_reconcile') {
    if (finding.sample_size <= 0) return 'no lab yet'
    return `${finding.sample_size} ${finding.sample_size === 1 ? 'reading' : 'readings'}`
  }
  return `n=${finding.sample_size}`
}

export function isSafeInternalLink(path: string): boolean {
  return path.startsWith('/') && !path.startsWith('//')
}

export function splitParagraphs(text: string | null | undefined): string[] {
  if (!text) return []
  return text
    .split(/\n+/)
    .map((para) => para.trim())
    .filter(Boolean)
}

export function getFindingParagraphs(
  finding: Pick<CorrelationFinding, 'detail' | 'summary'>,
): string[] {
  const source = finding.detail && finding.detail.trim() ? finding.detail : finding.summary
  return splitParagraphs(source)
}

export function getTechnicalLabel(
  finding: Pick<CorrelationFinding, 'technical_label' | 'headline' | 'gene_context'>,
): string | null {
  if (finding.technical_label && finding.technical_label.trim()) {
    return finding.technical_label.trim()
  }
  if (finding.technical_label === null) return null
  if (
    finding.gene_context?.call &&
    !finding.headline.includes(finding.gene_context.call)
  ) {
    return `${finding.gene_context.gene} ${finding.gene_context.call}`.trim()
  }
  return null
}

export function matchesCorrelationQuery(
  f: Pick<
    CorrelationFinding,
    | 'headline'
    | 'summary'
    | 'detail'
    | 'technical_label'
    | 'range_label'
    | 'freshness_label'
    | 'merged_products'
    | 'exposure'
    | 'outcome'
  >,
  rawQuery: string,
): boolean {
  const q = rawQuery.trim().toLowerCase()
  if (!q) return true
  return (
    f.headline.toLowerCase().includes(q) ||
    f.summary.toLowerCase().includes(q) ||
    (f.detail ?? '').toLowerCase().includes(q) ||
    (f.technical_label ?? '').toLowerCase().includes(q) ||
    (f.range_label ?? '').toLowerCase().includes(q) ||
    (f.freshness_label ?? '').toLowerCase().includes(q) ||
    (f.merged_products ?? []).some((p) => p.toLowerCase().includes(q)) ||
    f.exposure.toLowerCase().includes(q) ||
    f.outcome.toLowerCase().includes(q)
  )
}

/** Clip an OLS regression line y = slope * x + intercept cleanly to plot bounds without distorting slope. */
export function clipTrendLine(
  slope: number,
  intercept: number,
  xMin: number,
  xMax: number,
  yMin: number,
  yMax: number,
): { x1: number; y1: number; x2: number; y2: number } | null {
  if (!Number.isFinite(slope) || !Number.isFinite(intercept)) return null
  if (Math.abs(slope) < 1e-9) {
    const y = Math.max(yMin, Math.min(yMax, intercept))
    return { x1: xMin, y1: y, x2: xMax, y2: y }
  }
  const eps = 1e-6 * Math.max(1, xMax - xMin, yMax - yMin)
  const candidates: { x: number; y: number }[] = [
    { x: xMin, y: slope * xMin + intercept },
    { x: xMax, y: slope * xMax + intercept },
    { x: (yMin - intercept) / slope, y: yMin },
    { x: (yMax - intercept) / slope, y: yMax },
  ].filter(
    (p) =>
      Number.isFinite(p.x) &&
      Number.isFinite(p.y) &&
      p.x >= xMin - eps &&
      p.x <= xMax + eps &&
      p.y >= yMin - eps &&
      p.y <= yMax + eps,
  )
  if (candidates.length < 2) return null
  candidates.sort((a, b) => a.x - b.x)
  const first = candidates[0]
  const last = candidates[candidates.length - 1]
  return { x1: first.x, y1: first.y, x2: last.x, y2: last.y }
}
