import type { ReactNode } from 'react'
import { LoadingSpinner } from '../components/common/LoadingSpinner'
import { formatDay } from '../lib/datetime'

/** Small pieces the demo's screens share, in the app's idiom (THEME.md). */

export const DAY: Intl.DateTimeFormatOptions = { month: 'short', day: 'numeric', year: 'numeric' }
export const SHORT_DAY: Intl.DateTimeFormatOptions = { month: 'short', day: 'numeric' }

export function day(d: string | null | undefined, opts: Intl.DateTimeFormatOptions = DAY): string {
  return formatDay(d, opts)
}

/** 7.36 → "7h 22m". */
export function hm(hours: number | null | undefined): string {
  if (hours == null) return '--'
  const m = Math.round(hours * 60)
  return `${Math.floor(m / 60)}h ${String(m % 60).padStart(2, '0')}m`
}

export function mean(xs: (number | null | undefined)[]): number | null {
  const v = xs.filter((x): x is number => x != null)
  return v.length ? v.reduce((a, b) => a + b, 0) / v.length : null
}

export function PageHead({ title, state, children }: { title: string; state?: ReactNode; children?: ReactNode }) {
  return (
    <div className="mb-4 flex items-end justify-between gap-3 flex-wrap">
      <div>
        <h1 className="text-xl sm:text-2xl font-bold">{title}</h1>
        {state && <div className="mt-1 text-[11px] uppercase tracking-[0.14em] tabular-nums text-neutral-500 dark:text-neutral-400">{state}</div>}
      </div>
      {children}
    </div>
  )
}

export function Card({ title, meta, children, className = '' }: {
  title: string; meta?: ReactNode; children: ReactNode; className?: string
}) {
  return (
    <section className={`bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 ${className}`}>
      <div className="px-4 py-2.5 border-b border-neutral-100 dark:border-neutral-800 flex items-baseline justify-between gap-3 flex-wrap">
        <h2 className="text-xs font-semibold uppercase tracking-[0.18em]">{title}</h2>
        {meta && <span className="text-[10px] uppercase tracking-[0.14em] tabular-nums text-neutral-500 dark:text-neutral-400">{meta}</span>}
      </div>
      {children}
    </section>
  )
}

export function Loading() {
  return <div className="flex justify-center py-12"><LoadingSpinner size="lg" /></div>
}

/** A request that failed. Never shown as "no data": the demo always has data. */
export function Failed() {
  return <div className="py-12 text-center text-sm text-neutral-500 dark:text-neutral-400">This part of the demo didn't load. Reload the page.</div>
}

export function MicroLabel({ children }: { children: ReactNode }) {
  return <div className="text-[10px] uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500">{children}</div>
}
