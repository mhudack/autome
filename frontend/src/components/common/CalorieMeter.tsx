import { GOOD, OK, BAD } from '../charts/colors'

/** The day's calories against two lines: the goal, and what was actually burned.
 *
 *  One component, used by the dashboard card and the food log page. They drew
 *  two different bars before — the dashboard's went ink-then-red at 100%, the
 *  food page's green-yellow-red — so the same day looked like two different
 *  days depending on which screen you were on.
 *
 *  The goal is not the only line that matters: it is the measured burn minus a
 *  chosen deficit, so being over target and being over what the body actually
 *  spent are different days. Three bands, and THEME.md settles their colours —
 *  calories green under burn, red over, amber for the middle band.
 *
 *      0 ─────────── goal ─────────── burn ───────────>
 *          under         over goal        over burn
 *
 *  Everything is said once, in two sizes.
 *
 *  It briefly said everything twice: the header carried "consumed / goal
 *  (burn)" and a row beneath the track repeated GOAL and BURN under their
 *  markers, in a third typeface treatment, with the remainder in a fourth. The
 *  numbers under the track went. What they were for — telling you which line
 *  is which — the header already does by order, and the goal's marker is the
 *  only coloured thing on the track.
 */

const fmt = (n: number) => Math.round(n).toLocaleString()
const calWord = (n: number) => (Math.round(n) === 1 ? 'calorie' : 'calories')

export function CalorieMeter({
  calories,
  goal,
  burn,
  endOfDayGoalEstimate,
  endOfDayBurnEstimate,
  activeCalories,
  goalFromBurnSoFar = false,
  aside,
  summary = 'default',
}: {
  calories: number
  goal: number
  burn?: number | null
  /** Today in deficit mode, from the server: where the goal is expected to
   *  land by the end of the day (HUD-458). When present it takes the
   *  right-hand side, over `aside`. */
  endOfDayGoalEstimate?: number | null
  /** Today in deficit mode, from the server: where total burn is expected to
   *  land by the end of the day. Used by `summary="remaining"` until real burn
   *  catches up or no estimate is available. */
  endOfDayBurnEstimate?: number | null
  /** Shown beside the estimate. */
  activeCalories?: number | null
  /** Today in deficit mode: the goal still rises with the burn, so the
   *  right-hand figure says "so far" (HUD-458). */
  goalFromBurnSoFar?: boolean
  /** Replaces the right-hand figure ("320 to goal") when given. */
  aside?: string | null
  /** `'remaining'` renders the homepage Food Log header ("X calories eaten,
   *  Y calories to [estimated] goal, Z to burn") and scales the bar to the
   *  same effective targets. */
  summary?: 'default' | 'remaining'
}) {
  const hasBurn = burn !== null && burn !== undefined && burn > 0

  const useEstimatedGoal =
    summary === 'remaining' &&
    endOfDayGoalEstimate !== null &&
    endOfDayGoalEstimate !== undefined &&
    endOfDayGoalEstimate > 0 &&
    (!hasBurn || endOfDayGoalEstimate > goal)
  const useEstimatedBurn =
    summary === 'remaining' &&
    endOfDayBurnEstimate !== null &&
    endOfDayBurnEstimate !== undefined &&
    endOfDayBurnEstimate > 0 &&
    (!hasBurn || endOfDayBurnEstimate > burn!)

  const barGoal = useEstimatedGoal ? endOfDayGoalEstimate! : goal
  const barBurn = useEstimatedBurn ? endOfDayBurnEstimate! : hasBurn ? burn! : null
  const hasBarBurn = barBurn !== null && barBurn > 0

  // Scale to whatever the day actually reached, so nothing is drawn off the end.
  const ceiling = Math.max(barGoal, hasBarBurn ? barBurn! : 0, calories) || 1
  const at = (n: number) => Math.min(Math.max((n / ceiling) * 100, 0), 100)
  const pct = (n: number) => `${at(n)}%`

  // The two lines in the order they actually fall. Normally the goal is the
  // lower one — it is the burn minus a deficit — but on a quiet day with a
  // fixed goal the burn comes in under it, and assuming otherwise made the
  // bands overlap and count the same calories twice.
  const lo = hasBarBurn ? Math.min(barGoal, barBurn!) : barGoal
  const hi = hasBarBurn ? Math.max(barGoal, barBurn!) : barGoal

  const first = Math.min(calories, lo)
  const middle = Math.max(Math.min(calories, hi) - lo, 0)
  const last = Math.max(calories - hi, 0)

  const eatenRounded = Math.round(calories)
  const goalDiff = Math.round(barGoal) - eatenRounded
  const burnDiff = hasBarBurn ? Math.round(barBurn!) - eatenRounded : null

  // Said as a figure rather than a verdict — the bar already carries the colour.
  const soFar = goalFromBurnSoFar ? ' so far' : ''
  const standing =
    hasBurn && calories > burn!
      ? `${fmt(calories - burn!)} over burn${soFar}`
      : calories > goal
        ? `${fmt(calories - goal)} over ${goalFromBurnSoFar ? 'so far' : 'goal'}`
        : `${fmt(goal - calories)} to goal${soFar}`

  const hasEstimate = endOfDayGoalEstimate !== null && endOfDayGoalEstimate !== undefined
  // Each part is a figure and its label. The estimate's label has a phone
  // form: "EOD Estimate" there, "End of Day Goal Estimate" from sm up (HUD-479).
  type Part = { figure: string; label: string; short?: string }
  const parts: Part[] = hasEstimate
    ? [
        { figure: fmt(endOfDayGoalEstimate), label: 'End of Day Goal Estimate', short: 'EOD Estimate' },
        ...(activeCalories !== null && activeCalories !== undefined
          ? [{ figure: fmt(activeCalories), label: 'Active' }]
          : []),
      ]
    : (aside || standing).split(' · ').map((part) => ({ figure: part, label: '' }))

  // The burn marker earns its place only when it falls INSIDE the track.
  //
  // Burn is usually the largest of the three, so it is usually the ceiling —
  // and a marker at the ceiling is a hairline flush against the right-hand
  // end, drawing a border rather than marking a threshold. It reappears on its
  // own when something overtakes it: a day eaten past the burn, or a fixed
  // goal set above it.
  const burnInside = hasBarBurn && at(barBurn!) < 99.5

  return (
    <div>
      {summary !== 'remaining' ? (
        <>
          {/* Two treatments, and only two: the figure that moves during the day,
              and the frame it is read against. */}
          {/* Wraps on a phone (HUD-275): the aside drops to its own line, right
              aligned, and breaks only between its " · " parts, never inside one.
              Unwrappable, it made the whole page wider than the screen. */}
          <div className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-0.5 mb-2">
            {/* Each figure with its label is one unbreakable part; the burn
                parenthetical drops to its own line before anything is cut (HUD-290). */}
            <span className="text-xl sm:text-2xl font-bold text-neutral-900 dark:text-white tabular-nums">
              <span className="whitespace-nowrap">
                {fmt(calories)}
                <span className="text-sm font-normal text-neutral-500 dark:text-neutral-400">
                  {' / '}{fmt(goal)} Goal
                </span>
              </span>
              {hasBurn && ' '}
              {hasBurn && (
                <span className="whitespace-nowrap text-sm font-normal text-neutral-500 dark:text-neutral-400">
                  ({fmt(burn!)} Total Burn)
                </span>
              )}
            </span>
            {/* With the estimate, a phone gives the aside its own line, left
                aligned under the goal (HUD-479); from sm up it sits on the right,
                as before. */}
            <span
              data-meter-aside
              className={`min-w-0 text-sm text-neutral-500 dark:text-neutral-400 tabular-nums ${
                hasEstimate ? 'basis-full sm:basis-auto sm:ml-auto text-left sm:text-right' : 'ml-auto text-right'
              }`}
            >
              {parts.map((part, i) => (
                <span key={i}>
                  {i > 0 && ' · '}
                  <span className="whitespace-nowrap">
                    {part.figure}
                    {part.label && ' '}
                    {part.short ? (
                      <>
                        <span className="sm:hidden">{part.short}</span>
                        <span className="hidden sm:inline">{part.label}</span>
                      </>
                    ) : (
                      part.label
                    )}
                  </span>
                </span>
              ))}
            </span>
          </div>
        </>
      ) : (
        <p className="mb-2 text-sm text-neutral-500 dark:text-neutral-400 tabular-nums">
          <span className="text-xl sm:text-2xl font-bold text-neutral-900 dark:text-white">
            {fmt(eatenRounded)}
          </span>{' '}
          {calWord(eatenRounded)} eaten, {fmt(Math.abs(goalDiff))} {calWord(Math.abs(goalDiff))}{' '}
          {goalDiff >= 0 ? 'to' : 'over'} {useEstimatedGoal ? 'estimated goal' : 'goal'}
          {burnDiff !== null && (
            <>
              , {fmt(Math.abs(burnDiff))} {burnDiff >= 0 ? 'to' : 'over'} burn
            </>
          )}
        </p>
      )}

      {/* The outer box is the positioning context and is NOT clipped, so the
          goal line can stand proud of the track. The track clips the bands. */}
      <div className="relative h-4">
        <div className="absolute inset-0 rounded-full bg-neutral-200 dark:bg-neutral-800 overflow-hidden">
          {/* inset-0, not inset-y-0: the children's widths are percentages,
              and a shrink-to-fit box gives them nothing to be a percentage of. */}
          <div className="absolute inset-0 flex">
            <div style={{ width: pct(first), backgroundColor: GOOD }} />
            <div style={{ width: pct(middle), backgroundColor: OK }} />
            <div style={{ width: pct(last), backgroundColor: BAD }} />
          </div>
        </div>

        {/* The goal: taller than the track and solid, so it reads as a line
            rather than a seam even where it lands on the green band. The only
            coloured mark on the track, which is what identifies it. */}
        <div
          className="absolute -top-1.5 -bottom-1.5 w-[3px] rounded-sm"
          style={{ left: pct(barGoal), marginLeft: -1.5, backgroundColor: GOOD }}
        />
        {burnInside && (
          <div
            className="absolute inset-y-0 w-px bg-neutral-400 dark:bg-neutral-500"
            style={{ left: pct(barBurn!) }}
          />
        )}
      </div>
    </div>
  )
}
