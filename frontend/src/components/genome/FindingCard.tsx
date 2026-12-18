import type { ReactNode } from 'react'
import { Link } from 'react-router-dom'

/**
 * The genome pages' module (HUD-232; THEME.md "Genetic findings"): a card
 * with a small-caps label, an optional aside on the right (a count, an
 * outbound link), and hairline-divided sections under it. The variant page's
 * ClinVar, SNPedia, PharmGKB and GWAS modules and the insights page's domain
 * modules are all this, so a source never gets its own coloured box again.
 */
export function FindingCard({
  label,
  aside,
  children,
  className = '',
}: {
  label: ReactNode
  aside?: ReactNode
  children: ReactNode
  className?: string
}) {
  return (
    <section
      className={`bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 overflow-hidden ${className}`}
    >
      <header className="px-4 sm:px-5 py-3 border-b border-neutral-100 dark:border-neutral-800 flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1">
        <h2 className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white">
          {label}
        </h2>
        {aside && (
          <div className="shrink-0 text-[10px] uppercase tracking-[0.14em] tabular-nums text-neutral-500 dark:text-neutral-400">
            {aside}
          </div>
        )}
      </header>
      <div className="divide-y divide-neutral-100 dark:divide-neutral-800">{children}</div>
    </section>
  )
}

/** One section of a FindingCard: the padding every row in the card shares. */
export function FindingRow({ children, className = '' }: { children: ReactNode; className?: string }) {
  return <div className={`px-4 sm:px-5 py-4 ${className}`}>{children}</div>
}

/**
 * Label-and-value facts. Side by side from `sm` (a fixed label column), the
 * label above its value on a phone, where a 12rem column would leave the
 * value a third of the screen.
 */
export function FactList({ children, className = '' }: { children: ReactNode; className?: string }) {
  return <dl className={`space-y-3 sm:space-y-2 ${className}`}>{children}</dl>
}

/** `prose` sets a multi-sentence value in the body face (THEME.md "Typeface"). */
export function Fact({ label, children, prose = false }: { label: ReactNode; children: ReactNode; prose?: boolean }) {
  return (
    <div className="sm:grid sm:grid-cols-[12rem_1fr] sm:gap-4">
      <dt className="text-[10px] uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500 sm:pt-[3px]">
        {label}
      </dt>
      <dd className={`mt-0.5 sm:mt-0 ${prose ? 'prose-body text-[15px]' : 'text-sm leading-relaxed'} text-neutral-800 dark:text-neutral-200 min-w-0`}>
        {children}
      </dd>
    </div>
  )
}

const OUT_LINK_CLS =
  'text-neutral-700 dark:text-neutral-300 underline decoration-dotted underline-offset-2 hover:decoration-solid hover:text-neutral-900 dark:hover:text-white'

/** Ink outbound link, dotted underline (THEME.md "Links"), with the ↗ that
 *  says it leaves the page. `href` is another site, in a new tab; `to` is
 *  another page of the app, in the same tab (a new tab in the iOS app's web
 *  view goes nowhere), as from the Browse source row (HUD-367). */
export function OutLink({ href, to, children }:
  { href: string; to?: never; children: ReactNode } | { to: string; href?: never; children: ReactNode }) {
  const arrow = <span aria-hidden="true" className="ml-0.5">↗</span>
  if (to !== undefined) {
    return <Link to={to} className={OUT_LINK_CLS}>{children}{arrow}</Link>
  }
  return (
    <a
      href={href}
      target="_blank"
      rel="noopener noreferrer"
      className={OUT_LINK_CLS}
    >
      {children}
      {arrow}
    </a>
  )
}

/**
 * ClinVar significance as a verdict: coloured small-caps text, never a
 * filled capsule (THEME.md "Verdict vs. confidence"). ClinVar's own
 * convention: red pathogenic, amber likely pathogenic, green benign. Every
 * other class (VUS, conflicting, risk factor, drug response) carries no hue.
 * Returns '' for those so a caller chooses its own ink or mute.
 */
export function significanceHue(significance: string | null | undefined): string {
  if (!significance) return ''
  const sig = significance.toLowerCase()
  if (sig.includes('conflict')) return ''
  if (sig.includes('likely_pathogenic') || sig.includes('likely pathogenic')) {
    return 'text-amber-600 dark:text-amber-400'
  }
  if (sig.includes('pathogenic')) return 'text-red-600 dark:text-red-400'
  if (sig.includes('benign')) return 'text-green-600 dark:text-green-400'
  return ''
}
