/**
 * A dashboard card's header "+" (THEME.md, Dashboard cards): the food card's
 * ink square, shared so the food and workouts cards can't drift.
 *
 * The `after:` inset gives it a 44px touch target without changing how it
 * looks.
 */
export function CardAddButton({ label, onClick }: { label: string; onClick: () => void }) {
  return (
    <button
      type="button"
      onClick={onClick}
      aria-label={label}
      title={label}
      className="relative after:absolute after:-inset-2 after:content-[''] p-1.5 rounded-lg bg-neutral-900 dark:bg-white text-white dark:text-black hover:opacity-80 transition-colors"
    >
      <svg className="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true">
        <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M12 4v16m8-8H4" />
      </svg>
    </button>
  )
}
