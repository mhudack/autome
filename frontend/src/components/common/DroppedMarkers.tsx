/**
 * The names of the rows a lab-report upload read but didn't keep (HUD-28), so
 * the person can check them against the PDF. A closed native `<details>` with
 * a small-caps summary, per THEME.md; nothing renders when there are none.
 */
export function DroppedMarkers({ names, className = '' }: { names?: string[] | null; className?: string }) {
  const list = (names ?? []).filter(n => typeof n === 'string' && n.trim())
  if (list.length === 0) return null
  return (
    <details className={className}>
      <summary className="cursor-pointer text-[10px] uppercase tracking-[0.12em] text-neutral-400 dark:text-neutral-500 hover:text-neutral-900 dark:hover:text-white">
        Not read
      </summary>
      <p className="mt-1 text-[11px] leading-relaxed text-neutral-500 dark:text-neutral-400">
        {list.join(', ')}
      </p>
    </details>
  )
}
