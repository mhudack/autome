import { FoodPhotos, useFoodPhotos } from '../components/food/FoodPhotos'
import { Fragment, lazy, Suspense, useState, useMemo, useRef, useEffect, useCallback } from 'react'
import { Link } from 'react-router-dom'
import type { Html5Qrcode } from 'html5-qrcode'
import { canUseNativeBarcodeScanner, scanNativeBarcode } from '../lib/nativeBarcode'
import { CalorieMeter } from '../components/common/CalorieMeter'
import { MacroBars } from '../components/common/MacroBars'
import { useOuraAutoSync } from '../hooks/useOura'
import { useWithingsAutoSync } from '../hooks/useWithings'
import {
  useHabits,
  useToggleCompletion,
  useAllCompletions,
  shouldCompleteToday,
  type Habit,
} from '../hooks/useHabits'
import { useHabitsEnabled } from '../hooks/useHabitsEnabled'
import { useGlp1Enabled } from '../hooks/useGlp1Enabled'
import { useGratitudeEnabled } from '../hooks/useGratitude'
import { useSetupHidden, isSetupKnownCompleteLocally } from '../hooks/useSetupHidden'
import { rollingLabel, rollingTargetMet, windowFetchStart } from '../lib/habits'
import { useToday, localDay } from '../hooks/useToday'
import {
  useDailyNutrition,
  useAddFoodLog,
  useEstimateFood,
  useBarcodeLookup,
  useFoodGoals,
  useEnergyBalance,
  MEAL_ORDER,
  MEAL_LABELS,
  type MealType,
  type FoodEstimation,
} from '../hooks/useFood'
import { LoadingSpinner } from '../components/common/LoadingSpinner'
import { ModuleSkeleton, SkeletonBlock } from '../components/common/ModuleSkeleton'
import { DeferredViewport } from '../components/common/DeferredViewport'
import { CardAddButton } from '../components/common/CardAddButton'
import { DashboardCardEmpty } from '../components/dashboard/DashboardCardEmpty'
import { WorkoutsCard } from '../components/dashboard/WorkoutsCard'
import { DailyHealthSection } from '../components/dashboard/DailyHealthSection'
import { formatDay } from '../lib/datetime'
import { MoodReminderCard, AssistantHealthBanner, DashboardConnectNotices } from '../components/dashboard/DashboardChrome'
import { backState } from '../lib/backLink'
import { useFeatures } from '../hooks/useFeatures'
import { CorrelationsCard } from '../components/dashboard/CorrelationsCard'
import { useDashboardLayout } from '../hooks/useDashboardLayout'
import type { ModuleId } from '../lib/dashboardLayout'

// Optional and below-the-fold Dashboard cards are lazy-loaded so cold load of `/`
// doesn't eagerly download Recharts (vendor-charts, 446 kB), Outliner + react-markdown
// (155 kB), GenesVsRealityCard (168 kB), SetupChecklist (56 kB), or Glp1Card (21 kB).
const TidesModule = lazy(() => import('../components/TidesModule').then(m => ({ default: m.TidesModule })))
const LazySetupChecklist = lazy(() => import('../components/dashboard/SetupChecklist').then(m => ({ default: m.SetupChecklist })))
const BiometricsSection = lazy(() => import('../components/dashboard/BiometricsAndBody').then(m => ({ default: m.BiometricsSection })))
const CaltrackSection = lazy(() => import('../components/dashboard/BiometricsAndBody').then(m => ({ default: m.CaltrackSection })))
const LazyGlp1Card = lazy(() => import('../components/glp1/Glp1Card').then(m => ({ default: m.Glp1Card })))
const LazyGratitudeDashboardCard = lazy(() => import('../components/gratitude/GratitudeDashboardCard').then(m => ({ default: m.GratitudeDashboardCard })))
const DiaryCard = lazy(() => import('../components/wiki/DiaryCard').then(m => ({ default: m.DiaryCard })))
const BodyDnaCard = lazy(() => import('../components/dna/BodyDnaCard').then(m => ({ default: m.BodyDnaCard })))

function SetupChecklist({
  onSettled,
  visible,
}: {
  onSettled: () => void
  visible: boolean
}) {
  const [hidden, , loaded] = useSetupHidden()
  if (hidden || !loaded) return null
  return (
    <Suspense fallback={null}>
      <LazySetupChecklist onSettled={onSettled} visible={visible} />
    </Suspense>
  )
}

function Glp1Card() {
  if (useGlp1Enabled() !== true) return null
  return (
    <Suspense fallback={<ModuleSkeleton title="GLP-1" minHeightClass="min-h-[180px]" />}>
      <LazyGlp1Card />
    </Suspense>
  )
}

function GratitudeDashboardCard() {
  if (useGratitudeEnabled() !== true) return null
  return (
    <Suspense fallback={<ModuleSkeleton title="Gratitude" minHeightClass="min-h-[140px]" />}>
      <LazyGratitudeDashboardCard />
    </Suspense>
  )
}

function CardSkeleton({ minHeight, title }: { minHeight: string; title?: string }) {
  return <ModuleSkeleton title={title} minHeightClass={minHeight} />
}

function moduleFallback(id: ModuleId) {
  if (id === 'biometrics') return <CardSkeleton title="Biometrics" minHeight="min-h-[260px]" />
  if (id === 'food_body') return <CardSkeleton title="Nutrition" minHeight="min-h-[220px]" />
  if (id === 'body_dna') return <CardSkeleton title="Body & DNA" minHeight="min-h-[160px]" />
  if (id === 'diary') return <CardSkeleton title="Diary" minHeight="min-h-[120px]" />
  if (id === 'tides') return <CardSkeleton title="Tides" minHeight="min-h-[120px]" />
  return null
}

// Helper functions for habits
function getWeekDates(): Date[] {
  const dates: Date[] = []
  const today = new Date()
  // Start 6 days ago (T-6), end with today (T)
  const startDate = new Date(today)
  startDate.setDate(today.getDate() - 6)

  for (let i = 0; i < 7; i++) {
    const date = new Date(startDate)
    date.setDate(startDate.getDate() + i)
    dates.push(date)
  }
  return dates
}

function formatDateStr(date: Date): string {
  return localDay(date)
}

function formatDayLabelShort(date: Date): string {
  const days = ['M', 'T', 'W', 'T', 'F', 'S', 'S']
  const dayIdx = date.getDay()
  return days[dayIdx === 0 ? 6 : dayIdx - 1]
}

function HabitsModule() {
  return useHabitsEnabled() === true ? <HabitsSection /> : null
}

// Habits dashboard section
function HabitsSection() {
  const { data: habits, isLoading } = useHabits()
  const toggleCompletion = useToggleCompletion()

  const weekDates = useMemo(() => getWeekDates(), [])
  const today = formatDateStr(new Date())

  const dateRange = useMemo(() => ({
    // Six days before the first one shown: a weekly habit's target is
    // judged on the 7 days ending on each day (HUD-481).
    start: windowFetchStart(formatDateStr(weekDates[0])),
    end: formatDateStr(weekDates[weekDates.length - 1]),
  }), [weekDates])

  const { data: completionsData } = useAllCompletions(dateRange.start, dateRange.end)

  const getCompletionsMap = (habit: Habit): Map<string, boolean> => {
    const map = new Map<string, boolean>()
    if (completionsData && completionsData[habit.id]) {
      const habitCompletions = completionsData[habit.id]
      for (const [dateStr, count] of Object.entries(habitCompletions)) {
        if (count > 0) {
          map.set(dateStr, true)
        }
      }
    }
    return map
  }

  const handleToggle = (habitId: number, date: string, completed: boolean) => {
    toggleCompletion.mutate({ habitId, date, completed })
  }

  if (isLoading) {
    return (
      <ModuleSkeleton
        title="Habits"
        minHeightClass="min-h-[176px]"
        lines={3}
      />
    )
  }

  if (!habits || habits.length === 0) {
    return (
      <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-3 sm:p-4">
        <div className="mb-3">
          <Link to="/habits" className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white hover:opacity-60 transition-opacity">Habits</Link>
        </div>
        <DashboardCardEmpty
          body="Add daily or weekly habits to check them off in one tap, track consistency across the week, and build streaks."
          actions={[{ label: 'Create habits', to: '/habits' }]}
        />
      </div>
    )
  }

  return (
    <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 px-2.5 py-3 sm:p-4">
      <div className="mb-3">
        <Link to="/habits" className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white hover:opacity-60 transition-opacity">Habits</Link>
      </div>

      {/* Day labels header */}
      <div className="flex items-center gap-2 mb-2 px-1">
        <div className="flex-1" />
        <div className="flex gap-1">
          {weekDates.map((date) => {
            const dateStr = formatDateStr(date)
            const isToday = dateStr === today
            return (
              <div
                key={dateStr}
                className={`w-6 h-6 rounded flex items-center justify-center text-xs font-medium ${
                  isToday
                    ? 'bg-neutral-900 dark:bg-white text-white dark:text-black'
                    : 'text-neutral-400 dark:text-neutral-500'
                }`}
              >
                {formatDayLabelShort(date)}
              </div>
            )
          })}
        </div>
      </div>

      {/* Habits list */}
      <div className="space-y-1">
        {habits.slice(0, 6).map((habit) => {
          const completions = getCompletionsMap(habit)
          const isActiveToday = shouldCompleteToday(habit)

          // Weekly habits: the 7 days ending on this day hold the target.
          const isWeeklyTargetMet = (dateStr: string): boolean =>
            habit.frequency_type === 'weekly' && rollingTargetMet(completionsData?.[habit.id], dateStr, habit.frequency_value)

          return (
            <div key={habit.id} className="flex items-center gap-2 py-1.5 px-1 rounded hover:bg-neutral-50 dark:hover:bg-neutral-900/60">
              {/* Habit info — click opens long-term history */}
              <Link
                to={`/habits/${habit.id}`}
                state={backState('/', 'Dashboard')}
                className="flex-1 min-w-0 flex items-center gap-2 group/habit"
              >
                <span className="min-w-0 text-sm leading-snug text-neutral-900 dark:text-neutral-100 line-clamp-2 break-words group-hover/habit:underline decoration-dotted underline-offset-2">
                  {habit.name}
                </span>
                {habit.current_streak > 0 && (
                  <span className="text-xs tabular-nums text-neutral-400 dark:text-neutral-500 flex-shrink-0">{habit.current_streak}d</span>
                )}
              </Link>

              {/* Week checkboxes */}
              <div className="flex gap-1">
                {weekDates.map((date) => {
                  const dateStr = formatDateStr(date)
                  const isCompleted = completions.get(dateStr) || false
                  const isToday = dateStr === today
                  const isFuture = dateStr > today
                  // For weekly habits: show lighter checkmark if target met but this day not completed
                  const isStreakMaintained = !isCompleted && !isFuture && isWeeklyTargetMet(dateStr)

                  return (
                    <button
                      key={dateStr}
                      type="button"
                      aria-pressed={isCompleted}
                      aria-label={`${habit.name}, ${dateStr}${isCompleted ? ', completed' : ''}`}
                      onClick={() => !isFuture && handleToggle(habit.id, dateStr, !isCompleted)}
                      disabled={isFuture}
                      className={`
                        relative w-6 h-6 rounded flex items-center justify-center text-xs font-medium
                        touch-manipulation select-none transition-transform duration-100 motion-reduce:transition-none motion-reduce:active:scale-100
                        after:content-[''] after:absolute after:-inset-y-2 after:-inset-x-0.5
                        ${isFuture ? 'opacity-30 cursor-not-allowed' : 'cursor-pointer active:scale-95 sm:hover:scale-110'}
                        ${isCompleted
                          ? 'bg-neutral-900 dark:bg-white text-white dark:text-black'
                          : isStreakMaintained
                            ? 'bg-neutral-900/35 dark:bg-white/35 text-white dark:text-black'
                            : isToday && isActiveToday
                              ? 'border border-dashed border-neutral-300 dark:border-neutral-600 text-neutral-400'
                              : 'border border-neutral-200 dark:border-neutral-800 text-neutral-300 dark:text-neutral-600'
                        }
                      `}
                      title={isStreakMaintained ? rollingLabel(completionsData?.[habit.id], dateStr) : undefined}
                    >
                      {isCompleted || isStreakMaintained ? '·' : ''}
                    </button>
                  )
                })}
              </div>
            </div>
          )
        })}
      </div>

      {/* Show more link if > 6 habits */}
      {habits.length > 6 && (
        <Link
          to="/habits"
          className="block text-center text-xs uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400 hover:opacity-60 mt-2 pt-2 border-t border-neutral-100 dark:border-neutral-700"
        >
          +{habits.length - 6} more habits
        </Link>
      )}
    </div>
  )
}

// Food logging section for dashboard
function FoodLogSection() {
  // Must agree with the Food page, which asks the server. Two views of one
  // day's food disagreeing about which day it is would be worse than both
  // being wrong the same way.
  const { data: todayInfo } = useToday()
  const todayStr = todayInfo?.date ?? localDay()
  const { data: nutrition, isLoading } = useDailyNutrition(todayStr)
  const { data: foodGoals } = useFoodGoals()
  // The meter draws the measured burn as its second line.
  const { data: energy } = useEnergyBalance(todayStr)
  const addFoodLog = useAddFoodLog()
  const estimateFood = useEstimateFood()
  const barcodeLookup = useBarcodeLookup()

  const [isAdding, setIsAdding] = useState(false)
  const [addTab, setAddTab] = useState<'estimate' | 'quick'>('estimate')
  const [scanning, setScanning] = useState(false)
  const [description, setDescription] = useState('')
  const [estimation, setEstimation] = useState<FoodEstimation | null>(null)
  const [selectedMeal, setSelectedMeal] = useState<MealType>('breakfast')

  // Quick add state
  const [quickName, setQuickName] = useState('')
  const [quickCalories, setQuickCalories] = useState('')
  const [quickProtein, setQuickProtein] = useState('')
  const [quickCarbs, setQuickCarbs] = useState('')
  const [quickFat, setQuickFat] = useState('')
  const [quickFiber, setQuickFiber] = useState('')

  // Barcode scan state
  const [scannerActive, setScannerActive] = useState(false)
  const [scannedFood, setScannedFood] = useState<{
    food_name: string; calories: string; protein: string; carbs: string; fat: string; fiber: string; sugar: string; sodium: string
  } | null>(null)
  const [scannerError, setScannerError] = useState<string | null>(null)
  const scannerRef = useRef<Html5Qrcode | null>(null)
  const scannerMountedRef = useRef(false)

  // Use dynamic goals from settings, with activity adjustment
  // Today's goal moves with the burn, so it comes from the same response as
  // the estimate beside it; /goals can lag by minutes (HUD-458).
  const calorieGoal = energy?.goal?.adjusted_calorie_goal || foodGoals?.adjusted_calorie_goal || foodGoals?.calorie_goal || 2000
  const proteinGoal = foodGoals?.protein_goal || 150
  const carbsGoal = foodGoals?.carbs_goal || 250
  const fatGoal = foodGoals?.fat_goal || 65
  const fiberGoal = foodGoals?.fiber_goal || 30

  // Auto-select meal based on time of day
  const autoSelectMeal = () => {
    const hour = new Date().getHours()
    if (hour < 11) setSelectedMeal('breakfast')
    else if (hour < 14) setSelectedMeal('lunch')
    else if (hour < 17) setSelectedMeal('snacks')
    else setSelectedMeal('dinner')
  }

  const photos = useFoodPhotos(isAdding && addTab === 'estimate' && !scanning, estimateFood.isPending, () => {
    estimateFood.reset()
    setEstimation(null)
  })
  const { files: imageFiles, isDragging } = photos

  const handleEstimate = () => {
    if (!description && !imageFiles.length) return
    estimateFood.mutate({
      description: description || undefined,
      images: imageFiles.length ? imageFiles : undefined,
    }, { onSuccess: setEstimation })
  }

  // Blank means "now"; the estimator fills it when the text names a time.
  const [logTime, setLogTime] = useState('')

  useEffect(() => {
    if (estimation?.log_time) setLogTime(estimation.log_time)
  }, [estimation?.log_time])

  const handleAddFood = async () => {
    if (!estimation) return
    await addFoodLog.mutateAsync({
      log_date: todayStr,
      log_time: logTime || undefined,
      meal: selectedMeal,
      food_name: estimation.food_name,
      // Per unit, with the count as servings (HUD-417).
      servings: estimation.quantity || 1,
      calories: estimation.per_unit.calories ?? undefined,
      protein: estimation.per_unit.protein ?? undefined,
      carbs: estimation.per_unit.carbs ?? undefined,
      fat: estimation.per_unit.fat ?? undefined,
      fiber: estimation.per_unit.fiber ?? undefined,
      caffeine: estimation.per_unit.caffeine ?? undefined,
      alcohol_drinks: estimation.per_unit.alcohol_drinks ?? undefined,
      photo_ids: estimation.photo_ids?.length ? estimation.photo_ids : undefined,
    })
    handleCancel()
  }

  const stopScanner = useCallback(async () => {
    if (scannerRef.current) {
      try {
        const state = scannerRef.current.getState()
        if (state === 2) await scannerRef.current.stop()
      } catch { /* ignore */ }
      scannerRef.current = null
    }
    setScannerActive(false)
  }, [])

  const startScanner = useCallback(async () => {
    setScannerError(null)
    setScannedFood(null)

    const lookupBarcode = async (decodedText: string) => {
      try {
        const result = await barcodeLookup.mutateAsync(decodedText)
        const label = result.brand ? `${result.food_name} (${result.brand})` : result.food_name
        setScannedFood({
          food_name: label,
          calories: result.calories?.toString() || '',
          protein: result.protein?.toString() || '',
          carbs: result.carbs?.toString() || '',
          fat: result.fat?.toString() || '',
          fiber: result.fiber?.toString() || '',
          sugar: result.sugar?.toString() || '',
          sodium: result.sodium?.toString() || '',
        })
      } catch (err: unknown) {
        setScannerError(err instanceof Error ? err.message : 'Barcode not found')
      }
    }

    if (canUseNativeBarcodeScanner()) {
      setScannerActive(true)
      const outcome = await scanNativeBarcode()
      setScannerActive(false)
      if (outcome.kind === 'scanned') {
        await lookupBarcode(outcome.code)
        return
      }
      if (outcome.kind === 'cancelled' || outcome.kind === 'busy') {
        setScanning(false)
        scannerMountedRef.current = false
        return
      }
      if (outcome.kind === 'denied') {
        setScannerError(outcome.message)
        return
      }
    }

    await new Promise((r) => setTimeout(r, 100))
    const el = document.getElementById('dashboard-barcode-scanner')
    if (!el) return
    try {
      const { Html5Qrcode } = await import('html5-qrcode')
      const scanner = new Html5Qrcode('dashboard-barcode-scanner')
      scannerRef.current = scanner
      setScannerActive(true)
      await scanner.start(
        { facingMode: 'environment' },
        { fps: 10, qrbox: { width: 250, height: 150 } },
        async (decodedText) => {
          try { await scanner.stop() } catch { /* ignore */ }
          scannerRef.current = null
          setScannerActive(false)
          await lookupBarcode(decodedText)
        },
        () => {},
      )
    } catch (err: unknown) {
      setScannerActive(false)
      setScannerError(
        err instanceof Error && err.message.includes('Permission')
          ? 'Camera permission denied. Please allow camera access and try again.'
          : err instanceof Error ? err.message : 'Failed to start camera',
      )
    }
  }, [barcodeLookup])

  const handleStartScan = () => {
    setScanning(true)
    setScannerError(null)
    setScannedFood(null)
    scannerMountedRef.current = false
  }

  const handleCancelScan = () => {
    stopScanner()
    setScanning(false)
    setScannerError(null)
    setScannedFood(null)
    scannerMountedRef.current = false
  }

  const handleScanTryAgain = async () => {
    setScannerError(null)
    setScannedFood(null)
    scannerMountedRef.current = false
    await new Promise((r) => setTimeout(r, 50))
    scannerMountedRef.current = true
    startScanner()
  }

  // Auto-start scanner when scanning mode activated
  useEffect(() => {
    if (isAdding && scanning && !scannerActive && !scannedFood && !scannerError && !barcodeLookup.isPending) {
      if (!scannerMountedRef.current) {
        scannerMountedRef.current = true
        startScanner()
      }
    }
    if (!scanning) scannerMountedRef.current = false
  }, [isAdding, scanning, scannerActive, scannedFood, scannerError, barcodeLookup.isPending, startScanner])

  // Cleanup scanner on unmount
  useEffect(() => {
    return () => {
      if (scannerRef.current) {
        try {
          const state = scannerRef.current.getState()
          if (state === 2) scannerRef.current.stop().catch(() => {})
        } catch { /* ignore */ }
      }
    }
  }, [])

  const handleAddScannedFood = async () => {
    if (!scannedFood) return
    await addFoodLog.mutateAsync({
      log_date: todayStr,
      log_time: logTime || undefined,
      meal: selectedMeal,
      food_name: scannedFood.food_name,
      servings: 1,
      calories: scannedFood.calories ? parseFloat(scannedFood.calories) : undefined,
      protein: scannedFood.protein ? parseFloat(scannedFood.protein) : undefined,
      carbs: scannedFood.carbs ? parseFloat(scannedFood.carbs) : undefined,
      fat: scannedFood.fat ? parseFloat(scannedFood.fat) : undefined,
      fiber: scannedFood.fiber ? parseFloat(scannedFood.fiber) : undefined,
      sugar: scannedFood.sugar ? parseFloat(scannedFood.sugar) : undefined,
      sodium: scannedFood.sodium ? parseFloat(scannedFood.sodium) : undefined,
    })
    handleCancel()
  }

  const handleQuickAdd = async () => {
    if (!quickName) return
    await addFoodLog.mutateAsync({
      log_date: todayStr,
      log_time: logTime || undefined,
      meal: selectedMeal,
      food_name: quickName,
      servings: 1,
      calories: quickCalories ? parseFloat(quickCalories) : undefined,
      protein: quickProtein ? parseFloat(quickProtein) : undefined,
      carbs: quickCarbs ? parseFloat(quickCarbs) : undefined,
      fat: quickFat ? parseFloat(quickFat) : undefined,
      fiber: quickFiber ? parseFloat(quickFiber) : undefined,
    })
    handleCancel()
  }

  const handleCancel = () => {
    stopScanner()
    setIsAdding(false)
    setAddTab('estimate')
    setScanning(false)
    // Detach the pending callback so a cancelled meal cannot fill the next one.
    estimateFood.reset()
    photos.clear()
    setDescription('')
    setEstimation(null)
    setQuickName(''); setQuickCalories(''); setQuickProtein(''); setQuickCarbs(''); setQuickFat(''); setQuickFiber('')
    setScannedFood(null); setScannerError(null)
    scannerMountedRef.current = false
  }

  if (isLoading) {
    return (
      <div
        aria-busy="true"
        aria-label="Loading Food Log"
        className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 px-2.5 py-3 sm:p-4 min-h-[196px] sm:min-h-[154px]"
      >
        <div className="flex items-center justify-between mb-3">
          <span className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white">Food Log</span>
          <SkeletonBlock className="h-7 w-7 rounded-full" />
        </div>
        <div className="mb-3 space-y-2" aria-hidden="true">
          <SkeletonBlock className="h-6 w-2/3" />
          <SkeletonBlock className="h-2.5 w-full rounded-full" />
        </div>
        <div className="grid grid-cols-2 sm:grid-cols-4 gap-3 mb-2.5" aria-hidden="true">
          <SkeletonBlock className="h-8 w-full" />
          <SkeletonBlock className="h-8 w-full" />
          <SkeletonBlock className="h-8 w-full" />
          <SkeletonBlock className="h-8 w-full" />
        </div>
      </div>
    )
  }

  const calories = nutrition?.total_calories || 0
  const protein = nutrition?.total_protein || 0
  const carbs = nutrition?.total_carbs || 0
  const fat = nutrition?.total_fat || 0
  const fiber = nutrition?.total_fiber || 0


  // Show add food interface with tabs
  if (isAdding) {
    const hasResults = (addTab === 'estimate' && estimation) || scannedFood || addTab === 'quick'

    return (
      <div
        className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-3 sm:p-4 relative"
        {...photos.dropHandlers}
      >
        {isDragging && (
          <div className="absolute inset-0 z-10 flex items-center justify-center bg-white/95 dark:bg-black/90 border-2 border-dashed border-neutral-900 dark:border-white rounded-2xl pointer-events-none">
            <div className="text-neutral-900 dark:text-white text-xs uppercase tracking-[0.14em] font-medium">
              Drop photos for one meal
            </div>
          </div>
        )}
        <div className="flex items-center justify-between mb-3">
          <h2 className="text-base sm:text-lg font-semibold text-neutral-900 dark:text-white">Add Food</h2>
          <div className="flex items-center gap-1.5">
            <button
              onClick={scanning ? handleCancelScan : handleStartScan}
              className={`p-1.5 rounded-lg transition-colors ${scanning ? 'bg-neutral-900 text-white dark:bg-white dark:text-black' : 'text-neutral-400 hover:text-neutral-600 dark:hover:text-neutral-300 hover:bg-neutral-100 dark:hover:bg-neutral-900'}`}
              title={scanning ? 'Cancel scan' : 'Scan barcode'}
            >
              <svg className="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M4 3v18m3-18v18m4-18v18m3-18v18m3-18v18m3-18v18" />
              </svg>
            </button>
            <button
              onClick={handleCancel}
              className="text-sm text-neutral-500 dark:text-neutral-400 hover:text-neutral-700 dark:hover:text-neutral-200"
            >
              Cancel
            </button>
          </div>
        </div>

        {/* Barcode scanner overlay */}
        {(scanning || scannedFood) ? (
          <div className="space-y-3">
            {!scannedFood && !scannerError && (
              <>
                <div id="dashboard-barcode-scanner" className="w-full rounded-lg overflow-hidden bg-black" style={{ minHeight: 220 }} />
                {barcodeLookup.isPending && (
                  <div className="flex items-center justify-center gap-2 text-sm text-neutral-600 dark:text-neutral-400">
                    <LoadingSpinner /> Looking up barcode...
                  </div>
                )}
              </>
            )}
            {scannerError && (
              <div className="text-center space-y-3">
                <div className="p-3 bg-red-50 dark:bg-red-900/20 border border-red-200 dark:border-red-800 rounded-lg text-sm text-red-700 dark:text-red-400">
                  {scannerError}
                </div>
                <button onClick={handleScanTryAgain} className="px-4 py-2 text-sm font-medium text-neutral-900 dark:text-white hover:bg-neutral-100 dark:hover:bg-neutral-900 rounded-full transition-colors">
                  Try Again
                </button>
              </div>
            )}
            {scannedFood && (
              <div className="space-y-3">
                <div className="bg-neutral-50 dark:bg-neutral-700/50 rounded-lg p-3">
                  <input
                    type="text"
                    value={scannedFood.food_name}
                    onChange={(e) => setScannedFood({ ...scannedFood, food_name: e.target.value })}
                    className="w-full font-medium text-neutral-900 dark:text-white bg-transparent border-none p-0 focus:outline-none focus:ring-0 text-sm"
                  />
                  <div className="text-sm text-neutral-600 dark:text-neutral-300 mt-1">
                    {scannedFood.calories || 0} cal | P: {scannedFood.protein || 0}g | C: {scannedFood.carbs || 0}g | F: {scannedFood.fat || 0}g
                  </div>
                </div>
                <button onClick={handleScanTryAgain} className="text-xs uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400 hover:opacity-60">
                  Scan Again
                </button>
              </div>
            )}
          </div>
        ) : (
          <>
            {/* Tabs (hidden when scanning) */}
            <div className="flex border-b border-neutral-200 dark:border-neutral-800 mb-3">
              <button
                onClick={() => setAddTab('estimate')}
                className={`flex-1 py-1.5 text-xs font-medium ${addTab === 'estimate' ? 'text-neutral-900 dark:text-white border-b-2 border-neutral-900 dark:border-white' : 'text-neutral-500 dark:text-neutral-400'}`}
              >
                AI Estimate
              </button>
              <button
                onClick={() => setAddTab('quick')}
                className={`flex-1 py-1.5 text-xs font-medium ${addTab === 'quick' ? 'text-neutral-900 dark:text-white border-b-2 border-neutral-900 dark:border-white' : 'text-neutral-500 dark:text-neutral-400'}`}
              >
                Quick Add
              </button>
            </div>

            {/* AI Estimate tab */}
            {addTab === 'estimate' && (
              <>
                {!estimation ? (
                  <div className="space-y-3">
                    <textarea
                      value={description}
                      disabled={estimateFood.isPending}
                      onChange={(e) => setDescription(e.target.value)}
                      className="w-full px-3 py-2 border border-neutral-200 dark:border-neutral-600 rounded-lg bg-white dark:bg-neutral-700 text-neutral-900 dark:text-white resize-none text-sm"
                      placeholder="Describe your food, e.g. 'grilled chicken with rice'"
                      rows={2}
                      autoFocus
                    />
                    <FoodPhotos {...photos.picker} />
                    {estimateFood.isError && <p className="text-sm text-red-500">{estimateFood.error.message}</p>}
                    <button
                      onClick={handleEstimate}
                      disabled={(!description && !imageFiles.length) || estimateFood.isPending}
                      className="w-full py-2 bg-neutral-900 dark:bg-white text-white dark:text-black rounded-full hover:opacity-80 disabled:opacity-50 font-medium text-xs uppercase tracking-[0.14em] flex items-center justify-center gap-2"
                    >
                      {estimateFood.isPending ? <><LoadingSpinner /> Estimating...</> : 'Estimate Nutrition'}
                    </button>
                  </div>
                ) : (
                  <div className="space-y-3">
                    <div className="bg-neutral-50 dark:bg-neutral-700/50 rounded-lg p-3">
                      <div className="font-medium text-neutral-900 dark:text-white">
                        {estimation.food_name}{estimation.quantity > 1 ? ` × ${estimation.quantity}` : ''}
                      </div>
                      <div className="text-sm text-neutral-600 dark:text-neutral-300 mt-1">
                        {estimation.per_unit.calories} cal{estimation.quantity > 1 ? ' each' : ''} | P: {estimation.per_unit.protein || 0}g | C: {estimation.per_unit.carbs || 0}g | F: {estimation.per_unit.fat || 0}g
                      </div>
                      {estimation.same_as && (
                        <div className="text-xs text-neutral-500 dark:text-neutral-400 mt-1">
                          {estimation.same_as.reused
                        ? `Same as your entry on ${formatDay(estimation.same_as.log_date, { month: 'short', day: 'numeric' })}`
                        : `Your entry on ${formatDay(estimation.same_as.log_date, { month: 'short', day: 'numeric' })}: ${estimation.same_as.calories} kcal`}
                        </div>
                      )}
                      <span className={`inline-flex items-center px-1.5 py-0.5 rounded text-xs font-medium mt-1 ${
                        estimation.confidence === 'high' ? 'bg-green-100 text-green-700 dark:bg-green-900/30 dark:text-green-400' :
                        estimation.confidence === 'medium' ? 'bg-yellow-100 text-yellow-700 dark:bg-yellow-900/30 dark:text-yellow-400' :
                        'bg-red-100 text-red-700 dark:bg-red-900/30 dark:text-red-400'
                      }`}>
                        {estimation.confidence}
                      </span>
                    </div>
                    <button onClick={() => setEstimation(null)} className="text-xs uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400 hover:opacity-60">
                      Re-estimate
                    </button>
                  </div>
                )}
              </>
            )}

            {/* Quick Add tab */}
            {addTab === 'quick' && (
              <div className="space-y-3">
                <input
                  type="text"
                  value={quickName}
                  onChange={(e) => setQuickName(e.target.value)}
                  className="w-full px-3 py-2 border border-neutral-200 dark:border-neutral-600 rounded-lg bg-white dark:bg-neutral-700 text-neutral-900 dark:text-white text-sm"
                  placeholder="Food name"
                  autoFocus
                />
                <div className="grid grid-cols-3 gap-2">
                  <input type="number" value={quickCalories} onChange={(e) => setQuickCalories(e.target.value)} className="px-2 py-1.5 border border-neutral-200 dark:border-neutral-600 rounded-lg bg-white dark:bg-neutral-700 text-neutral-900 dark:text-white text-sm" placeholder="Cal" />
                  <input type="number" value={quickProtein} onChange={(e) => setQuickProtein(e.target.value)} className="px-2 py-1.5 border border-neutral-200 dark:border-neutral-600 rounded-lg bg-white dark:bg-neutral-700 text-neutral-900 dark:text-white text-sm" placeholder="Protein (g)" />
                  <input type="number" value={quickCarbs} onChange={(e) => setQuickCarbs(e.target.value)} className="px-2 py-1.5 border border-neutral-200 dark:border-neutral-600 rounded-lg bg-white dark:bg-neutral-700 text-neutral-900 dark:text-white text-sm" placeholder="Carbs (g)" />
                  <input type="number" value={quickFat} onChange={(e) => setQuickFat(e.target.value)} className="px-2 py-1.5 border border-neutral-200 dark:border-neutral-600 rounded-lg bg-white dark:bg-neutral-700 text-neutral-900 dark:text-white text-sm" placeholder="Fat (g)" />
                  <input type="number" value={quickFiber} onChange={(e) => setQuickFiber(e.target.value)} className="px-2 py-1.5 border border-neutral-200 dark:border-neutral-600 rounded-lg bg-white dark:bg-neutral-700 text-neutral-900 dark:text-white text-sm" placeholder="Fiber (g)" />
                </div>
              </div>
            )}
          </>
        )}

        {/* Meal selector + action buttons (shown when results are ready) */}
        {hasResults && (
          <div className="space-y-3 mt-3">
            <div>
              <div className="flex items-baseline justify-between gap-2 mb-1.5">
                <span className="text-xs text-neutral-500 dark:text-neutral-400">Add to meal</span>
                {/* Blank means "now". Filled in automatically when the
                    description names a time. */}
                <label className="flex items-baseline gap-1.5">
                  <span className="text-[9px] uppercase tracking-[0.12em] text-neutral-400 dark:text-neutral-600">at</span>
                  <input
                    type="time"
                    value={logTime}
                    onChange={(e) => setLogTime(e.target.value)}
                    className="bg-transparent border-b border-neutral-200 dark:border-neutral-800 text-[11px] tabular-nums text-neutral-700 dark:text-neutral-300 focus:outline-none focus:border-neutral-900 dark:focus:border-white"
                    title="Time eaten — leave blank for now"
                  />
                </label>
              </div>
              <div className="grid grid-cols-4 gap-1.5">
                {MEAL_ORDER.map((meal) => (
                  <button
                    key={meal}
                    onClick={() => setSelectedMeal(meal)}
                    className={`py-1.5 px-2 text-xs rounded-lg border transition-colors ${
                      selectedMeal === meal
                        ? 'bg-neutral-900 dark:bg-white text-white dark:text-black border-neutral-900 dark:border-white'
                        : 'border-neutral-200 dark:border-neutral-600 text-neutral-700 dark:text-neutral-300 hover:bg-neutral-50 dark:hover:bg-neutral-700'
                    }`}
                  >
                    {MEAL_LABELS[meal].label}
                  </button>
                ))}
              </div>
            </div>

            {scannedFood ? (
              <button
                onClick={handleAddScannedFood}
                disabled={!scannedFood.food_name || addFoodLog.isPending}
                className="w-full py-2 bg-neutral-900 dark:bg-white text-white dark:text-black rounded-full hover:opacity-80 disabled:opacity-50 font-medium text-xs uppercase tracking-[0.14em]"
              >
                {addFoodLog.isPending ? 'Adding...' : 'Add to Log'}
              </button>
            ) : addTab === 'estimate' && estimation ? (
              <button
                onClick={handleAddFood}
                disabled={addFoodLog.isPending}
                className="w-full py-2 bg-neutral-900 dark:bg-white text-white dark:text-black rounded-full hover:opacity-80 disabled:opacity-50 font-medium text-xs uppercase tracking-[0.14em]"
              >
                {addFoodLog.isPending ? 'Adding...' : 'Add to Log'}
              </button>
            ) : addTab === 'quick' ? (
              <button
                onClick={handleQuickAdd}
                disabled={!quickName || addFoodLog.isPending}
                className="w-full py-2 bg-neutral-900 dark:bg-white text-white dark:text-black rounded-full hover:opacity-80 disabled:opacity-50 font-medium text-xs uppercase tracking-[0.14em]"
              >
                {addFoodLog.isPending ? 'Adding...' : 'Add Food'}
              </button>
            ) : null}
          </div>
        )}
      </div>
    )
  }

  // Default view - summary with quick add
  return (
    <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 px-2.5 py-3 sm:p-4 min-h-[196px] sm:min-h-[154px]">
      <div className="flex items-center justify-between mb-3">
        <Link to="/food" className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white hover:opacity-60 transition-opacity">Food Log</Link>
        <CardAddButton label="Add food" onClick={() => { setIsAdding(true); autoSelectMeal(); }} />
      </div>

      {/* Homepage summary: remaining calories against effective goal and burn
          (using end-of-day estimates until real burn catches up or none exist). */}
      <div className="mb-3 min-h-[58px] sm:min-h-[44px]">
        <CalorieMeter
          calories={calories}
          goal={calorieGoal}
          burn={energy?.burn?.total_calories ?? null}
          endOfDayGoalEstimate={energy?.goal?.end_of_day_goal_estimate ?? null}
          endOfDayBurnEstimate={energy?.goal?.end_of_day_burn_estimate ?? null}
          summary="remaining"
        />
      </div>

      <MacroBars
        protein={protein} carbs={carbs} fat={fat} fiber={fiber}
        proteinGoal={proteinGoal} carbsGoal={carbsGoal}
        fatGoal={fatGoal} fiberGoal={fiberGoal}
        className="mb-2.5"
      />

    </div>
  )
}

/** One module of the dashboard, by its id in lib/dashboardLayout. Several
 *  draw nothing until they apply (GLP-1 and Gratitude once switched on in
 *  Settings, Body DNA once there's a genome, Mood when a check-in is due). */
function renderModule(id: ModuleId, mikeOnly: boolean) {
  switch (id) {
    // Sleep, readiness, activity, weight: today's numbers.
    case 'daily': return <DailyHealthSection />
    // Cross-record statistical correlations (fast-moving, labs, genetics).
    case 'correlations': return <CorrelationsCard />
    // Optional (HUD-420): hidden until switched on in Settings.
    case 'diary': return <DiaryCard />
    // Behind the operator personal-modules flag; off by default.
    // unless switched on in Settings, with a station chosen.
    case 'tides': return mikeOnly ? <TidesModule /> : null
    case 'food': return <FoodLogSection />
    // Today, this week, the last sessions, and inline logging.
    case 'workouts': return <WorkoutsCard />
    // HUD-140; by default directly below Workouts (HUD-135).
    case 'glp1': return <Glp1Card />
    // HUD-320.
    case 'gratitude': return <GratitudeDashboardCard />
    // Sleep, readiness, activity, resting HR and HRV.
    case 'biometrics':
      return (
        <DeferredViewport fallback={<CardSkeleton title="Biometrics" minHeight="min-h-[260px]" />}>
          <BiometricsSection />
        </DeferredViewport>
      )
    // HUD-328: the way in, once a genome is processed.
    case 'body_dna':
      return (
        <DeferredViewport fallback={<CardSkeleton title="Body & DNA" minHeight="min-h-[160px]" />}>
          <BodyDnaCard />
        </DeferredViewport>
      )
    // Calories, protein, macros, weight and body fat on one date axis.
    case 'food_body':
      return (
        <DeferredViewport fallback={<CardSkeleton title="Nutrition" minHeight="min-h-[220px]" />}>
          <CaltrackSection />
        </DeferredViewport>
      )
    case 'mood': return <MoodReminderCard />
    // Hidden while off in Settings (HUD-435); the habits are kept.
    case 'habits': return <HabitsModule />
  }
}

export function Dashboard() {
  const mikeOnly = !!useFeatures().data?.mike_only
  const { layout, loaded } = useDashboardLayout()
  const [setupHidden, , setupHiddenLoaded] = useSetupHidden()
  const [setupSettled, setSetupSettled] = useState(isSetupKnownCompleteLocally)
  const markSetupSettled = useCallback(() => setSetupSettled(true), [])
  const setupReady = setupSettled || (setupHiddenLoaded && setupHidden)

  // Safety valve: never block dashboard cards indefinitely if the lazy
  // SetupChecklist chunk or onboarding check stalls.
  useEffect(() => {
    if (setupReady || !setupHiddenLoaded) return
    const timer = window.setTimeout(() => setSetupSettled(true), 2500)
    return () => window.clearTimeout(timer)
  }, [setupReady, setupHiddenLoaded])

  // Auto-sync integrations on Dashboard load (syncs if data is stale)
  useOuraAutoSync()
  useWithingsAutoSync()

  return (
    <div className="space-y-3 sm:space-y-6">
      <AssistantHealthBanner />

      {/* First run, all of it: what to connect and do, until it's done (or hidden).
          Mounted while resolving so its queries run in parallel, and revealed
          atomically alongside the dashboard modules so it never pushes Today /
          Food / Workouts down mid-load. */}
      <SetupChecklist onSettled={markSetupSettled} visible={setupReady && loaded} />
      {/* Back here from a device sign-in started on this page: what happened.
          While the checklist is showing, it carries the progress line. */}
      <DashboardConnectNotices />

      {!(setupReady && loaded) && (
        <div className="space-y-3 sm:space-y-6" aria-busy="true" aria-label="Loading dashboard">
          <ModuleSkeleton title="Today" minHeightClass="min-h-[214px] lg:min-h-[172px]" lines={3} />
          <ModuleSkeleton title="Food Log" minHeightClass="min-h-[196px] sm:min-h-[154px]" lines={2} />
          <ModuleSkeleton title="Workouts" minHeightClass="min-h-[260px]" lines={4} />
        </div>
      )}

      {/* The modules, in the person's order, minus the ones they hid
          (HUD-413; Settings → Dashboard → Cards). Drawn once preferences and
          first-run setup state are ready, so neither hidden modules flash nor
          SetupChecklist shoves cards down mid-load. */}
      {setupReady && loaded && layout.order.filter(id => !layout.hidden.includes(id)).map(id => (
        <Fragment key={id}>
          <Suspense fallback={moduleFallback(id)}>{renderModule(id, mikeOnly)}</Suspense>
        </Fragment>
      ))}

      {setupReady && loaded && (
        <div className="flex justify-center">
          <Link to="/settings#dashboard"
            className="inline-flex min-h-[44px] items-center px-3 text-[11px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400 hover:text-neutral-900 dark:hover:text-white transition-colors">
            Customize
          </Link>
        </div>
      )}
    </div>
  )
}

