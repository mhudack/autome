import { useEffect, useRef, type ReactNode } from 'react'
import { Link } from 'react-router-dom'
import { formatDay } from '../../lib/datetime'
import { formatLift, formatVolume, type LiftingUnit } from '../../lib/units'
import type { BriefLift } from '../../hooks/useFitnessBrief'
import type {
  AgingProjection,
  DnaLabContextItem,
  FitnessGap,
  FitnessPillar,
} from '../../lib/workoutsBrief'
import { formatBwRatio } from '../../lib/workoutsBrief'
import { AgingProjectionChart, CalmLiftChart } from './WorkoutsVisuals'

/**
 * Flush top-right native <dialog> slide-over drawer matching LabsDrawer.tsx:
 * - Opened via showModal() with closedby="any" + Safari pointer-bounds fallback.
 * - Uses native top-layer containment (no document.body overflow mutation).
 */
export function WorkoutsSlideOver({
  open,
  resetKey,
  onClose,
  headingId = 'workouts-drawer-heading',
  children,
}: {
  open: boolean
  resetKey?: string
  onClose: () => void
  headingId?: string
  children: ReactNode
}) {
  const dialogRef = useRef<HTMLDialogElement>(null)

  useEffect(() => {
    const dialog = dialogRef.current
    if (!dialog) return
    if (open) {
      if (!dialog.open) dialog.showModal()
      dialog.scrollTop = 0
    } else if (dialog.open) {
      dialog.close()
    }
  }, [open, resetKey])

  useEffect(() => {
    const dialog = dialogRef.current
    if (!dialog || 'closedBy' in HTMLDialogElement.prototype) return
    const outside = (e: PointerEvent) => {
      const r = dialog.getBoundingClientRect()
      return e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom
    }
    let pressedOutside = false
    const onDown = (e: PointerEvent) => {
      pressedOutside = outside(e)
    }
    const onUp = (e: PointerEvent) => {
      const was = pressedOutside
      pressedOutside = false
      if (was && outside(e)) dialog.close()
    }
    dialog.addEventListener('pointerdown', onDown)
    dialog.addEventListener('pointerup', onUp)
    return () => {
      dialog.removeEventListener('pointerdown', onDown)
      dialog.removeEventListener('pointerup', onUp)
    }
  }, [])

  return (
    <dialog
      ref={dialogRef}
      {...({ closedby: 'any' } as Record<string, string>)}
      aria-labelledby={headingId}
      onClose={() => {
        if (dialogRef.current) dialogRef.current.returnValue = ''
        onClose()
      }}
      className="fixed inset-y-0 right-0 left-auto !m-0 !ml-auto p-0 border-0 border-l border-neutral-200 dark:border-neutral-800 bg-white dark:bg-black text-neutral-900 dark:text-neutral-50 w-full max-w-[640px] h-[100dvh] max-h-[100dvh] overflow-y-auto overscroll-contain backdrop:bg-black/45 print:hidden"
    >
      {open ? <div className="px-4 sm:px-8 py-5 sm:py-7 pb-16">{children}</div> : null}
    </dialog>
  )
}

export function PillarDrawerBody({
  pillar,
  agingProjection,
  onClose,
}: {
  pillar: FitnessPillar
  agingProjection: AgingProjection | null
  onClose: () => void
}) {
  const toneCls =
    pillar.tone === 'good'
      ? 'text-green-600 dark:text-green-400'
      : pillar.tone === 'bad'
        ? 'text-red-600 dark:text-red-400'
        : 'text-neutral-900 dark:text-white'

  return (
    <div>
      <div className="flex items-center justify-between gap-3 mb-3.5">
        <span className="text-[10px] font-medium uppercase tracking-[0.15em] text-neutral-500 dark:text-neutral-400">
          {pillar.role}
        </span>
        <button
          type="button"
          autoFocus
          onClick={onClose}
          className="shrink-0 rounded-full border border-neutral-200 dark:border-neutral-800 px-3 py-1 text-[10px] uppercase tracking-[0.13em] text-neutral-600 dark:text-neutral-300 hover:border-neutral-900 dark:hover:border-white hover:text-neutral-900 dark:hover:text-white transition-colors"
        >
          Close
        </button>
      </div>

      <h1
        id="workouts-drawer-heading"
        className="font-body text-2xl sm:text-[26px] font-semibold tracking-tight leading-tight text-neutral-900 dark:text-white"
      >
        {pillar.title}
      </h1>

      <div className="mt-3 flex items-baseline gap-3 flex-wrap">
        <span className={`text-[30px] font-semibold tracking-tight tabular-nums leading-none ${toneCls}`}>
          {pillar.value}
        </span>
        {pillar.unit && (
          <span className="text-xs text-neutral-500 dark:text-neutral-400">{pillar.unit}</span>
        )}
      </div>

      {pillar.id === 'aging' && agingProjection && (
        <div className="mt-5">
          <AgingProjectionChart projection={agingProjection} />
        </div>
      )}

      <div className="mt-6">
        <h2 className="text-[10px] font-semibold uppercase tracking-[0.15em] text-neutral-500 dark:text-neutral-400 mb-2">
          What this is &amp; why you care
        </h2>
        <p className="prose-body text-[15px] text-neutral-700 dark:text-neutral-300">
          {pillar.whyCare}
        </p>
      </div>

      <div className="mt-6">
        <h2 className="text-[10px] font-semibold uppercase tracking-[0.15em] text-neutral-500 dark:text-neutral-400 mb-2">
          What your data shows
        </h2>
        <p className="prose-body text-[15.5px] text-neutral-900 dark:text-neutral-100">
          {pillar.meaning}
        </p>
      </div>

      {pillar.advice.length > 0 && (
        <div className="mt-6">
          <h2 className="text-[10px] font-semibold uppercase tracking-[0.15em] text-neutral-500 dark:text-neutral-400 mb-2">
            What to do
          </h2>
          <ul className="list-disc pl-5 space-y-2">
            {pillar.advice.map((line, i) => (
              <li key={i} className="prose-body text-[15px] text-neutral-900 dark:text-neutral-100">
                {line}
              </li>
            ))}
          </ul>
        </div>
      )}

      {pillar.history.length > 0 && (
        <div className="mt-7 pt-5 border-t border-neutral-100 dark:border-neutral-800">
          <h2 className="text-[10px] font-semibold uppercase tracking-[0.15em] text-neutral-500 dark:text-neutral-400 mb-2.5">
            Recent checkpoints
          </h2>
          {/* Mobile stacked checkpoint list (zero horizontal clipping at 375px) */}
          <div className="sm:hidden rounded-xl border border-neutral-200/70 dark:border-neutral-800 divide-y divide-neutral-100 dark:divide-neutral-800/80 overflow-hidden">
            {pillar.history.map((h, i) => (
              <div key={`${h.date}-${i}`} className="px-3.5 py-2.5 flex items-baseline justify-between gap-3">
                <div className="min-w-0">
                  <div className="text-xs font-medium text-neutral-900 dark:text-neutral-100 truncate">
                    {h.note}
                  </div>
                  <div className="text-[11px] tabular-nums text-neutral-500 dark:text-neutral-400">
                    {formatDay(h.date, { month: 'short', day: 'numeric', year: 'numeric' })}
                  </div>
                </div>
                <div className="text-xs font-semibold tabular-nums text-neutral-900 dark:text-neutral-100 whitespace-nowrap shrink-0">
                  {h.val}
                </div>
              </div>
            ))}
          </div>

          <div
            tabIndex={0}
            role="region"
            aria-label={`${pillar.title} checkpoints`}
            className="hidden sm:block overflow-x-auto rounded-xl border border-neutral-200/70 dark:border-neutral-800"
          >
            <table className="w-full border-collapse text-xs">
              <thead className="bg-neutral-50 dark:bg-neutral-950">
                <tr className="border-b border-neutral-200/70 dark:border-neutral-800 text-[10px] uppercase tracking-[0.12em] text-neutral-500 dark:text-neutral-400">
                  <th scope="col" className="text-left font-medium px-3 py-2">Date</th>
                  <th scope="col" className="text-left font-medium px-3 py-2">Reading</th>
                  <th scope="col" className="text-left font-medium px-3 py-2">Context</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-neutral-100 dark:divide-neutral-800/80">
                {pillar.history.map((h, i) => (
                  <tr key={`${h.date}-${i}`}>
                    <th scope="row" className="text-left font-normal px-3 py-2 tabular-nums text-neutral-600 dark:text-neutral-400 whitespace-nowrap">
                      {formatDay(h.date, { month: 'short', day: 'numeric', year: 'numeric' })}
                    </th>
                    <td className="px-3 py-2 tabular-nums font-medium text-neutral-900 dark:text-neutral-100 whitespace-nowrap">
                      {h.val}
                    </td>
                    <td className="px-3 py-2 text-neutral-500 dark:text-neutral-400 whitespace-nowrap">
                      {h.note}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </div>
  )
}

export function GapDrawerBody({ gap, onClose }: { gap: FitnessGap; onClose: () => void }) {
  return (
    <div>
      <div className="flex items-center justify-between gap-3 mb-3.5">
        <span className="text-[10px] font-medium uppercase tracking-[0.15em] text-neutral-500 dark:text-neutral-400">
          {gap.role}
        </span>
        <button
          type="button"
          autoFocus
          onClick={onClose}
          className="shrink-0 rounded-full border border-neutral-200 dark:border-neutral-800 px-3 py-1 text-[10px] uppercase tracking-[0.13em] text-neutral-600 dark:text-neutral-300 hover:border-neutral-900 dark:hover:border-white hover:text-neutral-900 dark:hover:text-white transition-colors"
        >
          Close
        </button>
      </div>

      <h1
        id="workouts-drawer-heading"
        className="font-body text-2xl sm:text-[26px] font-semibold tracking-tight leading-tight text-neutral-900 dark:text-white"
      >
        {gap.title}
      </h1>

      <div className="mt-3 flex items-baseline gap-2.5 flex-wrap">
        <span
          className={`text-[30px] font-semibold tracking-tight tabular-nums leading-none ${
            gap.flag ? 'text-red-600 dark:text-red-400' : 'text-neutral-900 dark:text-white'
          }`}
        >
          {gap.value}
        </span>
        <span className="text-xs text-neutral-500 dark:text-neutral-400">{gap.unit}</span>
        {gap.liftName && (
          <Link
            to={`/workouts/exercise/${encodeURIComponent(gap.liftName)}`}
            className="ml-auto text-[10.5px] uppercase tracking-[0.13em] text-neutral-500 dark:text-neutral-400 underline decoration-dotted underline-offset-2 hover:text-neutral-900 dark:hover:text-white hover:decoration-solid"
          >
            Open exercise history →
          </Link>
        )}
      </div>

      <div className="mt-6">
        <h2 className="text-[10px] font-semibold uppercase tracking-[0.15em] text-neutral-500 dark:text-neutral-400 mb-2">
          Why you care
        </h2>
        <p className="prose-body text-[15px] text-neutral-700 dark:text-neutral-300">
          {gap.whyCare}
        </p>
      </div>

      <div className="mt-6">
        <h2 className="text-[10px] font-semibold uppercase tracking-[0.15em] text-neutral-500 dark:text-neutral-400 mb-2">
          What your workouts show
        </h2>
        <p className="prose-body text-[15.5px] text-neutral-900 dark:text-neutral-100">
          {gap.meaning}
        </p>
      </div>

      <div className="mt-6">
        <h2 className="text-[10px] font-semibold uppercase tracking-[0.15em] text-neutral-500 dark:text-neutral-400 mb-2">
          What to do
        </h2>
        <ul className="list-disc pl-5 space-y-2">
          {gap.advice.map((line, i) => (
            <li key={i} className="prose-body text-[15px] text-neutral-900 dark:text-neutral-100">
              {line}
            </li>
          ))}
        </ul>
      </div>
    </div>
  )
}

export function LiftDrawerBody({
  lift,
  lu,
  bodyWeightKg,
  onClose,
}: {
  lift: BriefLift
  lu: LiftingUnit
  bodyWeightKg: number | null
  onClose: () => void
}) {
  const bwRatio = formatBwRatio(lift.current_e1rm_kg, bodyWeightKg)
  const deltaTone =
    lift.delta_90d_pct != null && lift.delta_90d_pct >= 3.0
      ? 'text-green-600 dark:text-green-400'
      : lift.delta_90d_pct != null && lift.delta_90d_pct <= -3.0
        ? 'text-red-600 dark:text-red-400'
        : 'text-neutral-900 dark:text-white'
  const recentSessions = [...lift.points].reverse().slice(0, 8)

  return (
    <div>
      <div className="flex items-center justify-between gap-3 mb-3.5">
        <span className="text-[10px] font-medium uppercase tracking-[0.15em] text-neutral-500 dark:text-neutral-400">
          {lift.role}
        </span>
        <button
          type="button"
          autoFocus
          onClick={onClose}
          className="shrink-0 rounded-full border border-neutral-200 dark:border-neutral-800 px-3 py-1 text-[10px] uppercase tracking-[0.13em] text-neutral-600 dark:text-neutral-300 hover:border-neutral-900 dark:hover:border-white hover:text-neutral-900 dark:hover:text-white transition-colors"
        >
          Close
        </button>
      </div>

      <div className="flex items-baseline justify-between gap-3 flex-wrap">
        <h1
          id="workouts-drawer-heading"
          className="font-body text-2xl sm:text-[26px] font-semibold tracking-tight leading-tight text-neutral-900 dark:text-white"
        >
          {lift.variations && lift.variations.length > 1 ? lift.display_name : lift.exercise_name}
        </h1>
        <Link
          to={`/workouts/exercise/${encodeURIComponent(lift.exercise_name)}`}
          className="text-[10.5px] uppercase tracking-[0.13em] text-neutral-500 dark:text-neutral-400 underline decoration-dotted underline-offset-2 hover:text-neutral-900 dark:hover:text-white hover:decoration-solid whitespace-nowrap"
        >
          Full exercise page →
        </Link>
      </div>

      <div className="mt-3 flex flex-col sm:flex-row sm:items-baseline gap-1.5 sm:gap-3">
        <div className="flex items-baseline gap-2.5">
          <span className={`text-[28px] sm:text-[32px] font-semibold tracking-tight tabular-nums leading-none ${deltaTone}`}>
            {formatLift(lift.current_e1rm_kg, lu)}
          </span>
          <span className="text-xs text-neutral-500 dark:text-neutral-400">est. 1RM</span>
        </div>
        <span className="sm:ml-auto text-xs tabular-nums text-neutral-500 dark:text-neutral-400">
          {bwRatio ? `${bwRatio} · ` : ''}
          {lift.delta_90d_pct != null ? `90d ${lift.delta_90d_pct >= 0 ? '+' : '−'}${Math.abs(lift.delta_90d_pct)}% · ` : ''}
          PR {formatLift(lift.pr_e1rm_kg, lu)}
        </span>
      </div>

      <CalmLiftChart lift={lift} lu={lu} />

      <div className="mt-6">
        <h2 className="text-[10px] font-semibold uppercase tracking-[0.15em] text-neutral-500 dark:text-neutral-400 mb-2">
          Progression
        </h2>
        <p className="prose-body text-[15px] text-neutral-700 dark:text-neutral-300">
          {lift.prev_90d_e1rm_kg != null && lift.delta_90d_pct != null
            ? `Estimated 1RM moved from ${formatLift(lift.prev_90d_e1rm_kg, lu)} to ${formatLift(lift.current_e1rm_kg, lu)} (${lift.delta_90d_pct >= 0 ? '+' : '−'}${Math.abs(lift.delta_90d_pct)}%) across ${lift.sessions_90d} sessions in the last 90 days.`
            : `Latest estimated 1RM is ${formatLift(lift.current_e1rm_kg, lu)} across ${lift.total_sessions} logged ${lift.total_sessions === 1 ? 'session' : 'sessions'}.`}
          {bwRatio ? ` Relative to your latest scale weight, that is ${bwRatio}.` : ''}
        </p>
      </div>

      <div className="mt-7 pt-5 border-t border-neutral-100 dark:border-neutral-800">
        <h2 className="text-[10px] font-semibold uppercase tracking-[0.15em] text-neutral-500 dark:text-neutral-400 mb-2.5">
          Recent working sessions ({recentSessions.length})
        </h2>
        {/* Mobile stacked session cards (zero truncated columns at 375px) */}
        <div className="sm:hidden rounded-xl border border-neutral-200/70 dark:border-neutral-800 divide-y divide-neutral-100 dark:divide-neutral-800/80 overflow-hidden">
          {recentSessions.map((pt, i) => (
            <div key={`${pt.date}-${i}`} className="px-3.5 py-2.5 space-y-0.5">
              <div className="flex items-baseline justify-between gap-2">
                <span className="text-xs tabular-nums text-neutral-600 dark:text-neutral-400">
                  {formatDay(pt.date, { month: 'short', day: 'numeric', year: 'numeric' })}
                  {pt.variation ? ` · ${pt.variation}` : ''}
                </span>
                <span className="text-xs font-semibold tabular-nums text-neutral-900 dark:text-neutral-100 whitespace-nowrap shrink-0">
                  {formatLift(pt.e1rm_kg, lu)}
                  <span className="ml-1 text-[10px] font-normal text-neutral-400 dark:text-neutral-500">1RM</span>
                </span>
              </div>
              <div className="flex items-baseline justify-between gap-2 text-[11px] tabular-nums text-neutral-500 dark:text-neutral-400">
                <span>
                  Top set {formatLift(pt.top_set_weight_kg, lu)} × {pt.top_set_reps}
                </span>
                <span>Vol {formatVolume(pt.volume_kg, lu)}</span>
              </div>
            </div>
          ))}
        </div>

        <div
          tabIndex={0}
          role="region"
          aria-label={`${lift.exercise_name} recent sessions`}
          className="hidden sm:block overflow-x-auto rounded-xl border border-neutral-200/70 dark:border-neutral-800"
        >
          <table className="w-full border-collapse text-xs">
            <thead className="bg-neutral-50 dark:bg-neutral-950">
              <tr className="border-b border-neutral-200/70 dark:border-neutral-800 text-[10px] uppercase tracking-[0.12em] text-neutral-500 dark:text-neutral-400">
                <th scope="col" className="text-left font-medium px-3 py-2">Date</th>
                <th scope="col" className="text-left font-medium px-3 py-2">Top set</th>
                <th scope="col" className="text-left font-medium px-3 py-2">Est. 1RM</th>
                <th scope="col" className="text-left font-medium px-3 py-2">Volume</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-neutral-100 dark:divide-neutral-800/80">
              {recentSessions.map((pt, i) => (
                <tr key={`${pt.date}-${i}`}>
                  <th scope="row" className="text-left font-normal px-3 py-2 tabular-nums text-neutral-600 dark:text-neutral-400 whitespace-nowrap">
                    {formatDay(pt.date, { month: 'short', day: 'numeric', year: 'numeric' })}
                  </th>
                  <td className="px-3 py-2 tabular-nums text-neutral-900 dark:text-neutral-100 whitespace-nowrap">
                    {formatLift(pt.top_set_weight_kg, lu)} × {pt.top_set_reps}
                    {pt.variation && (
                      <span className="ml-1.5 text-[10px] text-neutral-500 dark:text-neutral-400">
                        · {pt.variation}
                      </span>
                    )}
                  </td>
                  <td className="px-3 py-2 tabular-nums font-medium text-neutral-900 dark:text-neutral-100 whitespace-nowrap">
                    {formatLift(pt.e1rm_kg, lu)}
                  </td>
                  <td className="px-3 py-2 tabular-nums text-neutral-500 dark:text-neutral-400 whitespace-nowrap">
                    {formatVolume(pt.volume_kg, lu)}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  )
}

export function ContextDrawerBody({
  item,
  onClose,
}: {
  item: DnaLabContextItem
  onClose: () => void
}) {
  return (
    <div>
      <div className="flex items-center justify-between gap-3 mb-3.5">
        <span className="text-[10px] font-medium uppercase tracking-[0.15em] text-neutral-500 dark:text-neutral-400">
          {item.source}
        </span>
        <button
          type="button"
          autoFocus
          onClick={onClose}
          className="shrink-0 rounded-full border border-neutral-200 dark:border-neutral-800 px-3 py-1 text-[10px] uppercase tracking-[0.13em] text-neutral-600 dark:text-neutral-300 hover:border-neutral-900 dark:hover:border-white hover:text-neutral-900 dark:hover:text-white transition-colors"
        >
          Close
        </button>
      </div>

      <h1
        id="workouts-drawer-heading"
        className="font-body text-2xl font-semibold tracking-tight leading-tight text-neutral-900 dark:text-white"
      >
        {item.title}
      </h1>

      <div className="mt-3 flex items-baseline gap-3 flex-wrap">
        <span className="text-2xl font-semibold tabular-nums text-neutral-900 dark:text-white">
          {item.value}
        </span>
        <span className="text-xs text-neutral-500 dark:text-neutral-400">· {item.note}</span>
        <Link
          to={item.linkTo}
          className="ml-auto text-[10.5px] uppercase tracking-[0.13em] text-neutral-500 dark:text-neutral-400 underline decoration-dotted underline-offset-2 hover:text-neutral-900 dark:hover:text-white hover:decoration-solid"
        >
          {item.linkLabel} →
        </Link>
      </div>

      <div className="mt-6">
        <h2 className="text-[10px] font-semibold uppercase tracking-[0.15em] text-neutral-500 dark:text-neutral-400 mb-2">
          Why this matters for training
        </h2>
        <p className="prose-body text-[15px] text-neutral-700 dark:text-neutral-300">
          {item.whyCare}
        </p>
      </div>

      <div className="mt-6">
        <h2 className="text-[10px] font-semibold uppercase tracking-[0.15em] text-neutral-500 dark:text-neutral-400 mb-2">
          What your record shows
        </h2>
        <p className="prose-body text-[15.5px] text-neutral-900 dark:text-neutral-100">
          {item.summary}
        </p>
      </div>
    </div>
  )
}
