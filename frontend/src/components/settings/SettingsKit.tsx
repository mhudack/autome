import type { ReactNode } from 'react'

/**
 * The pieces every Settings section is built from, so the page reads as one
 * thing. It used to be eight cards, each with its own heading style, two of
 * them drawing their own card, cards nested inside cards, and a yellow box
 * and a green box. Now: a few groups, one card each, hairline-divided items,
 * and one heading style for an item.
 */

/** A group: small-caps title, then one card whose items are divided by
 *  hairlines. Each item owns its padding — see `Item`. */
export function SettingsGroup({ id, title, children }: { id: string; title: string; children: ReactNode }) {
  return (
    <section id={id} className="scroll-mt-32 md:scroll-mt-24">
      <h2 className="mb-2 px-1 text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white">
        {title}
      </h2>
      <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 divide-y divide-neutral-100 dark:divide-neutral-800">
        {children}
      </div>
    </section>
  )
}

/** One item in a group, with the group's padding. */
export function Item({
  id,
  children,
  className = '',
}: {
  id?: string
  children: ReactNode
  className?: string
}) {
  return (
    <div id={id} className={`p-4 sm:p-5 ${id ? 'scroll-mt-32 md:scroll-mt-24 ' : ''}${className}`}>
      {children}
    </div>
  )
}

/** An item's heading: title, an optional line under it, an optional control
 *  on the right (a switch, a Save, a New). `stack` puts a wide control (two
 *  or more pills) under the text below `sm`, so the line isn't squeezed. */
export function ItemHead({ title, desc, action, stack = false }: {
  title: ReactNode; desc?: ReactNode; action?: ReactNode; stack?: boolean
}) {
  return (
    <div className={stack
      ? 'flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between sm:gap-4'
      : 'flex items-start justify-between gap-4'}>
      <div className="min-w-0">
        <h3 className="text-sm font-semibold text-neutral-900 dark:text-white">{title}</h3>
        {desc && <p className="mt-0.5 text-xs leading-relaxed text-neutral-500 dark:text-neutral-400 max-w-prose">{desc}</p>}
      </div>
      {action && <div className="shrink-0">{action}</div>}
    </div>
  )
}

/** The small outlined button settings use for secondary actions. */
export const SMALL_BTN_CLS =
  'px-2.5 py-1 rounded-full text-[10px] uppercase tracking-[0.12em] font-medium ' +
  'border border-neutral-200 dark:border-neutral-800 text-neutral-700 dark:text-neutral-200 ' +
  'hover:border-neutral-900 dark:hover:border-white transition-colors disabled:opacity-50'
