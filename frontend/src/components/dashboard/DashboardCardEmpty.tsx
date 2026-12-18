import type { ReactNode } from 'react'
import { Link } from 'react-router-dom'
import { ACTION_PILL_CLS, SECONDARY_PILL_CLS } from '../common/controls'
import { routeShape, track } from '../../lib/analytics'

export interface DashboardEmptyAction {
  label: string
  to?: string
  onClick?: () => void
  outline?: boolean
  disabled?: boolean
}

/**
 * Shared blank-state body for dashboard cards (Workouts, Biometrics,
 * Nutrition, Habits). One typography rhythm (`.prose-body`), one left-aligned
 * action row underneath, and one pill system: filled `ACTION_PILL_CLS` for
 * direct logging/creating actions (`Log workout`, `Log food`, `Create habits`),
 * outlined `SECONDARY_PILL_CLS` (`outline: true` or secondary position) for
 * device connections and settings (`Connect Oura`, `Connect Withings`,
 * `Set food goals`).
 */
export function DashboardCardEmpty({
  body,
  actions = [],
  note,
}: {
  body: ReactNode
  actions?: DashboardEmptyAction[]
  note?: ReactNode
}) {
  return (
    <div className="pt-0.5 pb-1 space-y-3" data-dashboard-empty="true">
      <p className="prose-body text-[14.5px] sm:text-[15px] text-neutral-600 dark:text-neutral-300">
        {body}
      </p>
      {actions.length > 0 && (
        <div className="flex flex-wrap items-center gap-2">
          {actions.map((a, i) => {
            const cls = i === 0 && !a.outline ? ACTION_PILL_CLS : SECONDARY_PILL_CLS
            const log = () =>
              track('empty_state_action', {
                action: a.label,
                page: routeShape(window.location.pathname),
              })
            return a.to ? (
              <Link key={a.label} to={a.to} className={cls} onClick={log}>
                {a.label}
              </Link>
            ) : (
              <button
                key={a.label}
                type="button"
                disabled={a.disabled}
                onClick={() => {
                  log()
                  a.onClick?.()
                }}
                className={`${cls} disabled:opacity-50 disabled:cursor-not-allowed`}
              >
                {a.label}
              </button>
            )
          })}
        </div>
      )}
      {note}
    </div>
  )
}
