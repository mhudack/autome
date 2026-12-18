import { useQuery, useMutation, useQueryClient, type QueryClient } from '@tanstack/react-query'
import { useEffect } from 'react'
import { IS_NATIVE } from '../lib/config'
import { FRESH_ON_RETURN_MS } from '../lib/queryFreshness'

// Matches NUTRITION_IMPORTED_EVENT in lib/healthNutrition.ts; kept literal here
// so web bundles (Dashboard, Food) don't eagerly pull native HealthKit or
// mobileAuth/widgetBridge modules.
const NUTRITION_IMPORTED_EVENT = 'hh:nutrition-imported'

function syncNativeFoodChange(pushHealth: boolean): void {
  if (!IS_NATIVE) return
  void import('../lib/widgetBridge').then(({ reloadFoodWidget }) => reloadFoodWidget())
  if (pushHealth) {
    void import('../lib/healthNutrition').then(({ pushNutrition }) => pushNutrition())
  }
}

const API_BASE = '/api/food'

async function fetchJson<T>(url: string): Promise<T> {
  const response = await fetch(url, { credentials: 'include' })
  if (!response.ok) {
    const text = await response.text()
    console.error('[fetchJson] Error response:', text)
    throw new Error(`API error: ${response.status}`)
  }
  return response.json()
}

async function postJson<T>(url: string, body?: unknown): Promise<T> {
  const response = await fetch(url, {
    method: 'POST',
    headers: body ? { 'Content-Type': 'application/json' } : {},
    body: body ? JSON.stringify(body) : undefined,
    credentials: 'include',
  })
  if (!response.ok) {
    const error = await response.json().catch(() => ({ detail: 'Request failed' }))
    throw new Error(error.detail || `API error: ${response.status}`)
  }
  return response.json()
}

async function putJson<T>(url: string, body: unknown): Promise<T> {
  const response = await fetch(url, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
    credentials: 'include',
  })
  if (!response.ok) {
    const error = await response.json().catch(() => ({ detail: 'Request failed' }))
    throw new Error(error.detail || `API error: ${response.status}`)
  }
  return response.json()
}

async function deleteJson<T>(url: string): Promise<T> {
  const response = await fetch(url, { method: 'DELETE', credentials: 'include' })
  if (!response.ok) {
    const error = await response.json().catch(() => ({ detail: 'Request failed' }))
    throw new Error(error.detail || `API error: ${response.status}`)
  }
  return response.json()
}

// Types
export type MealType = 'breakfast' | 'lunch' | 'dinner' | 'snacks'

export interface FoodLogEntry {
  id: number
  log_date: string
  meal: string
  food_id?: number | null
  food_name: string
  servings: number
  calories?: number | null
  protein?: number | null
  carbs?: number | null
  fat?: number | null
  fiber?: number | null
  sugar?: number | null
  sodium?: number | null
  caffeine?: number | null
  alcohol_drinks?: number | null
  created_at: string
  /** Estimation photos linked to this entry, served at /api/food/photos/:id */
  photo_ids?: number[]
}

/** One app's day total, read from Apple Health (HUD-26). Read-only. A
 *  nutrient the app never wrote is null, not 0. */
export interface ImportedNutritionItem {
  source_bundle: string
  source_name: string
  calories: number | null
  protein_g: number | null
  carbs_g: number | null
  fat_g: number | null
  fiber_g: number | null
  sugar_g: number | null
  sodium_mg: number | null
  caffeine_mg: number | null
  alcohol_drinks: number | null
  synced_at: string | null
}

export interface FoodLogCreate {
  log_date: string
  /** Optional "HH:MM"; omitted means "now". */
  log_time?: string | null
  meal: MealType
  food_id?: number | null
  food_name: string
  servings: number
  calories?: number | null
  protein?: number | null
  carbs?: number | null
  fat?: number | null
  fiber?: number | null
  sugar?: number | null
  sodium?: number | null
  caffeine?: number | null
  alcohol_drinks?: number | null
  /** Photos saved during estimation, to link to the created entry. */
  photo_ids?: number[]
}

export interface FoodLogUpdate {
  meal?: MealType
  food_name?: string
  servings?: number
  calories?: number | null
  protein?: number | null
  carbs?: number | null
  fat?: number | null
  fiber?: number | null
  sugar?: number | null
  sodium?: number | null
  caffeine?: number | null
  alcohol_drinks?: number | null
}

export interface DailyNutrition {
  date: string
  total_calories: number
  total_protein: number
  total_carbs: number
  total_fat: number
  total_fiber: number
  total_sugar: number
  total_sodium: number
  total_caffeine: number
  total_alcohol_drinks: number
  meals: Record<string, { calories: number; protein: number; carbs: number; fat: number }>
  // Calorie goal for this specific day, derived under the configured goal
  // mode (fixed / activity / deficit). Lets historical days show their own
  // adjusted target, not just today.
  calorie_goal: number
  goal_mode: GoalMode
  adjusted_calorie_goal: number
  active_calories: number   // Oura active calories for the day
  burned_calories: number   // Oura total calorie expenditure for the day
  /** What other apps wrote to Apple Health that day; the totals include it. */
  imported?: ImportedNutritionItem[]
  /** The day has entries here and from other apps. */
  both_sources?: boolean
}

export interface CaffeineLogEntry {
  id: number
  food_name: string
  caffeine: number    // mg for this entry
  logged_at: string   // ISO timestamp
  meal: string
}

export interface CaffeineReport {
  date: string
  total_caffeine: number  // mg
  entries: CaffeineLogEntry[]
}

export interface AlcoholLogEntry {
  id: number
  food_name: string
  alcohol_drinks: number  // US standard drinks for this entry
  logged_at: string      // ISO timestamp
  meal: string
}

export interface AlcoholDay {
  date: string
  drinks: number
  /** Whether anything at all was logged that day. A day with nothing logged
   *  is untracked, not dry — the chart draws it as an empty slot rather than
   *  as a zero, which would be a claim the data doesn't support. */
  tracked: boolean
}

export interface AlcoholReport {
  date: string
  total_alcohol_drinks: number  // US standard drinks for the day
  week_drinks: number           // rolling 7 days ending on `date`
  weekly_guideline: number     // the user's weekly limit in US standard drinks
  entries: AlcoholLogEntry[]
  /** The same 7 days `week_drinks` sums, oldest first. */
  week_by_day: AlcoholDay[]
}

export interface FoodLogResponse {
  date: string
  meals: Record<MealType, FoodLogEntry[]>
  imported?: ImportedNutritionItem[]
}

export interface WeeklySummary {
  start_date: string
  end_date: string
  daily: Record<string, {
    total_calories: number
    total_protein: number
    total_carbs: number
    total_fat: number
    total_fiber: number
    total_sugar: number
    total_sodium: number
    total_caffeine: number
    total_alcohol_drinks: number
    imported?: ImportedNutritionItem[]
    both_sources?: boolean
  }>
  averages: {
    calories: number
    protein: number
    carbs: number
    fat: number
    caffeine: number
    alcohol_drinks: number
  }
  week_alcohol_drinks: number
  weekly_alcohol_guideline: number
  days_logged: number
}

export interface FoodEstimation {
  food_name: string
  serving_description: string
  calories: number | null
  protein: number | null
  carbs: number | null
  fat: number | null
  fiber: number | null
  caffeine: number | null
  alcohol_drinks: number | null
  /** "HH:MM" when the description named a time, otherwise null. */
  log_time: string | null
  confidence: 'high' | 'medium' | 'low'
  /** Permanent ids of the photos this estimate was made from. */
  photo_ids: number[]
  /** How many units were described (HUD-417). The top-level numbers are the
   *  whole quantity (what older app builds save as one serving); `per_unit`
   *  is one unit, which is what to save with `quantity` as servings. */
  quantity: number
  per_unit: {
    calories: number | null
    protein: number | null
    carbs: number | null
    fat: number | null
    fiber: number | null
    caffeine: number | null
    alcohol_drinks: number | null
  }
  /** The person's earlier entry for the same item, or null. `reused`: the
   *  numbers above are that entry's; false when it was too far from the
   *  fresh estimate to reuse unasked. */
  same_as: { log_date: string; food_name: string; calories: number | null; reused: boolean } | null
}

// Food Log Hooks
export function useFoodLog(date: string) {
  return useQuery({
    queryKey: ['food-log', date],
    queryFn: () => fetchJson<FoodLogResponse>(`${API_BASE}/log?log_date=${date}`),
    staleTime: FRESH_ON_RETURN_MS,
    enabled: !!date,
  })
}

/** Everything on a day's food screens, invalidated together.
 *
 *  In one place because it was in three, and the two queries added after those
 *  three were written never joined the list: `energy-balance` — the arithmetic
 *  at the foot of the food log — and `calorie-balance`. Logging a meal updated
 *  the totals, the macros and the meter around them while the sum explaining
 *  where the target came from sat on the previous answer until something else
 *  happened to refetch it.
 *
 *  A hand-kept list of things to invalidate rots the same way a hand-kept list
 *  of tests does. `frontend/test_food_invalidation.py` fails if a query is
 *  declared in this file and not named here.
 */
export function invalidateFoodDay(queryClient: QueryClient, logDate: string) {
  for (const key of [
    ['food-log', logDate],
    ['daily-nutrition', logDate],
    ['caffeine', logDate],
    ['alcohol', logDate],
    ['energy-balance', logDate],
  ]) {
    queryClient.invalidateQueries({ queryKey: key })
  }
  // Prefix-matched: these are keyed by a range rather than by the day, and any
  // range containing this day is now wrong.
  queryClient.invalidateQueries({ queryKey: ['weekly-nutrition'] })
  queryClient.invalidateQueries({ queryKey: ['calorie-balance'] })
}

export function useAddFoodLog() {
  const queryClient = useQueryClient()

  return useMutation({
    meta: { event: 'food_logged' },
    mutationFn: (entry: FoodLogCreate) =>
      postJson<FoodLogEntry>(`${API_BASE}/log`, entry),
    onSuccess: (_, variables) => {
      invalidateFoodDay(queryClient, variables.log_date)
      syncNativeFoodChange(true) // keep home-screen widget & Apple Health in sync
    },
  })
}

export function useUpdateFoodLog() {
  const queryClient = useQueryClient()

  return useMutation({
    mutationFn: ({ id, ...update }: FoodLogUpdate & { id: number; log_date: string }) =>
      putJson<FoodLogEntry>(`${API_BASE}/log/${id}`, update),
    onSuccess: (_, variables) => {
      invalidateFoodDay(queryClient, variables.log_date)
      syncNativeFoodChange(true) // keep home-screen widget & Apple Health in sync
    },
  })
}

export function useDeleteFoodLog() {
  const queryClient = useQueryClient()

  return useMutation({
    mutationFn: (params: { id: number; log_date: string }) =>
      deleteJson(`${API_BASE}/log/${params.id}`),
    onSuccess: (_, variables) => {
      invalidateFoodDay(queryClient, variables.log_date)
      syncNativeFoodChange(true) // keep home-screen widget & Apple Health in sync
    },
  })
}

// AI Food Estimation
export function useEstimateFood() {
  return useMutation({
    meta: { event: 'food_estimated' },
    mutationFn: async (params: { description?: string; images?: File[] }) => {
      const formData = new FormData()
      if (params.description) {
        formData.append('description', params.description)
      }
      if (params.images) {
        for (const image of params.images) {
          formData.append('images', image)
        }
      }
      const response = await fetch(`${API_BASE}/estimate`, {
        method: 'POST',
        body: formData,
        credentials: 'include',
      })
      if (!response.ok) {
        const error = await response.json().catch(() => ({ detail: 'Estimation failed' }))
        throw new Error(error.detail || `API error: ${response.status}`)
      }
      return response.json() as Promise<FoodEstimation>
    },
  })
}

// Barcode Lookup
export interface BarcodeLookupResult {
  food_name: string
  brand: string | null
  serving_description: string
  calories: number | null
  protein: number | null
  carbs: number | null
  fat: number | null
  fiber: number | null
  sugar: number | null
  sodium: number | null
  caffeine: number | null
  alcohol_drinks: number | null
}

export function useBarcodeLookup() {
  return useMutation({
    mutationFn: async (barcode: string) => {
      const response = await fetch(`${API_BASE}/barcode/${barcode}`, {
        credentials: 'include',
      })
      if (!response.ok) {
        const error = await response.json().catch(() => ({ detail: 'Barcode lookup failed' }))
        throw new Error(error.detail || `API error: ${response.status}`)
      }
      return response.json() as Promise<BarcodeLookupResult>
    },
  })
}

// Nutrition Summary Hooks
export function useDailyNutrition(date: string) {
  return useQuery({
    queryKey: ['daily-nutrition', date],
    queryFn: () => fetchJson<DailyNutrition>(`${API_BASE}/summary?log_date=${date}`),
    staleTime: FRESH_ON_RETURN_MS,
    enabled: !!date,
  })
}

export function useWeeklyNutrition(date?: string) {
  return useQuery({
    queryKey: ['weekly-nutrition', date],
    queryFn: () => fetchJson<WeeklySummary>(`${API_BASE}/summary/week${date ? `?log_date=${date}` : ''}`),
    staleTime: FRESH_ON_RETURN_MS,
  })
}

// Daily energy balance for the deficit/surplus chart. Both nets are
// `consumed - reference` (negative = deficit, positive = surplus):
//   net_burn — vs Oura total burn (null with no burn data / nothing logged)
//   net_goal — vs the day's calorie goal (null with nothing logged)
export interface CalorieBalanceDay {
  date: string
  consumed: number
  burned: number | null
  goal: number
  net_burn: number | null
  net_goal: number | null
  // Grams. Null on days too lightly tracked to count, same rule as the nets.
  protein: number | null
  carbs: number | null
  fat: number | null
  fiber: number | null
}

export interface CalorieBalance {
  start_date: string
  end_date: string
  daily: CalorieBalanceDay[]
  protein_goal: number
  carbs_goal: number
  fat_goal: number
  fiber_goal: number
}

export function useCalorieBalance(days: number = 30) {
  return useQuery({
    queryKey: ['calorie-balance', days],
    queryFn: () => fetchJson<CalorieBalance>(`${API_BASE}/balance?days=${days}`),
    staleTime: FRESH_ON_RETURN_MS,
  })
}

export function useCaffeineReport(date: string) {
  return useQuery({
    queryKey: ['caffeine', date],
    queryFn: () => fetchJson<CaffeineReport>(`${API_BASE}/caffeine?log_date=${date}`),
    staleTime: FRESH_ON_RETURN_MS,
    enabled: !!date,
  })
}

export function useAlcoholReport(date: string) {
  return useQuery({
    queryKey: ['alcohol', date],
    queryFn: () => fetchJson<AlcoholReport>(`${API_BASE}/alcohol?log_date=${date}`),
    staleTime: FRESH_ON_RETURN_MS,
    enabled: !!date,
  })
}

// Helper functions
export function formatCalories(cal: number | null | undefined): string {
  if (cal == null) return '-'
  return Math.round(cal).toLocaleString()
}

export function formatMacro(value: number | null | undefined, unit: string = 'g'): string {
  if (value == null) return '-'
  return `${Math.round(value)}${unit}`
}

export const MEAL_LABELS: Record<MealType, { label: string; icon: string }> = {
  breakfast: { label: 'Breakfast', icon: '🌅' },
  lunch: { label: 'Lunch', icon: '🌞' },
  dinner: { label: 'Dinner', icon: '🌙' },
  snacks: { label: 'Snacks', icon: '🍿' },
}

export const MEAL_ORDER: MealType[] = ['breakfast', 'lunch', 'dinner', 'snacks']

// Food Goals
//
// Macro grams (protein_goal/carbs_goal/fat_goal) are derived server-side
// from calorie_goal × macro_pct/100 / kcal_per_g. The percentages are
// the source of truth on writes — sending grams alone is no longer
// supported. The grams stay on responses so dashboards and progress
// bars can keep using them.
//
// `goal_mode` picks how the daily target is derived:
//   - 'fixed'    → calorie_goal as-is
//   - 'activity' → calorie_goal + that day's Oura active calories
//   - 'deficit'  → that day's Oura total burn − calorie_deficit
export type GoalMode = 'fixed' | 'activity' | 'deficit'

export interface FoodGoals {
  calorie_goal: number
  protein_goal: number
  carbs_goal: number
  fat_goal: number
  fiber_goal: number
  protein_pct: number
  carbs_pct: number
  fat_pct: number
  activity_adjustment: boolean
  goal_mode: GoalMode
  calorie_deficit: number
  food_region: string
  adjusted_calorie_goal: number
  today_active_calories: number
  today_total_calories: number
  /** Weekly US standard drinks. */
  alcohol_weekly_goal?: number
  /** True once the person has saved goals; false while these are defaults. */
  is_set?: boolean
  /** Latest plausible Withings weight the protein cap is computed from. */
  body_weight_kg?: number | null
  max_protein_g_per_kg?: number
  /** The protein cap in grams; null when no plausible weight is on record. */
  protein_cap_g?: number | null
}

export interface FoodGoalsUpdate {
  calorie_goal: number
  protein_pct: number
  carbs_pct: number
  fat_pct: number
  fiber_goal: number
  activity_adjustment: boolean
  goal_mode: GoalMode
  calorie_deficit: number
  food_region: string
  /** Weekly US standard drinks. */
  alcohol_weekly_goal?: number
}

export function useFoodGoals() {
  return useQuery({
    queryKey: ['food-goals'],
    queryFn: () => fetchJson<FoodGoals>(`${API_BASE}/goals`),
  })
}

export function useUpdateFoodGoals() {
  const queryClient = useQueryClient()

  return useMutation({
    meta: { event: 'food_goals_saved', props: (v: unknown) => ({ mode: (v as { goal_mode?: string })?.goal_mode }) },
    mutationFn: (goals: FoodGoalsUpdate) =>
      putJson<FoodGoals>(`${API_BASE}/goals`, goals),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['food-goals'] })
      syncNativeFoodChange(false) // goal change shifts the widget's progress rings
    },
  })
}

export interface EnergyBalance {
  date: string
  body: {
    measured_on: string | null
    weight_kg: number | null
    lean_mass_kg: number | null
    fat_ratio: number | null
  }
  bmr: {
    formula: string
    equation: string
    value: number | null
    oura_implied_resting: number | null
  }
  burn: {
    total_calories: number
    active_calories: number
    resting_calories: number | null
    source: string
  }
  goal: {
    mode: 'fixed' | 'activity' | 'deficit'
    base_goal: number
    calorie_deficit: number
    adjusted_calorie_goal: number
    floored: boolean
    min_deficit_goal: number
    /** Deficit mode: the burn the goal was built on; see `burn_basis`. */
    planning_burn: number | null
    typical_burn: number | null
    burn_basis: 'actual' | 'so_far' | 'typical' | 'none' | null
    /** How many days the typical burn was taken over. */
    typical_days: number
    /** Today in deficit mode with enough history; null otherwise (HUD-458). */
    end_of_day_goal_estimate: number | null
    /** The day's estimated final burn the goal estimate is taken from. */
    end_of_day_burn_estimate: number | null
  }
  intake: {
    calories: number
    entries: number
    remaining: number
    net_vs_burn: number | null
  }
  workouts: Array<{
    name: string
    source: string
    duration_seconds: number | null
    calories: number | null
  }>
}

export function useEnergyBalance(date: string) {
  return useQuery({
    queryKey: ['energy-balance', date],
    queryFn: () => fetchJson<EnergyBalance>(`${API_BASE}/energy-balance?log_date=${date}`),
    staleTime: FRESH_ON_RETURN_MS,
    enabled: !!date,
  })
}

/** Refetch the food screens when a pull from Apple Health has changed what
 *  other apps contributed (HUD-26). */
export function useRefreshOnNutritionImport() {
  const queryClient = useQueryClient()
  useEffect(() => {
    const refresh = () => {
      for (const key of ['food-log', 'daily-nutrition', 'weekly-nutrition', 'calorie-balance', 'energy-balance', 'caffeine', 'alcohol']) {
        queryClient.invalidateQueries({ queryKey: [key] })
      }
    }
    window.addEventListener(NUTRITION_IMPORTED_EVENT, refresh)
    return () => window.removeEventListener(NUTRITION_IMPORTED_EVENT, refresh)
  }, [queryClient])
}
