import { useState, useEffect, useMemo } from 'react'
import { Link } from 'react-router-dom'
import { useFoodGoals, useUpdateFoodGoals, type FoodGoalsUpdate, type GoalMode } from '../hooks/useFood'
import { ACTION_PILL_CLS, FIELD_CLS, togglePillCls } from '../components/common/controls'
import { useWithingsLatest, useBodyTrendHeadlines, useWithingsConnect } from '../hooks/useWithings'
import { ModuleSkeleton } from '../components/common/ModuleSkeleton'
import { MACRO_COLORS } from '../components/charts/colors'
import { useUnits } from '../hooks/useUnits'
import { IS_NATIVE } from '../lib/config'
import { formatBodyWeight, formatBodyWeightRate, fromBodyWeight } from '../lib/units'
import { headlineFigures } from '../lib/bodyTrend'
import { formatDay } from '../lib/datetime'

/*
 * The page answers one question first — what am I aiming for today? — and
 * then has one section per lever: calories, macros, limits. It used to open
 * with body stats, hide the useful calculator behind a disclosure, describe
 * the three calorie modes as three bordered cards, and keep Save at the very
 * bottom, so a change at the top had no visible way to be kept.
 */

// Katch-McArdle when body fat is known (lean mass drives BMR); otherwise a
// rough weight-only estimate.
function calculateBMR(weightKg: number, bodyFatPercent: number | null): number {
  if (bodyFatPercent && bodyFatPercent > 0) {
    const leanBodyMass = weightKg * (1 - bodyFatPercent / 100)
    return Math.round(370 + 21.6 * leanBodyMass)
  }
  return Math.round(weightKg * 22)
}

// BMR + NEAT (~15% of BMR) + thermic effect of food (~10%) + active calories.
function calculateTDEE(bmr: number, avgActiveCalories: number): number {
  return Math.round(bmr + bmr * 0.15 + bmr * 0.1 + avgActiveCalories)
}

// A protein-heavy cut: 2.3 g/kg lean mass protein, 0.8 g/kg body weight fat,
// carbs take the rest (never under 50 g).
function calculateCutMacros(targetCalories: number, weightKg: number, leanMassKg: number) {
  const protein = Math.round(leanMassKg * 2.3)
  const fat = Math.round(weightKg * 0.8)
  const carbs = Math.max(50, Math.round((targetCalories - protein * 4 - fat * 9) / 4))
  return { protein, carbs, fat }
}

const MODES: { value: GoalMode; label: string; desc: string }[] = [
  { value: 'fixed', label: 'Fixed', desc: 'The same target every day.' },
  { value: 'activity', label: 'Plus activity', desc: "Your goal plus that day's active calories from Oura." },
  { value: 'deficit', label: 'Below burn', desc: "That day's total burn from Oura, minus a set deficit. Never below 1,200." },
]

const PRESETS = [
  { label: 'Balanced', protein: 30, carbs: 40, fat: 30 },
  { label: 'High protein', protein: 40, carbs: 35, fat: 25 },
  { label: 'Lower carb', protein: 35, carbs: 25, fat: 40 },
]

// Weekly loss rates offered, in the unit shown: round kg for kg, round pounds
// for lb and stone (HUD-425). The plan's maths converts to kg.
const RATES_KG = [0.25, 0.5, 0.75, 1.0]
const RATES_LB = [0.5, 1, 1.5, 2]

const SECTION_CLS = 'bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-4 sm:p-6'
const H2_CLS = 'text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white'
const NUM_CLS = `${FIELD_CLS} w-24 py-1.5 text-right tabular-nums`
const RANGE_CLS = 'w-full accent-neutral-900 dark:accent-white cursor-pointer'

const fmt = (n: number) => Math.round(n).toLocaleString('en-US')

/** `embedded`: drawn inside Settings' Goals group, which carries the title. */
export default function FoodGoals({ embedded = false }: { embedded?: boolean } = {}) {
  const withingsConnect = useWithingsConnect()
  const { data: goals, isLoading: goalsLoading } = useFoodGoals()
  const { data: withingsLatest } = useWithingsLatest()
  const bodyTrend = useBodyTrendHeadlines()
  const updateGoals = useUpdateFoodGoals()

  // Macros are held as percentages of the calorie goal; grams are derived,
  // so moving the calorie target carries the grams with it.
  const [calorieGoal, setCalorieGoal] = useState(2000)
  const [proteinPct, setProteinPct] = useState(30)
  const [carbsPct, setCarbsPct] = useState(50)
  const [fatPct, setFatPct] = useState(20)
  const [fiberGoal, setFiberGoal] = useState(30)
  const [alcoholGoal, setAlcoholGoal] = useState(14)
  const [goalMode, setGoalMode] = useState<GoalMode>('activity')
  const [calorieDeficit, setCalorieDeficit] = useState(500)
  const [hasChanges, setHasChanges] = useState(false)
  const wu = useUnits().body_weight
  // An index into the offered rates, so a change of unit keeps the choice.
  const [rateIdx, setRateIdx] = useState(1)
  const rates = wu === 'kg' ? RATES_KG : RATES_LB.map(r => fromBodyWeight(r, 'lb'))
  const rate = rates[rateIdx] ?? rates[1]  // kg per week

  const loadFrom = (g: NonNullable<typeof goals>) => {
    setCalorieGoal(g.calorie_goal)
    setProteinPct(g.protein_pct)
    setCarbsPct(g.carbs_pct)
    setFatPct(g.fat_pct)
    setFiberGoal(g.fiber_goal)
    if (g.alcohol_weekly_goal != null) setAlcoholGoal(g.alcohol_weekly_goal)
    setGoalMode(g.goal_mode)
    if (g.calorie_deficit > 0) setCalorieDeficit(g.calorie_deficit)
    setHasChanges(false)
  }
  useEffect(() => { if (goals) loadFrom(goals) }, [goals])  // eslint-disable-line react-hooks/exhaustive-deps

  const touch = () => setHasChanges(true)

  // Body composition, from the scale (same EWMA trend as Dashboard & Body comp).
  // One source for weight and fat %, and nothing until the trend settles, so
  // BMR and the plan don't change under the reader.
  const body = headlineFigures(bodyTrend, { weight: withingsLatest?.weight, fatRatio: withingsLatest?.fat_ratio })
  const weight = body.weight
  const bodyFat = body.fat
  const leanMass = weight ? weight * (1 - (bodyFat ?? 20) / 100) : null
  const bmr = weight ? calculateBMR(weight, bodyFat) : null
  const tdee = bmr ? calculateTDEE(bmr, goals?.today_active_calories || 300) : null

  const isDeficit = goalMode === 'deficit'
  const activeToday = goals?.today_active_calories ?? 0
  const burnToday = goals?.today_total_calories ?? 0

  // Today's target as the form currently stands, so every edit shows its
  // effect at the top before it's saved.
  const today = useMemo(() => {
    if (goalMode === 'deficit') {
      if (burnToday > 0) {
        return { cal: Math.max(1200, burnToday - calorieDeficit), how: `${fmt(burnToday)} burned so far − ${fmt(calorieDeficit)} deficit` }
      }
      return { cal: calorieGoal, how: 'No Oura burn yet today, so the fallback target' }
    }
    if (goalMode === 'activity' && activeToday > 0) {
      return { cal: calorieGoal + activeToday, how: `${fmt(calorieGoal)} goal + ${fmt(activeToday)} active` }
    }
    return { cal: calorieGoal, how: goalMode === 'activity' ? `${fmt(calorieGoal)} goal + no activity yet` : 'Fixed' }
  }, [goalMode, burnToday, activeToday, calorieDeficit, calorieGoal])

  // Grams follow today's target. Protein tops out at a per-kg cap (#41). The
  // server computes it from the latest plausible weigh-in and is what stores
  // the goal, so the preview takes its figure rather than re-deriving one
  // that can land a gram away on a .5 (HUD-128).
  const proteinCap = goals?.protein_cap_g ?? null
  const proteinFromPct = Math.round(today.cal * proteinPct / 100 / 4)
  const proteinCapped = proteinCap != null && proteinFromPct > proteinCap
  const grams = {
    protein: proteinCapped ? proteinCap! : proteinFromPct,
    carbs: Math.round(today.cal * carbsPct / 100 / 4),
    fat: Math.round(today.cal * fatPct / 100 / 9),
  }

  // Editing one share rebalances the other two in proportion, so the three
  // always sum to 100.
  const setMacroPct = (which: 'protein' | 'carbs' | 'fat', raw: number) => {
    const newPct = Math.max(0, Math.min(100, Math.round(raw) || 0))
    const current = { protein: proteinPct, carbs: carbsPct, fat: fatPct }
    const others = (['protein', 'carbs', 'fat'] as const).filter(k => k !== which)
    const otherTotal = current[others[0]] + current[others[1]]
    const remaining = 100 - newPct
    let first = otherTotal <= 0 ? Math.round(remaining / 2) : Math.round(current[others[0]] / otherTotal * remaining)
    first = Math.max(0, Math.min(remaining, first))
    const setters = { protein: setProteinPct, carbs: setCarbsPct, fat: setFatPct }
    setters[which](newPct)
    setters[others[0]](first)
    setters[others[1]](Math.max(0, remaining - first))
    touch()
  }

  const plan = useMemo(() => {
    if (!tdee || !weight || !leanMass) return null
    const dailyDeficit = Math.round(rate * 7700 / 7)  // ~7,700 kcal per kg of fat
    const targetCalories = Math.max(1200, tdee - dailyDeficit)
    return { targetCalories, dailyDeficit, ...calculateCutMacros(targetCalories, weight, leanMass) }
  }, [tdee, weight, leanMass, rate])

  // In "below burn" the plan becomes the deficit; otherwise a fixed target —
  // the plan's maintenance figure already includes activity, so "plus
  // activity" on top of it would count the same calories twice.
  const applyPlan = () => {
    if (!plan) return
    const cal = plan.targetCalories
    const p = Math.round(plan.protein * 4 / cal * 100)
    const f = Math.round(plan.fat * 9 / cal * 100)
    if (isDeficit) setCalorieDeficit(plan.dailyDeficit)
    else { setGoalMode('fixed'); setCalorieGoal(cal) }
    setProteinPct(p)
    setFatPct(f)
    setCarbsPct(Math.max(0, 100 - p - f))
    touch()
  }

  const handleSave = async () => {
    const update: FoodGoalsUpdate = {
      calorie_goal: calorieGoal,
      protein_pct: proteinPct,
      carbs_pct: carbsPct,
      fat_pct: fatPct,
      fiber_goal: fiberGoal,
      alcohol_weekly_goal: alcoholGoal,
      goal_mode: goalMode,
      calorie_deficit: calorieDeficit,
      // Derived mirror for any consumer still reading the boolean.
      activity_adjustment: goalMode === 'activity',
      food_region: goals?.food_region || 'US',
    }
    await updateGoals.mutateAsync(update)
    setHasChanges(false)
  }

  if (goalsLoading) {
    return (
      <div className="space-y-4 pb-4">
        <ModuleSkeleton title="Today's target" minHeightClass="min-h-[168px]" lines={3} />
        <ModuleSkeleton title="Calories" minHeightClass="min-h-[200px]" lines={3} />
        <ModuleSkeleton title="Macros" minHeightClass="min-h-[220px]" lines={4} />
      </div>
    )
  }

  const mode = MODES.find(m => m.value === goalMode)!
  const activePreset = PRESETS.find(p => p.protein === proteinPct && p.carbs === carbsPct && p.fat === fatPct)
  const macroRows = [
    { key: 'protein' as const, label: 'Protein', pct: proteinPct, g: grams.protein },
    { key: 'carbs' as const, label: 'Carbs', pct: carbsPct, g: grams.carbs },
    { key: 'fat' as const, label: 'Fat', pct: fatPct, g: grams.fat },
  ]

  return (
    <div className="space-y-4 pb-4">
      {!embedded && (
        <div className="flex items-baseline justify-between gap-3">
          <h1 className={H2_CLS}>Food goals</h1>
          <Link to="/food" className="text-[10px] uppercase tracking-[0.12em] text-neutral-500 hover:text-neutral-900 dark:hover:text-white">
            Food log
          </Link>
        </div>
      )}

      {/* Today's target — the answer, live as the form changes. */}
      <section className={SECTION_CLS}>
        <div className="text-[10px] font-medium uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500">Today's target</div>
        <div className="mt-1 text-4xl font-bold tabular-nums text-neutral-900 dark:text-white">
          {fmt(today.cal)}<span className="ml-1 text-base font-normal text-neutral-400">cal</span>
        </div>
        <div className="mt-1 text-xs text-neutral-500 dark:text-neutral-400">{today.how}</div>
        <div className="mt-4 grid grid-cols-3 sm:grid-cols-5 border-t border-l border-neutral-100 dark:border-neutral-800">
          {[
            { label: 'Protein', value: `${grams.protein}`, unit: 'g', color: MACRO_COLORS.protein },
            { label: 'Carbs', value: `${grams.carbs}`, unit: 'g', color: MACRO_COLORS.carbs },
            { label: 'Fat', value: `${grams.fat}`, unit: 'g', color: MACRO_COLORS.fat },
            { label: 'Fiber', value: `${fiberGoal}`, unit: 'g min' },
            { label: 'Alcohol', value: `${alcoholGoal}`, unit: '/ week max' },
          ].map(m => (
            <div key={m.label} className="px-3 py-2.5 border-r border-b border-neutral-100 dark:border-neutral-800">
              <div className="flex items-center gap-1.5 text-[10px] font-medium uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500">
                {m.color && <span className="inline-block w-2 h-2 rounded-full" style={{ background: m.color }} />}
                {m.label}
              </div>
              <div className="text-lg font-bold tabular-nums text-neutral-900 dark:text-white">
                {m.value}<span className="ml-0.5 text-xs font-normal text-neutral-400">{m.unit}</span>
              </div>
            </div>
          ))}
        </div>
      </section>

      {/* Calories */}
      <section className={SECTION_CLS}>
        <h2 className={H2_CLS}>Calories</h2>
        <div className="mt-3 flex flex-wrap gap-2">
          {MODES.map(m => (
            <button key={m.value} type="button" className={togglePillCls(goalMode === m.value)}
              onClick={() => { setGoalMode(m.value); touch() }}>
              {m.label}
            </button>
          ))}
        </div>
        <p className="mt-2 text-sm text-neutral-600 dark:text-neutral-300">{mode.desc}</p>

        <div className="mt-4 space-y-4">
          {isDeficit && (
            <NumberSlider label="Deficit" unit="cal" min={0} max={1500} step={50}
              value={calorieDeficit} onChange={v => { setCalorieDeficit(v); touch() }} />
          )}
          <NumberSlider
            label={isDeficit ? 'Before Oura syncs' : goalMode === 'activity' ? 'Base goal' : 'Daily goal'}
            unit="cal" min={1000} max={4000} step={50}
            value={calorieGoal} onChange={v => { setCalorieGoal(v); touch() }} />
        </div>

        {/* Suggest a target from the scale's numbers. */}
        <div className="mt-6 pt-5 border-t border-neutral-100 dark:border-neutral-800">
          <div className="text-[10px] font-medium uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500">Suggest from my body</div>
          {weight && bmr && tdee && plan ? (
            <>
              <p className="mt-1 text-xs text-neutral-500 dark:text-neutral-400 tabular-nums">
                {formatBodyWeight(weight, wu)}{bodyFat ? ` at ${bodyFat.toFixed(1)}% fat` : ''} · BMR {fmt(bmr)} · maintenance about {fmt(tdee)} cal
                {body.fromTrend ? ` · Withings trend${body.asOf ? `, as of ${formatDay(body.asOf, { month: 'short', day: 'numeric', year: 'numeric' })}` : ''}` : ''}
              </p>
              <div className="mt-3 flex flex-wrap items-center gap-2">
                <span className="text-sm text-neutral-600 dark:text-neutral-300 mr-1">Lose</span>
                {rates.map((r, i) => (
                  <button key={i} type="button" className={togglePillCls(rateIdx === i)} onClick={() => setRateIdx(i)}>
                    {formatBodyWeightRate(r, wu)}
                  </button>
                ))}
              </div>
              <div className="mt-3 flex flex-wrap items-center justify-between gap-3">
                <div className="text-sm tabular-nums text-neutral-900 dark:text-white">
                  <span className="font-semibold">{fmt(plan.targetCalories)} cal</span>
                  <span className="text-neutral-500 dark:text-neutral-400"> ({fmt(plan.dailyDeficit)} under maintenance)</span>
                  <span className="text-neutral-500 dark:text-neutral-400"> · {plan.protein} g protein · {plan.carbs} g carbs · {plan.fat} g fat</span>
                </div>
                <button type="button" onClick={applyPlan}
                  className="px-3 py-1.5 rounded-full text-[10px] uppercase tracking-[0.12em] font-medium border border-neutral-900 dark:border-white text-neutral-900 dark:text-white hover:bg-neutral-900 hover:text-white dark:hover:bg-white dark:hover:text-black transition-colors">
                  Use this
                </button>
              </div>
            </>
          ) : body.loading ? null : (
            <p className="mt-1 text-sm text-neutral-600 dark:text-neutral-300">
              Needs your weight and body fat.{' '}
              <button type="button" onClick={() => withingsConnect.mutate('empty_state')}
                className="text-neutral-900 dark:text-white underline decoration-dotted underline-offset-2 hover:decoration-solid">
                Connect Withings
              </button>
            </p>
          )}
        </div>
      </section>

      {/* Macros */}
      <section className={SECTION_CLS}>
        <h2 className={H2_CLS}>Macros</h2>
        <div className="mt-3 flex flex-wrap gap-2">
          {PRESETS.map(p => (
            <button key={p.label} type="button" className={togglePillCls(activePreset === p)}
              onClick={() => { setProteinPct(p.protein); setCarbsPct(p.carbs); setFatPct(p.fat); touch() }}>
              {p.label}
            </button>
          ))}
        </div>

        <div className="mt-4 flex h-2 w-full gap-[2px]">
          {macroRows.map(m => m.pct > 0 && (
            <div key={m.key} className="h-full rounded-full" style={{ width: `${m.pct}%`, background: MACRO_COLORS[m.key] }} />
          ))}
        </div>

        <div className="mt-4 space-y-3">
          {macroRows.map(m => (
            <div key={m.key} className="grid grid-cols-[5rem_1fr_auto] sm:grid-cols-[6.5rem_1fr_auto] items-center gap-3">
              <span className="flex items-center gap-2 text-sm text-neutral-900 dark:text-white">
                <span className="inline-block w-2.5 h-2.5 rounded-full" style={{ background: MACRO_COLORS[m.key] }} />
                {m.label}
              </span>
              <input type="range" min={0} max={100} step={1} value={m.pct} aria-label={`${m.label} percent`}
                onChange={e => setMacroPct(m.key, parseInt(e.target.value))} className={RANGE_CLS} />
              <span className="flex items-center gap-2">
                <input type="number" min={0} max={100} value={m.pct} aria-label={`${m.label} percent`}
                  onChange={e => setMacroPct(m.key, parseInt(e.target.value))}
                  className={`${FIELD_CLS} w-16 py-1.5 text-right tabular-nums`} />
                <span className="w-[4.5rem] whitespace-nowrap text-xs text-neutral-500 dark:text-neutral-400 tabular-nums">% · {m.g} g</span>
              </span>
            </div>
          ))}
        </div>
        {proteinCapped && (
          <p className="mt-3 text-xs text-neutral-500 dark:text-neutral-400">
            Protein capped at {proteinCap} g, {goals?.max_protein_g_per_kg} g/kg of {formatBodyWeight(goals?.body_weight_kg, wu)}.
          </p>
        )}
      </section>

      {/* Limits — fiber is a floor, alcohol a weekly ceiling. */}
      <section className={SECTION_CLS}>
        <h2 className={H2_CLS}>Limits</h2>
        <div className="mt-3 divide-y divide-neutral-100 dark:divide-neutral-800">
          <LimitRow label="Fiber" hint="at least, per day" unit="g"
            value={fiberGoal} onChange={v => { setFiberGoal(v); touch() }} />
          <LimitRow label="Alcohol" hint="at most, per week" unit="drinks"
            value={alcoholGoal} onChange={v => { setAlcoholGoal(v); touch() }} />
        </div>
      </section>

      {/* Save — pinned to the bottom of the screen (above the native app's bottom bar) while there's something to save. */}
      {hasChanges && (
        <div className={`sticky ${IS_NATIVE ? 'bottom-[calc(3.5rem+env(safe-area-inset-bottom))] md:bottom-0 md:pb-[calc(0.75rem+env(safe-area-inset-bottom))]' : 'bottom-0 pb-[calc(0.75rem+env(safe-area-inset-bottom))]'} z-10 -mx-4 sm:mx-0 px-4 sm:px-5 py-3 sm:rounded-2xl border-t sm:border border-neutral-200 dark:border-neutral-800 bg-white/95 dark:bg-black/95 backdrop-blur flex items-center justify-between gap-3`}>
          <span className="text-sm text-neutral-600 dark:text-neutral-300">Unsaved changes</span>
          <span className="flex items-center gap-3">
            <button type="button" onClick={() => goals && loadFrom(goals)}
              className="text-[10px] uppercase tracking-[0.12em] text-neutral-500 hover:text-neutral-900 dark:hover:text-white">
              Discard
            </button>
            <button type="button" onClick={handleSave} disabled={updateGoals.isPending}
              className={`${ACTION_PILL_CLS} disabled:opacity-50`}>
              {updateGoals.isPending ? 'Saving…' : 'Save'}
            </button>
          </span>
        </div>
      )}
    </div>
  )
}

function NumberSlider({ label, unit, min, max, step, value, onChange }: {
  label: string; unit: string; min: number; max: number; step: number
  value: number; onChange: (v: number) => void
}) {
  return (
    <div>
      <div className="flex items-center justify-between gap-3">
        <label className="text-sm text-neutral-900 dark:text-white">{label}</label>
        <span className="flex items-center gap-2">
          <input type="number" min={min} step={step} value={value} aria-label={label}
            onChange={e => onChange(Math.max(0, parseInt(e.target.value) || 0))} className={NUM_CLS} />
          <span className="w-6 text-xs text-neutral-500">{unit}</span>
        </span>
      </div>
      <input type="range" min={min} max={max} step={step} value={Math.min(max, Math.max(min, value))}
        aria-label={label} onChange={e => onChange(parseInt(e.target.value))} className={`mt-2 ${RANGE_CLS}`} />
    </div>
  )
}

function LimitRow({ label, hint, unit, value, onChange }: {
  label: string; hint: string; unit: string; value: number; onChange: (v: number) => void
}) {
  return (
    <div className="py-3 first:pt-0 last:pb-0 flex items-center justify-between gap-3">
      <div>
        <div className="text-sm text-neutral-900 dark:text-white">{label}</div>
        <div className="text-xs text-neutral-500 dark:text-neutral-400">{hint}</div>
      </div>
      <span className="flex items-center gap-2">
        <input type="number" min={0} step={1} value={value} aria-label={label}
          onChange={e => onChange(Math.max(0, parseFloat(e.target.value) || 0))} className={NUM_CLS} />
        <span className="w-12 text-xs text-neutral-500">{unit}</span>
      </span>
    </div>
  )
}
