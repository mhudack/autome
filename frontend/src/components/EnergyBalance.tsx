import { useEnergyBalance } from '../hooks/useFood'
import { useUnits } from '../hooks/useUnits'
import { formatBodyWeight } from '../lib/units'
import { ModuleSkeleton } from './common/ModuleSkeleton'

/** The arithmetic behind the day's calorie target.
 *
 * The rest of the page shows one goal figure, which reads as a setting when
 * it is actually a derivation: Oura's measured burn, minus a deficit chosen
 * in settings, under a mode that changes the formula entirely. This is the
 * working shown — a ledger you can check, not a summary you have to trust.
 *
 * The one thing it deliberately does not do is pretend Katch-McArdle drives
 * the target. It doesn't; Oura's total does. Both resting figures sit on the
 * same rows so agreement (or a gap) is a fact you can see.
 */

const fmt = (n: number | null | undefined) =>
  n === null || n === undefined ? '—' : Math.round(n).toLocaleString()

const signed = (n: number | null | undefined) =>
  n === null || n === undefined ? '—' : `${n < 0 ? '−' : '+'}${Math.abs(Math.round(n)).toLocaleString()}`

/** "Aug 14" — the page writes dates in words everywhere else; a raw ISO
 *  string in the middle of a sentence looks like a leaked database value. */
function fmtDay(iso: string): string {
  const d = new Date(`${iso}T12:00:00`)
  return isNaN(d.getTime())
    ? iso
    : d.toLocaleDateString('en-US', { month: 'short', day: 'numeric' })
}

function fmtDuration(seconds: number | null): string {
  if (!seconds) return ''
  const m = Math.round(seconds / 60)
  return m >= 60 ? `${Math.floor(m / 60)}h ${m % 60}m` : `${m}m`
}

/** One line of the ledger. `rule` draws the hairline a sum sits under. */
function Row({
  label,
  value,
  note,
  strong = false,
  rule = false,
  muted = false,
}: {
  label: React.ReactNode
  value: React.ReactNode
  note?: React.ReactNode
  strong?: boolean
  rule?: boolean
  muted?: boolean
}) {
  return (
    <div className={rule ? 'border-t border-neutral-200 dark:border-neutral-800 pt-2 mt-2' : ''}>
      <div className="flex items-baseline justify-between gap-4">
        <span
          className={`text-sm ${
            strong
              ? 'font-medium text-neutral-900 dark:text-white'
              : muted
                ? 'text-neutral-400 dark:text-neutral-500'
                : 'text-neutral-600 dark:text-neutral-400'
          }`}
        >
          {label}
        </span>
        <span
          className={`tabular-nums whitespace-nowrap ${
            strong
              ? 'text-base font-bold text-neutral-900 dark:text-white'
              : muted
                ? 'text-sm text-neutral-400 dark:text-neutral-500'
                : 'text-sm text-neutral-700 dark:text-neutral-300'
          }`}
        >
          {value}
        </span>
      </div>
      {note && (
        <p className="text-[11px] text-neutral-400 dark:text-neutral-500 mt-0.5 pr-4">{note}</p>
      )}
    </div>
  )
}

function Group({ title, meta, children }: { title: string; meta?: React.ReactNode; children: React.ReactNode }) {
  return (
    <div>
      <div className="flex items-baseline justify-between gap-3 mb-2">
        <h3 className="text-[11px] uppercase tracking-[0.14em] font-semibold text-neutral-500 dark:text-neutral-400">
          {title}
        </h3>
        {meta && (
          <span className="text-[10px] uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500">
            {meta}
          </span>
        )}
      </div>
      <div className="space-y-1.5">{children}</div>
    </div>
  )
}

const MODE_LABEL: Record<string, string> = {
  fixed: 'fixed',
  activity: 'activity',
  deficit: 'deficit',
}

export function EnergyBalance({ date }: { date: string }) {
  const { data, isLoading, isError } = useEnergyBalance(date)
  const wu = useUnits().body_weight

  if (isLoading && !data) {
    return <ModuleSkeleton title="The Math" minHeightClass="min-h-[280px]" lines={4} />
  }

  if (isError || !data) return null

  const { body, bmr, burn, goal, intake, workouts } = data
  const hasBurn = burn.total_calories > 0
  const estimate = goal.mode === 'deficit' ? goal.end_of_day_goal_estimate ?? null : null
  const estimateRows = estimate !== null && (
    <>
      <Row label="End of Day Goal Estimate" value={fmt(estimate)} muted />
      {goal.end_of_day_burn_estimate !== null && goal.end_of_day_burn_estimate !== undefined && (
        <Row
          label="End of Day Burn Estimate"
          value={fmt(goal.end_of_day_burn_estimate)}
          note="Resting + active so far + typical active still to come"
          muted
        />
      )}
    </>
  )

  return (
    <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-5 sm:p-6">
      <div className="flex items-baseline justify-between gap-3 mb-5">
        <h2 className="text-xs uppercase tracking-[0.18em] font-semibold text-neutral-900 dark:text-white">
          The Math
        </h2>
        <span className="text-[10px] uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500">
          how today's target is built
        </span>
      </div>

      <div className="grid grid-cols-1 md:grid-cols-2 gap-x-10 gap-y-6">
        {/* Resting */}
        <Group title="Resting burn" meta={bmr.formula}>
          {bmr.value ? (
            <>
              <Row
                label={
                  <>
                    {/* units-ok: Katch-McArdle is defined in kg, so the
                        formula keeps the kg figure; the person's unit
                        follows it when it isn't kg (HUD-425). */}
                    370 + 21.6 × {body.lean_mass_kg} kg lean
                    {wu !== 'kg' && body.lean_mass_kg != null && <> ({formatBodyWeight(body.lean_mass_kg, wu)})</>}
                  </>
                }
                value={`${fmt(bmr.value)} kcal`}
                note={
                  body.measured_on
                    ? `${formatBodyWeight(body.weight_kg, wu)} at ${body.fat_ratio}% fat, weighed ${fmtDay(body.measured_on)}`
                    : undefined
                }
              />
              {bmr.oura_implied_resting !== null && (
                <Row label="Oura's implied resting" value={fmt(bmr.oura_implied_resting)} muted />
              )}
            </>
          ) : (
            <Row
              label="No body composition on record"
              value="—"
              muted
            />
          )}
        </Group>

        {/* Burn */}
        <Group title="Burn" meta="Oura">
          {hasBurn ? (
            <>
              <Row label="Resting" value={fmt(burn.resting_calories)} />
              <Row label="Active" value={signed(burn.active_calories)} />
              <Row label="Oura total burn" value={fmt(burn.total_calories)} strong rule />
              {workouts.length > 0 ? (
                <div className="pt-2 space-y-0.5">
                  <div className="text-[10px] uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500 pb-0.5">
                    Workouts, included in active
                  </div>
                  {workouts.map((w, i) => (
                    <div
                      key={i}
                      className="flex items-baseline justify-between gap-3 text-[11px] text-neutral-400 dark:text-neutral-500"
                    >
                      <span className="truncate">
                        {w.name}
                        {w.duration_seconds ? ` · ${fmtDuration(w.duration_seconds)}` : ''}
                      </span>
                      <span className="tabular-nums whitespace-nowrap">
                        {w.calories ? `${fmt(w.calories)} kcal` : ''}
                      </span>
                    </div>
                  ))}
                </div>
              ) : (
                <p className="text-[10px] uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500 pt-2">
                  No workouts logged
                </p>
              )}
            </>
          ) : (
            <Row
              label="No Oura data for this day"
              value="—"
              muted
            />
          )}
        </Group>

        {/* Target. Oura's total burn appears in every branch, whether or not
            the mode uses it — it's the day's headline figure, and leaving it
            out of two modes made the same number appear and disappear
            depending on a setting. */}
        <Group title="Target" meta={`${MODE_LABEL[goal.mode]} mode`}>
          {estimate !== null && hasBurn ? (
            <>
              <Row label="Burned so far" value={fmt(burn.total_calories)} />
              <Row label="Programmed deficit" value={signed(-goal.calorie_deficit)} />
              <Row label="Today's goal" value={fmt(goal.adjusted_calorie_goal)} strong rule />
              {goal.floored && (
                <p className="text-[11px] text-neutral-400 dark:text-neutral-500">
                  {estimate > goal.min_deficit_goal
                    ? `Floored at ${fmt(goal.min_deficit_goal)} until burn so far reaches ${fmt(goal.min_deficit_goal + Math.max(0, goal.calorie_deficit))}`
                    : `Floored at ${fmt(goal.min_deficit_goal)} — the full deficit would go below it.`}
                </p>
              )}
              {estimateRows}
            </>
          ) : goal.mode === 'deficit' && goal.planning_burn ? (
            <>
              {/* 'typical' is now only a day not yet reached (HUD-458). */}
              {goal.burn_basis === 'typical' ? (
                <>
                  <Row
                    label="Typical day's burn"
                    value={fmt(goal.planning_burn)}
                    note={`25th percentile of ${goal.typical_days} days`}
                  />
                  <Row label="Burned so far" value={fmt(burn.total_calories)} muted />
                </>
              ) : goal.burn_basis === 'so_far' ? (
                <>
                  <Row label="Burned so far" value={fmt(burn.total_calories)} />
                  {goal.typical_burn !== null && (
                    <Row label="Typical day's burn" value={fmt(goal.typical_burn)} muted />
                  )}
                </>
              ) : (
                <Row label="Oura total burn" value={fmt(burn.total_calories)} />
              )}
              <Row label="Programmed deficit" value={signed(-goal.calorie_deficit)} />
              <Row label="Today's goal" value={fmt(goal.adjusted_calorie_goal)} strong rule />
              {goal.floored && (
                <p className="text-[11px] text-neutral-400 dark:text-neutral-500">
                  Floored at {fmt(goal.min_deficit_goal)} — the full deficit would go below it.
                </p>
              )}
            </>
          ) : goal.mode === 'activity' && hasBurn ? (
            <>
              <Row label="Base goal" value={fmt(goal.base_goal)} />
              <Row label="Active calories" value={signed(burn.active_calories)} />
              <Row label="Today's goal" value={fmt(goal.adjusted_calorie_goal)} strong rule />
              <Row
                label="Oura total burn"
                value={fmt(burn.total_calories)}
                muted
              />
            </>
          ) : goal.mode === 'fixed' ? (
            <>
              <Row label="Base goal" value={fmt(goal.base_goal)} />
              <Row
                label="Today's goal"
                value={fmt(goal.adjusted_calorie_goal)}
                strong
                rule
              />
              {hasBurn && (
                <Row
                  label="Oura total burn"
                  value={fmt(burn.total_calories)}
                  muted
                />
              )}
            </>
          ) : (
            /* A mode that needs Oura, on a day Oura has nothing for. The
               backend falls back to the base goal; say so rather than
               rendering another mode's arithmetic. */
            <>
              <Row label="Base goal" value={fmt(goal.base_goal)} />
              <Row label="Today's goal" value={fmt(goal.adjusted_calorie_goal)} strong rule />
              <Row
                label="Oura total burn"
                value="—"
                muted
              />
              {estimateRows}
            </>
          )}
        </Group>

        {/* Intake */}
        <Group title="Intake" meta={`${intake.entries} ${intake.entries === 1 ? 'entry' : 'entries'}`}>
          <Row label="Eaten" value={fmt(intake.calories)} />
          <Row label="Goal" value={fmt(goal.adjusted_calorie_goal)} />
          <Row
            label={
              goal.mode === 'deficit' && goal.burn_basis === 'so_far'
                ? intake.remaining >= 0 ? 'Left so far' : 'Over so far'
                : intake.remaining >= 0 ? 'Left today' : 'Over'
            }
            value={fmt(Math.abs(intake.remaining))}
            strong
            rule
          />
          {intake.net_vs_burn !== null && (
            <Row
              label="Net against burn"
              value={signed(intake.net_vs_burn)}
              muted
            />
          )}
        </Group>
      </div>
    </div>
  )
}
