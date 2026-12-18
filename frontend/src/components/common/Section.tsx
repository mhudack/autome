import type { ReactNode } from 'react'

/**
 * One card on a page: small-caps title on the left, meta on the right, content
 * below. The workouts pages all use it, so a section can't become two shapes
 * for one idea depending on which file it was written in.
 */
export function Section({
  title,
  meta,
  children,
}: {
  title: string
  meta?: ReactNode
  children: ReactNode
}) {
  return (
    <section className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-3 sm:p-4">
      <div className="mb-3 flex items-baseline justify-between gap-3 flex-wrap">
        <h2 className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white">
          {title}
        </h2>
        {meta && (
          <span className="text-[10px] sm:text-xs text-neutral-400 dark:text-neutral-500 text-right">
            {meta}
          </span>
        )}
      </div>
      {children}
    </section>
  )
}
