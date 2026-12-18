import { Link } from 'react-router-dom'
import {
  type ActiveIngredient,
  type SupplementDnaBadge,
} from '../../hooks/useSupplements'

export function SupplementDnaCard({
  dnaMatches,
  activeIngredients,
  intakeTip,
  sideEffects,
}: {
  dnaMatches: SupplementDnaBadge[]
  activeIngredients: ActiveIngredient[]
  intakeTip: string | null
  sideEffects: string[]
}) {
  const hasAny =
    dnaMatches.length > 0 ||
    activeIngredients.length > 0 ||
    !!intakeTip ||
    sideEffects.length > 0

  if (!hasAny) return null

  return (
    <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-5 sm:p-6 space-y-4">
      <h2 className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white">
        DNA, ingredients &amp; guidance
      </h2>

      {dnaMatches.length > 0 && (
        <div className="space-y-2">
          {dnaMatches.map((m, idx) => {
            const isAlert = m.severity === 'alert' || m.severity === 'warn'
            return (
              <div
                key={`${m.kind}-${m.gene}-${idx}`}
                className={`rounded-xl border px-3.5 py-2.5 flex items-start justify-between gap-3 ${
                  isAlert
                    ? 'border-red-200 dark:border-red-900/60'
                    : 'border-neutral-200 dark:border-neutral-800'
                }`}
              >
                <div className="min-w-0">
                  <div
                    className={`text-[10px] uppercase tracking-[0.14em] font-semibold ${
                      isAlert
                        ? 'text-red-600 dark:text-red-400'
                        : 'text-neutral-900 dark:text-white'
                    }`}
                  >
                    {m.label}
                  </div>
                  <p className="prose-body text-[13.5px] text-neutral-600 dark:text-neutral-300 mt-0.5">
                    {m.detail}
                  </p>
                </div>
                <Link
                  to={m.link}
                  className="text-[10px] uppercase tracking-[0.12em] text-neutral-500 hover:text-neutral-900 dark:hover:text-white shrink-0 mt-0.5"
                >
                  DNA ›
                </Link>
              </div>
            )
          })}
        </div>
      )}

      {activeIngredients.length > 0 && (
        <div className="border-t border-neutral-100 dark:border-neutral-800/80 pt-3">
          <div className="text-[10px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400 mb-2">
            Active ingredients per serving
          </div>
          <div className="flex flex-wrap gap-1.5">
            {activeIngredients.map((ing, i) => (
              <span
                key={`${ing.name}-${i}`}
                className="inline-flex items-baseline gap-1 px-2.5 py-1 rounded-full text-xs border border-neutral-200 dark:border-neutral-800 text-neutral-800 dark:text-neutral-200"
              >
                <span>{ing.name}</span>
                {ing.amount != null && (
                  <span className="text-neutral-500 dark:text-neutral-400 tabular-nums">
                    {ing.amount}
                    {ing.unit ? ` ${ing.unit}` : ''}
                  </span>
                )}
              </span>
            ))}
          </div>
        </div>
      )}

      {intakeTip && (
        <div className="border-t border-neutral-100 dark:border-neutral-800/80 pt-3">
          <div className="text-[10px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400 mb-1">
            Timing &amp; absorption
          </div>
          <p className="prose-body text-[13.5px] text-neutral-700 dark:text-neutral-300">
            {intakeTip.charAt(0).toUpperCase() + intakeTip.slice(1)}
          </p>
        </div>
      )}

      {sideEffects.length > 0 && (
        <div className="border-t border-neutral-100 dark:border-neutral-800/80 pt-3">
          <div className="text-[10px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400 mb-1">
            Common watch-outs
          </div>
          <p className="prose-body text-[13px] text-neutral-500 dark:text-neutral-400">
            {sideEffects.join(' · ')}
          </p>
        </div>
      )}
    </div>
  )
}
