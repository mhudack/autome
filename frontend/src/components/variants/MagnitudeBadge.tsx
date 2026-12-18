interface MagnitudeBadgeProps {
  value: number | null
  size?: 'sm' | 'md'
  /**
   * Where the figure came from: `genotype` when SNPedia's page for the
   * carried genotype supplied it, `unresolved` when it is the rsID-level
   * value and the carried genotype's own page was not fetched — in which
   * case it may be the magnitude of a different genotype.
   */
  source?: 'genotype' | 'unresolved' | null
}

/**
 * SNPedia magnitude, as a figure rather than a pill.
 *
 * It used to be a filled capsule running blue → yellow → orange → red, which
 * read as a severity heat map. Magnitude isn't that: it's "how interesting is
 * this variant", so a 4.0 is more *notable* than a 1.0, not more dangerous. A
 * high-magnitude protective variant was coming out bright red.
 *
 * Whether something is good or bad is what repute says, so that's the only
 * field here carrying color. Magnitude carries weight instead — the figure
 * gets darker and heavier as it climbs, which reads as emphasis without
 * implying a verdict.
 */
export function MagnitudeBadge({ value, size = 'md', source }: MagnitudeBadgeProps) {
  if (value === null || value === undefined) {
    return <span className="text-neutral-300 dark:text-neutral-700 tabular-nums">—</span>
  }

  // Weight, not hue. Below 2 is background noise and stays quiet. A figure
  // not resolved to the carried genotype stays quiet at any value.
  const toneClass =
    source === 'unresolved'
      ? 'text-neutral-400 dark:text-neutral-500'
      : value >= 4
      ? 'text-neutral-900 dark:text-white font-semibold'
      : value >= 3
      ? 'text-neutral-900 dark:text-white font-medium'
      : value >= 2
      ? 'text-neutral-600 dark:text-neutral-300'
      : 'text-neutral-400 dark:text-neutral-500'

  const sizeClass = size === 'sm' ? 'text-[11px]' : 'text-sm'

  return (
    <span
      className={`tabular-nums ${toneClass} ${sizeClass}`}
      title={
        source === 'unresolved'
          ? `SNPedia magnitude ${value.toFixed(1)} for the rsID, not resolved to your genotype`
          : `SNPedia magnitude ${value.toFixed(1)} — how noteworthy this variant is, not how harmful`
      }
    >
      {value.toFixed(1)}
    </span>
  )
}
