import { FoodPhotos, useFoodPhotos } from './FoodPhotos'
import { useState, useRef, useEffect, useCallback } from 'react'
import type { Html5Qrcode } from 'html5-qrcode'
import { canUseNativeBarcodeScanner, scanNativeBarcode } from '../../lib/nativeBarcode'
import { ModalDialog } from '../common/ModalDialog'
import {
  useAddFoodLog,
  useUpdateFoodLog,
  useEstimateFood,
  useBarcodeLookup,
  MEAL_LABELS,
  type MealType,
  type FoodLogEntry,
  type FoodLogCreate,
  type FoodEstimation,
} from '../../hooks/useFood'
import { LoadingSpinner } from '../common/LoadingSpinner'
import { formatDay } from '../../lib/datetime'
import { timeOfDay } from './foodUtils'

export function FoodEstimateModal({
  meal,
  date,
  onClose,
  editEntry,
}: {
  meal: MealType
  date: string
  onClose: () => void
  editEntry?: FoodLogEntry | null
}) {
  const [activeTab, setActiveTab] = useState<'estimate' | 'quick'>(editEntry ? 'quick' : 'estimate')
  const [scanning, setScanning] = useState(false)

  // AI Estimate state
  const [description, setDescription] = useState('')
  const [estimation, setEstimation] = useState<FoodEstimation | null>(null)
  const [editedEstimation, setEditedEstimation] = useState<{
    food_name: string
    servings: string
    calories: string
    protein: string
    carbs: string
    fat: string
    fiber: string
  } | null>(null)

  // Quick add state
  const [quickAddName, setQuickAddName] = useState(editEntry?.food_name || '')
  const [quickAddCalories, setQuickAddCalories] = useState<string>(
    editEntry?.calories?.toString() || ''
  )
  const [quickAddProtein, setQuickAddProtein] = useState<string>(
    editEntry?.protein?.toString() || ''
  )
  const [quickAddCarbs, setQuickAddCarbs] = useState<string>(
    editEntry?.carbs?.toString() || ''
  )
  const [quickAddFat, setQuickAddFat] = useState<string>(
    editEntry?.fat?.toString() || ''
  )
  const [quickAddFiber, setQuickAddFiber] = useState<string>(
    editEntry?.fiber?.toString() || ''
  )

  // Barcode scan state
  const [scannerActive, setScannerActive] = useState(false)
  const [scannedFood, setScannedFood] = useState<{
    food_name: string
    serving_description: string
    servings: string
    calories: string
    protein: string
    carbs: string
    fat: string
    fiber: string
    sugar: string
    sodium: string
  } | null>(null)
  const [scannerError, setScannerError] = useState<string | null>(null)
  const scannerRef = useRef<Html5Qrcode | null>(null)
  const scannerMountedRef = useRef(false)

  const estimateFood = useEstimateFood()
  const barcodeLookup = useBarcodeLookup()
  const addFoodLog = useAddFoodLog()
  const updateFoodLog = useUpdateFoodLog()

  const isEditing = !!editEntry

  const stopScanner = useCallback(async () => {
    if (scannerRef.current) {
      try {
        const state = scannerRef.current.getState()
        if (state === 2) { // SCANNING
          await scannerRef.current.stop()
        }
      } catch {
        // ignore cleanup errors
      }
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
        const label = result.brand
          ? `${result.food_name} (${result.brand})`
          : result.food_name
        setScannedFood({
          food_name: label,
          serving_description: result.serving_description || '',
          servings: '1',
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

    // Native iOS AVFoundation scanner: zero html5-qrcode load or webview camera overhead.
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
      // outcome.kind === 'fallback' → fall through to html5-qrcode below
    }

    // Small delay to ensure DOM element exists
    await new Promise((r) => setTimeout(r, 100))

    const el = document.getElementById('barcode-scanner')
    if (!el) return

    try {
      const { Html5Qrcode } = await import('html5-qrcode')
      const scanner = new Html5Qrcode('barcode-scanner')
      scannerRef.current = scanner
      setScannerActive(true)

      await scanner.start(
        { facingMode: 'environment' },
        { fps: 10, qrbox: { width: 250, height: 150 } },
        async (decodedText) => {
          // Stop scanner on successful scan
          try {
            await scanner.stop()
          } catch {
            // ignore
          }
          scannerRef.current = null
          setScannerActive(false)
          await lookupBarcode(decodedText)
        },
        () => {
          // ignore non-match frames
        },
      )
    } catch (err: unknown) {
      setScannerActive(false)
      setScannerError(
        err instanceof Error && err.message.includes('Permission')
          ? 'Camera permission denied. Please allow camera access and try again.'
          : err instanceof Error
          ? err.message
          : 'Failed to start camera',
      )
    }
  }, [barcodeLookup])

  // Auto-start scanner when scanning mode is activated
  useEffect(() => {
    if (scanning && !scannerActive && !scannedFood && !scannerError && !barcodeLookup.isPending) {
      if (!scannerMountedRef.current) {
        scannerMountedRef.current = true
        startScanner()
      }
    }
    if (!scanning) {
      scannerMountedRef.current = false
    }
  }, [scanning, scannerActive, scannedFood, scannerError, barcodeLookup.isPending, startScanner])

  // Cleanup scanner on unmount
  useEffect(() => {
    return () => {
      if (scannerRef.current) {
        try {
          const state = scannerRef.current.getState()
          if (state === 2) {
            scannerRef.current.stop().catch(() => {})
          }
        } catch {
          // ignore
        }
      }
    }
  }, [])

  const photos = useFoodPhotos(activeTab === 'estimate' && !scanning, estimateFood.isPending, () => {
    estimateFood.reset()
    setEstimation(null)
    setEditedEstimation(null)
  })
  const { files: imageFiles, isDragging } = photos

  const handleEstimate = async () => {
    if (!description && imageFiles.length === 0) return

    try {
      const result = await estimateFood.mutateAsync({
        description: description || undefined,
        images: imageFiles.length > 0 ? imageFiles : undefined,
      })
      setEstimation(result)
      setEditedEstimation({
        food_name: result.food_name,
        servings: String(result.quantity || 1),
        // One unit's numbers, with the count as servings (HUD-417).
        calories: result.per_unit.calories?.toString() || '',
        protein: result.per_unit.protein?.toString() || '',
        carbs: result.per_unit.carbs?.toString() || '',
        fat: result.per_unit.fat?.toString() || '',
        fiber: result.per_unit.fiber?.toString() || '',
      })
    } catch {
      // Error is in estimateFood.error
    }
  }

  // Blank means "now" — the backend falls back to CURRENT_TIMESTAMP, which is
  // what every entry did before this existed. When editing, seed from the
  // entry's own timestamp so the field shows what's actually stored rather
  // than reading as "unset" and silently re-stamping it on save.
  const [logTime, setLogTime] = useState(() => timeOfDay(editEntry?.created_at))

  useEffect(() => {
    setLogTime(timeOfDay(editEntry?.created_at))
  }, [editEntry?.created_at])

  useEffect(() => {
    if (estimation?.log_time) setLogTime(estimation.log_time)
  }, [estimation?.log_time])

  const handleSaveEstimation = async () => {
    if (!editedEstimation) return

    const entry: FoodLogCreate = {
      log_date: date,
      log_time: logTime || undefined,
      meal,
      food_name: editedEstimation.food_name,
      // The estimate is per unit (HUD-417): three cans are three servings of
      // one can, not one serving of three.
      servings: parseFloat(editedEstimation.servings) > 0 ? parseFloat(editedEstimation.servings) : 1,
      calories: editedEstimation.calories ? parseFloat(editedEstimation.calories) : undefined,
      protein: editedEstimation.protein ? parseFloat(editedEstimation.protein) : undefined,
      carbs: editedEstimation.carbs ? parseFloat(editedEstimation.carbs) : undefined,
      fat: editedEstimation.fat ? parseFloat(editedEstimation.fat) : undefined,
      fiber: editedEstimation.fiber ? parseFloat(editedEstimation.fiber) : undefined,
      // Pass the AI's alcohol estimate through; if absent the backend infers
      // it from the drink name, same as caffeine.
      alcohol_drinks: estimation?.per_unit.alcohol_drinks ?? undefined,
      // Pass the AI's caffeine estimate through; if absent the backend infers
      // it from the food name (e.g. coffee/tea).
      caffeine: estimation?.per_unit.caffeine ?? undefined,
      // Link the saved estimation photos to this entry so they show in
      // the nutrition view.
      photo_ids: estimation?.photo_ids?.length ? estimation.photo_ids : undefined,
    }

    if (editEntry) {
      await updateFoodLog.mutateAsync({ id: editEntry.id, ...entry })
    } else {
      await addFoodLog.mutateAsync(entry)
    }
    onClose()
  }

  const handleQuickAdd = async () => {
    const entry: FoodLogCreate = {
      log_date: date,
      log_time: logTime || undefined,
      meal,
      food_name: quickAddName,
      servings: 1,
      calories: quickAddCalories ? parseFloat(quickAddCalories) : undefined,
      protein: quickAddProtein ? parseFloat(quickAddProtein) : undefined,
      carbs: quickAddCarbs ? parseFloat(quickAddCarbs) : undefined,
      fat: quickAddFat ? parseFloat(quickAddFat) : undefined,
      fiber: quickAddFiber ? parseFloat(quickAddFiber) : undefined,
    }

    if (editEntry) {
      await updateFoodLog.mutateAsync({ id: editEntry.id, ...entry })
    } else {
      await addFoodLog.mutateAsync(entry)
    }
    onClose()
  }

  const handleSaveBarcodeFood = async () => {
    if (!scannedFood) return

    const servings = parseFloat(scannedFood.servings)
    const entry: FoodLogCreate = {
      log_date: date,
      log_time: logTime || undefined,
      meal,
      food_name: scannedFood.food_name,
      servings: servings > 0 ? servings : 1,
      calories: scannedFood.calories ? parseFloat(scannedFood.calories) : undefined,
      protein: scannedFood.protein ? parseFloat(scannedFood.protein) : undefined,
      carbs: scannedFood.carbs ? parseFloat(scannedFood.carbs) : undefined,
      fat: scannedFood.fat ? parseFloat(scannedFood.fat) : undefined,
      fiber: scannedFood.fiber ? parseFloat(scannedFood.fiber) : undefined,
      sugar: scannedFood.sugar ? parseFloat(scannedFood.sugar) : undefined,
      sodium: scannedFood.sodium ? parseFloat(scannedFood.sodium) : undefined,
    }

    await addFoodLog.mutateAsync(entry)
    onClose()
  }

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

  const handleTryAgain = async () => {
    setScannerError(null)
    setScannedFood(null)
    scannerMountedRef.current = false
    await new Promise((r) => setTimeout(r, 50))
    scannerMountedRef.current = true
    startScanner()
  }

  const confidenceBadge = (confidence: string) => {
    const colors = {
      high: 'bg-green-100 text-green-700 dark:bg-green-900/30 dark:text-green-400',
      medium: 'bg-yellow-100 text-yellow-700 dark:bg-yellow-900/30 dark:text-yellow-400',
      low: 'bg-red-100 text-red-700 dark:bg-red-900/30 dark:text-red-400',
    }
    return (
      <span className={`inline-flex items-center px-2 py-0.5 rounded text-xs font-medium ${colors[confidence as keyof typeof colors] || colors.medium}`}>
        {confidence} confidence
      </span>
    )
  }

  return (
    <ModalDialog
      onClose={onClose}
      closedby="closerequest"
      ariaLabel={isEditing ? 'Edit Food' : `Add to ${MEAL_LABELS[meal].label}`}
      className="w-[calc(100%-2rem)] max-w-lg"
    >
      <div
        className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 w-full max-h-[90vh] overflow-hidden flex flex-col relative"
        {...photos.dropHandlers}
      >
        {isDragging && (
          <div className="absolute inset-0 z-10 flex items-center justify-center bg-white/95 dark:bg-black/90 border-2 border-dashed border-neutral-900 dark:border-white rounded-lg pointer-events-none">
            <div className="text-neutral-900 dark:text-white text-xs uppercase tracking-[0.14em] font-medium">
              Drop photos for one meal
            </div>
          </div>
        )}
        {/* Header */}
        <div className="flex items-center justify-between p-4 border-b border-neutral-200 dark:border-neutral-800">
          <div className="flex items-baseline gap-3 min-w-0">
            <h2 className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white">
              {isEditing ? 'Edit Food' : `Add to ${MEAL_LABELS[meal].label}`}
            </h2>
            {/* Blank means "now". The estimator fills this in when the
                description names a time ("9:45 AM"), so the common case is
                that you never touch it. */}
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
          <div className="flex items-center gap-1">
            {!isEditing && (
              <button
                onClick={scanning ? handleCancelScan : handleStartScan}
                className={`p-1.5 rounded-lg transition-colors ${scanning ? 'bg-neutral-900 text-white dark:bg-white dark:text-black' : 'text-neutral-400 hover:text-neutral-600 dark:hover:text-neutral-300 hover:bg-neutral-100 dark:hover:bg-neutral-900'}`}
                title={scanning ? 'Cancel scan' : 'Scan barcode'}
              >
                <svg className="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                  <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M4 3v18m3-18v18m4-18v18m3-18v18m3-18v18m3-18v18" />
                </svg>
              </button>
            )}
            <button
              onClick={onClose}
              className="p-1 text-neutral-400 hover:text-neutral-600 dark:hover:text-neutral-300"
            >
              <svg className="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M6 18L18 6M6 6l12 12" />
              </svg>
            </button>
          </div>
        </div>

        {/* Tabs (hidden when scanning) */}
        {!scanning && !scannedFood && (
          <div className="flex border-b border-neutral-200 dark:border-neutral-800">
            <button
              onClick={() => setActiveTab('estimate')}
              className={`flex-1 py-2 text-sm font-medium ${
                activeTab === 'estimate'
                  ? 'text-neutral-900 dark:text-white border-b-2 border-neutral-900 dark:border-white'
                  : 'text-neutral-500 dark:text-neutral-400'
              }`}
            >
              AI Estimate
            </button>
            <button
              onClick={() => setActiveTab('quick')}
              className={`flex-1 py-2 text-sm font-medium ${
                activeTab === 'quick'
                  ? 'text-neutral-900 dark:text-white border-b-2 border-neutral-900 dark:border-white'
                  : 'text-neutral-500 dark:text-neutral-400'
              }`}
            >
              Quick Add
            </button>
          </div>
        )}

        {/* Content */}
        <div className="flex-1 overflow-y-auto p-4">
          {scanning || scannedFood ? (
            <div className="space-y-4">
              {/* Scanner viewport */}
              {!scannedFood && !scannerError && (
                <>
                  <div
                    id="barcode-scanner"
                    className="w-full rounded-lg overflow-hidden bg-black"
                    style={{ minHeight: 250 }}
                  />
                  {barcodeLookup.isPending && (
                    <div className="flex items-center justify-center gap-2 text-sm text-neutral-600 dark:text-neutral-400">
                      <LoadingSpinner />
                      Looking up barcode...
                    </div>
                  )}
                </>
              )}

              {/* Error */}
              {scannerError && (
                <div className="text-center space-y-3">
                  <div className="p-3 bg-red-50 dark:bg-red-900/20 border border-red-200 dark:border-red-800 rounded-lg text-sm text-red-700 dark:text-red-400">
                    {scannerError}
                  </div>
                  <button
                    onClick={handleTryAgain}
                    className="px-4 py-2 text-sm font-medium text-neutral-900 dark:text-white hover:bg-neutral-100 dark:hover:bg-neutral-900 rounded-lg transition-colors"
                  >
                    Try Again
                  </button>
                </div>
              )}

              {/* Scanned results (editable) */}
              {scannedFood && (
                <div className="space-y-3">
                  <div className="flex items-center justify-between">
                    <span className="text-sm font-medium text-neutral-700 dark:text-neutral-300">
                      Scanned Food
                    </span>
                    <button
                      onClick={handleTryAgain}
                      className="text-sm text-neutral-900 dark:text-white hover:underline"
                    >
                      Scan Again
                    </button>
                  </div>

                  <div>
                    <label className="block text-sm font-medium text-neutral-700 dark:text-neutral-300 mb-1">
                      Food Name
                    </label>
                    <input
                      type="text"
                      value={scannedFood.food_name}
                      onChange={(e) => setScannedFood({ ...scannedFood, food_name: e.target.value })}
                      className="w-full px-3 py-2 border border-neutral-300 dark:border-neutral-600 rounded-lg bg-white dark:bg-neutral-700 text-neutral-900 dark:text-white"
                    />
                  </div>

                  <div>
                    <label className="block text-sm font-medium text-neutral-700 dark:text-neutral-300 mb-1">
                      Portion (servings)
                    </label>
                    <input
                      type="number"
                      min="0"
                      step="0.25"
                      inputMode="decimal"
                      value={scannedFood.servings}
                      onChange={(e) => setScannedFood({ ...scannedFood, servings: e.target.value })}
                      className="w-full px-3 py-2 border border-neutral-300 dark:border-neutral-600 rounded-lg bg-white dark:bg-neutral-700 text-neutral-900 dark:text-white"
                    />
                    <p className="mt-1 text-xs text-neutral-500 dark:text-neutral-400">
                      Values below are per serving{scannedFood.serving_description ? ` (${scannedFood.serving_description})` : ''}. Enter how many you ate — e.g. 0.5 for half.
                    </p>
                  </div>

                  <div className="grid grid-cols-2 gap-3">
                    <div>
                      <label className="block text-sm font-medium text-neutral-700 dark:text-neutral-300 mb-1">Calories <span className="text-neutral-400">/ serving</span></label>
                      <input type="number" value={scannedFood.calories} onChange={(e) => setScannedFood({ ...scannedFood, calories: e.target.value })} className="w-full px-3 py-2 border border-neutral-300 dark:border-neutral-600 rounded-lg bg-white dark:bg-neutral-700 text-neutral-900 dark:text-white" />
                    </div>
                    <div>
                      <label className="block text-sm font-medium text-neutral-700 dark:text-neutral-300 mb-1">Protein (g)</label>
                      <input type="number" value={scannedFood.protein} onChange={(e) => setScannedFood({ ...scannedFood, protein: e.target.value })} className="w-full px-3 py-2 border border-neutral-300 dark:border-neutral-600 rounded-lg bg-white dark:bg-neutral-700 text-neutral-900 dark:text-white" />
                    </div>
                    <div>
                      <label className="block text-sm font-medium text-neutral-700 dark:text-neutral-300 mb-1">Carbs (g)</label>
                      <input type="number" value={scannedFood.carbs} onChange={(e) => setScannedFood({ ...scannedFood, carbs: e.target.value })} className="w-full px-3 py-2 border border-neutral-300 dark:border-neutral-600 rounded-lg bg-white dark:bg-neutral-700 text-neutral-900 dark:text-white" />
                    </div>
                    <div>
                      <label className="block text-sm font-medium text-neutral-700 dark:text-neutral-300 mb-1">Fat (g)</label>
                      <input type="number" value={scannedFood.fat} onChange={(e) => setScannedFood({ ...scannedFood, fat: e.target.value })} className="w-full px-3 py-2 border border-neutral-300 dark:border-neutral-600 rounded-lg bg-white dark:bg-neutral-700 text-neutral-900 dark:text-white" />
                    </div>
                    <div>
                      <label className="block text-sm font-medium text-neutral-700 dark:text-neutral-300 mb-1">Fiber (g)</label>
                      <input type="number" value={scannedFood.fiber} onChange={(e) => setScannedFood({ ...scannedFood, fiber: e.target.value })} className="w-full px-3 py-2 border border-neutral-300 dark:border-neutral-600 rounded-lg bg-white dark:bg-neutral-700 text-neutral-900 dark:text-white" />
                    </div>
                    <div>
                      <label className="block text-sm font-medium text-neutral-700 dark:text-neutral-300 mb-1">Sugar (g)</label>
                      <input type="number" value={scannedFood.sugar} onChange={(e) => setScannedFood({ ...scannedFood, sugar: e.target.value })} className="w-full px-3 py-2 border border-neutral-300 dark:border-neutral-600 rounded-lg bg-white dark:bg-neutral-700 text-neutral-900 dark:text-white" />
                    </div>
                  </div>

                  {(() => {
                    const s = parseFloat(scannedFood.servings)
                    const mult = s > 0 ? s : 1
                    const cals = parseFloat(scannedFood.calories)
                    const p = parseFloat(scannedFood.protein)
                    const c = parseFloat(scannedFood.carbs)
                    const f = parseFloat(scannedFood.fat)
                    const fmt = (v: number) => (Number.isInteger(v) ? v.toString() : v.toFixed(1))
                    return (
                      <div className="rounded-lg bg-neutral-50 dark:bg-neutral-700/40 px-3 py-2 text-sm text-neutral-700 dark:text-neutral-300">
                        Logging {fmt(mult)} serving{mult !== 1 ? 's' : ''}:{' '}
                        <span className="font-medium">{Number.isFinite(cals) ? `${fmt(cals * mult)} kcal` : '—'}</span>
                        {Number.isFinite(p) && ` · P ${fmt(p * mult)}g`}
                        {Number.isFinite(c) && ` · C ${fmt(c * mult)}g`}
                        {Number.isFinite(f) && ` · F ${fmt(f * mult)}g`}
                      </div>
                    )
                  })()}
                </div>
              )}
            </div>
          ) : activeTab === 'estimate' ? (
            <div className="space-y-4">
              {/* Description input */}
              <div>
                <label className="block text-sm font-medium text-neutral-700 dark:text-neutral-300 mb-1">
                  Describe your food
                </label>
                <textarea
                  value={description}
                  disabled={estimateFood.isPending}
                  onChange={(e) => {
                    setDescription(e.target.value)
                    // Reset estimation when description changes
                    if (estimation) {
                      setEstimation(null)
                      setEditedEstimation(null)
                    }
                  }}
                  className="w-full px-3 py-2 border border-neutral-300 dark:border-neutral-600 rounded-lg bg-white dark:bg-neutral-700 text-neutral-900 dark:text-white resize-none"
                  placeholder="e.g., grilled chicken breast with 1 cup rice and steamed broccoli"
                  rows={3}
                  autoFocus
                />
              </div>

              <FoodPhotos {...photos.picker} />
              {/* Estimate button */}
              {!estimation && (
                <button
                  onClick={handleEstimate}
                  disabled={(!description && imageFiles.length === 0) || estimateFood.isPending}
                  className="w-full py-2.5 bg-neutral-900 dark:bg-white text-white dark:text-black rounded-lg hover:opacity-80 disabled:opacity-50 disabled:cursor-not-allowed font-medium flex items-center justify-center gap-2"
                >
                  {estimateFood.isPending ? (
                    <>
                      <LoadingSpinner />
                      Estimating...
                    </>
                  ) : (
                    <>
                      <svg className="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                        <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M13 10V3L4 14h7v7l9-11h-7z" />
                      </svg>
                      Estimate Nutrition
                    </>
                  )}
                </button>
              )}

              {/* Error */}
              {estimateFood.isError && (
                <div className="p-3 bg-red-50 dark:bg-red-900/20 border border-red-200 dark:border-red-800 rounded-lg text-sm text-red-700 dark:text-red-400">
                  {estimateFood.error.message}
                </div>
              )}

              {/* Results */}
              {estimation && editedEstimation && (
                <div className="space-y-3">
                  <div className="flex items-center justify-between">
                    <span className="text-sm font-medium text-neutral-700 dark:text-neutral-300">
                      Estimation Results
                    </span>
                    {confidenceBadge(estimation.confidence)}
                  </div>

                  {estimation.serving_description && (
                    <p className="text-xs text-neutral-500 dark:text-neutral-400">
                      Portion: {estimation.serving_description}
                    </p>
                  )}
                  {estimation.same_as && (
                    <p className="text-xs text-neutral-500 dark:text-neutral-400">
                      {estimation.same_as.reused
                        ? `Same as your entry on ${formatDay(estimation.same_as.log_date, { month: 'short', day: 'numeric' })}`
                        : `Your entry on ${formatDay(estimation.same_as.log_date, { month: 'short', day: 'numeric' })}: ${estimation.same_as.calories} kcal`}
                    </p>
                  )}

                  <div>
                    <label className="block text-sm font-medium text-neutral-700 dark:text-neutral-300 mb-1">
                      Food Name
                    </label>
                    <input
                      type="text"
                      value={editedEstimation.food_name}
                      onChange={(e) => setEditedEstimation({ ...editedEstimation, food_name: e.target.value })}
                      className="w-full px-3 py-2 border border-neutral-300 dark:border-neutral-600 rounded-lg bg-white dark:bg-neutral-700 text-neutral-900 dark:text-white"
                    />
                  </div>

                  <div className="grid grid-cols-2 gap-3">
                    <div>
                      <label className="block text-sm font-medium text-neutral-700 dark:text-neutral-300 mb-1">
                        Servings
                      </label>
                      <input
                        type="number"
                        min="0"
                        step="any"
                        value={editedEstimation.servings}
                        onChange={(e) => setEditedEstimation({ ...editedEstimation, servings: e.target.value })}
                        className="w-full px-3 py-2 border border-neutral-300 dark:border-neutral-600 rounded-lg bg-white dark:bg-neutral-700 text-neutral-900 dark:text-white"
                      />
                    </div>
                    <div>
                      <label className="block text-sm font-medium text-neutral-700 dark:text-neutral-300 mb-1">
                        Calories per serving
                      </label>
                      <input
                        type="number"
                        value={editedEstimation.calories}
                        onChange={(e) => setEditedEstimation({ ...editedEstimation, calories: e.target.value })}
                        className="w-full px-3 py-2 border border-neutral-300 dark:border-neutral-600 rounded-lg bg-white dark:bg-neutral-700 text-neutral-900 dark:text-white"
                      />
                    </div>
                    <div>
                      <label className="block text-sm font-medium text-neutral-700 dark:text-neutral-300 mb-1">
                        Protein (g)
                      </label>
                      <input
                        type="number"
                        value={editedEstimation.protein}
                        onChange={(e) => setEditedEstimation({ ...editedEstimation, protein: e.target.value })}
                        className="w-full px-3 py-2 border border-neutral-300 dark:border-neutral-600 rounded-lg bg-white dark:bg-neutral-700 text-neutral-900 dark:text-white"
                      />
                    </div>
                    <div>
                      <label className="block text-sm font-medium text-neutral-700 dark:text-neutral-300 mb-1">
                        Carbs (g)
                      </label>
                      <input
                        type="number"
                        value={editedEstimation.carbs}
                        onChange={(e) => setEditedEstimation({ ...editedEstimation, carbs: e.target.value })}
                        className="w-full px-3 py-2 border border-neutral-300 dark:border-neutral-600 rounded-lg bg-white dark:bg-neutral-700 text-neutral-900 dark:text-white"
                      />
                    </div>
                    <div>
                      <label className="block text-sm font-medium text-neutral-700 dark:text-neutral-300 mb-1">
                        Fat (g)
                      </label>
                      <input
                        type="number"
                        value={editedEstimation.fat}
                        onChange={(e) => setEditedEstimation({ ...editedEstimation, fat: e.target.value })}
                        className="w-full px-3 py-2 border border-neutral-300 dark:border-neutral-600 rounded-lg bg-white dark:bg-neutral-700 text-neutral-900 dark:text-white"
                      />
                    </div>
                    <div>
                      <label className="block text-sm font-medium text-neutral-700 dark:text-neutral-300 mb-1">
                        Fiber (g)
                      </label>
                      <input
                        type="number"
                        value={editedEstimation.fiber}
                        onChange={(e) => setEditedEstimation({ ...editedEstimation, fiber: e.target.value })}
                        className="w-full px-3 py-2 border border-neutral-300 dark:border-neutral-600 rounded-lg bg-white dark:bg-neutral-700 text-neutral-900 dark:text-white"
                      />
                    </div>
                  </div>

                  <button
                    onClick={() => {
                      setEstimation(null)
                      setEditedEstimation(null)
                    }}
                    className="text-sm text-neutral-900 dark:text-white hover:underline"
                  >
                    Re-estimate
                  </button>
                </div>
              )}
            </div>
          ) : (
            /* Quick Add tab */
            <div className="space-y-4">
              <div>
                <label className="block text-sm font-medium text-neutral-700 dark:text-neutral-300 mb-1">
                  Food Name
                </label>
                <input
                  type="text"
                  value={quickAddName}
                  onChange={(e) => setQuickAddName(e.target.value)}
                  className="w-full px-3 py-2 border border-neutral-300 dark:border-neutral-600 rounded-lg bg-white dark:bg-neutral-700 text-neutral-900 dark:text-white"
                  placeholder="e.g., Homemade soup"
                  autoFocus
                />
              </div>
              <div className="grid grid-cols-2 gap-4">
                <div>
                  <label className="block text-sm font-medium text-neutral-700 dark:text-neutral-300 mb-1">
                    Calories
                  </label>
                  <input
                    type="number"
                    value={quickAddCalories}
                    onChange={(e) => setQuickAddCalories(e.target.value)}
                    className="w-full px-3 py-2 border border-neutral-300 dark:border-neutral-600 rounded-lg bg-white dark:bg-neutral-700 text-neutral-900 dark:text-white"
                    placeholder="kcal"
                  />
                </div>
                <div>
                  <label className="block text-sm font-medium text-neutral-700 dark:text-neutral-300 mb-1">
                    Protein (g)
                  </label>
                  <input
                    type="number"
                    value={quickAddProtein}
                    onChange={(e) => setQuickAddProtein(e.target.value)}
                    className="w-full px-3 py-2 border border-neutral-300 dark:border-neutral-600 rounded-lg bg-white dark:bg-neutral-700 text-neutral-900 dark:text-white"
                    placeholder="g"
                  />
                </div>
                <div>
                  <label className="block text-sm font-medium text-neutral-700 dark:text-neutral-300 mb-1">
                    Carbs (g)
                  </label>
                  <input
                    type="number"
                    value={quickAddCarbs}
                    onChange={(e) => setQuickAddCarbs(e.target.value)}
                    className="w-full px-3 py-2 border border-neutral-300 dark:border-neutral-600 rounded-lg bg-white dark:bg-neutral-700 text-neutral-900 dark:text-white"
                    placeholder="g"
                  />
                </div>
                <div>
                  <label className="block text-sm font-medium text-neutral-700 dark:text-neutral-300 mb-1">
                    Fat (g)
                  </label>
                  <input
                    type="number"
                    value={quickAddFat}
                    onChange={(e) => setQuickAddFat(e.target.value)}
                    className="w-full px-3 py-2 border border-neutral-300 dark:border-neutral-600 rounded-lg bg-white dark:bg-neutral-700 text-neutral-900 dark:text-white"
                    placeholder="g"
                  />
                </div>
                <div>
                  <label className="block text-sm font-medium text-neutral-700 dark:text-neutral-300 mb-1">
                    Fiber (g)
                  </label>
                  <input
                    type="number"
                    value={quickAddFiber}
                    onChange={(e) => setQuickAddFiber(e.target.value)}
                    className="w-full px-3 py-2 border border-neutral-300 dark:border-neutral-600 rounded-lg bg-white dark:bg-neutral-700 text-neutral-900 dark:text-white"
                    placeholder="g"
                  />
                </div>
              </div>
            </div>
          )}
        </div>

        {/* Footer */}
        <div className="p-4 border-t border-neutral-200 dark:border-neutral-800">
          {scannedFood ? (
            <button
              onClick={handleSaveBarcodeFood}
              disabled={!scannedFood.food_name || addFoodLog.isPending}
              className="w-full py-2 bg-neutral-900 dark:bg-white text-white dark:text-black rounded-lg hover:opacity-80 disabled:opacity-50 disabled:cursor-not-allowed font-medium"
            >
              {addFoodLog.isPending ? 'Adding...' : 'Add to Log'}
            </button>
          ) : activeTab === 'estimate' && estimation && editedEstimation ? (
            <button
              onClick={handleSaveEstimation}
              disabled={!editedEstimation.food_name || addFoodLog.isPending || updateFoodLog.isPending}
              className="w-full py-2 bg-neutral-900 dark:bg-white text-white dark:text-black rounded-lg hover:opacity-80 disabled:opacity-50 disabled:cursor-not-allowed font-medium"
            >
              {addFoodLog.isPending || updateFoodLog.isPending
                ? 'Saving...'
                : isEditing
                ? 'Save Changes'
                : 'Add to Log'}
            </button>
          ) : activeTab === 'quick' ? (
            <button
              onClick={handleQuickAdd}
              disabled={!quickAddName || addFoodLog.isPending || updateFoodLog.isPending}
              className="w-full py-2 bg-neutral-900 dark:bg-white text-white dark:text-black rounded-lg hover:opacity-80 disabled:opacity-50 disabled:cursor-not-allowed font-medium"
            >
              {addFoodLog.isPending || updateFoodLog.isPending
                ? 'Adding...'
                : isEditing
                ? 'Save Changes'
                : 'Add Food'}
            </button>
          ) : (
            <button
              onClick={onClose}
              className="w-full py-2 bg-neutral-100 dark:bg-neutral-700 text-neutral-700 dark:text-neutral-300 rounded-lg hover:bg-neutral-200 dark:hover:bg-neutral-600 font-medium"
            >
              Cancel
            </button>
          )}
        </div>
      </div>
    </ModalDialog>
  )
}
