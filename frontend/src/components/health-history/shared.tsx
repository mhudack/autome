import type { ReactNode } from 'react'

/**
 * The row vocabulary every section shares, lifted out of Your Conditions:
 * a hairline-divided list on the module's own surface, actions that surface
 * on hover, and type tags as small-caps text. Every other tab had its rows in
 * `bg-neutral-50 dark:bg-neutral-800 rounded-lg` boxes — a second surface per
 * row, stacked inside a module that is already a surface.
 */
export const ROW_LIST_CLS =
  'divide-y divide-neutral-100 dark:divide-neutral-800 ' +
  'border-t border-neutral-200 dark:border-neutral-800'
export const ROW_CLS = 'flex items-start justify-between gap-3 py-3 group'
export const ROW_ACTIONS_CLS =
  'flex items-center gap-1 shrink-0 sm:opacity-0 sm:group-hover:opacity-100 transition-opacity'
export const TYPE_TAG_CLS = 'text-[10px] uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500'
export const FIELD_LABEL_CLS =
  'block text-[10px] font-medium uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500'

/**
 * The house content module. Every tab used to render into one shared
 * `dark:bg-neutral-900 rounded-xl p-6` box, which is the inner-card style
 * standing in for a page card — so six different ideas shared one surface and
 * none of them had a label.
 */
export function Module({
  title,
  action,
  description,
  children,
}: {
  title: string
  action?: ReactNode
  description?: string
  children: ReactNode
}) {
  return (
    <section className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-3 sm:p-4">
      <div className="mb-3 flex items-baseline justify-between gap-3 flex-wrap">
        <h2 className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white">
          {title}
        </h2>
        {action}
      </div>
      {description && (
        <p className="-mt-1 mb-3 text-sm text-neutral-500 dark:text-neutral-400">{description}</p>
      )}
      {children}
    </section>
  )
}
