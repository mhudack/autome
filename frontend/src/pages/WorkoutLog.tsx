import { useEffect, useRef } from 'react'
import { useNavigate, useParams } from 'react-router-dom'
import { useActiveWorkout, useStartWorkout } from '../hooks/useWorkoutLog'
import { WorkoutLogger } from '../components/WorkoutLogger'
import { LoadingSpinner } from '../components/common/LoadingSpinner'

export function WorkoutLog() {
  const navigate = useNavigate()
  const { id } = useParams<{ id?: string }>()
  const editingId = id ? parseInt(id, 10) : undefined
  const isEditing = editingId !== undefined && !Number.isNaN(editingId)

  const { data: activeWorkout, isLoading } = useActiveWorkout()
  const startWorkout = useStartWorkout()
  const autoStartAttempted = useRef(false)

  // Auto-start a workout only when there's no :id in the URL and no
  // active session yet (the normal "start a new workout" flow). When
  // editing a specific past workout we never auto-start.
  useEffect(() => {
    if (isEditing) return
    if (autoStartAttempted.current) return
    if (activeWorkout) {
      autoStartAttempted.current = true
      return
    }
    if (!isLoading && !activeWorkout && !startWorkout.isPending) {
      autoStartAttempted.current = true
      startWorkout.mutate({ name: 'Workout' })
    }
  }, [isEditing, isLoading, activeWorkout, startWorkout])

  if (!isEditing && (isLoading || startWorkout.isPending)) {
    return (
      <div className="flex flex-col items-center justify-center py-20">
        <LoadingSpinner size="lg" />
        <p className="mt-4 text-neutral-500 dark:text-neutral-400">
          {startWorkout.isPending ? 'Starting workout...' : 'Loading...'}
        </p>
      </div>
    )
  }

  return (
    <div className="space-y-6">
      {/* Header with back button */}
      <div className="flex items-center gap-4">
        <button
          onClick={() => navigate('/workouts')}
          className="p-2 text-neutral-400 hover:text-neutral-600 dark:hover:text-neutral-300 hover:bg-neutral-100 dark:hover:bg-neutral-700 rounded-lg transition-colors"
        >
          <svg className="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
            <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M15 19l-7-7 7-7" />
          </svg>
        </button>
        <div>
          <h1 className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white">{isEditing ? 'Edit workout' : 'Workout'}</h1>
          <p className="text-neutral-600 dark:text-neutral-400">
            {isEditing
              ? 'Adjust exercises, sets, and start/end time'
              : 'Log your exercises and track progress'}
          </p>
        </div>
      </div>

      {/* Workout Logger */}
      <WorkoutLogger workoutId={editingId} onComplete={() => navigate('/workouts')} />
    </div>
  )
}
