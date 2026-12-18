import { ActionsSection } from '../components/actions/ActionsSection'
import { GenomeGate } from '../components/genome/NoGenome'

/**
 * The follow-up layer gets its own page. It opened at the top of the
 * dashboard for half a day — a medical to-do list before breakfast reads as
 * nagging, not help. Now it lives where you go deliberately, and the
 * dashboard carries only a one-line count.
 */
export function Actions() {
  return (
    <div className="space-y-4 sm:space-y-6">
      <div className="flex items-baseline justify-between gap-3 flex-wrap">
        <h1 className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white">
          Actions
        </h1>
        <span className="text-[10px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
          extracted from your insights · screenings recur
        </span>
      </div>
      <GenomeGate><ActionsSection /></GenomeGate>
    </div>
  )
}
