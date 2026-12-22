import { useState, useMemo, useEffect, useRef, type CSSProperties } from 'react'
import { blurUpdate, checkboxUpdate, finishLossPrompt, isTimedSet, uncheckedSetsWithNumbers } from '../lib/workoutSetEdits'
import { useQueryClient } from '@tanstack/react-query'
import { App as CapApp } from '@capacitor/app'
import { elapsedSeconds } from '../lib/workoutClock'
import { IS_NATIVE } from '../lib/config'
import { ModalDialog } from './common/ModalDialog'
import {
  deviceTimeZone,
  isForeignZone,
  toDatetimeLocalInZone,
  zoneAbbreviation,
} from '../lib/datetime'
import {
  useActiveWorkout,
  useStartWorkout,
  useStartPlannedWorkout,
  useFinishWorkout,
  useUpdateWorkout,
  useManualWorkout,
  useAddSet,
  useUpdateSet,
  useDeleteSet,
  useExerciseLibrary,
  useExerciseCategories,
  useEquipmentTypes,
  useAddCustomExercise,
  SimilarExerciseError,
  usePreviousSets,
  useToggleExerciseWarmup,
  useUpdateExerciseNotes,
  type ManualWorkout,
  type ManualSet,
  type ExerciseLibraryItem,
} from '../hooks/useWorkoutLog'
import { LoadingSpinner } from './common/LoadingSpinner'
import { WorkoutNote } from './WorkoutNote'
import { useUnits } from '../hooks/useUnits'
import { followLiftBox, formatDistanceLong, formatLift, formatVolume as formatVolumeIn, liftBox, liftBoxKg, liftInput, liftNumber, type LiftingUnit } from '../lib/units'
import { useWorkoutVideos, type WorkoutVideo } from '../hooks/useWorkoutVideos'
import { VideoThumbChip, VideoUploadTrigger } from './workouts/WorkoutVideoControls'
import { WorkoutVideoPlayerModal, type SetOption } from './workouts/WorkoutVideoPlayerModal'
import { WorkoutSetTimer } from './workouts/WorkoutSetTimer'
import {
  DEFAULT_TIMED_SET_SECONDS,
  readPreferredRestSeconds,
  type SetTimerRequest,
  type TimerMode,
} from '../lib/restTimer'
import { unlockTimerAudio } from '../lib/timerAlerts'

/* Theme note: this logger predated THEME.md and carried its own idiom —
 * gradient header, blue primaries, yellow warmup surfaces, purple volume.
 * It now follows the contract: monochrome chrome, ink pills, hairline
 * dividers, and warmup expressed as weight (muted) plus a label, not a hue. */

const INPUT_CLS =
  'border border-neutral-200 dark:border-neutral-800 rounded-xl bg-white dark:bg-black ' +
  'text-neutral-900 dark:text-white placeholder-neutral-400 dark:placeholder-neutral-500'

const PILL_PRIMARY =
  'rounded-full bg-neutral-900 dark:bg-white text-white dark:text-black ' +
  'text-[11px] uppercase tracking-[0.14em] font-medium hover:opacity-80 transition-opacity ' +
  'disabled:opacity-50 disabled:cursor-not-allowed'

const PILL_SECONDARY =
  'rounded-full border border-neutral-200 dark:border-neutral-800 ' +
  'text-[11px] uppercase tracking-[0.14em] font-medium text-neutral-500 dark:text-neutral-400 ' +
  'hover:border-neutral-900 dark:hover:border-white hover:text-neutral-900 dark:hover:text-white transition-colors'

const PILL_DESTRUCTIVE =
  'rounded-full border border-neutral-200 dark:border-neutral-800 ' +
  'text-[11px] uppercase tracking-[0.14em] font-medium text-neutral-500 dark:text-neutral-400 ' +
  'hover:border-red-600 hover:text-red-600 dark:hover:border-red-400 dark:hover:text-red-400 transition-colors'

function formatDuration(seconds: number): string {
  const hrs = Math.floor(seconds / 3600)
  const mins = Math.floor((seconds % 3600) / 60)
  const secs = seconds % 60
  if (hrs > 0) {
    return `${hrs}:${mins.toString().padStart(2, '0')}:${secs.toString().padStart(2, '0')}`
  }
  return `${mins}:${secs.toString().padStart(2, '0')}`
}

/** True if this library entry's equipment indicates a resistance band.
 *  Match casefully — users add custom exercises with all sorts of
 *  spellings (Band / Bands / Resistance Band / mini-band). */
function isBandedEquipment(equipment: string | null | undefined): boolean {
  if (!equipment) return false
  const e = equipment.toLowerCase()
  return e === 'band' || e === 'bands' || e.includes('resistance band')
}

/** Format a seconds value as "mm:ss" (or "h:mm:ss" past an hour) for
 *  the time-based set input. Returns '' for null/0 so the placeholder shows. */
function formatTimeInput(seconds: number | null | undefined): string {
  if (seconds == null || seconds <= 0) return ''
  const h = Math.floor(seconds / 3600)
  const m = Math.floor((seconds % 3600) / 60)
  const s = Math.round(seconds % 60)
  const pad = (n: number) => String(n).padStart(2, '0')
  return h > 0 ? `${h}:${pad(m)}:${pad(s)}` : `${m}:${pad(s)}`
}

/** Parse mm:ss / h:mm:ss / a bare integer (treated as seconds) into seconds.
 *  Returns null when the input doesn't look like a duration. */
function parseTimeInput(value: string): number | null {
  const v = value.trim()
  if (!v) return null
  if (/^\d+$/.test(v)) return parseInt(v, 10)
  const parts = v.split(':').map(p => p.trim())
  if (parts.some(p => p === '' || !/^\d+$/.test(p))) return null
  const nums = parts.map(p => parseInt(p, 10))
  if (nums.length === 2) return nums[0] * 60 + nums[1]
  if (nums.length === 3) return nums[0] * 3600 + nums[1] * 60 + nums[2]
  return null
}

/** Editable datetime-local field with its own draft state.
 *  Saving on every keystroke caused a server roundtrip per character,
 *  and the resulting refetch overwrote the controlled value mid-typing
 *  (e.g. typing "30" in the minute slot would land as "00" because the
 *  cache reverted between keystrokes). Mirror the server value into
 *  local state while the user is focused; only commit on blur. */
function DateTimeField({
  label,
  value,
  timezone,
  onSave,
  placeholder,
}: {
  label: string
  value: string | null | undefined
  /** Zone the session was performed in — the field shows and reads back
   *  wall-clock time there, so editing a workout you did in New York from
   *  London doesn't shift it by five hours. */
  timezone: string
  onSave: (next: string) => void
  placeholder?: string
}) {
  const toLocal = (v: string | null | undefined) => toDatetimeLocalInZone(v, timezone)
  const [draft, setDraft] = useState(toLocal(value))
  const [focused, setFocused] = useState(false)
  useEffect(() => {
    if (!focused) setDraft(toLocal(value))
  }, [value, focused, timezone])
  return (
    <label className="flex items-center gap-2">
      <span className="text-[10px] uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500 w-12 sm:w-auto">{label}</span>
      <input
        type="datetime-local"
        value={draft}
        onChange={(e) => setDraft(e.target.value)}
        onFocus={() => setFocused(true)}
        onBlur={() => {
          setFocused(false)
          if (draft !== toLocal(value)) onSave(draft)
        }}
        placeholder={placeholder}
        className={`px-2 py-1 text-sm tabular-nums ${INPUT_CLS}`}
      />
    </label>
  )
}

function formatVolume(kg: number, lu: LiftingUnit): string {
  return formatVolumeIn(kg, lu)
}

/** Height and offset of the visual viewport (it shrinks and can shift when
 *  the iOS keyboard opens), or null where unsupported — callers fall back to CSS 100dvh. */
function useVisualViewport(): { height: number; top: number } | null {
  const read = () => {
    const vv = window.visualViewport
    return vv ? { height: vv.height, top: vv.offsetTop } : null
  }
  const [box, setBox] = useState(read)
  useEffect(() => {
    const vv = window.visualViewport
    if (!vv) return
    const update = () => setBox({ height: vv.height, top: vv.offsetTop })
    update()
    vv.addEventListener('resize', update)
    vv.addEventListener('scroll', update)
    return () => {
      vv.removeEventListener('resize', update)
      vv.removeEventListener('scroll', update)
    }
  }, [])
  return box
}

// Exercise Picker Modal
function ExercisePicker({
  onSelect,
  onClose,
}: {
  onSelect: (exercise: ExerciseLibraryItem, isWarmup: boolean) => void
  onClose: () => void
}) {
  const [search, setSearch] = useState('')
  const [selectedCategory, setSelectedCategory] = useState<string | null>(null)
  const [isWarmupExercise, setIsWarmupExercise] = useState(false)
  const [creating, setCreating] = useState(false)
  const { data: categories } = useExerciseCategories()
  const { data: exercises, isLoading } = useExerciseLibrary(search || undefined, selectedCategory || undefined)

  // Auto-check warmup when selecting Warmup category
  useEffect(() => {
    if (selectedCategory === 'Warmup') {
      setIsWarmupExercise(true)
    }
  }, [selectedCategory])

  const viewport = useVisualViewport()

  // Lock page scroll while the sheet is open so iOS doesn't scroll the
  // document to reveal the focused input.
  useEffect(() => {
    const prev = document.body.style.overflow
    document.body.style.overflow = 'hidden'
    return () => {
      document.body.style.overflow = prev
    }
  }, [])

  const chipCls = (active: boolean) =>
    `shrink-0 px-3 py-1 text-[10px] uppercase tracking-[0.12em] rounded-full transition-colors ${
      active
        ? 'bg-neutral-900 dark:bg-white text-white dark:text-black'
        : 'border border-neutral-200 dark:border-neutral-800 text-neutral-500 dark:text-neutral-400 hover:border-neutral-900 dark:hover:border-white'
    }`

  // Phone widths: the sheet fills the visual viewport (so its bottom edge
  // sits on the keyboard), anchored at the top. sm and up: centered modal.
  return (
    <div className="fixed inset-0 bg-black/50 flex items-start sm:items-center justify-center z-50 sm:p-4" onClick={onClose}>
      <div
        className="bg-white dark:bg-black sm:rounded-2xl border border-neutral-200 dark:border-neutral-800 sm:max-w-lg w-full h-[var(--vvh,100dvh)] translate-y-[var(--vvt,0px)] sm:translate-y-0 sm:h-auto max-h-none sm:max-h-[80vh] overflow-hidden flex flex-col"
        style={viewport ? ({ '--vvh': `${viewport.height}px`, '--vvt': `${viewport.top}px` } as CSSProperties) : undefined}
        onClick={(e) => e.stopPropagation()}
      >
        <div className="p-4 pt-[max(1rem,env(safe-area-inset-top))] sm:pt-4 pb-3 sm:pb-4 border-b border-neutral-200 dark:border-neutral-800 shrink-0">
          <div className="flex items-center justify-between mb-3">
            <h2 className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white">Add Exercise</h2>
            <button onClick={onClose} className="text-neutral-400 hover:text-neutral-900 dark:hover:text-white text-2xl leading-none">
              &times;
            </button>
          </div>
          <input
            type="text"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            placeholder="Search exercises..."
            autoFocus
            className={`w-full px-3 py-2 text-base sm:text-sm ${INPUT_CLS}`}
          />
        </div>

        {/* Category pills: one line, scrolls sideways on phones */}
        <div className="px-4 py-2 border-b border-neutral-200 dark:border-neutral-800 flex gap-1.5 overflow-x-auto [scrollbar-width:none] sm:flex-wrap shrink-0">
          <button onClick={() => setSelectedCategory(null)} className={chipCls(selectedCategory === null)}>
            All
          </button>
          {categories?.map((cat) => (
            <button key={cat} onClick={() => setSelectedCategory(cat)} className={chipCls(selectedCategory === cat)}>
              {cat}
            </button>
          ))}
        </div>

        {/* Warmup toggle */}
        <label className="px-4 py-1.5 min-h-[44px] sm:min-h-0 border-b border-neutral-200 dark:border-neutral-800 flex items-center gap-2 cursor-pointer shrink-0">
          <input
            type="checkbox"
            checked={isWarmupExercise}
            onChange={(e) => setIsWarmupExercise(e.target.checked)}
            className="w-4 h-4 rounded border-neutral-300 dark:border-neutral-600 accent-neutral-900 dark:accent-white"
          />
          <span className="text-xs text-neutral-700 dark:text-neutral-300">This is a warmup exercise</span>
        </label>

        {/* Exercise List */}
        <div className="flex-1 min-h-0 overflow-y-auto overscroll-contain">
          {creating ? (
            <NewExerciseForm
              defaultName={search}
              defaultCategory={selectedCategory ?? undefined}
              onCancel={() => setCreating(false)}
              onCreated={(exercise) => {
                setCreating(false)
                onSelect(exercise, isWarmupExercise || exercise.category === 'Warmup')
              }}
            />
          ) : isLoading ? (
            <div className="flex justify-center py-8">
              <LoadingSpinner size="md" />
            </div>
          ) : exercises?.length === 0 ? (
            <div className="px-4 py-8 text-center space-y-3">
              <p className="text-sm text-neutral-500 dark:text-neutral-400">No exercises found.</p>
              <button
                onClick={() => setCreating(true)}
                className={`px-4 py-1.5 ${PILL_PRIMARY}`}
              >
                {search.trim() ? `Create “${search.trim()}”` : '+ New exercise'}
              </button>
            </div>
          ) : (
            <div className="divide-y divide-neutral-100 dark:divide-neutral-800">
              {exercises?.map((exercise) => (
                <button
                  key={exercise.id}
                  onClick={() => onSelect(exercise, isWarmupExercise || exercise.category === 'Warmup')}
                  className="w-full px-4 py-3 text-left hover:bg-neutral-50 dark:hover:bg-neutral-900 transition-colors"
                >
                  <div className="font-medium text-sm text-neutral-900 dark:text-white">{exercise.name}</div>
                  <div className="text-xs text-neutral-500 dark:text-neutral-400">
                    {exercise.muscle_group} &middot; {exercise.equipment}
                  </div>
                </button>
              ))}
              <div className="sm:hidden px-4 pt-3 pb-[max(0.75rem,env(safe-area-inset-bottom))]">
                <button onClick={() => setCreating(true)} className={`w-full px-3 py-2 ${PILL_SECONDARY}`}>
                  {search.trim() ? `+ New exercise: “${search.trim()}”` : '+ New exercise'}
                </button>
              </div>
            </div>
          )}
        </div>

        {/* Footer: create-new shortcut, always available when not already
            in the creator form. */}
        {!creating && (
          <div className="hidden sm:block px-4 py-3 border-t border-neutral-200 dark:border-neutral-800 shrink-0">
            <button
              onClick={() => setCreating(true)}
              className={`w-full px-3 py-2 ${PILL_SECONDARY}`}
            >
              {search.trim() ? `+ New exercise: “${search.trim()}”` : '+ New exercise'}
            </button>
          </div>
        )}
      </div>
    </div>
  )
}

function NewExerciseForm({
  defaultName,
  defaultCategory,
  onCancel,
  onCreated,
}: {
  defaultName?: string
  defaultCategory?: string
  onCancel: () => void
  onCreated: (exercise: ExerciseLibraryItem) => void
}) {
  const { data: categories } = useExerciseCategories()
  const { data: equipmentTypes } = useEquipmentTypes()
  const create = useAddCustomExercise()

  const [name, setName] = useState((defaultName ?? '').trim())
  const [category, setCategory] = useState(defaultCategory ?? '')
  const [muscleGroup, setMuscleGroup] = useState('')
  const [equipment, setEquipment] = useState('')
  const [isCompound, setIsCompound] = useState(false)
  const [isTimeBased, setIsTimeBased] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [suggestion, setSuggestion] = useState<string | null>(null)

  const canSubmit = name.trim() && category.trim() && !create.isPending

  // `asName` is the suggested name when the person takes it; `confirmNew`
  // when they say theirs really is a new exercise.
  const submit = async (asName?: string, confirmNew?: boolean) => {
    if (!canSubmit) return
    setError(null)
    setSuggestion(null)
    try {
      const created = await create.mutateAsync({
        name: (asName ?? name).trim(),
        category: category.trim(),
        muscle_group: muscleGroup.trim() || undefined,
        equipment: equipment.trim() || undefined,
        is_compound: isCompound,
        is_time_based: isTimeBased,
        confirm_new: confirmNew,
      })
      onCreated(created as ExerciseLibraryItem)
    } catch (e: any) {
      if (e instanceof SimilarExerciseError) setSuggestion(e.suggestion)
      else setError(e?.message || 'Failed to create exercise')
    }
  }

  return (
    <form
      onSubmit={(e) => {
        e.preventDefault()
        submit()
      }}
      className="p-4 space-y-3"
    >
      <div className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white mb-1">New exercise</div>

      <label className="block">
        <span className="text-[11px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">Name</span>
        <input
          autoFocus
          value={name}
          onChange={(e) => setName(e.target.value)}
          placeholder="e.g. Cossack Squat (Barbell)"
          className={`mt-1 w-full px-3 py-2 text-sm ${INPUT_CLS}`}
        />
      </label>

      <div className="grid grid-cols-2 gap-3">
        <label className="block">
          <span className="text-[11px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">Category *</span>
          <input
            list="exercise-categories"
            value={category}
            onChange={(e) => setCategory(e.target.value)}
            placeholder="Legs / Chest / …"
            className={`mt-1 w-full px-3 py-2 text-sm ${INPUT_CLS}`}
          />
          <datalist id="exercise-categories">
            {categories?.map(c => <option key={c} value={c} />)}
          </datalist>
        </label>
        <label className="block">
          <span className="text-[11px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">Muscle group</span>
          <input
            value={muscleGroup}
            onChange={(e) => setMuscleGroup(e.target.value)}
            placeholder="Quads / Pecs / …"
            className={`mt-1 w-full px-3 py-2 text-sm ${INPUT_CLS}`}
          />
        </label>
      </div>

      <label className="block">
        <span className="text-[11px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">Equipment</span>
        <input
          list="exercise-equipment"
          value={equipment}
          onChange={(e) => setEquipment(e.target.value)}
          placeholder="Barbell / Dumbbell / Bodyweight / …"
          className={`mt-1 w-full px-3 py-2 text-sm ${INPUT_CLS}`}
        />
        <datalist id="exercise-equipment">
          {equipmentTypes?.map(eq => <option key={eq} value={eq} />)}
        </datalist>
      </label>

      <label className="flex items-center gap-2 cursor-pointer">
        <input
          type="checkbox"
          checked={isCompound}
          onChange={(e) => setIsCompound(e.target.checked)}
          className="w-4 h-4 rounded border-neutral-300 dark:border-neutral-600 accent-neutral-900 dark:accent-white"
        />
        <span className="text-sm text-neutral-700 dark:text-neutral-300">Compound movement</span>
      </label>

      <label className="flex items-center gap-2 cursor-pointer">
        <input
          type="checkbox"
          checked={isTimeBased}
          onChange={(e) => setIsTimeBased(e.target.checked)}
          className="w-4 h-4 rounded border-neutral-300 dark:border-neutral-600 accent-neutral-900 dark:accent-white"
        />
        <span className="text-sm text-neutral-700 dark:text-neutral-300">Time-based (logged by duration, e.g. plank)</span>
      </label>

      {error && <p className="text-xs text-red-600 dark:text-red-400">{error}</p>}

      {suggestion && (
        <div className="space-y-2 text-sm text-neutral-700 dark:text-neutral-300">
          <p>Did you mean {suggestion}?</p>
          <div className="flex gap-2">
            <button
              type="button"
              onClick={() => submit(suggestion)}
              className={`px-3 py-1.5 text-sm ${PILL_PRIMARY}`}
            >
              Use {suggestion}
            </button>
            <button
              type="button"
              onClick={() => submit(undefined, true)}
              className="px-3 py-1.5 text-sm text-neutral-500 dark:text-neutral-400 hover:text-neutral-900 dark:hover:text-white"
            >
              Create {name.trim()}
            </button>
          </div>
        </div>
      )}

      <div className="flex items-center justify-end gap-2 pt-1">
        <button
          type="button"
          onClick={onCancel}
          className="px-3 py-1.5 text-sm text-neutral-500 dark:text-neutral-400 hover:text-neutral-900 dark:hover:text-white"
        >
          Cancel
        </button>
        <button
          type="submit"
          disabled={!canSubmit}
          className={`px-4 py-1.5 ${PILL_PRIMARY}`}
        >
          {create.isPending ? 'Creating…' : 'Create & add to workout'}
        </button>
      </div>
    </form>
  )
}

// Set Input Row
function SetRow({
  set,
  workoutId,
  index,
  previousWeight,
  previousReps,
  previousDurationSeconds,
  onDelete,
  onStartTimer,
  isTimerActive,
  isWarmupExercise,
  isTimeBased,
  isBanded,
  hasPlan,
  videos,
  videosConfigured,
  onOpenVideo,
  onVideoError,
}: {
  set: ManualSet
  workoutId: number
  index: number
  previousWeight?: number | null
  previousReps?: number | null
  previousDurationSeconds?: number | null
  onDelete: () => void
  onStartTimer?: () => void
  isTimerActive?: boolean
  isWarmupExercise: boolean
  isTimeBased: boolean
  isBanded: boolean
  /** The workout came from a plan: targets show as placeholders and each
   *  row has a checkbox (HUD-355). */
  hasPlan: boolean
  videos?: WorkoutVideo[]
  videosConfigured?: boolean
  onOpenVideo?: (video: WorkoutVideo) => void
  onVideoError?: (msg: string | null) => void
}) {
  const updateSet = useUpdateSet()
  // The box holds the person's lifting unit; saves convert back to kg at
  // three decimals, so a pound figure reads back as typed (HUD-425).
  const { lifting: lu, distance: du } = useUnits()
  // A planned set with a duration target and no reps target is a timed set
  // even when the exercise isn't flagged time-based in the library.
  const timed = isTimedSet({
    isTimeBased,
    hasPlan,
    targetDurationSeconds: set.target_duration_seconds,
    targetReps: set.target_reps,
    reps: set.reps,
  })
  // The box's text and the unit it was typed in (HUD-425 review): a unit
  // change mid-edit keeps the typing in its own unit.
  const [box, setBox] = useState(() => liftBox(set.weight_kg, lu))
  const weight = box.text
  const [reps, setReps] = useState(set.reps?.toString() || '')
  const [timeStr, setTimeStr] = useState(formatTimeInput(set.duration_seconds))
  // Which boxes hold typing the server hasn't seen. The set can change under
  // an open workout (Claude adds a set over MCP, HUD-287): a box with no
  // unsaved typing follows the server, one with typing keeps it and its save
  // goes out on blur, so whichever write is latest wins. Only edited fields
  // are sent, so a stale copy of the other box never overwrites a newer value.
  const dirty = useRef({ weight: false, reps: false, time: false })
  useEffect(() => {
    setBox(b => followLiftBox(b, dirty.current.weight, set.weight_kg, lu))
  }, [set.weight_kg, lu])
  useEffect(() => {
    if (!dirty.current.reps) setReps(set.reps?.toString() || '')
  }, [set.reps])
  useEffect(() => {
    if (!dirty.current.time) setTimeStr(formatTimeInput(set.duration_seconds))
  }, [set.duration_seconds])

  // The typing the server hasn't seen, as a set update. Clears the dirty
  // flags; empty when there is nothing to send.
  const collectEdits = () => {
    const d = dirty.current
    const updates: { weight_kg?: number; reps?: number; duration_seconds?: number } = {}
    if (d.weight && weight) {
      const kg = liftBoxKg(box)
      if (kg != null) updates.weight_kg = kg
      else setBox(liftBox(set.weight_kg, lu))
    }
    if (d.reps && !timed && reps) updates.reps = parseInt(reps)
    if (d.time && timed) {
      const secs = parseTimeInput(timeStr)
      if (secs != null) updates.duration_seconds = secs
      else setTimeStr(formatTimeInput(set.duration_seconds))
    }
    // A box cleared to empty can't be saved (the API has no clear); show the
    // stored value again rather than a blank the server doesn't have.
    if (d.weight && !weight) setBox(liftBox(set.weight_kg, lu))
    if (d.reps && !reps) setReps(set.reps?.toString() || '')
    dirty.current = { weight: false, reps: false, time: false }
    return updates
  }

  const handleSave = () => {
    const d = dirty.current
    if (!d.weight && !d.reps && !d.time) return
    // On a plan the checkbox is the only thing that checks a set: typing an
    // actual and tapping away must not tick it.
    const updates = blurUpdate(collectEdits(), hasPlan, !!set.completed_at)
    if (!updates) return
    updateSet.mutate({ workoutId, setId: set.id, updates })
  }

  // The checkbox: one PUT carrying any edited values with the new state, so
  // an edit replaces the copied target.
  const pendingChecked = updateSet.isPending ? updateSet.variables?.updates.completed : undefined
  const checked = pendingChecked ?? !!set.completed_at
  const handleToggleChecked = () => {
    const updates = checkboxUpdate(collectEdits(), checked)
    updateSet.mutate({ workoutId, setId: set.id, updates })
  }

  const handleToggleSetType = () => {
    // Toggle between working and warmup set types
    const newType = set.set_type === 'warmup' ? 'working' : 'warmup'
    updateSet.mutate({
      workoutId,
      setId: set.id,
      updates: { set_type: newType },
    })
  }

  const volume = set.weight_kg && set.reps ? set.weight_kg * set.reps : 0
  const isWarmupSet = set.set_type === 'warmup'
  const muted = isWarmupSet || isWarmupExercise

  // Targets the two boxes can't show.
  const targetExtras = hasPlan && !set.completed_at
    ? [
        set.target_rpe != null ? `RPE ${set.target_rpe}` : null,
        set.target_distance_meters != null
          ? (du === 'mi' ? formatDistanceLong(set.target_distance_meters, du) : `${set.target_distance_meters.toLocaleString('en-US')} m`)
          : null,
        !timed && set.target_duration_seconds != null ? formatTimeInput(set.target_duration_seconds) : null,
      ].filter(Boolean).join(' · ')
    : ''

  return (
    <div>
    <div className="flex items-center gap-1.5 sm:gap-2 py-2 px-3">
      {/* Set number — warmup sets read "W" and sit muted; weight not hue. */}
      <button
        onClick={handleToggleSetType}
        className={`w-7 sm:w-8 shrink-0 text-center text-sm tabular-nums rounded transition-colors ${
          isWarmupSet
            ? 'font-medium text-neutral-400 dark:text-neutral-500'
            : 'font-medium text-neutral-500 dark:text-neutral-400 hover:bg-neutral-100 dark:hover:bg-neutral-900'
        }`}
        title="Click to toggle warmup set"
      >
        {isWarmupSet ? 'W' : index + 1}
      </button>

      {/* Previous (reference). A plan row has its targets in the boxes. */}
      {!hasPlan && <div className="w-14 sm:w-16 shrink-0 text-xs tabular-nums text-neutral-400 dark:text-neutral-500 text-center truncate">
        {isTimeBased
          ? (previousDurationSeconds
              ? (previousWeight ? `${liftNumber(previousWeight, lu)} × ${formatTimeInput(previousDurationSeconds)}` : formatTimeInput(previousDurationSeconds))
              : '-')
          : (previousWeight && previousReps ? `${liftNumber(previousWeight, lu)} × ${previousReps}` : '-')}
      </div>}

      {/* Weight (the lifting unit) or Band level (0-9) */}
      <div className="flex-1 min-w-[3.25rem]">
        {isBanded ? (
          <select
            value={set.band_level == null ? '' : String(set.band_level)}
            onChange={(e) => {
              const v = e.target.value
              updateSet.mutate({
                workoutId,
                setId: set.id,
                updates: { band_level: v === '' ? null : parseInt(v, 10) },
              })
            }}
            className={`w-full px-2 py-1.5 text-center text-sm tabular-nums ${INPUT_CLS}`}
          >
            <option value="">band</option>
            {Array.from({ length: 10 }).map((_, i) => (
              <option key={i} value={i}>{i}</option>
            ))}
          </select>
        ) : (
          <input
            type="number"
            value={weight}
            onChange={(e) => { dirty.current.weight = true; setBox(b => ({ text: e.target.value, unit: b.unit })) }}
            onBlur={handleSave}
            placeholder={hasPlan && set.target_weight_kg != null ? liftInput(set.target_weight_kg, lu) : lu}
            className={`w-full px-2 py-1.5 text-center text-sm tabular-nums ${INPUT_CLS} ${muted ? 'text-neutral-500 dark:text-neutral-400' : ''}`}
          />
        )}
      </div>

      {/* Reps OR Time */}
      <div className="flex-1 min-w-[3.25rem]">
        {timed ? (
          <input
            type="text"
            inputMode="numeric"
            value={timeStr}
            onChange={(e) => { dirty.current.time = true; setTimeStr(e.target.value) }}
            onBlur={handleSave}
            placeholder={(hasPlan && formatTimeInput(set.target_duration_seconds)) || 'mm:ss'}
            className={`w-full px-2 py-1.5 text-center text-sm tabular-nums ${INPUT_CLS} ${muted ? 'text-neutral-500 dark:text-neutral-400' : ''}`}
          />
        ) : (
          <input
            type="number"
            value={reps}
            onChange={(e) => { dirty.current.reps = true; setReps(e.target.value) }}
            onBlur={handleSave}
            placeholder={hasPlan && set.target_reps != null ? String(set.target_reps) : 'reps'}
            className={`w-full px-2 py-1.5 text-center text-sm tabular-nums ${INPUT_CLS} ${muted ? 'text-neutral-500 dark:text-neutral-400' : ''}`}
          />
        )}
      </div>

      {/* Volume / total time — hidden on narrow mobile viewports so row actions never clip */}
      {!hasPlan && <div className="hidden sm:block w-14 shrink-0 text-right text-xs tabular-nums text-neutral-500 dark:text-neutral-400">
        {isTimeBased
          ? (set.duration_seconds ? formatTimeInput(set.duration_seconds) : '-')
          : (volume > 0 ? formatVolume(volume, lu) : '-')}
      </div>}

      {/* Done. onMouseDown keeps focus in an open box, so tapping the
          checkbox doesn't blur-save the same edit a second time. */}
      {hasPlan && (
        <button
          type="button"
          role="checkbox"
          aria-checked={checked}
          aria-label={`Set ${index + 1} done`}
          disabled={updateSet.isPending}
          onMouseDown={(e) => e.preventDefault()}
          onClick={handleToggleChecked}
          className="shrink-0 w-11 h-11 -my-2 flex items-center justify-center"
        >
          <span
            className={`w-6 h-6 rounded-md border flex items-center justify-center transition-colors ${
              checked
                ? 'bg-neutral-900 dark:bg-white border-neutral-900 dark:border-white text-white dark:text-black'
                : 'border-neutral-300 dark:border-neutral-700'
            }`}
          >
            {checked && (
              <svg className="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={3} d="M5 13l4 4L19 7" />
              </svg>
            )}
          </span>
        </button>
      )}

      {/* Row action cluster */}
      <div className="flex items-center gap-0.5 shrink-0">
        {videosConfigured && (
          <VideoUploadTrigger
            workoutId={workoutId}
            setId={set.id}
            exerciseName={set.exercise_name}
            variant="icon"
            onError={onVideoError}
          />
        )}

        {onStartTimer && (
          <button
            type="button"
            onClick={onStartTimer}
            aria-label={timed ? `Start set timer for set ${index + 1}` : `Start rest timer for set ${index + 1}`}
            title={timed ? 'Start set timer' : 'Start rest timer'}
            className={`p-1.5 rounded-full transition-colors ${
              isTimerActive
                ? 'bg-neutral-900 dark:bg-white text-white dark:text-black'
                : 'text-neutral-400 hover:text-neutral-900 dark:hover:text-white'
            }`}
          >
            <svg className="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true">
              <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M12 8v4l3 2m6-2a9 9 0 11-18 0 9 9 0 0118 0z" />
            </svg>
          </button>
        )}

        <button
          onClick={onDelete}
          aria-label="Delete set"
          className="p-1 text-neutral-400 hover:text-red-600 dark:hover:text-red-400 transition-colors"
        >
          <svg className="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24">
            <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M6 18L18 6M6 6l12 12" />
          </svg>
        </button>
      </div>
    </div>
    {targetExtras && (
      <div className="px-3 pb-1.5 -mt-1 pl-[2.75rem] text-[10px] tabular-nums text-neutral-400 dark:text-neutral-500">
        Target {targetExtras}
      </div>
    )}
    {videos && videos.length > 0 && onOpenVideo && (
      <div className="px-3 pb-2 -mt-0.5 pl-[2.75rem] flex items-center gap-1.5 flex-wrap">
        {videos.map((v) => (
          <VideoThumbChip key={v.id} video={v} onOpen={onOpenVideo} />
        ))}
      </div>
    )}
    </div>
  )
}

// Exercise Card with Sets
function ExerciseCard({
  exerciseName,
  sets,
  workoutId,
  onAddSet,
  isWarmupExercise,
  onToggleWarmup,
  isTimeBased,
  isBanded,
  initialNotes,
  onStartTimer,
  activeTimerSetId,
  hasPlan,
  videosBySet,
  exerciseVideos,
  videosConfigured,
  onOpenVideo,
}: {
  exerciseName: string
  sets: ManualSet[]
  workoutId: number
  onAddSet: (exerciseName: string, isWarmup: boolean) => void
  isWarmupExercise: boolean
  onToggleWarmup: () => void
  isTimeBased: boolean
  isBanded: boolean
  initialNotes: string
  onStartTimer: (opts: {
    mode: TimerMode
    seconds: number
    exerciseName: string
    setNumber: number
    totalSets: number
    setId: number
  }) => void
  activeTimerSetId?: number
  hasPlan: boolean
  videosBySet: Map<number, WorkoutVideo[]>
  exerciseVideos: WorkoutVideo[]
  videosConfigured: boolean
  onOpenVideo: (video: WorkoutVideo) => void
}) {
  const deleteSet = useDeleteSet()
  const updateNotes = useUpdateExerciseNotes()
  const lu = useUnits().lifting
  const { data: previousData } = usePreviousSets(workoutId, exerciseName)
  const [notes, setNotes] = useState(initialNotes)
  const [notesFocused, setNotesFocused] = useState(false)
  const [notesOpen, setNotesOpen] = useState(initialNotes.trim().length > 0)
  const [videoError, setVideoError] = useState<string | null>(null)
  useEffect(() => {
    if (!notesFocused) setNotes(initialNotes)
  }, [initialNotes, notesFocused])
  useEffect(() => {
    if (initialNotes.trim().length > 0) setNotesOpen(true)
  }, [initialNotes])

  const workingSets = sets.filter((s) => s.set_type !== 'warmup')
  const totalVolume = workingSets.reduce((sum, s) => sum + (s.weight_kg || 0) * (s.reps || 0), 0)
  const totalDuration = workingSets.reduce((sum, s) => sum + (s.duration_seconds || 0), 0)

  return (
    <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 overflow-hidden">
      {/* Exercise Header */}
      <div className="px-4 py-3 border-b border-neutral-200 dark:border-neutral-800">
        <div className="flex items-center justify-between">
          <div className="flex items-center gap-2">
            {/* Warmup toggle — a label, not a pictogram; ink inversion when on. */}
            <button
              onClick={onToggleWarmup}
              className={`px-1.5 py-0.5 text-[10px] uppercase tracking-[0.12em] rounded transition-colors ${
                isWarmupExercise
                  ? 'bg-neutral-900 dark:bg-white text-white dark:text-black'
                  : 'border border-neutral-200 dark:border-neutral-800 text-neutral-400 dark:text-neutral-500 hover:border-neutral-900 dark:hover:border-white hover:text-neutral-900 dark:hover:text-white'
              }`}
              title={isWarmupExercise ? 'Convert to working exercise' : 'Convert to warmup exercise'}
            >
              W
            </button>
            <div>
              <div className="flex items-center gap-2">
                <h4 className={`font-medium ${isWarmupExercise ? 'text-neutral-500 dark:text-neutral-400' : 'text-neutral-900 dark:text-white'}`}>
                  {exerciseName}
                </h4>
                {isWarmupExercise && (
                  <span className="text-[10px] uppercase tracking-[0.12em] text-neutral-400 dark:text-neutral-500">
                    warmup
                  </span>
                )}
              </div>
              {previousData?.pr_weight && !isWarmupExercise && (
                <div className="text-xs tabular-nums text-neutral-500 dark:text-neutral-400">
                  PR: {formatLift(previousData.pr_weight, lu)}
                </div>
              )}
            </div>
          </div>
          {!isWarmupExercise && (
            <div className="text-right">
              <div className="text-sm font-bold tabular-nums text-neutral-900 dark:text-white">
                {isTimeBased ? formatTimeInput(totalDuration) || '-' : formatVolume(totalVolume, lu)}
              </div>
              <div className="text-xs tabular-nums text-neutral-500 dark:text-neutral-400">
                {workingSets.length} sets
              </div>
            </div>
          )}
        </div>
      </div>

      {/* Per-exercise notes & optional exercise-level video — collapsible, autosaves on blur. */}
      <div className="px-3 pt-2 pb-1.5 border-b border-neutral-100 dark:border-neutral-800 space-y-1.5">
        {notesOpen ? (
          <div className="space-y-1.5">
            <textarea
              value={notes}
              onChange={(e) => setNotes(e.target.value)}
              onFocus={() => setNotesFocused(true)}
              onBlur={() => {
                setNotesFocused(false)
                if (notes !== initialNotes) {
                  updateNotes.mutate({ workoutId, exerciseName, notes })
                }
              }}
              placeholder="Notes (e.g. form cue, band setup, fatigue)…"
              rows={notes ? 2 : 1}
              className={`w-full px-2 py-1 text-sm resize-none ${INPUT_CLS}`}
            />
            {videosConfigured && (
              <div className="flex items-center gap-3 flex-wrap">
                <VideoUploadTrigger
                  workoutId={workoutId}
                  setId={null}
                  exerciseName={exerciseName}
                  variant="text"
                  label="+ Add exercise video"
                  onError={setVideoError}
                />
              </div>
            )}
          </div>
        ) : (
          <div className="flex items-center gap-3 flex-wrap">
            <button
              type="button"
              onClick={() => setNotesOpen(true)}
              className="text-xs text-neutral-400 dark:text-neutral-500 hover:text-neutral-900 dark:hover:text-white"
            >
              + Add notes
            </button>
            {videosConfigured && (
              <VideoUploadTrigger
                workoutId={workoutId}
                setId={null}
                exerciseName={exerciseName}
                variant="text"
                label="+ Add video"
                onError={setVideoError}
              />
            )}
          </div>
        )}
        {exerciseVideos.length > 0 && (
          <div className="flex items-center gap-1.5 flex-wrap pt-0.5">
            {exerciseVideos.map((v) => (
              <VideoThumbChip key={v.id} video={v} onOpen={onOpenVideo} />
            ))}
          </div>
        )}
        {videoError && (
          <p className="text-[11px] text-red-600 dark:text-red-400">{videoError}</p>
        )}
      </div>

      {/* Set Headers */}
      <div className="flex items-center gap-1.5 sm:gap-2 py-2 px-3 text-[10px] uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500 border-b border-neutral-100 dark:border-neutral-800">
        <div className="w-7 sm:w-8 shrink-0 text-center">Set</div>
        {!hasPlan && <div className="w-14 sm:w-16 shrink-0 text-center">Prev</div>}
        <div className="flex-1 min-w-[3.25rem] text-center">{isBanded ? 'Band' : lu}</div>
        <div className="flex-1 min-w-[3.25rem] text-center">{isTimeBased ? 'Time' : 'Reps'}</div>
        {!hasPlan && <div className="hidden sm:block w-14 shrink-0 text-right">{isTimeBased ? 'Time' : 'Vol'}</div>}
        {hasPlan && <div className="w-11 shrink-0 text-center">Done</div>}
        <div className={`${videosConfigured ? 'w-[4.75rem]' : 'w-[3.25rem]'} shrink-0`}></div>
      </div>

      {/* Sets — one surface, hairline-divided, not a stack of filled tiles. */}
      <div className="divide-y divide-neutral-100 dark:divide-neutral-800">
        {(() => {
          let workingIdx = -1
          return sets.map((set, idx) => {
            const isWarmupSet = set.set_type === 'warmup'
            // Map this row to the same-numbered working set from the most
            // recent previous session. Warmups don't get a "previous" — the
            // bug was every row showing recent_sets[0].
            if (!isWarmupSet) workingIdx += 1
            const prev = !isWarmupSet ? previousData?.recent_sets[workingIdx] : undefined
            return (
              <SetRow
                key={set.id}
                set={set}
                workoutId={workoutId}
                index={idx}
                previousWeight={prev?.weight_kg}
                previousReps={prev?.reps}
                previousDurationSeconds={prev?.duration_seconds}
                onDelete={() => deleteSet.mutate({ workoutId, setId: set.id })}
                onStartTimer={() => {
                  const timed = isTimedSet({
                    isTimeBased,
                    hasPlan,
                    targetDurationSeconds: set.target_duration_seconds,
                    targetReps: set.target_reps,
                    reps: set.reps,
                  })
                  const seconds = timed
                    ? ((set.duration_seconds || null) ??
                      (set.target_duration_seconds || null) ??
                      (prev?.duration_seconds || null) ??
                      DEFAULT_TIMED_SET_SECONDS)
                    : readPreferredRestSeconds()
                  onStartTimer({
                    mode: timed ? 'set' : 'rest',
                    seconds,
                    exerciseName,
                    setNumber: idx + 1,
                    totalSets: sets.length,
                    setId: set.id,
                  })
                }}
                isTimerActive={activeTimerSetId === set.id}
                isWarmupExercise={isWarmupExercise}
                isTimeBased={isTimeBased}
                isBanded={isBanded}
                hasPlan={hasPlan}
                videos={videosBySet.get(set.id)}
                videosConfigured={videosConfigured}
                onOpenVideo={onOpenVideo}
                onVideoError={setVideoError}
              />
            )
          })
        })()}
      </div>

      {/* Add Set Button */}
      <div className="px-3 py-3 border-t border-neutral-100 dark:border-neutral-800">
        <button
          onClick={() => onAddSet(exerciseName, isWarmupExercise)}
          className={`w-full py-1.5 ${PILL_SECONDARY}`}
        >
          + Add Set
        </button>
      </div>
    </div>
  )
}

// The workout clock. Its own component, as DateTimeLine is on the
// Dashboard: it changes every second, and inside ActiveWorkoutView that
// re-rendered the whole logger with it (HUD-406). For a completed workout it
// shows the recorded duration; for an active one it ticks. Both ends are
// absolute instants, so it stays right across a zone change mid-session.
function Elapsed({ start, end, running }: { start: string | null | undefined; end: string | null | undefined; running: boolean }) {
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    if (!start || !running) return
    setNow(Date.now())
    const id = setInterval(() => setNow(Date.now()), 1000)
    return () => clearInterval(id)
  }, [start, running])
  return <>{formatDuration(elapsedSeconds(start, end, running, now))}</>
}

// Active Workout View
function ActiveWorkoutView({ workout, onComplete }: { workout: ManualWorkout; onComplete?: () => void }) {
  const queryClient = useQueryClient()
  const lu = useUnits().lifting
  const finishWorkout = useFinishWorkout()
  const updateWorkout = useUpdateWorkout()
  const addSet = useAddSet()
  const updateSet = useUpdateSet()
  const startPlanned = useStartPlannedWorkout()
  const toggleWarmup = useToggleExerciseWarmup()
  const hasPlan = workout.has_plan === true
  const isPlanned = workout.status === 'planned'
  const [showExercisePicker, setShowExercisePicker] = useState(false)
  const [showConfirmDiscard, setShowConfirmDiscard] = useState(false)
  const [showConfirmFinish, setShowConfirmFinish] = useState(false)
  const [showTimes, setShowTimes] = useState(false)
  const [playingVideo, setPlayingVideo] = useState<WorkoutVideo | null>(null)
  const { data: videoData } = useWorkoutVideos(workout.id)
  const { videosBySet, exerciseVideosMap } = useMemo(() => {
    const bySet = new Map<number, WorkoutVideo[]>()
    const byEx = new Map<string, WorkoutVideo[]>()
    for (const v of videoData?.videos ?? []) {
      if (v.set_id != null) {
        const list = bySet.get(v.set_id) ?? []
        list.push(v)
        bySet.set(v.set_id, list)
      } else {
        const key = v.exercise_name.toLowerCase()
        const list = byEx.get(key) ?? []
        list.push(v)
        byEx.set(key, list)
      }
    }
    return { videosBySet: bySet, exerciseVideosMap: byEx }
  }, [videoData?.videos])

  const playingSetOptions: SetOption[] = useMemo(() => {
    if (!playingVideo) return []
    const target = playingVideo.exercise_name.toLowerCase()
    const matching = workout.sets.filter((s) => s.exercise_name.toLowerCase() === target)
    return matching.map((s, idx) => {
      const parts = [s.set_type === 'warmup' ? 'Warmup' : `Set ${idx + 1}`]
      if (s.weight_kg != null && s.reps != null) parts.push(`${formatLift(s.weight_kg, lu)} × ${s.reps}`)
      else if (s.reps != null) parts.push(`${s.reps} reps`)
      return { id: s.id, label: parts.join(' · ') }
    })
  }, [playingVideo, workout.sets, lu])

  // The workout can change on the server while it is open here (Claude adds
  // or edits a set over MCP, HUD-287). Fetch it again whenever the screen
  // comes back: tab visible, window focused, or the native app foregrounded.
  useEffect(() => {
    const refresh = () => {
      if (document.visibilityState === 'hidden') return
      queryClient.invalidateQueries({ queryKey: ['workouts', 'active'] })
      queryClient.invalidateQueries({ queryKey: ['workouts', 'manual', workout.id] })
    }
    document.addEventListener('visibilitychange', refresh)
    window.addEventListener('focus', refresh)
    const resumed = IS_NATIVE
      ? CapApp.addListener('appStateChange', ({ isActive }) => { if (isActive) refresh() })
      : null
    return () => {
      document.removeEventListener('visibilitychange', refresh)
      window.removeEventListener('focus', refresh)
      void resumed?.then((h) => h.remove())
    }
  }, [queryClient, workout.id])

  // Quick lookup of which library exercises are time-based / banded so
  // each card can pick the right input. The library is small and cached.
  const { data: libraryAll } = useExerciseLibrary()
  const timeBasedNames = useMemo(() => {
    const s = new Set<string>()
    for (const ex of libraryAll ?? []) if (ex.is_time_based) s.add(ex.name)
    return s
  }, [libraryAll])
  const bandedNames = useMemo(() => {
    const s = new Set<string>()
    for (const ex of libraryAll ?? []) if (isBandedEquipment(ex.equipment)) s.add(ex.name)
    return s
  }, [libraryAll])

  // Per-set / rest timer launch request. All ticking lives inside
  // WorkoutSetTimer so ActiveWorkoutView never re-renders per second.
  const [timerRequest, setTimerRequest] = useState<SetTimerRequest | null>(null)
  const timerSeqRef = useRef(0)
  const startTimer = (opts: Omit<SetTimerRequest, 'id'>) => {
    // Unlock Web Audio synchronously inside the user gesture so iOS Safari
    // can chime when the countdown hits 0:00 without another tap.
    unlockTimerAudio()
    timerSeqRef.current += 1
    setTimerRequest({ ...opts, id: timerSeqRef.current })
  }
  const handleSaveTimerSetDuration = (setId: number, seconds: number) => {
    updateSet.mutate({
      workoutId: workout.id,
      setId,
      updates: {
        duration_seconds: seconds,
        ...(hasPlan ? { completed: true } : {}),
      },
    })
  }

  const isCompleted = workout.status === 'completed'
  // Where this session was performed. Wall-clock times get shown and edited
  // in that zone; older workouts predating the column fall back to here.
  const workoutZone = workout.timezone || deviceTimeZone()

  // Group sets by exercise
  const exerciseGroups = useMemo(() => {
    const groups: Record<string, { sets: ManualSet[]; isWarmupExercise: boolean }> = {}
    workout.sets.forEach((set) => {
      if (!groups[set.exercise_name]) {
        groups[set.exercise_name] = { sets: [], isWarmupExercise: set.is_warmup_exercise }
      }
      groups[set.exercise_name].sets.push(set)
      // If any set is marked as warmup exercise, mark the whole group
      if (set.is_warmup_exercise) {
        groups[set.exercise_name].isWarmupExercise = true
      }
    })
    return groups
  }, [workout.sets])

  // Separate warmup and working exercises
  const warmupExercises = useMemo(() => {
    return Object.entries(exerciseGroups).filter(([_, group]) => group.isWarmupExercise)
  }, [exerciseGroups])

  const workingExercises = useMemo(() => {
    return Object.entries(exerciseGroups).filter(([_, group]) => !group.isWarmupExercise)
  }, [exerciseGroups])

  const handleAddExercise = (exercise: ExerciseLibraryItem, isWarmup: boolean) => {
    addSet.mutate({
      workoutId: workout.id,
      set: {
        exercise_name: exercise.name,
        set_type: 'working',
        is_warmup_exercise: isWarmup,
      },
    })
    setShowExercisePicker(false)
  }

  const handleAddSet = (exerciseName: string, isWarmup: boolean) => {
    addSet.mutate({
      workoutId: workout.id,
      set: {
        exercise_name: exerciseName,
        set_type: 'working',
        is_warmup_exercise: isWarmup,
      },
    })
  }

  const handleToggleExerciseWarmup = (exerciseName: string, currentIsWarmup: boolean) => {
    toggleWarmup.mutate({
      workoutId: workout.id,
      exerciseName,
      isWarmup: !currentIsWarmup,
    })
  }

  const handleFinish = (confirmed = false) => {
    // A plan's Finish deletes the unchecked sets: ask first when any of them
    // hold typed numbers.
    if (hasPlan && !confirmed && uncheckedSetsWithNumbers(workout.sets) > 0) {
      setShowConfirmFinish(true)
      return
    }
    setShowConfirmFinish(false)
    finishWorkout.mutate(workout.id, {
      // A plan's Finish prunes the unchecked sets on the server: stay and
      // show the workout it returns, instead of leaving the screen.
      onSuccess: () => { if (!hasPlan) onComplete?.() }
    })
  }

  const handleDiscard = async () => {
    try {
      const response = await fetch(`/api/workouts/log/${workout.id}`, {
        method: 'DELETE',
        credentials: 'include',
      })
      if (response.ok) {
        setShowConfirmDiscard(false)
        // Navigate away first, before clearing cache, to prevent
        // WorkoutLog's auto-start effect from creating a new workout
        onComplete?.()
        // Then clear the active workout from cache
        queryClient.setQueryData(['workouts', 'active'], null)
        queryClient.removeQueries({ queryKey: ['workouts', 'manual', workout.id] })
        queryClient.removeQueries({ queryKey: ['workout-videos', workout.id] })
        queryClient.invalidateQueries({ queryKey: ['workouts', 'list'] })
        queryClient.invalidateQueries({ queryKey: ['exercise-videos'] })
      }
    } catch (error) {
      console.error('Error deleting workout:', error)
    }
  }

  return (
    <div className="space-y-4">
      {/* Workout Header — a card like every other module, not a gradient. */}
      <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-4">
        <div className="flex items-center justify-between">
          <div className="flex-1 min-w-0 pr-3">
            <div className="text-[10px] uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500">
              {isCompleted ? 'Editing Workout' : isPlanned ? 'Planned Workout' : 'Active Workout'}
            </div>
            <input
              type="text"
              value={workout.name}
              onChange={(e) => updateWorkout.mutate({ workoutId: workout.id, updates: { name: e.target.value } })}
              className="text-xl font-bold bg-transparent border-none outline-none w-full text-neutral-900 dark:text-white no-focus-ring"
            />
          </div>
          <div className="text-right shrink-0">
            <div className="text-2xl sm:text-3xl font-bold tabular-nums text-neutral-900 dark:text-white"><Elapsed start={workout.start_time} end={workout.end_time} running={!isCompleted} /></div>
            <div className="text-xs tabular-nums text-neutral-500 dark:text-neutral-400">
              {workout.exercise_count} exercises &middot; {formatVolume(workout.total_volume, lu)}
            </div>
          </div>
        </div>
        {hasPlan && (
          <div className="mt-2" data-testid="session-notes">
            <WorkoutNote workoutId={workout.id} initial={workout.notes ?? ''} compact />
          </div>
        )}
        {!isPlanned && <div className="mt-2">
          <div className="flex items-center justify-between gap-2 flex-wrap">
            <button
              type="button"
              onClick={() => setShowTimes(v => !v)}
              className="text-[10px] uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500 underline decoration-dotted underline-offset-2 hover:text-neutral-900 dark:hover:text-white"
            >
              {showTimes ? 'Hide times' : 'Edit start/end time'}
            </button>
            {!isCompleted && (
              <button
                type="button"
                onClick={() => startTimer({ mode: 'rest', seconds: readPreferredRestSeconds() })}
                className={`px-3 py-1 inline-flex items-center gap-1.5 ${PILL_SECONDARY}`}
              >
                <svg className="w-3.5 h-3.5" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true">
                  <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M12 8v4l3 2m6-2a9 9 0 11-18 0 9 9 0 0118 0z" />
                </svg>
                <span>Rest timer</span>
              </button>
            )}
          </div>
          {showTimes && (
            <div className="mt-2 flex flex-col sm:flex-row gap-2 text-xs items-start sm:items-center">
              <DateTimeField
                label="Start"
                value={workout.start_time}
                timezone={workoutZone}
                onSave={(v) => {
                  if (!v) return
                  updateWorkout.mutate({
                    workoutId: workout.id,
                    updates: { start_time: v, timezone: workoutZone },
                  })
                }}
              />
              <DateTimeField
                label="End"
                value={workout.end_time}
                timezone={workoutZone}
                placeholder="now"
                onSave={(v) => {
                  updateWorkout.mutate({
                    workoutId: workout.id,
                    updates: { end_time: v || null, timezone: workoutZone },
                  })
                }}
              />
              {/* Only worth saying when you're not where you trained. */}
              {isForeignZone(workoutZone) && (
                <span className="text-neutral-400 dark:text-neutral-500" title={workoutZone}>
                  times in {zoneAbbreviation(workout.start_time, workoutZone)}
                </span>
              )}
            </div>
          )}
        </div>}
      </div>

      {/* Warmup Exercises Section */}
      {warmupExercises.length > 0 && (
        <div className="space-y-3">
          <div className="flex items-center gap-2 px-1">
            <div className="h-px flex-1 bg-neutral-200 dark:bg-neutral-800" />
            <span className="text-[10px] font-semibold text-neutral-400 dark:text-neutral-500 uppercase tracking-[0.14em]">
              Warmup
            </span>
            <div className="h-px flex-1 bg-neutral-200 dark:bg-neutral-800" />
          </div>
          {warmupExercises.map(([exerciseName, group]) => (
            <ExerciseCard
              key={exerciseName}
              exerciseName={exerciseName}
              sets={group.sets}
              workoutId={workout.id}
              onAddSet={handleAddSet}
              isWarmupExercise={true}
              onToggleWarmup={() => handleToggleExerciseWarmup(exerciseName, true)}
              isTimeBased={timeBasedNames.has(exerciseName)}
              isBanded={bandedNames.has(exerciseName)}
              initialNotes={workout.exercise_notes?.[exerciseName] ?? ''}
              onStartTimer={startTimer}
              activeTimerSetId={timerRequest?.setId}
              hasPlan={hasPlan}
              videosBySet={videosBySet}
              exerciseVideos={exerciseVideosMap.get(exerciseName.toLowerCase()) ?? []}
              videosConfigured={videoData?.configured === true}
              onOpenVideo={setPlayingVideo}
            />
          ))}
        </div>
      )}

      {/* Working Exercises Section */}
      {workingExercises.length > 0 && (
        <div className="space-y-3">
          {warmupExercises.length > 0 && (
            <div className="flex items-center gap-2 px-1">
              <div className="h-px flex-1 bg-neutral-200 dark:bg-neutral-800" />
              <span className="text-[10px] font-semibold text-neutral-400 dark:text-neutral-500 uppercase tracking-[0.14em]">
                Working Exercises
              </span>
              <div className="h-px flex-1 bg-neutral-200 dark:bg-neutral-800" />
            </div>
          )}
          {workingExercises.map(([exerciseName, group]) => (
            <ExerciseCard
              key={exerciseName}
              exerciseName={exerciseName}
              sets={group.sets}
              workoutId={workout.id}
              onAddSet={handleAddSet}
              isWarmupExercise={false}
              onToggleWarmup={() => handleToggleExerciseWarmup(exerciseName, false)}
              isTimeBased={timeBasedNames.has(exerciseName)}
              isBanded={bandedNames.has(exerciseName)}
              initialNotes={workout.exercise_notes?.[exerciseName] ?? ''}
              onStartTimer={startTimer}
              activeTimerSetId={timerRequest?.setId}
              hasPlan={hasPlan}
              videosBySet={videosBySet}
              exerciseVideos={exerciseVideosMap.get(exerciseName.toLowerCase()) ?? []}
              videosConfigured={videoData?.configured === true}
              onOpenVideo={setPlayingVideo}
            />
          ))}
        </div>
      )}

      {/* Add Exercise Button */}
      <button
        onClick={() => setShowExercisePicker(true)}
        className="w-full py-4 border border-dashed border-neutral-200 dark:border-neutral-800 rounded-2xl text-[11px] uppercase tracking-[0.14em] font-medium text-neutral-500 dark:text-neutral-400 hover:border-neutral-900 hover:text-neutral-900 dark:hover:border-white dark:hover:text-white transition-colors"
      >
        + Add Exercise
      </button>

      {/* Action Buttons — destructive sits apart and only reddens on hover. */}
      <div className="flex gap-3 pt-4">
        <button
          onClick={() => setShowConfirmDiscard(true)}
          className={`flex-1 py-3 px-4 ${PILL_DESTRUCTIVE}`}
        >
          {isCompleted ? 'Delete' : 'Discard'}
        </button>
        {isPlanned ? (
          <button
            onClick={() => startPlanned.mutate(workout.id)}
            disabled={startPlanned.isPending}
            className={`flex-1 py-3 px-4 ${PILL_PRIMARY}`}
          >
            {startPlanned.isPending ? 'Starting...' : 'Start'}
          </button>
        ) : (
          <button
            onClick={isCompleted ? () => onComplete?.() : () => handleFinish()}
            disabled={!isCompleted && (hasPlan ? !workout.sets.some((x) => x.completed_at) : workout.set_count === 0)}
            className={`flex-1 py-3 px-4 ${PILL_PRIMARY}`}
          >
            {isCompleted ? 'Done' : 'Finish Workout'}
          </button>
        )}
      </div>
      {finishWorkout.isError && !isCompleted && (
        <p className="text-sm text-neutral-600 dark:text-neutral-400 pt-2">{finishWorkout.error.message}</p>
      )}

      {/* Exercise Picker Modal */}
      {showExercisePicker && (
        <ExercisePicker onSelect={handleAddExercise} onClose={() => setShowExercisePicker(false)} />
      )}

      {/* Workout Video Player Modal */}
      <WorkoutVideoPlayerModal
        video={playingVideo}
        setOptions={playingSetOptions}
        onClose={() => setPlayingVideo(null)}
        onUpdated={(updated) => setPlayingVideo(updated)}
      />

      {/* Confirm Finish Modal (plan: unchecked sets with numbers) */}
      {showConfirmFinish && (
        <ModalDialog
          onClose={() => setShowConfirmFinish(false)}
          closedby="closerequest"
          ariaLabel="Finish Workout?"
          className="w-[calc(100%-2rem)] max-w-sm"
        >
          <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-6 w-full">
            <h3 className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white mb-2">Finish Workout?</h3>
            <p className="text-sm text-neutral-600 dark:text-neutral-400 mb-4">
              {finishLossPrompt(uncheckedSetsWithNumbers(workout.sets))}
            </p>
            <div className="flex gap-3">
              <button
                autoFocus
                onClick={() => setShowConfirmFinish(false)}
                className={`flex-1 py-2 ${PILL_SECONDARY}`}
              >
                Go back
              </button>
              <button
                onClick={() => handleFinish(true)}
                className={`flex-1 py-2 ${PILL_DESTRUCTIVE}`}
              >
                Finish
              </button>
            </div>
          </div>
        </ModalDialog>
      )}

      {/* Confirm Discard Modal */}
      {showConfirmDiscard && (
        <ModalDialog
          onClose={() => setShowConfirmDiscard(false)}
          closedby="closerequest"
          ariaLabel="Discard Workout?"
          className="w-[calc(100%-2rem)] max-w-sm"
        >
          <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-6 w-full">
            <h3 className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white mb-2">Discard Workout?</h3>
            <p className="text-sm text-neutral-600 dark:text-neutral-400 mb-4">
              This will permanently delete this workout and all logged sets.
            </p>
            <div className="flex gap-3">
              <button
                autoFocus
                onClick={() => setShowConfirmDiscard(false)}
                className={`flex-1 py-2 ${PILL_SECONDARY}`}
              >
                Cancel
              </button>
              <button
                onClick={handleDiscard}
                className={`flex-1 py-2 ${PILL_DESTRUCTIVE}`}
              >
                Discard
              </button>
            </div>
          </div>
        </ModalDialog>
      )}

      {/* Front-and-center per-set / rest countdown timer */}
      <WorkoutSetTimer
        request={timerRequest}
        onClose={() => setTimerRequest(null)}
        onSaveSetDuration={handleSaveTimerSetDuration}
      />
    </div>
  )
}

// Start Workout View
function StartWorkoutView({ onStarted }: { onStarted: () => void }) {
  const startWorkout = useStartWorkout()

  const handleStart = () => {
    startWorkout.mutate({ name: 'Workout' }, { onSuccess: onStarted })
  }

  return (
    <div className="text-center py-12">
      <h3 className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white mb-2">Start a Workout</h3>
      <p className="text-sm text-neutral-500 dark:text-neutral-400 mb-6 max-w-sm mx-auto">
        Log your exercises, track your sets, and watch your progress over time.
      </p>
      <button
        onClick={handleStart}
        disabled={startWorkout.isPending}
        className={`px-8 py-3 ${PILL_PRIMARY}`}
      >
        {startWorkout.isPending ? 'Starting...' : 'Start Empty Workout'}
      </button>
    </div>
  )
}

// Main Workout Logger Component. With no workoutId, it loads/auto-starts
// the user's currently-active workout (the existing /workouts/log flow).
// With a workoutId, it loads that specific workout for editing — used by
// /workouts/log/:id so a completed session can have its sets, times, and
// exercises corrected after the fact.
export function WorkoutLogger({ onComplete, workoutId }: { onComplete?: () => void; workoutId?: number } = {}) {
  const isEditing = workoutId !== undefined
  // Polls only here, with the live logger open; elsewhere it is read once.
  const { data: activeWorkout, isLoading: loadingActive, refetch } = useActiveWorkout({ poll: !isEditing })
  const { data: editingWorkout, isLoading: loadingEditing } = useManualWorkout(isEditing ? workoutId : null)

  const isLoading = isEditing ? loadingEditing : loadingActive

  if (isLoading) {
    return (
      <div className="flex justify-center py-12">
        <LoadingSpinner size="lg" />
      </div>
    )
  }

  if (isEditing) {
    if (!editingWorkout) {
      return (
        <div className="py-12 text-center text-neutral-500 dark:text-neutral-400">
          Workout not found.
        </div>
      )
    }
    return <ActiveWorkoutView workout={editingWorkout} onComplete={onComplete} />
  }

  if (activeWorkout) {
    return <ActiveWorkoutView workout={activeWorkout} onComplete={onComplete} />
  }

  return <StartWorkoutView onStarted={() => refetch()} />
}
