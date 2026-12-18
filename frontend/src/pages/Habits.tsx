import { memo, useDeferredValue, useState, useMemo } from 'react'
import { Link } from 'react-router-dom'
import { useToday, localDay } from '../hooks/useToday'
import { backState } from '../lib/backLink'
import {
  BarChart, Bar, YAxis, Tooltip, ResponsiveContainer,
} from 'recharts'
import {
  useHabits,
  useHabitsSummary,
  useCreateHabit,
  useUpdateHabit,
  useToggleCompletion,
  useDeleteHabit,
  useReorderHabits,
  useAllCompletions,
  getFrequencyLabel,
  shouldCompleteToday,
  type Habit,
  type HabitCreate,
  type HabitUpdate,
} from '../hooks/useHabits'
import { Metric, MetricSlab } from '../components/common/Metric'
import { SkeletonBlock } from '../components/common/ModuleSkeleton'
import { ACTION_PILL_CLS } from '../components/common/controls'
import { rollingLabel, rollingTargetMet, shiftDay, weeklyAdherenceSeries, windowAdherencePct, windowFetchStart, type WeeklyAdherencePoint } from '../lib/habits'
import { EmptyState } from '../components/common/EmptyState'
import { Band, PanelTooltip, longAxis, usePanelChrome, weekOf } from '../components/charts/panelKit'

// Expanded icon set with categories
const HABIT_ICONS = {
  general: ['✓', '⭐', '🎯', '🌟', '💎', '🏆', '🔥', '⚡', '✨', '🎪'],
  fitness: ['💪', '🏃', '🚴', '🏊', '🧘', '🏋️', '⛹️', '🤸', '🚶', '🧗'],
  nutrition: ['🥗', '🥦', '🥕', '🍎', '🍌', '🥑', '🍇', '🥒', '🍊', '🥬', '🫐', '🍓', '🥚', '🍗', '🐟', '🥜', '🫘', '🧀'],
  hydration: ['💧', '🚰', '🥤', '☕', '🍵', '🧃'],
  wellness: ['💊', '🧴', '🩺', '💉', '🌡️', '😴', '🛁', '🧠', '❤️', '🫀'],
  mindfulness: ['🧘', '📿', '🕯️', '🌸', '☮️', '🙏', '😌', '🌈'],
  productivity: ['📚', '💻', '📝', '📖', '✏️', '🗂️', '📅', '⏰', '🎓', '💼'],
  social: ['👥', '💬', '📞', '✉️', '🤝', '👪', '❤️', '🫂'],
  creative: ['🎨', '🎵', '🎸', '📷', '✍️', '🎬', '🎭', '🎪'],
  outdoor: ['🌳', '🌻', '☀️', '🏕️', '🥾', '🌊', '⛰️', '🏖️'],
}


// Helper to get dates for the 7-day view (T-6 to today, with today as most recent)
function getWeekDates(weeksBack = 0): Date[] {
  const dates: Date[] = []
  const today = new Date()
  // Start 6 days ago (T-6), end with today (T)
  const startDate = new Date(today)
  startDate.setDate(today.getDate() - 6 - weeksBack * 7)

  for (let i = 0; i < 7; i++) {
    const date = new Date(startDate)
    date.setDate(startDate.getDate() + i)
    dates.push(date)
  }
  return dates
}

function formatDate(date: Date): string {
  // localDay, not toISOString: the latter is the UTC date, so this page
  // rolled over to tomorrow at 8pm in New York — on GMT's schedule, which is
  // exactly how it was reported.
  return localDay(date)
}

function formatDayLabel(date: Date): string {
  const days = ['M', 'T', 'W', 'T', 'F', 'S', 'S']
  const dayIdx = date.getDay()
  return days[dayIdx === 0 ? 6 : dayIdx - 1]
}

// "8 Aug" — the card header says which week the single-letter columns are.
function formatRangeLabel(date: Date): string {
  return date.toLocaleDateString('en-US', { day: 'numeric', month: 'short' })
}

// Only enable HTML5 drag-and-drop on fine-pointer hover devices so mobile
// touch taps on checkboxes never contend with touch-drag gesture recognition.
const SUPPORTS_DESKTOP_DRAG =
  typeof window !== 'undefined' &&
  typeof window.matchMedia === 'function' &&
  window.matchMedia('(hover: hover) and (pointer: fine)').matches

// Habit Row Component
function HabitRow({
  habit,
  today,
  dates,
  completions,
  counts,
  onToggle,
  onEdit,
  onDelete,
  onDragStart,
  onDragOver,
  onDragEnd,
  onDrop,
  isDragging,
  isDragOver,
}: {
  habit: Habit
  today: string
  dates: Date[]
  completions: Map<string, boolean>
  /** Day -> count, reaching six days before the first day shown. */
  counts: Record<string, number> | undefined
  onToggle: (date: string, completed: boolean) => void
  onEdit: () => void
  onDelete: () => void
  onDragStart: () => void
  onDragOver: (e: React.DragEvent) => void
  onDragEnd: () => void
  onDrop: () => void
  isDragging: boolean
  isDragOver: boolean
}) {
  const isActiveToday = shouldCompleteToday(habit)

  // Weekly habits: the 7 days ending on this day hold the target (HUD-481).
  const isWeeklyTargetMet = (dateStr: string): boolean =>
    habit.frequency_type === 'weekly' && rollingTargetMet(counts, dateStr, habit.frequency_value)

  return (
    <div
      draggable={SUPPORTS_DESKTOP_DRAG || undefined}
      onDragStart={SUPPORTS_DESKTOP_DRAG ? onDragStart : undefined}
      onDragOver={SUPPORTS_DESKTOP_DRAG ? onDragOver : undefined}
      onDragEnd={SUPPORTS_DESKTOP_DRAG ? onDragEnd : undefined}
      onDrop={SUPPORTS_DESKTOP_DRAG ? onDrop : undefined}
      className={`py-3 border-b border-neutral-100 dark:border-neutral-800 group transition-colors ${
        isDragging ? 'opacity-50' : ''
      } ${isDragOver ? 'border-t-2 border-t-neutral-900 dark:border-t-white' : ''}`}
    >
      {/* Phone: the name line (with its actions) on top, the seven days
          spanning the row beneath it. Desktop: one horizontal row. */}
      <div className="flex flex-wrap sm:flex-nowrap items-center gap-x-2 gap-y-2 sm:gap-3">
        {/* Drag handle - hidden on mobile */}
        <div className="hidden sm:block cursor-grab active:cursor-grabbing text-neutral-300 dark:text-neutral-600 hover:text-neutral-400 dark:hover:text-neutral-500">
          <svg className="w-5 h-5" fill="currentColor" viewBox="0 0 24 24">
            <path d="M8 6a2 2 0 1 1-4 0 2 2 0 0 1 4 0zM8 12a2 2 0 1 1-4 0 2 2 0 0 1 4 0zM8 18a2 2 0 1 1-4 0 2 2 0 0 1 4 0zM14 6a2 2 0 1 1-4 0 2 2 0 0 1 4 0zM14 12a2 2 0 1 1-4 0 2 2 0 0 1 4 0zM14 18a2 2 0 1 1-4 0 2 2 0 0 1 4 0z" />
          </svg>
        </div>

        {/* Habit info — click opens long-term history */}
        <div className="flex-1 min-w-0 order-1">
          <Link
            to={`/habits/${habit.id}`}
            state={backState('/habits', 'Habits')}
            className="flex items-center gap-2 group/habit"
          >
            <div className="min-w-0 flex-1">
              <h3 className="font-medium text-neutral-900 dark:text-neutral-100 sm:truncate text-sm sm:text-base group-hover/habit:underline decoration-dotted underline-offset-2">
                {habit.name}
              </h3>
              <p className="text-xs text-neutral-500 dark:text-neutral-400 sm:truncate">
                {getFrequencyLabel(habit)}
                {habit.current_streak > 0 && (
                  <span className="ml-1 sm:ml-2 text-neutral-400 dark:text-neutral-500">
                    {habit.current_streak}d
                  </span>
                )}
              </p>
            </div>
          </Link>
        </div>

        {/* Week checkboxes */}
        <div className="order-3 sm:order-2 basis-full sm:basis-auto grid grid-cols-7 gap-1 sm:flex sm:gap-1 flex-shrink-0">
          {dates.map((date) => {
            const dateStr = formatDate(date)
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
                onClick={() => !isFuture && onToggle(dateStr, !isCompleted)}
                disabled={isFuture}
                className={`
                  w-full h-10 sm:w-8 sm:h-8 rounded-lg flex items-center justify-center text-sm font-medium
                  touch-manipulation select-none transition-transform duration-100 motion-reduce:transition-none motion-reduce:active:scale-100
                  ${isFuture ? 'opacity-30 cursor-not-allowed' : 'cursor-pointer active:scale-95 sm:hover:scale-110'}
                  ${isCompleted
                    ? 'bg-neutral-900 dark:bg-white text-white dark:text-black'
                    : isStreakMaintained
                      ? 'bg-neutral-400 dark:bg-neutral-500 text-white dark:text-black'
                      : isToday && isActiveToday
                        ? 'border-2 border-dashed border-neutral-300 dark:border-neutral-600 text-neutral-400'
                        : 'bg-neutral-100 dark:bg-neutral-800 text-neutral-400'
                  }
                `}
                title={isStreakMaintained ? rollingLabel(counts, dateStr) : dateStr}
              >
                {isCompleted ? '✓' : isStreakMaintained ? '✓' : ''}
              </button>
            )
          })}
        </div>

        {/* Actions - always visible on mobile, hover on desktop; fixed 52px on
            sm+ so day-label columns above stay pixel-aligned with checkboxes. */}
        <div className="order-2 sm:order-3 flex sm:w-[52px] sm:justify-end gap-0.5 sm:gap-1 opacity-100 sm:opacity-0 sm:group-hover:opacity-100 transition-opacity flex-shrink-0">
          <button
            onClick={onEdit}
            className="p-2.5 sm:p-1 text-neutral-400 hover:text-neutral-900 dark:hover:text-white transition-colors"
            title="Edit habit"
          >
            <svg className="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24">
              <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M11 5H6a2 2 0 00-2 2v11a2 2 0 002 2h11a2 2 0 002-2v-5m-1.414-9.414a2 2 0 112.828 2.828L11.828 15H9v-2.828l8.586-8.586z" />
            </svg>
          </button>
          <button
            onClick={onDelete}
            className="p-2.5 sm:p-1 text-neutral-400 hover:text-red-500 transition-colors"
            title="Archive habit"
          >
            <svg className="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24">
              <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M19 7l-.867 12.142A2 2 0 0116.138 21H7.862a2 2 0 01-1.995-1.858L5 7m5 4v6m4-6v6m1-10V4a1 1 0 00-1-1h-4a1 1 0 00-1 1v3M4 7h16" />
            </svg>
          </button>
        </div>
      </div>
    </div>
  )
}

// Icon Picker Component
function IconPicker({
  selected,
  onSelect,
}: {
  selected: string
  onSelect: (icon: string) => void
}) {
  const [expandedCategory, setExpandedCategory] = useState<string | null>(null)

  const categoryLabels: Record<string, string> = {
    general: 'General',
    fitness: 'Fitness',
    nutrition: 'Nutrition',
    hydration: 'Hydration',
    wellness: 'Wellness',
    mindfulness: 'Mindfulness',
    productivity: 'Productivity',
    social: 'Social',
    creative: 'Creative',
    outdoor: 'Outdoor',
  }

  // Show quick picks (first 2 from each category) or expanded view
  const quickPicks = Object.values(HABIT_ICONS).map(icons => icons.slice(0, 2)).flat()

  return (
    <div className="space-y-2">
      {/* Quick picks */}
      <div className="flex gap-1 flex-wrap">
        {quickPicks.map((i, idx) => (
          <button
            key={`quick-${i}-${idx}`}
            type="button"
            onClick={() => onSelect(i)}
            className={`w-8 h-8 rounded-lg flex items-center justify-center transition-transform ${
              selected === i
                ? 'bg-neutral-200 dark:bg-neutral-700 scale-110 ring-2 ring-neutral-900 dark:ring-white'
                : 'bg-neutral-100 dark:bg-neutral-800 hover:bg-neutral-200 dark:hover:bg-neutral-700'
            }`}
          >
            {i}
          </button>
        ))}
        <button
          type="button"
          onClick={() => setExpandedCategory(expandedCategory ? null : 'all')}
          className="w-8 h-8 rounded-lg flex items-center justify-center bg-neutral-100 dark:bg-neutral-800 hover:bg-neutral-200 dark:hover:bg-neutral-700 text-neutral-500 text-xs"
          title="Show all icons"
        >
          {expandedCategory ? '−' : '+'}
        </button>
      </div>

      {/* Expanded category view */}
      {expandedCategory && (
        <div className="border border-neutral-200 dark:border-neutral-800 rounded-lg p-3 space-y-3 max-h-64 overflow-y-auto">
          {Object.entries(HABIT_ICONS).map(([category, icons]) => (
            <div key={category}>
              <label className="block text-xs font-medium text-neutral-500 dark:text-neutral-400 mb-1">
                {categoryLabels[category]}
              </label>
              <div className="flex gap-1 flex-wrap">
                {icons.map((i, idx) => (
                  <button
                    key={`${category}-${i}-${idx}`}
                    type="button"
                    onClick={() => {
                      onSelect(i)
                      setExpandedCategory(null)
                    }}
                    className={`w-8 h-8 rounded-lg flex items-center justify-center transition-transform ${
                      selected === i
                        ? 'bg-neutral-200 dark:bg-neutral-700 scale-110 ring-2 ring-neutral-900 dark:ring-white'
                        : 'bg-neutral-100 dark:bg-neutral-800 hover:bg-neutral-200 dark:hover:bg-neutral-700'
                    }`}
                  >
                    {i}
                  </button>
                ))}
              </div>
            </div>
          ))}
        </div>
      )}
    </div>
  )
}

// Habit Form (for create and edit)
function HabitForm({
  habit,
  onSubmit,
  onCancel,
}: {
  habit?: Habit
  onSubmit: (data: HabitCreate | (HabitUpdate & { id: number })) => void
  onCancel: () => void
}) {
  const isEditing = !!habit
  const [name, setName] = useState(habit?.name || '')
  const [frequencyType, setFrequencyType] = useState<'daily' | 'weekly' | 'specific_days'>(
    habit?.frequency_type || 'daily'
  )
  const [frequencyValue, setFrequencyValue] = useState(habit?.frequency_value || 3)
  const [selectedDays, setSelectedDays] = useState<number[]>(
    habit?.frequency_days ? habit.frequency_days.split(',').map(Number) : [0, 1, 2, 3, 4]
  )
  const [color, setColor] = useState(habit?.color || '#4F46E5')
  const [icon, setIcon] = useState(habit?.icon || '✓')

  const colors = [
    '#4F46E5', '#059669', '#DC2626', '#D97706', '#7C3AED', '#EC4899', '#0891B2', '#65A30D',
    '#1D4ED8', '#BE185D', '#047857', '#B45309', '#6D28D9', '#0369A1', '#4338CA', '#DB2777',
  ]

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault()
    if (!name.trim()) return

    const data = {
      name: name.trim(),
      color,
      icon,
      frequency_type: frequencyType,
      frequency_value: frequencyType === 'weekly' ? frequencyValue : 1,
      frequency_days: frequencyType === 'specific_days' ? selectedDays.join(',') : undefined,
    }

    if (isEditing) {
      onSubmit({ ...data, id: habit.id })
    } else {
      onSubmit(data)
    }
  }

  const dayLabels = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun']

  return (
    <form onSubmit={handleSubmit} className="bg-white dark:bg-neutral-900 rounded-xl p-4 border border-neutral-200 dark:border-neutral-800 mb-4">
      <div className="space-y-4">
        {/* Header */}
        <div className="flex items-center justify-between">
          <h3 className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white">
            {isEditing ? 'Edit Habit' : 'New Habit'}
          </h3>
          {isEditing && habit.current_streak > 0 && (
            <span className="text-sm text-neutral-400 dark:text-neutral-500">
              {habit.current_streak} day streak
            </span>
          )}
        </div>

        {/* Name */}
        <div>
          <input
            type="text"
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder="Habit name..."
            className="w-full px-3 py-2 bg-neutral-50 dark:bg-neutral-800 border border-neutral-200 dark:border-neutral-800 rounded-lg focus:ring-2 focus:ring-neutral-900 dark:ring-white focus:border-transparent"
            autoFocus
          />
        </div>

        {/* Frequency Type */}
        <div>
          <label className="block text-sm font-medium text-neutral-700 dark:text-neutral-300 mb-2">
            Frequency
          </label>
          <div className="flex gap-2 flex-wrap">
            {(['daily', 'weekly', 'specific_days'] as const).map((type) => (
              <button
                key={type}
                type="button"
                onClick={() => setFrequencyType(type)}
                className={`px-3 py-1.5 rounded-lg text-sm font-medium transition-colors ${
                  frequencyType === type
                    ? 'bg-neutral-900 dark:bg-white text-white dark:text-black'
                    : 'bg-neutral-100 dark:bg-neutral-800 text-neutral-600 dark:text-neutral-400 hover:bg-neutral-200 dark:hover:bg-neutral-700'
                }`}
              >
                {type === 'daily' ? 'Daily' : type === 'weekly' ? 'X per week' : 'Specific days'}
              </button>
            ))}
          </div>
        </div>

        {/* Weekly frequency value */}
        {frequencyType === 'weekly' && (
          <div>
            <label className="block text-sm font-medium text-neutral-700 dark:text-neutral-300 mb-2">
              Times per week: {frequencyValue}
            </label>
            <input
              type="range"
              min="1"
              max="7"
              value={frequencyValue}
              onChange={(e) => setFrequencyValue(parseInt(e.target.value))}
              className="w-full"
            />
          </div>
        )}

        {/* Specific days selector */}
        {frequencyType === 'specific_days' && (
          <div>
            <label className="block text-sm font-medium text-neutral-700 dark:text-neutral-300 mb-2">
              Select days
            </label>
            <div className="flex gap-1">
              {dayLabels.map((label, idx) => (
                <button
                  key={idx}
                  type="button"
                  onClick={() => {
                    if (selectedDays.includes(idx)) {
                      setSelectedDays(selectedDays.filter(d => d !== idx))
                    } else {
                      setSelectedDays([...selectedDays, idx].sort())
                    }
                  }}
                  className={`w-10 h-10 rounded-lg text-sm font-medium transition-colors ${
                    selectedDays.includes(idx)
                      ? 'bg-neutral-900 dark:bg-white text-white dark:text-black'
                      : 'bg-neutral-100 dark:bg-neutral-800 text-neutral-600 dark:text-neutral-400'
                  }`}
                >
                  {label}
                </button>
              ))}
            </div>
          </div>
        )}

        {/* Color and Icon */}
        <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
          <div>
            <label className="block text-sm font-medium text-neutral-700 dark:text-neutral-300 mb-2">
              Color
            </label>
            <div className="flex gap-1 flex-wrap">
              {colors.map((c) => (
                <button
                  key={c}
                  type="button"
                  onClick={() => setColor(c)}
                  className={`w-8 h-8 rounded-full transition-transform ${
                    color === c ? 'ring-2 ring-offset-2 ring-neutral-400 scale-110' : ''
                  }`}
                  style={{ backgroundColor: c }}
                />
              ))}
            </div>
          </div>
          <div>
            <label className="block text-sm font-medium text-neutral-700 dark:text-neutral-300 mb-2">
              Icon
            </label>
            <IconPicker selected={icon} onSelect={setIcon} />
          </div>
        </div>

        {/* Actions */}
        <div className="flex justify-end gap-2 pt-2">
          <button
            type="button"
            onClick={onCancel}
            className="px-4 py-2 text-neutral-600 dark:text-neutral-400 hover:text-neutral-900 dark:hover:text-neutral-100"
          >
            Cancel
          </button>
          <button
            type="submit"
            disabled={!name.trim()}
            className="px-4 py-2 bg-neutral-900 dark:bg-white text-white rounded-lg hover:opacity-80 disabled:opacity-50 disabled:cursor-not-allowed"
          >
            {isEditing ? 'Save Changes' : 'Create Habit'}
          </button>
        </div>
      </div>
    </form>
  )
}

// Main Page Component
export default function Habits() {
  const [showNewForm, setShowNewForm] = useState(false)
  const [editingHabit, setEditingHabit] = useState<Habit | null>(null)
  const [weeksBack, setWeeksBack] = useState(0)
  const [draggedHabitId, setDraggedHabitId] = useState<number | null>(null)
  const [dragOverHabitId, setDragOverHabitId] = useState<number | null>(null)

  const { data: habits, isLoading: habitsLoading } = useHabits()
  const { data: summary } = useHabitsSummary()
  // No habits and no form open: the empty state stands in for the week grid,
  // the summary and the chart, which would all be blank.
  const empty = !habitsLoading && habits?.length === 0 && !showNewForm

  return (
    <div className="space-y-6">
      {/* Header — the same row Workouts uses: title left, ink pill right,
          items-center, nothing else in it. The strapline went with the
          two-line block that was pushing the button out of alignment. */}
      <div className="flex items-center justify-between gap-3 flex-wrap">
        <h1 className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white">Habits</h1>
        {!showNewForm && !editingHabit && !empty && (
          <button
            onClick={() => setShowNewForm(true)}
            className={ACTION_PILL_CLS}
          >
          New habit
        </button>
        )}
      </div>

      {empty ? (
        <EmptyState
          title="No habits yet"
          body="Each habit gets a row of days to tick off, daily or a number of times a week, with streaks and a long-term trend."
          actions={[{ label: 'New habit', onClick: () => setShowNewForm(true) }]}
        />
      ) : (
      <HabitsContent
        showNewForm={showNewForm}
        setShowNewForm={setShowNewForm}
        editingHabit={editingHabit}
        setEditingHabit={setEditingHabit}
        weeksBack={weeksBack}
        setWeeksBack={setWeeksBack}
        draggedHabitId={draggedHabitId}
        setDraggedHabitId={setDraggedHabitId}
        dragOverHabitId={dragOverHabitId}
        setDragOverHabitId={setDragOverHabitId}
        habits={habits}
        habitsLoading={habitsLoading}
        summary={summary}
      />
      )}
    </div>
  )
}

// Content component (used by both standalone and embedded)
function HabitsContent({
  showNewForm,
  setShowNewForm,
  editingHabit,
  setEditingHabit,
  weeksBack,
  setWeeksBack,
  draggedHabitId,
  setDraggedHabitId,
  dragOverHabitId,
  setDragOverHabitId,
  habits,
  habitsLoading,
  summary,
}: {
  showNewForm: boolean
  setShowNewForm: (v: boolean) => void
  editingHabit: Habit | null
  setEditingHabit: (h: Habit | null) => void
  weeksBack: number
  setWeeksBack: React.Dispatch<React.SetStateAction<number>>
  draggedHabitId: number | null
  setDraggedHabitId: (id: number | null) => void
  dragOverHabitId: number | null
  setDragOverHabitId: (id: number | null) => void
  habits: Habit[] | undefined
  habitsLoading: boolean
  summary: ReturnType<typeof useHabitsSummary>['data']
}) {
  const createHabit = useCreateHabit()
  const updateHabit = useUpdateHabit()
  const toggleCompletion = useToggleCompletion()
  const deleteHabit = useDeleteHabit()
  const reorderHabits = useReorderHabits()

  const weekDates = useMemo(() => getWeekDates(weeksBack), [weeksBack])

  // Calculate date range for completions query
  const dateRange = useMemo(() => {
    if (weekDates.length === 0) return { start: '', end: '' }
    return {
      // Six days before the first one shown, for the rolling 7 (HUD-481).
      start: windowFetchStart(formatDate(weekDates[0])),
      end: formatDate(weekDates[weekDates.length - 1]),
    }
  }, [weekDates])

  // Fetch all completions for the displayed week
  const { data: completionsData } = useAllCompletions(dateRange.start, dateRange.end)

  // Build completion map for a specific habit from the fetched data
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

  const handleCreateHabit = async (habit: HabitCreate) => {
    await createHabit.mutateAsync(habit)
    setShowNewForm(false)
  }

  const handleUpdateHabit = async (data: HabitUpdate & { id: number }) => {
    await updateHabit.mutateAsync(data)
    setEditingHabit(null)
  }

  const handleFormSubmit = async (data: HabitCreate | (HabitUpdate & { id: number })) => {
    if ('id' in data) {
      await handleUpdateHabit(data)
    } else {
      await handleCreateHabit(data)
    }
  }

  const handleToggle = (habitId: number, date: string, completed: boolean) => {
    toggleCompletion.mutate({ habitId, date, completed })
  }

  const handleDelete = async (habitId: number) => {
    if (confirm('Archive this habit?')) {
      await deleteHabit.mutateAsync(habitId)
    }
  }

  const handleEdit = (habit: Habit) => {
    setEditingHabit(habit)
    setShowNewForm(false)
  }

  const handleDragStart = (habitId: number) => {
    setDraggedHabitId(habitId)
  }

  const handleDragOver = (e: React.DragEvent, habitId: number) => {
    e.preventDefault()
    if (draggedHabitId !== habitId) {
      setDragOverHabitId(habitId)
    }
  }

  const handleDragEnd = () => {
    setDraggedHabitId(null)
    setDragOverHabitId(null)
  }

  const handleDrop = (targetHabitId: number) => {
    if (!habits || draggedHabitId === null || draggedHabitId === targetHabitId) {
      return
    }

    const habitIds = habits.map(h => h.id)
    const draggedIndex = habitIds.indexOf(draggedHabitId)
    const targetIndex = habitIds.indexOf(targetHabitId)

    if (draggedIndex === -1 || targetIndex === -1) return

    // Remove dragged item and insert at target position
    const newOrder = [...habitIds]
    newOrder.splice(draggedIndex, 1)
    newOrder.splice(targetIndex, 0, draggedHabitId)

    reorderHabits.mutate(newOrder)
    setDraggedHabitId(null)
    setDragOverHabitId(null)
  }

  const today = new Date()
  const todayStr = formatDate(today)
  const isCurrentWeek = weeksBack === 0

  // Rolling 7-day adherence for the summary card. Uses the exact same fetch
  // window as weeksBack === 0 so TanStack Query deduplicates it on initial load.
  const currentWeekStart = shiftDay(todayStr, -6)
  const { data: currentWeekCompletions } = useAllCompletions(windowFetchStart(currentWeekStart), todayStr)
  const weeklyAdherencePct = useMemo(
    () => windowAdherencePct(habits, currentWeekCompletions, currentWeekStart, todayStr),
    [habits, currentWeekCompletions, currentWeekStart, todayStr],
  )

  return (
    <div>
      {/* The week's grid is the page's main module: one card, one idea —
          the nav, the day labels and the rows are all the same week, and they
          were three loose things floating on the page background. */}
      <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-3 sm:p-4">
        <div className="mb-3 flex items-baseline justify-between gap-3">
          <h2 className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white">
            Habits
          </h2>
          <span className="text-[10px] uppercase tracking-[0.14em] tabular-nums text-neutral-500 dark:text-neutral-400">
            {weekDates.length > 0 && `${formatRangeLabel(weekDates[0])} – ${formatRangeLabel(weekDates[weekDates.length - 1])}`}
          </span>
        </div>

        {/* The dashboard's Daily Health strip, inside the module rather than
            floating above it on the page ground — these four figures are about
            the habits below them, so they belong on the same black surface.
            Always reserve the 4-cell slab while summary loads so the week
            grid below never shifts downward. */}
        {summary ? (
          <MetricSlab className="grid-cols-2 sm:grid-cols-4 mb-3">
            <Metric
              label="Done today"
              value={`${summary.completed_today ?? 0}/${summary.active_habits ?? 0}`}
            />
            <Metric
              label="Avg streak"
              value={(summary.current_streak_average ?? 0).toFixed(1)}
              sub="days"
            />
            <Metric
              label="Streaks"
              value={summary.habits_with_streaks ?? 0}
              sub={`of ${summary.active_habits ?? 0} habits`}
            />
            <Metric
              label="This week"
              value={weeklyAdherencePct != null ? `${weeklyAdherencePct}%` : '--'}
              sub="7-day rate"
            />
          </MetricSlab>
        ) : (
          <MetricSlab className="grid-cols-2 sm:grid-cols-4 mb-3">
            {['Done today', 'Avg streak', 'Streaks', 'This week'].map((label) => (
              <div key={label} className="px-2.5 py-2 sm:px-3.5 sm:py-3 space-y-2" aria-hidden="true">
                <span className="block text-[9px] sm:text-[10px] font-medium uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500">
                  {label}
                </span>
                <SkeletonBlock className="h-6 w-12" />
                <SkeletonBlock className="h-3 w-16" />
              </div>
            ))}
          </MetricSlab>
        )}

      {/* Week Navigation — shares the exact horizontal padding, flex-1 left
          column, 7-day column widths, gap-3, and 52px actions spacer as
          HabitRow so M/T/W/T/F/S/S align pixel-for-pixel with the checkboxes. */}
      <div className="px-2 sm:px-4 flex flex-wrap sm:flex-nowrap items-center gap-x-2 gap-y-2 sm:gap-3 mb-3">
        {/* Week selector */}
        <div className="flex-1 min-w-0 flex items-center gap-1 sm:gap-2">
          <button
            onClick={() => setWeeksBack(w => w + 1)}
            className="p-1.5 sm:p-2 rounded-lg hover:bg-neutral-100 dark:hover:bg-neutral-800 transition-colors"
            aria-label="Previous week"
          >
            <svg className="w-4 h-4 sm:w-5 sm:h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
              <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M15 19l-7-7 7-7" />
            </svg>
          </button>
          <span className="text-xs sm:text-sm font-medium text-neutral-600 dark:text-neutral-400 min-w-[70px] sm:min-w-[100px] text-center">
            {isCurrentWeek ? 'This week' : `${weeksBack}w ago`}
          </span>
          <button
            onClick={() => setWeeksBack(w => Math.max(0, w - 1))}
            disabled={isCurrentWeek}
            className="p-1.5 sm:p-2 rounded-lg hover:bg-neutral-100 dark:hover:bg-neutral-800 transition-colors disabled:opacity-30"
            aria-label="Next week"
          >
            <svg className="w-4 h-4 sm:w-5 sm:h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
              <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M9 5l7 7-7 7" />
            </svg>
          </button>
        </div>

        {/* Day labels - aligned with checkboxes */}
        <div className="basis-full sm:basis-auto grid grid-cols-7 gap-1 sm:flex sm:gap-1 flex-shrink-0">
          {weekDates.map((date) => {
            const isToday = formatDate(date) === todayStr
            return (
              <div
                key={formatDate(date)}
                className={`w-full h-6 sm:w-8 sm:h-8 rounded-md sm:rounded-lg flex items-center justify-center text-[10px] sm:text-xs font-medium ${
                  isToday
                    ? 'bg-neutral-900 dark:bg-white text-white dark:text-black'
                    : 'text-neutral-500 dark:text-neutral-400'
                }`}
              >
                {formatDayLabel(date)}
              </div>
            )
          })}
        </div>

        {/* Spacer for actions column (matches HabitRow's sm:w-[52px]) */}
        <div className="hidden sm:block w-[52px] flex-shrink-0" aria-hidden="true" />
      </div>

      {/* New Habit Form — at the top now, under the button that opens it */}
      {showNewForm && !editingHabit && (
        <div className="mb-4">
          <HabitForm
            onSubmit={handleFormSubmit}
            onCancel={() => setShowNewForm(false)}
          />
        </div>
      )}

      {/* Edit Habit Form - shown inline at top when editing */}
      {editingHabit && (
        <HabitForm
          habit={editingHabit}
          onSubmit={handleFormSubmit}
          onCancel={() => setEditingHabit(null)}
        />
      )}

      {/* Habits List */}
      <div className="overflow-hidden border-t border-neutral-200 dark:border-neutral-800">
        {habitsLoading ? (
          <div className="p-8 text-center text-neutral-500">Loading habits...</div>
        ) : habits && habits.length > 0 ? (
          <div className="divide-y divide-neutral-100 dark:divide-neutral-800">
            {habits.map((habit) => (
              <div key={habit.id} className="px-2 sm:px-4">
                <HabitRow
                  habit={habit}
                  today={todayStr}
                  dates={weekDates}
                  completions={getCompletionsMap(habit)}
                  counts={completionsData?.[habit.id]}
                  onToggle={(date, completed) => handleToggle(habit.id, date, completed)}
                  onEdit={() => handleEdit(habit)}
                  onDelete={() => handleDelete(habit.id)}
                  onDragStart={() => handleDragStart(habit.id)}
                  onDragOver={(e) => handleDragOver(e, habit.id)}
                  onDragEnd={handleDragEnd}
                  onDrop={() => handleDrop(habit.id)}
                  isDragging={draggedHabitId === habit.id}
                  isDragOver={dragOverHabitId === habit.id}
                />
              </div>
            ))}
          </div>
        ) : !showNewForm ? (
          <div className="p-8 text-center text-neutral-500 dark:text-neutral-400">
            <p className="mb-2">No habits yet</p>
            <p className="text-sm">Create your first habit to start tracking!</p>
          </div>
        ) : null}
      </div>
      </div>

      {/* Long-term habit adherence (#66) */}
      <HabitAdherenceGraph />
    </div>
  )
}

const HabitAdherenceChart = memo(function HabitAdherenceChart({
  weekly,
}: {
  weekly: WeeklyAdherencePoint[]
}) {
  const { ink, track, axisStroke, cursorFill } = usePanelChrome()

  if (weekly.length < 2) return null
  const avgPct = Math.round(weekly.reduce((s, w) => s + w.pct, 0) / weekly.length)

  // One series, so ink (THEME colour policy 2), in the panels' Band header.
  return (
    <div className="mt-6 cv-auto-chart bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-4 sm:p-5">
      <Band
        title="Habit adherence over time"
        height="h-48"
        meta={`avg ${avgPct}% · weekly`}
      >
        <ResponsiveContainer width="100%" height="100%">
          <BarChart data={weekly} margin={{ top: 5, right: 10, left: 0, bottom: 0 }}>
            {longAxis(axisStroke, weekly.map((w) => w.date))}
            <YAxis
              domain={[0, 100]}
              ticks={[0, 50, 100]}
              tickFormatter={(v: number) => `${v}%`}
              tick={{ fontSize: 10 }}
              stroke={axisStroke}
              tickLine={false}
              axisLine={false}
              width={36}
            />
            <Tooltip
              cursor={{ fill: cursorFill }}
              content={
                <PanelTooltip
                  heading={weekOf}
                  rows={(d: { pct: number; done: number; expected: number }) => (
                    <div className="tabular-nums">
                      {d.pct}% ({d.done}/{d.expected})
                    </div>
                  )}
                />
              }
            />
            <Bar
              dataKey="pct"
              fill={ink}
              radius={[2, 2, 0, 0]}
              maxBarSize={14}
              background={{ fill: track }}
              isAnimationActive={false}
            />
          </BarChart>
        </ResponsiveContainer>
      </Band>
    </div>
  )
})

// Weekly habit adherence percentage across habits active in each week, from the
// beginning of available history — a long-term adherence trend (#66).
const HabitAdherenceGraph = memo(function HabitAdherenceGraph() {
  const start = useMemo(() => {
    const d = new Date()
    d.setDate(d.getDate() - 730)   // up to ~2 years of history
    return localDay(d)
  }, [])
  // Where he is, not where UTC is. The server resolves habit windows against
  // the location-derived day, so a client sending the UTC date would tick off
  // tomorrow's box for a few hours every evening west of Greenwich.
  const { data: todayInfo } = useToday()
  const today = todayInfo?.date ?? localDay()
  const { data: completions } = useAllCompletions(start, today)
  // Defer chart recomputation during optimistic habit taps so the 2-year
  // Recharts SVG never blocks the checkbox paint frame on mobile.
  const deferredCompletions = useDeferredValue(completions)
  // Include archived habits so historical weeks divide by the habits that were
  // actually active then, rather than only today's active list.
  const { data: allHabits } = useHabits(true)

  const weekly = useMemo(
    () => weeklyAdherenceSeries(allHabits, deferredCompletions, today),
    [allHabits, deferredCompletions, today],
  )

  return <HabitAdherenceChart weekly={weekly} />
})
