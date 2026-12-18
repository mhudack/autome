import type { ReactNode } from 'react'
import { Link } from 'react-router-dom'

/**
 * One reading in a divided widget slab: micro label, big figure, one line of
 * context. It deliberately carries no border of its own — the parent grid's
 * hairlines do the separating, which is what makes a row of these read as a
 * single Nothing-style widget rather than a row of competing cards.
 *
 * Shared by the dashboard's Daily Health strip and the Mood page's assessment
 * row so the two can't drift apart.
 */
export function Metric({
  to,
  label,
  value,
  unit,
  sub,
  subClass,
  valueClass,
  flag,
  size = 'default',
}: {
  /** Omit to render a non-interactive cell. */
  to?: string
  label: string
  value: ReactNode
  unit?: string
  sub?: string
  subClass?: string
  valueClass?: string
  /** Small marker beside the label — e.g. an assessment being due. */
  flag?: ReactNode
  /**
   * `compact` drops the figure a step and tightens the gutters, for slabs
   * that stay four or more across on a phone. The default figure needs about
   * 60px of column and a phone gives roughly 55, so a four-up row that isn't
   * compact wraps its own numbers.
   */
  size?: 'default' | 'compact'
}) {
  const compact = size === 'compact'
  const body = (
    <>
      <div className="flex items-center gap-1.5">
        <div className="text-[10px] font-medium uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500">
          {label}
        </div>
        {flag}
      </div>
      <div
        className={`font-bold tabular-nums leading-tight ${
          compact ? 'text-sm sm:text-lg whitespace-nowrap' : 'text-xl sm:text-2xl'
        } ${valueClass ?? 'text-neutral-900 dark:text-white'}`}
      >
        {value ?? '--'}
        {unit && value != null && (
          <span
            className={`font-normal text-neutral-400 ml-0.5 ${
              compact ? 'text-[10px]' : 'text-xs'
            }`}
          >
            {unit}
          </span>
        )}
      </div>
      {sub && (
        <div
          className={`text-[10px] tabular-nums mt-0.5 truncate ${
            subClass ?? 'text-neutral-400 dark:text-neutral-500'
          }`}
        >
          {sub}
        </div>
      )}
    </>
  )

  const cls =
    `block ${compact ? 'px-1.5 py-2 sm:px-3 sm:py-2.5' : 'px-2.5 py-2 sm:px-3 sm:py-2.5'} ` +
    'border-b border-r border-neutral-100 dark:border-neutral-800 transition-colors'
  if (!to) return <div className={cls}>{body}</div>
  return (
    <Link to={to} className={`${cls} hover:bg-neutral-50 dark:hover:bg-neutral-950`}>
      {body}
    </Link>
  )
}

/** The container the metrics sit in — one surface, hairline-divided. */
export function MetricSlab({ children, className = '' }: { children: ReactNode; className?: string }) {
  return (
    <div
      className={`grid border-t border-l border-neutral-100 dark:border-neutral-800 ${className}`}
    >
      {children}
    </div>
  )
}
