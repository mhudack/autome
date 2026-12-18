import { Link } from 'react-router-dom'

// Metric kinds the wiki knows about. Kept free of Recharts so WikiLink,
// WikilinkPopover, Outliner, and plain Wiki pages don't pull vendor-charts.
// The chart panel itself lives in MetricPanel.tsx and is lazy-loaded.
export type MetricKind = 'hrv' | 'rhr' | 'bp' | 'readiness' | 'sleep' | 'activity'

const METRICS: Array<{
  kind: MetricKind
  title: string                 // canonical title (also the wiki page name)
  aliases: string[]             // matched lower-case
  icon: string
  sourceHref: string            // raw-data page (Oura / Blood Pressure)
}> = [
  { kind: 'hrv',       title: 'HRV',            aliases: ['hrv', 'heart rate variability'], icon: '💓', sourceHref: '/oura' },
  { kind: 'rhr',       title: 'Resting HR',     aliases: ['rhr', 'resting hr', 'resting heart rate'], icon: '❤️', sourceHref: '/oura' },
  { kind: 'bp',        title: 'Blood Pressure', aliases: ['bp', 'blood pressure'], icon: '🩸', sourceHref: '/blood-pressure' },
  { kind: 'readiness', title: 'Readiness',      aliases: ['readiness', 'readiness score'], icon: '🟢', sourceHref: '/oura' },
  { kind: 'sleep',     title: 'Sleep',          aliases: ['sleep', 'sleep score'], icon: '🌙', sourceHref: '/oura' },
  { kind: 'activity',  title: 'Activity',       aliases: ['activity', 'activity score'], icon: '🏃', sourceHref: '/oura' },
]

export interface ResolvedMetric {
  kind: MetricKind
  title: string
  icon: string
  sourceHref: string
}

export function resolveMetric(query: string): ResolvedMetric | null {
  const q = query.trim().toLowerCase()
  for (const m of METRICS) {
    if (m.aliases.includes(q)) return m
  }
  return null
}

/** All known metric labels (used by the typeahead). Aliases are kept
 *  so the typeahead can match user input like "heart rate" against the
 *  canonical "HRV" / "Resting HR" titles. */
export const METRIC_SUGGESTIONS: Array<{ title: string; subtitle: string; icon: string; aliases: string[] }> = METRICS.map(m => ({
  title: m.title,
  subtitle: m.aliases.slice(1).join(' · ') || m.kind.toUpperCase(),
  icon: m.icon,
  aliases: m.aliases,
}))

/** Inline chip for [[metric:HRV]] — links to the wiki page for that
 *  metric (e.g. /wiki/HRV). The chart itself lives on that page (see
 *  MetricPanel.tsx), so the chip stays small and inline. */
export function MetricEmbed({ query, onClick }: { query: string; onClick?: (e: React.MouseEvent) => void }) {
  const resolved = resolveMetric(query)

  if (!resolved) {
    return (
      <span
        title={`Unknown metric "${query}". Known: HRV, RHR, BP.`}
        className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded text-sm bg-red-50 dark:bg-red-900/20 text-red-600 dark:text-red-300 align-baseline"
      >
        <span>📊</span>
        <span>{query}</span>
        <span className="text-[10px] opacity-70">unknown metric</span>
      </span>
    )
  }

  return (
    <Link
      to={`/wiki/${encodeURIComponent(resolved.title)}`}
      onClick={onClick}
      className="inline-flex items-baseline gap-1.5 px-1.5 py-0.5 rounded text-sm border border-neutral-200 dark:border-neutral-800 bg-neutral-50 dark:bg-neutral-900 text-neutral-800 dark:text-neutral-200 hover:border-neutral-900 dark:hover:border-white align-baseline"
    >
      {/* Type tag rather than the metric's emoji, matching the typed chips. */}
      <span className="text-[9px] uppercase tracking-[0.12em] text-neutral-400 dark:text-neutral-500">metric</span>
      <span className="font-medium">{resolved.title}</span>
    </Link>
  )
}
