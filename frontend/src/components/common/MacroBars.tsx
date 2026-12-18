import { MACRO_COLORS } from '../charts/colors'

/** Protein, carbs, fat and fiber, each eaten against its target.
 *
 *  One component, used by the dashboard card and the food log page — the same
 *  reason `CalorieMeter` is one component. The two screens drew the same four
 *  numbers in two different ways: the dashboard as a labelled bar, the food
 *  log as a slab of big figures, so the same day looked like two different
 *  days depending which screen you were on.
 *
 *  Protein, carbs and fat carry their identity colours from MACRO_COLORS —
 *  the same three the calorie panel's stacked bar uses, so a macro is one
 *  colour everywhere. Fiber is not part of that stack and stays ink.
 */

type Macro = {
  label: string
  value: number
  goal?: number | null
  /** Fill: the macro's own colour from MACRO_COLORS; fiber stays ink. */
  fill: string
}

/** "120 / 160" — eaten against target. Without a target there is only the
 *  figure; "120 / 0" would read as a goal of nothing. */
function pair(value: number, goal?: number | null): string {
  const v = Math.round(value).toLocaleString()
  return goal ? `${v} / ${Math.round(goal).toLocaleString()}` : v
}

function Bar({ label, value, goal, fill }: Macro) {
  const pct = goal ? Math.min((value / goal) * 100, 100) : 0
  return (
    <div>
      <div className="flex justify-between text-xs mb-1 gap-1">
        <span className="text-neutral-500 dark:text-neutral-400">{label}</span>
        <span className="font-medium text-neutral-700 dark:text-neutral-300 tabular-nums whitespace-nowrap">
          {pair(value, goal)}g
        </span>
      </div>
      <div className="h-1 bg-neutral-100 dark:bg-neutral-700 rounded-full overflow-hidden">
        <div
          className="h-full rounded-full transition-all duration-300"
          style={{ width: `${pct}%`, background: fill }}
        />
      </div>
    </div>
  )
}

export function MacroBars({
  protein,
  carbs,
  fat,
  fiber,
  proteinGoal,
  carbsGoal,
  fatGoal,
  fiberGoal,
  className = '',
}: {
  protein: number
  carbs: number
  fat: number
  fiber: number
  proteinGoal?: number | null
  carbsGoal?: number | null
  fatGoal?: number | null
  fiberGoal?: number | null
  className?: string
}) {
  return (
    // Two across on a phone: four columns of "120 / 160g" is about 55px of
    // column each on a narrow screen, and the figure wraps.
    <div className={`grid grid-cols-2 sm:grid-cols-4 gap-3 ${className}`}>
      <Bar label="Protein" value={protein} goal={proteinGoal} fill={MACRO_COLORS.protein} />
      <Bar label="Carbs" value={carbs} goal={carbsGoal} fill={MACRO_COLORS.carbs} />
      <Bar label="Fat" value={fat} goal={fatGoal} fill={MACRO_COLORS.fat} />
      <Bar label="Fiber" value={fiber} goal={fiberGoal} fill="currentColor" />
    </div>
  )
}
