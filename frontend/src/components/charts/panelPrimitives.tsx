import type { ReactNode } from 'react'
import { Link } from 'react-router-dom'

/**
 * Recharts-free layout primitives shared by custom-SVG chart panels
 * (`BiometricsPanel`, `CaltrackPanel`) so Dashboard and `/demo` never pull
 * `vendor-charts` (Recharts/Lodash/D3, ~446 kB) into their bundle graph.
 */
export function Band({
  title,
  meta,
  height = 'h-28',
  to,
  children,
}: {
  title: string
  meta?: ReactNode
  height?: string
  /** Makes the title a link to this route (a real anchor: keyboard and screen reader). */
  to?: string
  children: ReactNode
}) {
  return (
    <div className="pt-4 first:pt-0">
      {(title || meta) && (
        <div className="mb-1 flex items-baseline justify-between gap-3 flex-wrap">
          {to ? (
            <Link
              to={to}
              className="text-[11px] font-semibold uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400 hover:text-neutral-900 dark:hover:text-neutral-100 hover:underline focus-visible:underline active:opacity-60 py-1.5 -my-1.5"
            >
              {title}
            </Link>
          ) : (
            <span className="text-[11px] font-semibold uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
              {title}
            </span>
          )}
          {meta && (
            <span className="text-[10px] sm:text-xs text-neutral-400 dark:text-neutral-500 text-left sm:text-right">
              {meta}
            </span>
          )}
        </div>
      )}
      <div className={height}>{children}</div>
    </div>
  )
}

export function Swatch({ color, label }: { color: string; label: string }) {
  return (
    <span className="inline-flex items-center gap-1">
      <span className="inline-block h-2 w-2 rounded-full" style={{ backgroundColor: color }} />
      {label}
    </span>
  )
}
