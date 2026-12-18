import { useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import { isForeignZone, zoneAbbreviation, formatDay } from '../lib/datetime'
import { useStrongWorkoutDetail, useOuraWorkoutDetail, useManualWorkoutDetail } from '../hooks/useWorkouts'
import { useWorkoutVideos, type WorkoutVideo } from '../hooks/useWorkoutVideos'
import { LoadingSpinner } from './common/LoadingSpinner'
import { ModalDialog } from './common/ModalDialog'
import { WorkoutNote } from './WorkoutNote'
import { VideoThumbChip, VideoUploadTrigger } from './workouts/WorkoutVideoControls'
import { WorkoutVideoPlayerModal, type SetOption } from './workouts/WorkoutVideoPlayerModal'
import { PelotonWorkoutDetailSheet } from './workouts/PelotonDetailSheet'
import { useUnits } from '../hooks/useUnits'
import { formatDistanceLong, formatLift, formatVolume as formatVolumeIn, type LiftingUnit } from '../lib/units'

// Activity type display names
const ACTIVITY_NAMES: Record<string, string> = {
  walking: 'Walking',
  cycling: 'Cycling',
  strengthTraining: 'Strength Training',
  strength_training: 'Strength Training',
  swimming: 'Swimming',
  running: 'Running',
  hiking: 'Hiking',
  yoga: 'Yoga',
  HIIT: 'HIIT',
  houseWork: 'House Work',
  yardwork: 'Yard Work',
  tennis: 'Tennis',
  baseball: 'Baseball',
  other: 'Other',
  fitnessClass: 'Fitness Class',
  kettlebell: 'Kettlebell',
  pilates: 'Pilates',
  cardiovascularExercise: 'Cardio',
  pickleball: 'Pickleball',
  martialArts: 'Martial Arts',
  rowing: 'Rowing',
  stretching: 'Stretching',
  meditation: 'Meditation',
  cardio: 'Cardio',
  boxing: 'Boxing',
}

function formatDuration(seconds: number | null): string {
  if (!seconds) return '--'
  const mins = Math.floor(seconds / 60)
  if (mins < 60) return `${mins}m`
  const hours = Math.floor(mins / 60)
  const remainingMins = mins % 60
  return `${hours}h ${remainingMins}m`
}

function formatVolume(kg: number | null, lu: LiftingUnit): string {
  if (!kg) return '--'
  return formatVolumeIn(kg, lu)
}

function formatDate(dateStr: string, tz?: string | null): string {
  // `tz` goes in the third argument, not merged into the options. A calendar
  // day has no zone, and formatDay drops it for a bare YYYY-MM-DD — spread
  // into the options it would slip past that and shift the date again.
  return formatDay(dateStr, {
    weekday: 'short',
    day: 'numeric',
    month: 'short',
    year: 'numeric',
  }, tz)
}

/** `tz` is the IANA zone the session was performed in. With one, the value
 *  is an absolute instant and gets rendered where it happened — so a workout
 *  done in New York still reads 07:00 after you fly home. Without one it's a
 *  naive wall-clock string from an imported source, shown verbatim. */
function formatTime(timeStr: string | null | undefined, tz?: string | null): string {
  if (!timeStr) return '--'
  try {
    return new Date(timeStr).toLocaleTimeString('en-US', {
      hour: '2-digit',
      minute: '2-digit',
      ...(tz ? { timeZone: tz } : {}),
    })
  } catch {
    return timeStr.split('T')[1]?.slice(0, 5) || '--'
  }
}

function getActivityName(activity: string | null): string {
  if (!activity) return 'Workout'
  return ACTIVITY_NAMES[activity] || activity.replace(/([A-Z])/g, ' $1').trim()
}

function StatCard({ label, value, subValue }: { label: string; value: string | number; subValue?: string }) {
  return (
    <div className="bg-neutral-50 dark:bg-neutral-700 rounded-lg p-2 sm:p-3">
      <div className="text-xs text-neutral-500 dark:text-neutral-400">{label}</div>
      <div className="text-base sm:text-lg font-semibold text-neutral-900 dark:text-white">{value}</div>
      {subValue && <div className="text-xs text-neutral-500 dark:text-neutral-400">{subValue}</div>}
    </div>
  )
}

function SourceBadge({ source, app }: {
  source: 'strong' | 'oura' | 'manual' | 'healthkit' | 'peloton'
  /** The app that recorded it, for an import. "Apple Health" alone is where
   *  it arrived from, not what did the recording. */
  app?: string | null
}) {
  const styles = {
    strong: 'border border-neutral-200 dark:border-neutral-800 text-neutral-600 dark:text-neutral-400',
    oura: 'border border-neutral-200 dark:border-neutral-800 text-neutral-600 dark:text-neutral-400',
    manual: 'border border-neutral-200 dark:border-neutral-800 text-neutral-600 dark:text-neutral-400',
    healthkit: 'border border-neutral-200 dark:border-neutral-800 text-neutral-600 dark:text-neutral-400',
    peloton: 'border border-neutral-200 dark:border-neutral-800 text-neutral-600 dark:text-neutral-400',
  }
  const labels = { strong: 'Strong', oura: 'Oura', manual: 'Manual', healthkit: 'Apple Health', peloton: 'Peloton' }
  return (
    <span className={`inline-flex items-center px-1.5 py-0.5 rounded text-xs font-medium ${styles[source]}`}>
      {/* Named by whoever actually recorded it where we know — "Peloton" says
          more than "Apple Health", which is only how it got here. */}
      {source === 'healthkit' && app ? app : labels[source]}
    </span>
  )
}

export function StrongWorkoutDetailSheet({
  workoutId,
  onClose,
}: {
  workoutId: number
  onClose: () => void
}) {
  const { data, isLoading } = useStrongWorkoutDetail(workoutId)
  const lu = useUnits().lifting

  if (isLoading) {
    return (
      <ModalDialog onClose={onClose} ariaLabel="Loading workout">
        <div className="bg-white dark:bg-black rounded-lg p-8">
          <LoadingSpinner size="lg" />
        </div>
      </ModalDialog>
    )
  }

  if (!data) return null

  const { workout, exercises } = data

  return (
    <ModalDialog onClose={onClose} ariaLabel={workout.name || 'Workout'} className="w-[calc(100%-1rem)] sm:w-[calc(100%-2rem)] max-w-2xl">
      <div className="bg-white dark:bg-black rounded-lg w-full max-h-[90vh] overflow-hidden flex flex-col">
        {/* Header */}
        <div className="p-3 sm:p-4 border-b border-neutral-200 dark:border-neutral-800 flex items-start justify-between">
          <div className="min-w-0 flex-1">
            <div className="flex items-center gap-2 flex-wrap">
              <h2 className="text-base sm:text-lg font-semibold text-neutral-900 dark:text-white truncate">{workout.name || 'Workout'}</h2>
              <SourceBadge source="strong" />
            </div>
            <div className="text-sm text-neutral-500 dark:text-neutral-400">
              {formatDate(workout.date)}{workout.start_time ? <> at {formatTime(workout.start_time)}</> : null}
            </div>
          </div>
          <button
            onClick={onClose}
            className="text-neutral-400 hover:text-neutral-600 dark:hover:text-neutral-300 text-2xl leading-none ml-2"
          >
            &times;
          </button>
        </div>

        {/* Stats */}
        <div className="p-3 sm:p-4 border-b border-neutral-200 dark:border-neutral-800 grid grid-cols-2 sm:grid-cols-5 gap-2 sm:gap-3">
          <StatCard label="Duration" value={formatDuration(workout.duration_seconds)} />
          <StatCard label="Exercises" value={workout.exercise_count || 0} />
          <StatCard label="Sets" value={workout.set_count || 0} />
          <StatCard label="Volume" value={formatVolume(workout.total_volume, lu)} />
          <StatCard label="Calories" value={workout.calories ? `${workout.calories} kcal` : '--'} />
        </div>

        {/* Session note. Archive sessions live in manual_workouts since the
            merge, so this is the same field and the same editor. */}
        <div className="px-3 sm:px-4 py-3 border-b border-neutral-200 dark:border-neutral-800">
          <WorkoutNote workoutId={workout.id} initial={workout.notes ?? ''} />
        </div>

        {/* Exercises */}
        <div className="flex-1 overflow-y-auto p-3 sm:p-4 space-y-3 sm:space-y-4">
          {exercises.map((exercise) => (
            <div key={exercise.name} className="border border-neutral-200 dark:border-neutral-800 rounded-lg overflow-hidden">
              <div className="bg-neutral-50 dark:bg-neutral-700 px-3 py-2 flex items-center justify-between">
                {/* Into the exercise's own history. Every exercise name in
                    the app is a link to it; this sheet was the one place a
                    lift's name was inert. */}
                <Link
                  to={`/workouts/exercise/${encodeURIComponent(exercise.name)}`}
                  className="font-medium text-neutral-900 dark:text-white text-sm sm:text-base truncate underline decoration-dotted underline-offset-2 hover:decoration-solid"
                >
                  {exercise.name}
                </Link>
                <span className="text-xs sm:text-sm text-neutral-500 dark:text-neutral-400 flex-shrink-0 ml-2">
                  {exercise.sets.length} sets &middot; {formatVolume(exercise.total_volume, lu)}
                </span>
              </div>
              {exercise.notes && (
                <p className="prose-body !max-w-none px-3 py-2 text-[13px] text-neutral-600 dark:text-neutral-400 whitespace-pre-wrap border-t border-neutral-200 dark:border-neutral-800">
                  {exercise.notes}
                </p>
              )}
              <div className="overflow-x-auto">
                <table className="w-full text-sm">
                  <thead className="bg-neutral-50 dark:bg-neutral-700 border-t border-neutral-200 dark:border-neutral-600">
                    <tr>
                      <th className="text-left px-3 py-1.5 text-xs font-medium text-neutral-500 dark:text-neutral-400">Set</th>
                      <th className="text-right px-3 py-1.5 text-xs font-medium text-neutral-500 dark:text-neutral-400">Weight</th>
                      <th className="text-right px-3 py-1.5 text-xs font-medium text-neutral-500 dark:text-neutral-400">Reps</th>
                      {exercise.sets.some(s => s.rpe) && (
                        <th className="text-right px-3 py-1.5 text-xs font-medium text-neutral-500 dark:text-neutral-400">RPE</th>
                      )}
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-neutral-100 dark:divide-neutral-700">
                    {exercise.sets.map((set) => (
                      <tr key={set.id} className={set.set_order === 'W' ? 'bg-yellow-50 dark:bg-yellow-900/20' : ''}>
                        <td className="px-3 py-1.5 text-neutral-600 dark:text-neutral-400">
                          {set.set_order === 'W' ? 'Warmup' : set.set_order}
                        </td>
                        <td className="px-3 py-1.5 text-right font-medium text-neutral-900 dark:text-white">
                          {set.weight_kg ? formatLift(set.weight_kg, lu) : '--'}
                        </td>
                        <td className="px-3 py-1.5 text-right text-neutral-900 dark:text-white">
                          {set.reps ?? '--'}
                        </td>
                        {exercise.sets.some(s => s.rpe) && (
                          <td className="px-3 py-1.5 text-right text-neutral-600 dark:text-neutral-400">
                            {set.rpe ?? '--'}
                          </td>
                        )}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          ))}
        </div>
      </div>
    </ModalDialog>
  )
}

export function OuraWorkoutDetailSheet({
  workoutId,
  onClose,
}: {
  workoutId: string
  onClose: () => void
}) {
  const { data, isLoading } = useOuraWorkoutDetail(workoutId)
  const du = useUnits().distance

  if (isLoading) {
    return (
      <ModalDialog onClose={onClose} ariaLabel="Loading workout">
        <div className="bg-white dark:bg-black rounded-lg p-8">
          <LoadingSpinner size="lg" />
        </div>
      </ModalDialog>
    )
  }

  if (!data) return null

  const { workout } = data

  return (
    <ModalDialog onClose={onClose} ariaLabel={getActivityName(workout.activity_type)} className="w-[calc(100%-1rem)] sm:w-[calc(100%-2rem)] max-w-md">
      <div className="bg-white dark:bg-black rounded-lg w-full overflow-hidden">
        {/* Header */}
        <div className="p-3 sm:p-4 border-b border-neutral-200 dark:border-neutral-800 flex items-start justify-between">
          <div>
            <div className="flex items-center gap-2 flex-wrap">
              <h2 className="text-base sm:text-lg font-semibold text-neutral-900 dark:text-white">
                {getActivityName(workout.activity_type)}
              </h2>
              <SourceBadge source="oura" />
            </div>
            <div className="text-sm text-neutral-500 dark:text-neutral-400">
              {formatDate(workout.date)}{workout.start_time ? <> at {formatTime(workout.start_time)}</> : null}
            </div>
          </div>
          <button
            onClick={onClose}
            className="text-neutral-400 hover:text-neutral-600 dark:hover:text-neutral-300 text-2xl leading-none ml-2"
          >
            &times;
          </button>
        </div>

        {/* Stats */}
        <div className="p-3 sm:p-4 grid grid-cols-2 gap-2 sm:gap-3">
          <StatCard label="Duration" value={formatDuration(workout.duration_seconds)} />
          <StatCard label="Calories" value={workout.calories ? `${Math.round(workout.calories)} kcal` : '--'} />
          {workout.distance && (
            <StatCard label="Distance" value={formatDistanceLong(workout.distance, du)} />
          )}
          {workout.intensity && (
            <StatCard label="Intensity" value={workout.intensity.charAt(0).toUpperCase() + workout.intensity.slice(1)} />
          )}
          {workout.average_heart_rate && (
            <StatCard label="Avg Heart Rate" value={`${Math.round(workout.average_heart_rate)} bpm`} />
          )}
          {workout.max_heart_rate && (
            <StatCard label="Max Heart Rate" value={`${workout.max_heart_rate} bpm`} />
          )}
        </div>
        {data.matched_peloton && (
          <div className="px-3 sm:px-4 pb-4">
            <Link
              to={`/workouts/peloton/${encodeURIComponent(data.matched_peloton.peloton_workout_id)}`}
              onClick={onClose}
              className="block rounded-xl border border-neutral-200 dark:border-neutral-800 px-3 py-2.5 hover:border-neutral-900 dark:hover:border-white transition-colors"
            >
              <div className="text-[10px] font-semibold uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
                Matched Peloton class
              </div>
              <div className="mt-0.5 text-sm font-medium text-neutral-900 dark:text-white truncate">
                {data.matched_peloton.title}
                {data.matched_peloton.instructor_name ? ` · ${data.matched_peloton.instructor_name}` : ''}
              </div>
              <div className="mt-0.5 text-xs tabular-nums text-neutral-500 dark:text-neutral-400">
                {[
                  data.matched_peloton.total_work_kj != null ? `${Math.round(data.matched_peloton.total_work_kj)} kJ` : null,
                  data.matched_peloton.avg_output_watts != null ? `${Math.round(data.matched_peloton.avg_output_watts)} W avg` : null,
                  data.matched_peloton.avg_cadence != null ? `${Math.round(data.matched_peloton.avg_cadence)} rpm` : null,
                ]
                  .filter(Boolean)
                  .join(' · ')}
              </div>
            </Link>
          </div>
        )}
      </div>
    </ModalDialog>
  )
}

export function ManualWorkoutDetailSheet({
  workoutId,
  onClose,
}: {
  workoutId: number
  onClose: () => void
}) {
  const { data, isLoading } = useManualWorkoutDetail(workoutId)
  const { data: videoData } = useWorkoutVideos(workoutId)
  const [playingVideo, setPlayingVideo] = useState<WorkoutVideo | null>(null)
  const lu = useUnits().lifting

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
    if (!playingVideo || !data?.sets) return []
    const target = playingVideo.exercise_name.toLowerCase()
    const matching = data.sets.filter((s) => s.exercise_name.toLowerCase() === target)
    return matching.map((s, idx) => {
      const parts = [s.set_type === 'warmup' ? 'Warmup' : `Set ${idx + 1}`]
      if (s.weight_kg != null && s.reps != null) parts.push(`${formatLift(s.weight_kg, lu)} × ${s.reps}`)
      else if (s.reps != null) parts.push(`${s.reps} reps`)
      return { id: s.id, label: parts.join(' · ') }
    })
  }, [playingVideo, data?.sets, lu])

  // Group sets by exercise and determine warmup status
  const exerciseGroups = useMemo(() => {
    if (!data?.sets) return { warmup: [], working: [] }

    const groups: Record<string, { sets: typeof data.sets; isWarmupExercise: boolean }> = {}
    data.sets.forEach((set) => {
      if (!groups[set.exercise_name]) {
        groups[set.exercise_name] = { sets: [], isWarmupExercise: set.is_warmup_exercise }
      }
      groups[set.exercise_name].sets.push(set)
      if (set.is_warmup_exercise) {
        groups[set.exercise_name].isWarmupExercise = true
      }
    })

    const warmup = Object.entries(groups).filter(([_, g]) => g.isWarmupExercise)
    const working = Object.entries(groups).filter(([_, g]) => !g.isWarmupExercise)

    return { warmup, working }
  }, [data?.sets])

  if (isLoading) {
    return (
      <ModalDialog onClose={onClose} ariaLabel="Loading workout">
        <div className="bg-white dark:bg-black rounded-lg p-8">
          <LoadingSpinner size="lg" />
        </div>
      </ModalDialog>
    )
  }

  if (!data) return null

  const videosConfigured = videoData?.configured === true

  return (
    <>
    <ModalDialog onClose={onClose} ariaLabel={data.name || 'Workout'} className="w-[calc(100%-1rem)] sm:w-[calc(100%-2rem)] max-w-2xl">
      <div className="bg-white dark:bg-black rounded-lg w-full max-h-[90vh] overflow-hidden flex flex-col">
        {/* Header */}
        <div className="p-3 sm:p-4 border-b border-neutral-200 dark:border-neutral-800 flex items-start justify-between">
          <div className="min-w-0 flex-1">
            <div className="flex items-center gap-2 flex-wrap">
              <h2 className="text-base sm:text-lg font-semibold text-neutral-900 dark:text-white truncate">{data.name || 'Workout'}</h2>
              <SourceBadge source={data.source === 'healthkit' ? 'healthkit' : 'manual'} app={data.source_app} />
            </div>
            <div className="text-sm text-neutral-500 dark:text-neutral-400">
              {data.auto_closed && <span className="mr-2">Auto-finished</span>}
              {data.start_time ? (
                <>{formatDate(data.start_time, data.timezone)} at {formatTime(data.start_time, data.timezone)}</>
              ) : (data.plan_date ? `Planned ${formatDate(data.plan_date)}` : null)}
              {data.start_time && isForeignZone(data.timezone) && (
                <span className="ml-1 opacity-70" title={data.timezone ?? undefined}>
                  {zoneAbbreviation(data.start_time, data.timezone)}
                </span>
              )}
            </div>
          </div>
          <div className="flex items-center gap-1 ml-2">
            <Link
              to={`/workouts/log/${workoutId}`}
              onClick={onClose}
              className="px-2.5 py-1 text-[11px] uppercase tracking-[0.12em] font-medium text-neutral-700 dark:text-neutral-300 border border-neutral-200 dark:border-neutral-800 hover:border-neutral-900 dark:hover:border-white rounded-full transition-colors"
            >
              Edit
            </Link>
            <button
              onClick={onClose}
              className="text-neutral-400 hover:text-neutral-600 dark:hover:text-neutral-300 text-2xl leading-none"
            >
              &times;
            </button>
          </div>
        </div>

        {/* Stats */}
        {/* Exercises / Sets / Volume are strength questions. A bike ride has
            none of them, and three cards reading 0 look like missing data
            rather than an inapplicable one. */}
        {data.set_count || data.exercise_count ? (
          <div className="p-3 sm:p-4 border-b border-neutral-200 dark:border-neutral-800 grid grid-cols-2 sm:grid-cols-5 gap-2 sm:gap-3">
            <StatCard label="Duration" value={formatDuration(data.duration_seconds)} />
            <StatCard label="Exercises" value={data.exercise_count || 0} />
            <StatCard label="Sets" value={data.set_count || 0} />
            <StatCard label="Volume" value={formatVolume(data.total_volume, lu)} />
            <StatCard label="Calories" value={data.calories ? `${data.calories} kcal` : '--'} />
          </div>
        ) : (
          <div className="p-3 sm:p-4 border-b border-neutral-200 dark:border-neutral-800 grid grid-cols-2 sm:grid-cols-4 gap-2 sm:gap-3">
            <StatCard label="Duration" value={formatDuration(data.duration_seconds)} />
            <StatCard label="Calories" value={data.calories ? `${data.calories} kcal` : '--'} />
            {/* The half of a ride worth having. 275 kcal over 30 minutes says
                almost nothing; 148 average and 171 peak says what it was. */}
            <StatCard
              label="Avg HR"
              value={data.average_heart_rate ? `${data.average_heart_rate} bpm` : '--'}
              subValue={data.max_heart_rate ? `max ${data.max_heart_rate}` : undefined}
            />
            <StatCard label="Activity" value={getActivityName(data.activity_type ?? null)} />
          </div>
        )}

        {/* Session note. The endpoint has returned this all along. */}
        <div className="px-3 sm:px-4 py-3 border-b border-neutral-200 dark:border-neutral-800">
          <WorkoutNote workoutId={workoutId} initial={data.notes ?? ''} />
        </div>

        {/* Exercises */}
        <div className="flex-1 overflow-y-auto p-3 sm:p-4 space-y-3 sm:space-y-4">
          {/* Warmup Exercises */}
          {exerciseGroups.warmup.length > 0 && (
            <>
              <div className="flex items-center gap-2">
                <div className="h-px flex-1 bg-yellow-300 dark:bg-yellow-700" />
                <span className="text-xs font-semibold text-yellow-600 dark:text-yellow-400 uppercase tracking-wider">
                  Warmup
                </span>
                <div className="h-px flex-1 bg-yellow-300 dark:bg-yellow-700" />
              </div>
              {exerciseGroups.warmup.map(([name, group]) => (
                <ManualExerciseDetail
                  key={name}
                  workoutId={workoutId}
                  name={name}
                  sets={group.sets}
                  isWarmup={true}
                  notes={data.exercise_notes?.[name]}
                  videosBySet={videosBySet}
                  exerciseVideos={exerciseVideosMap.get(name.toLowerCase()) ?? []}
                  videosConfigured={videosConfigured}
                  onOpenVideo={setPlayingVideo}
                />
              ))}
            </>
          )}

          {/* Working Exercises */}
          {exerciseGroups.working.length > 0 && (
            <>
              {exerciseGroups.warmup.length > 0 && (
                <div className="flex items-center gap-2">
                  <div className="h-px flex-1 bg-neutral-300 dark:bg-neutral-600" />
                  <span className="text-xs font-semibold text-neutral-500 dark:text-neutral-400 uppercase tracking-wider">
                    Working Exercises
                  </span>
                  <div className="h-px flex-1 bg-neutral-300 dark:bg-neutral-600" />
                </div>
              )}
              {exerciseGroups.working.map(([name, group]) => (
                <ManualExerciseDetail
                  key={name}
                  workoutId={workoutId}
                  name={name}
                  sets={group.sets}
                  isWarmup={false}
                  notes={data.exercise_notes?.[name]}
                  videosBySet={videosBySet}
                  exerciseVideos={exerciseVideosMap.get(name.toLowerCase()) ?? []}
                  videosConfigured={videosConfigured}
                  onOpenVideo={setPlayingVideo}
                />
              ))}
            </>
          )}
        </div>
      </div>
    </ModalDialog>
    <WorkoutVideoPlayerModal
      video={playingVideo}
      setOptions={playingSetOptions}
      onClose={() => setPlayingVideo(null)}
      onUpdated={(updated) => setPlayingVideo(updated)}
    />
    </>
  )
}

function ManualExerciseDetail({
  workoutId,
  name,
  sets,
  isWarmup,
  notes,
  videosBySet,
  exerciseVideos,
  videosConfigured,
  onOpenVideo,
}: {
  workoutId: number
  name: string
  sets: Array<{
    id: number
    set_order: number
    set_type: string
    weight_kg: number | null
    reps: number | null
    rpe: number | null
    is_warmup_exercise: boolean
    notes?: string | null
  }>
  isWarmup: boolean
  notes?: string | null
  videosBySet: Map<number, WorkoutVideo[]>
  exerciseVideos: WorkoutVideo[]
  videosConfigured: boolean
  onOpenVideo: (video: WorkoutVideo) => void
}) {
  const lu = useUnits().lifting
  const [videoError, setVideoError] = useState<string | null>(null)
  const workingSets = sets.filter((s) => s.set_type !== 'warmup')
  const totalVolume = workingSets.reduce((sum, s) => sum + (s.weight_kg || 0) * (s.reps || 0), 0)
  const hasRpe = sets.some((s) => s.rpe)
  const colSpan = (hasRpe ? 4 : 3) + (videosConfigured ? 1 : 0)

  return (
    <div className={`border rounded-lg overflow-hidden ${
      isWarmup
        ? 'border-yellow-400 dark:border-yellow-600'
        : 'border-neutral-200 dark:border-neutral-800'
    }`}>
      <div className={`px-3 py-2 flex items-center justify-between gap-2 ${
        isWarmup
          ? 'bg-yellow-50 dark:bg-yellow-900/30'
          : 'bg-neutral-50 dark:bg-neutral-700'
      }`}>
        <div className="flex items-center gap-2 min-w-0">
          <Link
            to={`/workouts/exercise/${encodeURIComponent(name)}`}
            className="font-medium text-neutral-900 dark:text-white text-sm sm:text-base truncate underline decoration-dotted underline-offset-2 hover:decoration-solid"
          >
            {name}
          </Link>
          {isWarmup && (
            <span className="px-1.5 py-0.5 text-xs font-medium rounded bg-yellow-200 dark:bg-yellow-700 text-yellow-800 dark:text-yellow-200">
              WARMUP
            </span>
          )}
        </div>
        <div className="flex items-center gap-2.5 flex-shrink-0">
          {videosConfigured && (
            <VideoUploadTrigger
              workoutId={workoutId}
              setId={null}
              exerciseName={name}
              variant="text"
              label="+ Video"
              onError={setVideoError}
            />
          )}
          {!isWarmup && (
            <span className="text-xs sm:text-sm text-neutral-500 dark:text-neutral-400">
              {workingSets.length} sets &middot; {formatVolume(totalVolume, lu)}
            </span>
          )}
        </div>
      </div>
      {notes && (
        <p className="prose-body !max-w-none px-3 py-2 text-[13px] text-neutral-600 dark:text-neutral-400 whitespace-pre-wrap border-t border-neutral-200 dark:border-neutral-800">
          {notes}
        </p>
      )}
      {(exerciseVideos.length > 0 || videoError) && (
        <div className="px-3 py-2 border-t border-neutral-100 dark:border-neutral-800 space-y-1">
          {exerciseVideos.length > 0 && (
            <div className="flex items-center gap-1.5 flex-wrap">
              {exerciseVideos.map((v) => (
                <VideoThumbChip key={v.id} video={v} onOpen={onOpenVideo} />
              ))}
            </div>
          )}
          {videoError && (
            <p className="text-[11px] text-red-600 dark:text-red-400">{videoError}</p>
          )}
        </div>
      )}
      <div className="overflow-x-auto">
        <table className="w-full text-sm">
          <thead className={`border-t ${
            isWarmup
              ? 'bg-yellow-50 dark:bg-yellow-900/20 border-yellow-200 dark:border-yellow-700'
              : 'bg-neutral-50 dark:bg-neutral-700 border-neutral-200 dark:border-neutral-600'
          }`}>
            <tr>
              <th className="text-left px-3 py-1.5 text-xs font-medium text-neutral-500 dark:text-neutral-400">Set</th>
              <th className="text-right px-3 py-1.5 text-xs font-medium text-neutral-500 dark:text-neutral-400">Weight</th>
              <th className="text-right px-3 py-1.5 text-xs font-medium text-neutral-500 dark:text-neutral-400">Reps</th>
              {hasRpe && (
                <th className="text-right px-3 py-1.5 text-xs font-medium text-neutral-500 dark:text-neutral-400">RPE</th>
              )}
              {videosConfigured && (
                <th className="text-right px-2 py-1.5 text-xs font-medium text-neutral-500 dark:text-neutral-400 w-10">
                  <span className="sr-only">Video</span>
                </th>
              )}
            </tr>
          </thead>
          <tbody className="divide-y divide-neutral-100 dark:divide-neutral-700">
            {sets.map((set, idx) => (
              <tr key={set.id} className={
                set.set_type === 'warmup'
                  ? 'bg-yellow-50 dark:bg-yellow-900/20'
                  : isWarmup
                    ? 'bg-yellow-25 dark:bg-yellow-900/10'
                    : ''
              }>
                <td className="px-3 py-1.5 text-neutral-600 dark:text-neutral-400">
                  {set.set_type === 'warmup' ? (
                    <span className="px-1 py-0.5 text-xs rounded bg-yellow-200 dark:bg-yellow-700 text-yellow-800 dark:text-yellow-200">W</span>
                  ) : idx + 1}
                </td>
                <td className="px-3 py-1.5 text-right font-medium text-neutral-900 dark:text-white">
                  {set.weight_kg ? formatLift(set.weight_kg, lu) : '--'}
                </td>
                <td className="px-3 py-1.5 text-right text-neutral-900 dark:text-white">
                  {set.reps ?? '--'}
                </td>
                {hasRpe && (
                  <td className="px-3 py-1.5 text-right text-neutral-600 dark:text-neutral-400">
                    {set.rpe ?? '--'}
                  </td>
                )}
                {videosConfigured && (
                  <td className="px-2 py-1 text-right">
                    <VideoUploadTrigger
                      workoutId={workoutId}
                      setId={set.id}
                      exerciseName={name}
                      variant="icon"
                      onError={setVideoError}
                    />
                  </td>
                )}
              </tr>
            )).flatMap((row, idx) => {
              const set = sets[idx]
              const setVideos = videosBySet.get(set.id) ?? []
              if (!set.notes && setVideos.length === 0) return [row]
              return [
                row,
                <tr key={`${set.id}-extra`}>
                  <td
                    colSpan={colSpan}
                    className="px-3 pb-2 text-xs text-neutral-500 dark:text-neutral-400 space-y-1.5"
                  >
                    {set.notes && <div className="whitespace-pre-wrap">{set.notes}</div>}
                    {setVideos.length > 0 && (
                      <div className="flex items-center gap-1.5 flex-wrap">
                        {setVideos.map((v) => (
                          <VideoThumbChip key={v.id} video={v} onOpen={onOpenVideo} />
                        ))}
                      </div>
                    )}
                  </td>
                </tr>,
              ]
            })}
          </tbody>
        </table>
      </div>
    </div>
  )
}

export type SelectedWorkout =
  | { id: string; source: 'strong' | 'oura' | 'manual' | 'healthkit' | 'peloton' }
  | null

export function WorkoutDetailSheet({
  selectedWorkout,
  onClose,
}: {
  selectedWorkout: SelectedWorkout
  onClose: () => void
}) {
  if (!selectedWorkout) return null

  if (selectedWorkout.source === 'peloton') {
    return (
      <PelotonWorkoutDetailSheet
        workoutId={selectedWorkout.id}
        onClose={onClose}
      />
    )
  }

  if (selectedWorkout.source === 'strong') {
    return (
      <StrongWorkoutDetailSheet
        workoutId={parseInt(selectedWorkout.id)}
        onClose={onClose}
      />
    )
  }

  // HealthKit imports live in manual_workouts, so they read through the same
  // endpoint and the same sheet.
  if (selectedWorkout.source === 'manual' || selectedWorkout.source === 'healthkit') {
    return (
      <ManualWorkoutDetailSheet
        workoutId={parseInt(selectedWorkout.id)}
        onClose={onClose}
      />
    )
  }

  if (selectedWorkout.source === 'oura') {
    return (
      <OuraWorkoutDetailSheet
        workoutId={selectedWorkout.id}
        onClose={onClose}
      />
    )
  }

  // Explicit, not a fallback. Oura used to be the catch-all, so a source it
  // had never heard of — healthkit — was quietly sent to look itself up in
  // oura_workouts, where it does not exist: a spinner, then nothing.
  return null
}
