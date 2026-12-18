import type { FoodLogEntry } from '../../hooks/useFood'
import { AuthedImage } from '../common/AuthedImage'
import { ModalDialog } from '../common/ModalDialog'
import { assetUrl } from '../../lib/config'
import { formatDay } from '../../lib/datetime'
import { ReportProblem } from '../support/SupportKit'
import { toTitleCase } from './foodUtils'

export function NutritionLabelModal({
  entry,
  onClose,
}: {
  entry: FoodLogEntry
  onClose: () => void
}) {
  // Calculate total values based on servings
  const servings = entry.servings
  const calories = (entry.calories || 0) * servings
  const protein = (entry.protein || 0) * servings
  const carbs = (entry.carbs || 0) * servings
  const fat = (entry.fat || 0) * servings
  const fiber = (entry.fiber || 0) * servings
  const sugar = (entry.sugar || 0) * servings
  const sodium = (entry.sodium || 0) * servings
  const caffeine = (entry.caffeine || 0) * servings
  const alcoholDrinks = (entry.alcohol_drinks || 0) * servings

  // Daily values (FDA recommended)
  const dvCalories = 2000
  const dvFat = 78 // g
  const dvCarbs = 275 // g
  const dvFiber = 28 // g
  const dvProtein = 50 // g
  const dvSodium = 2300 // mg

  const pct = (value: number, dv: number) => Math.round((value / dv) * 100)

  return (
    <ModalDialog onClose={onClose} ariaLabel={`Nutrition Facts for ${toTitleCase(entry.food_name)}`} className="w-[calc(100%-2rem)] max-w-sm">
      <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 w-full overflow-hidden max-h-[90vh] overflow-y-auto">
        {/* The photo(s) the estimate was made from — primary evidence of
            what was actually eaten, kept permanently since m082. */}
        {(entry.photo_ids?.length ?? 0) > 0 && (
          <div className={`grid gap-px bg-neutral-200 dark:bg-neutral-800 ${
            entry.photo_ids!.length > 1 ? 'grid-cols-2' : 'grid-cols-1'
          }`}>
            {entry.photo_ids!.map((pid) => (
              <div key={pid} className="block bg-white dark:bg-black">
                {/* Fetched, not linked. The photo route needs a session, and
                    an <img src> cannot carry one on the phone: the app runs
                    from capacitor://localhost, so the API is cross-origin and
                    the bearer token only rides on fetch. On the web the
                    cookie covered it, which is why this looked fine there and
                    showed nothing on the phone. */}
                <AuthedImage
                  src={assetUrl(`/api/food/photos/${pid}`)}
                  alt={`Photo of ${entry.food_name}`}
                  className="w-full max-h-64 object-cover"
                  fallback="[photo unavailable]"
                />
              </div>
            ))}
          </div>
        )}

        {/* Nutrition Facts Label */}
        <div className="p-4 border-4 border-black dark:border-white">
          <div className="text-3xl font-black text-neutral-900 dark:text-white border-b border-neutral-900 dark:border-white pb-1">
            Nutrition Facts
          </div>

          <div className="text-sm text-neutral-700 dark:text-neutral-300 py-1 border-b-8 border-neutral-900 dark:border-white">
            <div className="font-bold text-neutral-900 dark:text-white truncate">
              {toTitleCase(entry.food_name)}
            </div>
            <div>Serving size: {servings} serving{servings !== 1 ? 's' : ''}</div>
          </div>

          <div className="py-1 border-b border-neutral-900 dark:border-white">
            <div className="flex justify-between items-baseline">
              <span className="text-xl font-black text-neutral-900 dark:text-white">Calories</span>
              <span className="text-3xl font-black text-neutral-900 dark:text-white">{Math.round(calories)}</span>
            </div>
          </div>

          <div className="text-right text-xs font-bold text-neutral-700 dark:text-neutral-300 py-1 border-b border-neutral-400 dark:border-neutral-600">
            % Daily Value*
          </div>

          {/* Fat */}
          <div className="flex justify-between py-1 border-b border-neutral-400 dark:border-neutral-600">
            <div>
              <span className="font-bold text-neutral-900 dark:text-white">Total Fat</span>
              <span className="text-neutral-700 dark:text-neutral-300 ml-1">{fat.toFixed(1)}g</span>
            </div>
            <span className="font-bold text-neutral-900 dark:text-white">{pct(fat, dvFat)}%</span>
          </div>

          {/* Carbs */}
          <div className="flex justify-between py-1 border-b border-neutral-400 dark:border-neutral-600">
            <div>
              <span className="font-bold text-neutral-900 dark:text-white">Total Carbohydrate</span>
              <span className="text-neutral-700 dark:text-neutral-300 ml-1">{carbs.toFixed(1)}g</span>
            </div>
            <span className="font-bold text-neutral-900 dark:text-white">{pct(carbs, dvCarbs)}%</span>
          </div>

          {/* Fiber - indented */}
          <div className="flex justify-between py-1 border-b border-neutral-400 dark:border-neutral-600 pl-4">
            <div>
              <span className="text-neutral-700 dark:text-neutral-300">Dietary Fiber</span>
              <span className="text-neutral-700 dark:text-neutral-300 ml-1">{fiber.toFixed(1)}g</span>
            </div>
            <span className="font-bold text-neutral-900 dark:text-white">{pct(fiber, dvFiber)}%</span>
          </div>

          {/* Sugar - indented */}
          <div className="flex justify-between py-1 border-b border-neutral-400 dark:border-neutral-600 pl-4">
            <div>
              <span className="text-neutral-700 dark:text-neutral-300">Total Sugars</span>
              <span className="text-neutral-700 dark:text-neutral-300 ml-1">{sugar.toFixed(1)}g</span>
            </div>
            <span className="text-neutral-500 dark:text-neutral-400"></span>
          </div>

          {/* Protein */}
          <div className="flex justify-between py-1 border-b-8 border-neutral-900 dark:border-white">
            <div>
              <span className="font-bold text-neutral-900 dark:text-white">Protein</span>
              <span className="text-neutral-700 dark:text-neutral-300 ml-1">{protein.toFixed(1)}g</span>
            </div>
            <span className="font-bold text-neutral-900 dark:text-white">{pct(protein, dvProtein)}%</span>
          </div>

          {/* Sodium */}
          <div className="flex justify-between py-1 border-b border-neutral-400 dark:border-neutral-600">
            <div>
              <span className="font-bold text-neutral-900 dark:text-white">Sodium</span>
              <span className="text-neutral-700 dark:text-neutral-300 ml-1">{Math.round(sodium)}mg</span>
            </div>
            <span className="font-bold text-neutral-900 dark:text-white">{pct(sodium, dvSodium)}%</span>
          </div>

          {/* Caffeine — only shown when present (coffee, tea, etc.); no FDA %DV */}
          {caffeine > 0 && (
            <div className="flex justify-between py-1 border-b border-neutral-400 dark:border-neutral-600">
              <div>
                <span className="font-bold text-neutral-900 dark:text-white">Caffeine</span>
                <span className="text-neutral-700 dark:text-neutral-300 ml-1">{Math.round(caffeine)}mg</span>
              </div>
              <span className="text-neutral-500 dark:text-neutral-400"></span>
            </div>
          )}

          {/* Alcohol — US standard drinks (1 drink = 14 g pure ethanol); no FDA %DV */}
          {alcoholDrinks > 0 && (
            <div className="flex justify-between py-1 border-b border-neutral-400 dark:border-neutral-600">
              <div>
                <span className="font-bold text-neutral-900 dark:text-white">Alcohol</span>
                <span className="text-neutral-700 dark:text-neutral-300 ml-1">
                  {alcoholDrinks.toFixed(1)} {alcoholDrinks === 1 ? 'drink' : 'drinks'}
                </span>
              </div>
              <span className="text-neutral-500 dark:text-neutral-400"></span>
            </div>
          )}

          <div className="text-xs text-neutral-600 dark:text-neutral-400 pt-2">
            * The % Daily Value tells you how much a nutrient in a serving contributes to a daily diet. {dvCalories} calories a day is used for general nutrition advice.
          </div>
        </div>

        {/* Close button */}
        <div className="p-4 border-t border-neutral-200 dark:border-neutral-800 space-y-3">
          <ReportProblem
            table="food_log"
            id={entry.id}
            label={`${toTitleCase(entry.food_name)} on ${formatDay(entry.log_date, { month: 'short', day: 'numeric', year: 'numeric' })}`}
          />
          <button
            onClick={onClose}
            className="w-full py-2 px-4 bg-neutral-100 dark:bg-neutral-700 text-neutral-700 dark:text-neutral-300 rounded-lg hover:bg-neutral-200 dark:hover:bg-neutral-600 transition-colors"
          >
            Close
          </button>
        </div>
      </div>
    </ModalDialog>
  )
}
