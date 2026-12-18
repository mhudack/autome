import type { ReactNode } from 'react'
import { CoverageLabel } from '../genome/CoverageLabel'
import { SECONDARY_PILL_CLS } from '../common/EmptyState'

/**
 * An import under way (HUD-78 §2.4): the pulsing ink dot and what's
 * happening, the server's status line in the coverage micro-label, and,
 * when there is a figure, a 4px ink bar on a neutral track with the figure
 * under it. A wait with no figure is the dot alone. No color.
 */

export function RunningDot() {
  return <span aria-hidden className="inline-block h-2 w-2 rounded-full bg-neutral-900 dark:bg-white animate-pulse motion-reduce:animate-none shrink-0" />
}

export function ProgressBar({ percent }: { percent: number }) {
  const p = Math.max(0, Math.min(100, percent))
  return (
    <div className="mt-2.5 h-1 rounded-full bg-neutral-100 dark:bg-neutral-900 overflow-hidden"
      role="progressbar" aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(p)}>
      <div className="h-full bg-neutral-900 dark:bg-white transition-[width] duration-300" style={{ width: `${p}%` }} />
    </div>
  )
}

export function ImportProgress({
  title, status, current, total, percent, figure, note, onCancel, cancelLabel = 'Cancel',
}: {
  title: string
  /** The server's status line ("23andMe v5: loading 612,000 calls…"). */
  status?: string | null
  current?: number | null
  total?: number | null
  /** Instead of current/total, a percentage (an upload). */
  percent?: number | null
  /** The figure under the bar; defaults to "current of total". */
  figure?: ReactNode
  note?: ReactNode
  onCancel?: () => void
  cancelLabel?: string
}) {
  const hasCounts = typeof current === 'number' && typeof total === 'number' && total > 0
  const pct = percent != null ? percent : hasCounts ? (current! / total!) * 100 : null
  const line = figure ?? (hasCounts ? `${current!.toLocaleString('en-US')} of ${total!.toLocaleString('en-US')}` : null)
  return (
    <div aria-live="polite">
      <div className="flex items-center gap-2">
        <RunningDot />
        <span className="text-sm font-semibold text-neutral-900 dark:text-white">{title}</span>
      </div>
      {status && <CoverageLabel className="mt-1.5">{status}</CoverageLabel>}
      {pct != null && <ProgressBar percent={pct} />}
      {line && <p className="mt-1.5 text-xs text-neutral-500 dark:text-neutral-400 tabular-nums">{line}</p>}
      {note && <p className="mt-2 text-xs text-neutral-500 dark:text-neutral-400">{note}</p>}
      {onCancel && (
        <div className="mt-3"><button type="button" onClick={onCancel} className={SECONDARY_PILL_CLS}>{cancelLabel}</button></div>
      )}
    </div>
  )
}

/** The small-caps state words (§2.4): by weight, never hue. Only
 *  "Not imported" is semibold ink. */
export type ImportState = 'imported' | 'partial' | 'running' | 'duplicate' | 'failed'

export const STATE_WORD: Record<ImportState, string> = {
  imported: 'Imported', partial: 'Partial', running: 'Running', duplicate: 'Already imported', failed: 'Not imported',
}

export function StateWord({ state, className = '' }: { state: ImportState; className?: string }) {
  const tone = state === 'failed' ? 'font-semibold text-neutral-900 dark:text-white' : 'text-neutral-400 dark:text-neutral-500'
  return <span className={`text-[10px] uppercase tracking-[0.14em] whitespace-nowrap ${tone} ${className}`}>{STATE_WORD[state]}</span>
}

/** "Not imported" and the fixed sentence, with the way forward. */
export function NotImported({ text, children }: { text: string; children?: ReactNode }) {
  return (
    <div role="alert">
      <StateWord state="failed" />
      <p className="mt-1 text-sm text-neutral-700 dark:text-neutral-200">{text}</p>
      {children && <div className="mt-3 flex flex-wrap gap-2">{children}</div>}
    </div>
  )
}
