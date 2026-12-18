interface ReputeBadgeProps {
  repute: string | null
  size?: 'sm' | 'md'
}

/**
 * SNPedia repute: is carrying this variant good or bad for you.
 *
 * Just the word. It used to be prefixed with "+" or "!" inside a filled
 * capsule — the glyph said nothing the word didn't, and a saturated green or
 * red block in every row of a long list is a lot of shouting for a field that
 * is often "neutral".
 *
 * This is the one genuinely semantic field in a variant row, so it keeps its
 * color — as text, at the weight the rest of the app uses for a verdict.
 */
export function ReputeBadge({ repute, size = 'md' }: ReputeBadgeProps) {
  if (!repute) {
    return <span className="text-neutral-300 dark:text-neutral-700">—</span>
  }

  const config: Record<string, { className: string; label: string }> = {
    good: { className: 'text-green-600 dark:text-green-400', label: 'Good' },
    bad: { className: 'text-red-600 dark:text-red-400', label: 'Bad' },
    neutral: { className: 'text-neutral-400 dark:text-neutral-500', label: 'Neutral' },
  }

  const { className, label } = config[repute] || config.neutral
  const sizeClass = size === 'sm' ? 'text-[11px]' : 'text-xs'

  return (
    <span
      className={`font-medium uppercase tracking-[0.1em] ${className} ${sizeClass}`}
      title={`SNPedia repute: ${label}`}
    >
      {label}
    </span>
  )
}
