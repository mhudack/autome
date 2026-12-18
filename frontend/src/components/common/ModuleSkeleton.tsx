import type { ReactNode } from 'react'

interface SkeletonBlockProps {
  className?: string
}

/** Calm, THEME.md-compliant placeholder block (monochrome surface, no jarring shimmer). */
export function SkeletonBlock({ className = 'h-4 w-full' }: SkeletonBlockProps) {
  return (
    <div
      aria-hidden="true"
      className={`rounded bg-neutral-100 dark:bg-neutral-900 ${className}`}
    />
  )
}

interface ModuleSkeletonProps {
  /** Optional uppercase micro-label rendered immediately so the card header never jumps. */
  title?: string
  /** Optional right-side header slot (e.g. static range label or button placeholder). */
  headerRight?: ReactNode
  /** Responsive min-height classes matching the loaded card height (desktop + mobile). */
  minHeightClass?: string
  /** Number of quiet placeholder rows to show when `children` is omitted. */
  lines?: number
  /** Extra classes on the outer card container. */
  className?: string
  /** Optional custom skeleton interior when a card has a distinct grid/chart layout. */
  children?: ReactNode
}

/**
 * Height-reserved card placeholder matching FullDNA's monochrome panel chrome.
 * Use in place of `if (isLoading) return null` or tiny spinners on modules that
 * sit above other content so staggered API responses never shift lower cards.
 */
export function ModuleSkeleton({
  title,
  headerRight,
  minHeightClass = 'min-h-[160px]',
  lines = 3,
  className = '',
  children,
}: ModuleSkeletonProps) {
  return (
    <div
      aria-busy="true"
      aria-label={title ? `Loading ${title}` : 'Loading module'}
      className={`bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-4 sm:p-6 ${minHeightClass} ${className}`}
    >
      {(title || headerRight) && (
        <div className="flex items-center justify-between gap-2 mb-3">
          {title ? (
            <h2 className="text-[11px] font-semibold uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
              {title}
            </h2>
          ) : (
            <SkeletonBlock className="h-3.5 w-24" />
          )}
          {headerRight}
        </div>
      )}
      {children ?? (
        <div className="space-y-3" aria-hidden="true">
          {Array.from({ length: lines }, (_, i) => (
            <SkeletonBlock
              key={i}
              className={i === 0 ? 'h-5 w-2/3' : i === lines - 1 ? 'h-3.5 w-1/2' : 'h-4 w-full'}
            />
          ))}
        </div>
      )}
    </div>
  )
}
