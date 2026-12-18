import type { ReactNode } from 'react'
import { Link } from 'react-router-dom'
import { ACTION_PILL_CLS, SECONDARY_PILL_CLS } from './controls'
import { routeShape, track } from '../../lib/analytics'

export { SECONDARY_PILL_CLS }

/**
 * What an empty page or module shows: what will be here, and the actions
 * that put it there. "No data" with no way forward is a bug (THEME.md,
 * "Setup and empty states").
 *
 * One sentence of body at most — what fills it, not why the page exists.
 * The first action is the primary (filled ink); the rest are outlines. An
 * action marked `outline` is outlined even when first: a retry after a
 * failed load is not the step that fills the page.
 * `bare` drops the card, for use inside a module that already has one.
 */

export interface EmptyAction {
  label: string
  /** An in-app route… */
  to?: string
  /** …an external URL… */
  href?: string
  /** …or a handler, e.g. opening a "New" modal on the same page. */
  onClick?: () => void
  /** Outlined even in first place (a "Try again"). */
  outline?: boolean
  /** While the action is already running (a retry in flight). */
  disabled?: boolean
}

export function EmptyState({
  title,
  body,
  actions = [],
  bare = false,
  children,
}: {
  title: string
  body?: ReactNode
  actions?: EmptyAction[]
  bare?: boolean
  children?: ReactNode
}) {
  const inner = (
    <>
      <div className="text-sm font-semibold text-neutral-900 dark:text-white">{title}</div>
      {body && <p className="prose-body mt-1 text-[15px] text-neutral-600 dark:text-neutral-300">{body}</p>}
      {children}
      {actions.length > 0 && (
        <div className="mt-4 flex flex-wrap items-center gap-2">
          {actions.map((a, i) => {
            const cls = i === 0 && !a.outline ? ACTION_PILL_CLS : SECONDARY_PILL_CLS
            // The button's own label and the page's route shape — UI words, not data.
            const note = () => track('empty_state_action', { action: a.label, page: routeShape(window.location.pathname) })
            const safeHref = a.href && /^https?:\/\//i.test(a.href) ? a.href : undefined
            return a.to
              ? <Link key={a.label} to={a.to} className={cls} onClick={note}>{a.label}</Link>
              : safeHref
                ? <a key={a.label} href={safeHref} target="_blank" rel="noopener noreferrer" className={cls} onClick={note}>{a.label}</a>
                : <button key={a.label} type="button" disabled={a.disabled} onClick={() => { note(); a.onClick?.() }} className={`${cls} disabled:opacity-50 disabled:cursor-not-allowed`}>{a.label}</button>
          })}
        </div>
      )}
    </>
  )
  if (bare) return <div className="py-6">{inner}</div>
  return (
    <section className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-5 sm:p-6">
      {inner}
    </section>
  )
}
