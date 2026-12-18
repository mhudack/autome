/**
 * The coverage micro-label (HUD-29, spec §5): one muted small-caps line that
 * says what part of the genome a figure rests on — "23andMe v5 array ·
 * 629,890 sites assayed", "CYP2C19: 3 of 9 defining positions assayed",
 * "Not tested by your chip". Facts only; never a reassurance. THEME.md
 * "Coverage labels".
 *
 * `tone="ink"` is for the one case where the label changes what the figure
 * means (a percentile withheld, a gene not callable) — weight, not hue.
 */
import type { ReactNode } from 'react'

export function CoverageLabel({ children, tone = 'muted', className = '', title }: {
  children: ReactNode
  tone?: 'muted' | 'ink'
  className?: string
  title?: string
}) {
  const color = tone === 'ink'
    ? 'text-neutral-900 dark:text-white font-semibold'
    : 'text-neutral-500 dark:text-neutral-400'
  return (
    <p className={`text-[11px] uppercase tracking-[0.14em] ${color} ${className}`} title={title}>
      {children}
    </p>
  )
}

/** Inline form of "Not tested by your chip", for table cells and genotype slots
 *  where a dash or a blank used to stand. */
export function NotTested({ className = '' }: { className?: string }) {
  return (
    <span className={`text-[11px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400 ${className}`}>
      Not tested by your chip
    </span>
  )
}
