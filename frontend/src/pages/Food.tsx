import { useState, useRef, useEffect, lazy, Suspense } from 'react'
import { DomainImportStrip } from '../components/import/DomainImportStrip'
import { useToday, localDay, shiftDay } from '../hooks/useToday'
import { useSearchParams } from 'react-router-dom'
import {
  useFoodLog,
  useDeleteFoodLog,
  useDailyNutrition,
  useRefreshOnNutritionImport,
  useCaffeineReport,
  useAlcoholReport,
  useFoodGoals,
  useEnergyBalance,
  formatCalories,
  formatMacro,
  MEAL_LABELS,
  MEAL_ORDER,
  type MealType,
  type FoodLogEntry,
  useCalorieBalance,
} from '../hooks/useFood'
import { ImportedNutrition } from '../components/ImportedNutrition'
import { EmptyState } from '../components/common/EmptyState'
import { SkeletonBlock } from '../components/common/ModuleSkeleton'
import { EnergyBalance } from '../components/EnergyBalance'
import { DayWorkouts } from '../components/workouts/DayWorkouts'
import { MacroBars } from '../components/common/MacroBars'
import { CalorieMeter } from '../components/common/CalorieMeter'
import { formatDay } from '../lib/datetime'
import { toTitleCase } from '../components/food/foodUtils'
import { CaffeineReportCard, AlcoholReportCard } from '../components/food/FoodReports'
import { NutritionLabelModal } from '../components/food/NutritionLabelModal'

const FoodEstimateModal = lazy(() =>
  import('../components/food/FoodEstimateModal').then((m) => ({ default: m.FoodEstimateModal }))
)

function formatDate(dateStr: string): string {
  // This page had the `+ 'T00:00:00'` trick and was one of the few that was
  // already right. Same behaviour, via the shared helper, so there is one
  // place that knows why it is needed.
  return formatDay(dateStr, {
    weekday: 'long',
    month: 'long',
    day: 'numeric',
    year: 'numeric',
  })
}

function DateNavigator({
  date,
  onDateChange,
  todayDate,
}: {
  date: string
  onDateChange: (date: string) => void
  /** Today where he is, per the server. Undefined until it resolves, in
   *  which case the UTC date stands in — the old behavior. */
  todayDate?: string
}) {
  // Do the arithmetic entirely in UTC: parsing as local midnight then
  // formatting back via toISOString() shifts the date in +UTC timezones
  // (e.g. London BST), which skipped a day on each step.
  const goToPrevDay = () => {
    onDateChange(shiftDay(date, -1))
  }

  const goToNextDay = () => {
    onDateChange(shiftDay(date, 1))
  }

  const goToToday = () => {
    onDateChange(todayDate ?? localDay())
  }

  const isToday = date === (todayDate ?? localDay())

  return (
    <div className="flex items-center justify-between">
      <button
        onClick={goToPrevDay}
        className="p-2 text-neutral-600 dark:text-neutral-400 hover:text-neutral-900 dark:hover:text-white hover:bg-neutral-100 dark:hover:bg-neutral-700 rounded-lg transition-colors"
      >
        <svg className="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
          <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M15 19l-7-7 7-7" />
        </svg>
      </button>
      <div className="text-center">
        <div className="text-lg font-semibold text-neutral-900 dark:text-white">{formatDate(date)}</div>
        {!isToday && (
          <button
            onClick={goToToday}
            className="text-sm text-neutral-900 dark:text-white hover:underline"
          >
            Go to today
          </button>
        )}
      </div>
      <button
        onClick={goToNextDay}
        className="p-2 text-neutral-600 dark:text-neutral-400 hover:text-neutral-900 dark:hover:text-white hover:bg-neutral-100 dark:hover:bg-neutral-700 rounded-lg transition-colors"
      >
        <svg className="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
          <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M9 5l7 7-7 7" />
        </svg>
      </button>
    </div>
  )
}

function NutritionSummary({
  calories,
  protein,
  carbs,
  fat,
  fiber,
  calorieGoal = 2000,
  totalBurn = null,
  endOfDayGoalEstimate = null,
  activeCalories = null,
  goalFromBurnSoFar = false,
  proteinGoal,
  carbsGoal,
  fatGoal,
  fiberGoal,
}: {
  calories: number
  protein: number
  carbs: number
  fat: number
  fiber: number
  calorieGoal?: number
  totalBurn?: number | null
  endOfDayGoalEstimate?: number | null
  activeCalories?: number | null
  goalFromBurnSoFar?: boolean
  proteinGoal?: number
  carbsGoal?: number
  fatGoal?: number
  fiberGoal?: number
}) {
  return (
    <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-4">
      <div className="mb-4">
        <CalorieMeter
          calories={calories}
          goal={calorieGoal}
          burn={totalBurn}
          endOfDayGoalEstimate={endOfDayGoalEstimate}
          activeCalories={activeCalories}
          goalFromBurnSoFar={goalFromBurnSoFar}
        />
      </div>

      {/* Macros as the dashboard's widget slab: one divided surface, the
          figure against its goal so the number has something to mean. */}
      {/* The dashboard's bars, not a second way of drawing the same four
          numbers. */}
      <MacroBars
        protein={protein} carbs={carbs} fat={fat} fiber={fiber}
        proteinGoal={proteinGoal} carbsGoal={carbsGoal}
        fatGoal={fatGoal} fiberGoal={fiberGoal}
      />
    </div>
  )
}

/** Height-matched placeholder for NutritionSummary (CalorieMeter + MacroBars)
 *  so Breakfast and the EOD estimate never jump as nutrition/energy resolve. */
function NutritionSummarySkeleton() {
  return (
    <div
      aria-busy="true"
      aria-label="Loading daily nutrition summary"
      className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-4"
    >
      <div className="mb-4" aria-hidden="true">
        <div className="flex items-baseline justify-between gap-3 mb-2">
          <SkeletonBlock className="h-7 w-48" />
          <SkeletonBlock className="h-4 w-36" />
        </div>
        <SkeletonBlock className="h-4 w-full rounded-full" />
      </div>
      <div className="grid grid-cols-2 sm:grid-cols-4 gap-3" aria-hidden="true">
        {Array.from({ length: 4 }, (_, i) => (
          <div key={i} className="space-y-1.5">
            <div className="flex items-baseline justify-between">
              <SkeletonBlock className="h-3 w-12" />
              <SkeletonBlock className="h-3 w-14" />
            </div>
            <SkeletonBlock className="h-1.5 w-full rounded-full" />
          </div>
        ))}
      </div>
    </div>
  )
}


function MealSection({
  meal,
  entries,
  onAdd,
  onDelete,
  onEdit,
  onView,
}: {
  meal: MealType
  entries: FoodLogEntry[]
  onAdd: () => void
  onDelete: (id: number) => void
  onEdit: (entry: FoodLogEntry) => void
  onView: (entry: FoodLogEntry) => void
}) {
  const { label } = MEAL_LABELS[meal]
  const totalCalories = entries.reduce((sum, e) => sum + (e.calories || 0) * e.servings, 0)

  return (
    <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800">
      <div className="flex items-center justify-between p-4 border-b border-neutral-200 dark:border-neutral-800">
        <div className="flex items-baseline gap-2">
          <span className="text-[11px] font-semibold uppercase tracking-[0.14em] text-neutral-900 dark:text-white">{label}</span>
          <span className="text-xs tabular-nums text-neutral-400 dark:text-neutral-500">
            {formatCalories(totalCalories)} cal
          </span>
        </div>
        <button
          onClick={onAdd}
          className="flex items-center gap-1 px-3 py-1.5 text-sm font-medium text-neutral-900 dark:text-white hover:bg-neutral-100 dark:hover:bg-neutral-900 rounded-lg transition-colors"
        >
          <svg className="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24">
            <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M12 4v16m8-8H4" />
          </svg>
          Add
        </button>
      </div>

      <div className="divide-y divide-neutral-100 dark:divide-neutral-700">
        {entries.length === 0 ? (
          <div className="p-4 text-center text-neutral-500 dark:text-neutral-400 text-sm">
            No foods logged
          </div>
        ) : (
          entries.map((entry) => (
            <FoodEntryRow
              key={entry.id}
              entry={entry}
              onDelete={() => onDelete(entry.id)}
              onEdit={() => onEdit(entry)}
              onView={() => onView(entry)}
            />
          ))
        )}
      </div>
    </div>
  )
}

function FoodEntryRow({
  entry,
  onDelete,
  onEdit,
  onView,
}: {
  entry: FoodLogEntry
  onDelete: () => void
  onEdit: () => void
  onView: () => void
}) {
  const totalCalories = (entry.calories || 0) * entry.servings

  return (
    <div className="flex items-center justify-between p-3 hover:bg-neutral-50 dark:hover:bg-neutral-700/50 group">
      <button
        onClick={onView}
        className="flex-1 min-w-0 text-left"
        title="View nutrition facts"
      >
        <div className="flex-1 min-w-0">
        <div className="flex items-center gap-2">
          <span className="font-medium text-neutral-900 dark:text-white truncate hover:opacity-60 transition-colors">
            {toTitleCase(entry.food_name)}
          </span>
          {entry.servings !== 1 && (
            <span className="text-xs text-neutral-500 dark:text-neutral-400">
              x{entry.servings}
            </span>
          )}
        </div>
        {/* Label/value pairs separated by whitespace, as on the wiki daily
            note — the pipe-delimited run read as one long string. */}
        <div className="mt-0.5 flex items-baseline gap-x-3 gap-y-0.5 flex-wrap text-[10px] leading-none">
          {([
            ['cal', formatCalories(totalCalories)],
            entry.protein != null ? ['p', formatMacro(entry.protein * entry.servings)] : null,
            entry.carbs != null ? ['c', formatMacro(entry.carbs * entry.servings)] : null,
            entry.fat != null ? ['f', formatMacro(entry.fat * entry.servings)] : null,
            entry.fiber != null ? ['fib', formatMacro(entry.fiber * entry.servings)] : null,
          ].filter(Boolean) as Array<[string, string]>).map(([k, v]) => (
            <span key={k} className="inline-flex items-baseline gap-1 whitespace-nowrap">
              <span className="uppercase tracking-[0.1em] text-neutral-400 dark:text-neutral-600">{k}</span>
              <span className="tabular-nums text-neutral-700 dark:text-neutral-300">{v}</span>
            </span>
          ))}
        </div>
        </div>
      </button>
      <div className="flex items-center gap-1 opacity-0 group-hover:opacity-100 transition-opacity">
        <button
          onClick={onEdit}
          className="p-1.5 text-neutral-400 hover:text-neutral-600 dark:hover:text-neutral-300"
          title="Edit"
        >
          <svg className="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24">
            <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M15.232 5.232l3.536 3.536m-2.036-5.036a2.5 2.5 0 113.536 3.536L6.5 21.036H3v-3.572L16.732 3.732z" />
          </svg>
        </button>
        <button
          onClick={onDelete}
          className="p-1.5 text-neutral-400 hover:text-red-600 dark:hover:text-red-400"
          title="Delete"
        >
          <svg className="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24">
            <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M6 18L18 6M6 6l12 12" />
          </svg>
        </button>
      </div>
    </div>
  )
}

/** Best guess at which meal you're logging based on the time of day —
 * mirrors the mobile app's openAdd() so a deep link without an explicit
 * meal still lands somewhere sensible. */
function mealForNow(): MealType {
  const h = new Date().getHours()
  if (h < 11) return 'breakfast'
  if (h < 15) return 'lunch'
  if (h < 21) return 'dinner'
  return 'snacks'
}

export default function Food() {
  // Honour a ?date=YYYY-MM-DD deep link (e.g. clicking a day on the
  // dashboard's calorie deficit/surplus graph — issue #30); fall back to today.
  // Seeded with the UTC date and corrected once the server says where he is.
  // A ?date= deep link always wins and is never corrected.
  const deepLinked = useRef(
    /^\d{4}-\d{2}-\d{2}$/.test(
      new URLSearchParams(window.location.search).get('date') ?? ''),
  )
  const [date, setDate] = useState(() => {
    const param = new URLSearchParams(window.location.search).get('date')
    return param && /^\d{4}-\d{2}-\d{2}$/.test(param) ? param : localDay()
  })
  const { data: today } = useToday()
  const correctedTo = useRef<string | null>(null)
  useEffect(() => {
    // Only move the view off the UTC date, and only once — otherwise paging
    // back to an earlier day would be yanked forward on every refetch.
    if (!today?.date || deepLinked.current) return
    if (correctedTo.current === today.date) return
    if (date === localDay() && today.date !== date) {
      correctedTo.current = today.date
      setDate(today.date)
    }
  }, [today?.date, date])
  const [addingToMeal, setAddingToMeal] = useState<MealType | null>(null)
  const [editingEntry, setEditingEntry] = useState<FoodLogEntry | null>(null)
  const [viewingEntry, setViewingEntry] = useState<FoodLogEntry | null>(null)
  const [searchParams, setSearchParams] = useSearchParams()

  // Deep link from the home-screen widget's "+" lands here as
  // /food?add=1[&meal=lunch]. Open the add-food modal once, then strip the
  // params so refreshes / back-navigation don't reopen it.
  useEffect(() => {
    if (searchParams.get('add') == null) return
    const mealParam = searchParams.get('meal') as MealType | null
    const meal = mealParam && MEAL_ORDER.includes(mealParam) ? mealParam : mealForNow()
    setAddingToMeal(meal)
    const next = new URLSearchParams(searchParams)
    next.delete('add')
    next.delete('meal')
    setSearchParams(next, { replace: true })
  }, [searchParams, setSearchParams])

  useRefreshOnNutritionImport()
  const { data: foodLog, isLoading: isLoadingLog } = useFoodLog(date)
  const { data: nutrition, isLoading: isLoadingNutrition } = useDailyNutrition(date)
  const { data: caffeine } = useCaffeineReport(date)
  const { data: alcohol, isLoading: isLoadingAlcohol } = useAlcoholReport(date)
  const { data: foodGoals } = useFoodGoals()
  // The same figures the ledger at the bottom of the page shows; the summary
  // needs the measured burn to draw its middle band.
  const { data: energy, isLoading: isLoadingEnergy } = useEnergyBalance(date)
  // Nothing logged in the last 30 days reads as a new account: the page
  // leads with what it does and the two things that start it, and the
  // caffeine and alcohol cards — all zeros — wait until there's food.
  const { data: balance } = useCalorieBalance(30)
  const newcomer = !!balance && !balance.daily.some((d) => d.consumed > 0)
  const deleteFoodLog = useDeleteFoodLog()

  // Use the per-day activity-adjusted calorie goal. The daily summary carries
  // the goal adjusted by THAT day's Oura active calories, so historical days
  // show their own adjusted target (not just today). Fall back to the goals
  // endpoint / base goal while the summary is loading. Today's goal moves with
  // the burn, so the response carrying the estimate goes first (HUD-458).
  const calorieGoal =
    energy?.goal?.adjusted_calorie_goal ||
    nutrition?.adjusted_calorie_goal ||
    foodGoals?.adjusted_calorie_goal ||
    foodGoals?.calorie_goal ||
    2000

  const handleDelete = async (id: number) => {
    if (confirm('Delete this entry?')) {
      await deleteFoodLog.mutateAsync({ id, log_date: date })
    }
  }

  const handleEdit = (entry: FoodLogEntry) => {
    setEditingEntry(entry)
    setAddingToMeal(entry.meal as MealType)
  }

  const handleView = (entry: FoodLogEntry) => {
    setViewingEntry(entry)
  }

  const handleCloseModal = () => {
    setAddingToMeal(null)
    setEditingEntry(null)
  }

  return (
    <div className="space-y-6">
        <h1 className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white">Food Log</h1>

      <DomainImportStrip domains="food" />

      {/* Date Navigator */}
      <DateNavigator date={date} onDateChange={setDate} todayDate={today?.date} />

      {/* Daily Summary */}
      {isLoadingNutrition || isLoadingEnergy ? (
        <NutritionSummarySkeleton />
      ) : nutrition ? (
        <NutritionSummary
          calories={nutrition.total_calories}
          protein={nutrition.total_protein}
          carbs={nutrition.total_carbs}
          fat={nutrition.total_fat}
          fiber={nutrition.total_fiber}
          calorieGoal={calorieGoal}
          totalBurn={energy?.burn?.total_calories ?? null}
          endOfDayGoalEstimate={energy?.goal?.end_of_day_goal_estimate ?? null}
          activeCalories={energy?.burn?.active_calories ?? null}
          goalFromBurnSoFar={energy?.goal?.burn_basis === 'so_far'}
          proteinGoal={foodGoals?.protein_goal}
          carbsGoal={foodGoals?.carbs_goal}
          fatGoal={foodGoals?.fat_goal}
          fiberGoal={foodGoals?.fiber_goal}
        />
      ) : null}

      {newcomer && (
        <EmptyState
          title="Nothing logged yet"
          body="Describe a meal, photograph it or scan a barcode, and it's estimated into calories, protein, carbs, fat and fiber."
          actions={[
            { label: 'Log food', onClick: () => setAddingToMeal(mealForNow()) },
            { label: 'Import your history', to: '/upload?type=nutrition&from=empty_state' },
            ...(foodGoals?.is_set ? [] : [{ label: 'Set food goals', to: '/settings#goals' }]),
          ]}
        />
      )}

      {/* Meal Sections */}
      {isLoadingLog ? (
        <div className="space-y-4" aria-busy="true" aria-label="Loading meals">
          {MEAL_ORDER.map((meal) => (
            <div
              key={meal}
              className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800"
            >
              <div className="flex items-center justify-between p-4 border-b border-neutral-200 dark:border-neutral-800">
                <div className="flex items-baseline gap-2">
                  <span className="text-[11px] font-semibold uppercase tracking-[0.14em] text-neutral-900 dark:text-white">
                    {MEAL_LABELS[meal].label}
                  </span>
                  <SkeletonBlock className="h-3 w-12" />
                </div>
                <SkeletonBlock className="h-7 w-14 rounded-lg" />
              </div>
              <div className="p-4 flex items-center justify-between gap-4" aria-hidden="true">
                <SkeletonBlock className="h-4 w-44" />
                <SkeletonBlock className="h-4 w-14" />
              </div>
            </div>
          ))}
        </div>
      ) : (
        <div className="space-y-4">
          {MEAL_ORDER.map((meal) => (
            <MealSection
              key={meal}
              meal={meal}
              entries={foodLog?.meals[meal] || []}
              onAdd={() => setAddingToMeal(meal)}
              onDelete={handleDelete}
              onEdit={handleEdit}
              onView={handleView}
            />
          ))}
        </div>
      )}

      {/* The day's sessions, below what was eaten (HUD-476) */}
      {!newcomer && <DayWorkouts date={date} />}

      {/* What other apps logged in Apple Health, by app; read-only */}
      <ImportedNutrition
        items={foodLog?.imported ?? nutrition?.imported}
        bothSources={nutrition?.both_sources}
      />

      {/* Caffeine report */}
      {!newcomer && <CaffeineReportCard report={caffeine} />}

      {/* Alcohol report */}
      {!newcomer && <AlcoholReportCard report={alcohol} isLoading={isLoadingAlcohol} />}

      {/* The arithmetic behind the day's target, last on the page */}
      <EnergyBalance date={date} />

      {/* Add Food Modal */}
      {addingToMeal && (
        <Suspense fallback={null}><FoodEstimateModal
          meal={addingToMeal}
          date={date}
          onClose={handleCloseModal}
          editEntry={editingEntry}
        /></Suspense>
      )}

      {/* Nutrition Label Modal */}
      {viewingEntry && (
        <NutritionLabelModal
          entry={viewingEntry}
          onClose={() => setViewingEntry(null)}
        />
      )}
    </div>
  )
}
