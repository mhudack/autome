import { useMemo, useState } from 'react'
import { useParams, Link } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import { WorkoutNote } from '../components/WorkoutNote'
import { formatDay } from '../lib/datetime'
import { useUnits } from '../hooks/useUnits'
import { formatDistance, formatLift, formatVolume, type DistanceUnit, type LiftingUnit } from '../lib/units'
import { ReportProblem } from '../components/support/SupportKit'
import { useWorkoutVideos, type WorkoutVideo } from '../hooks/useWorkoutVideos'
import { VideoThumbChip, VideoUploadTrigger } from '../components/workouts/WorkoutVideoControls'
import { WorkoutVideoPlayerModal, type SetOption } from '../components/workouts/WorkoutVideoPlayerModal'
import { ModuleSkeleton } from '../components/common/ModuleSkeleton'
import { PelotonDetailBody } from '../components/workouts/PelotonDetailSheet'
import { getActivityName } from '../components/workouts/WorkoutRow'
import type { PelotonWorkoutDetail } from '../hooks/useWorkouts'

type Source = 'strong' | 'manual' | 'oura' | 'peloton' | 'healthkit'

// The workout tables a support report can point at (HUD-68). Oura's aren't
// referenceable, so an Oura workout has no "Report a problem with this".
const WORKOUT_TABLE: Record<Source, string | null> = {
  strong: 'strong_workouts',
  manual: 'manual_workouts',
  healthkit: 'manual_workouts',
  oura: null,
  peloton: null,
}

interface WorkoutSet {
  id?: number
  exercise_name?: string
  set_order?: string | number | null
  set_type?: string | null
  weight_kg?: number | null
  reps?: number | null
  rpe?: number | null
  distance_meters?: number | null
  duration_seconds?: number | null
  notes?: string | null
}

interface ExerciseBlock {
  name: string
  sets: WorkoutSet[]
  total_volume: number | null
  max_weight: number | null
  notes?: string | null
}

interface UnifiedWorkout {
  id: string
  source: Source
  date: string | null
  start_time: string | null
  name: string
  duration_seconds: number | null
  activity_type: string | null
  calories: number | null
  distance: number | null
  exercise_count: number | null
  set_count: number | null
  total_volume: number | null
  intensity: string | null
  average_heart_rate: number | null
  max_heart_rate: number | null
  strain?: number | null
  auto_closed?: boolean
  notes?: string | null
}

interface DetailResponse {
  workout: UnifiedWorkout
  sets?: WorkoutSet[]
  exercises?: ExerciseBlock[]
}

interface BacklinksResponse {
  source: Source
  workout_id: string
  backlinks: Array<{ page_title: string; block_id: number; content: string }>
}

function useWorkoutDetail(source: Source | undefined, id: string | undefined) {
  return useQuery<DetailResponse>({
    queryKey: ['workout-detail', source, id],
    queryFn: async () => {
      const res = await fetch(`/api/workouts/detail/${source}/${encodeURIComponent(id!)}`, {
        credentials: 'include',
      })
      if (!res.ok) throw new Error(`API error: ${res.status}`)
      return res.json()
    },
    enabled: !!source && !!id,
  })
}

function useWorkoutBacklinks(source: Source | undefined, id: string | undefined) {
  return useQuery<BacklinksResponse>({
    queryKey: ['workout-backlinks', source, id],
    queryFn: async () => {
      const res = await fetch(
        `/api/workouts/detail/${source}/${encodeURIComponent(id!)}/backlinks`,
        { credentials: 'include' },
      )
      if (!res.ok) throw new Error(`API error: ${res.status}`)
      return res.json()
    },
    enabled: !!source && !!id,
  })
}

function fmtDate(d: string | null | undefined): string {
  if (!d) return '—'
  return formatDay(d, {
    day: 'numeric', month: 'short', year: 'numeric',
  })
}

function fmtDuration(seconds: number | null | undefined): string {
  if (seconds == null) return '—'
  const m = Math.round(seconds / 60)
  if (m < 60) return `${m} min`
  const h = Math.floor(m / 60)
  const rem = m % 60
  return rem ? `${h}h ${rem}m` : `${h}h`
}

function fmtVolume(v: number | null | undefined, lu: LiftingUnit): string {
  if (v == null || v === 0) return '—'
  return formatVolume(v, lu)
}

function fmtDistance(m: number | null | undefined, du: DistanceUnit): string {
  if (m == null) return '—'
  return formatDistance(m, du)
}

function StatCard({ label, value }: { label: string; value: React.ReactNode }) {
  return (
    <div className="bg-neutral-50 dark:bg-neutral-700/40 rounded-lg p-3">
      <div className="text-xs text-neutral-500 dark:text-neutral-400">{label}</div>
      <div className="text-lg font-semibold text-neutral-900 dark:text-white mt-0.5">{value}</div>
    </div>
  )
}

const SOURCE_BADGE: Record<Source, { label: string; cls: string }> = {
  strong:    { label: 'Strong',       cls: 'border border-neutral-200 dark:border-neutral-800 text-neutral-600 dark:text-neutral-400' },
  manual:    { label: 'Manual',       cls: 'border border-neutral-200 dark:border-neutral-800 text-neutral-600 dark:text-neutral-400' },
  healthkit: { label: 'Apple Health', cls: 'border border-neutral-200 dark:border-neutral-800 text-neutral-600 dark:text-neutral-400' },
  oura:      { label: 'Oura',         cls: 'border border-neutral-200 dark:border-neutral-800 text-neutral-600 dark:text-neutral-400' },
  peloton:   { label: 'Peloton',      cls: 'border border-neutral-200 dark:border-neutral-800 text-neutral-600 dark:text-neutral-400' },
}

export default function WorkoutDetail() {
  const { lifting: lu, distance: du } = useUnits()
  const { source, id } = useParams<{ source: Source; id: string }>()
  const { data, isLoading, error } = useWorkoutDetail(source, id)
  const { data: backlinksData } = useWorkoutBacklinks(source, id)
  const manualWorkoutId = source === 'manual' && id && /^\d+$/.test(id) ? parseInt(id, 10) : null
  const { data: videoData } = useWorkoutVideos(manualWorkoutId)
  const [playingVideo, setPlayingVideo] = useState<WorkoutVideo | null>(null)
  const [videoError, setVideoError] = useState<string | null>(null)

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
    if (!playingVideo || !data?.exercises) return []
    const target = playingVideo.exercise_name.toLowerCase()
    const ex = data.exercises.find((e) => e.name.toLowerCase() === target)
    if (!ex) return []
    return ex.sets
      .filter((s): s is WorkoutSet & { id: number } => typeof s.id === 'number')
      .map((s, idx) => {
        const parts = [s.set_type === 'warmup' ? 'Warmup' : `Set ${idx + 1}`]
        if (s.weight_kg != null && s.reps != null) parts.push(`${formatLift(s.weight_kg, lu)} × ${s.reps}`)
        else if (s.reps != null) parts.push(`${s.reps} reps`)
        return { id: s.id, label: parts.join(' · ') }
      })
  }, [playingVideo, data?.exercises, lu])

  if (!source || !id) return null

  if (isLoading) {
    return (
      <div className="space-y-4">
        <ModuleSkeleton title="Workout" minHeightClass="min-h-[140px]" lines={2} />
        <ModuleSkeleton minHeightClass="min-h-[320px]" lines={5} />
      </div>
    )
  }

  if (error || !data) {
    return (
      <div className="space-y-2">
        <h1 className="text-2xl font-bold text-neutral-900 dark:text-white">💪 Workout</h1>
        <p className="text-sm text-neutral-500 dark:text-neutral-400">
          No workout found at {source}/{id}.
        </p>
      </div>
    )
  }

  const w = data.workout
  const badge = SOURCE_BADGE[w.source] ?? SOURCE_BADGE.manual
  const isStrength = w.source === 'strong' || w.source === 'manual'
  const isPeloton = w.source === 'peloton' && 'peloton' in (data as unknown as Record<string, unknown>)

  return (
    <div className="space-y-8">
      {/* Header */}
      <div>
        <div className="flex items-baseline gap-3 flex-wrap">
          <h1 className="font-body text-2xl font-bold text-neutral-900 dark:text-white flex items-center gap-2">
            {isStrength && <span>💪</span>}
            <span>{w.name}</span>
          </h1>
          {!isPeloton && (
            <span className={`text-xs px-2 py-0.5 rounded-full ${badge.cls}`}>{badge.label}</span>
          )}
        </div>
        <p className="text-sm text-neutral-500 dark:text-neutral-400 mt-1">
          {fmtDate(w.date)}
          {w.auto_closed && ' · Auto-finished'}
          {w.activity_type && w.activity_type !== 'strength_training' && ` · ${getActivityName(w.activity_type)}`}
        </p>
        {WORKOUT_TABLE[w.source] && (
        <ReportProblem
          table={WORKOUT_TABLE[w.source]!}
          id={/^\d+$/.test(String(w.id)) ? Number(w.id) : null}
          label={`Workout on ${fmtDate(w.date)}`}
          className="mt-1 inline-block"
        />
        )}
        {w.source === 'oura' || w.source === 'peloton' ? (
          w.notes && (
            <p className="prose-body text-[15px] text-neutral-700 dark:text-neutral-300 mt-2 whitespace-pre-wrap">
              {w.notes}
            </p>
          )
        ) : (
          <WorkoutNote workoutId={w.id} initial={w.notes ?? ''} />
        )}
      </div>

      {/* Peloton unified detail body (metrics + chart + matched Apple Health / Oura breakdown) */}
      {isPeloton ? (
        <PelotonDetailBody data={data as unknown as PelotonWorkoutDetail} />
      ) : (
      /* Stats */
      <section>
        <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
          <StatCard label="Duration" value={fmtDuration(w.duration_seconds)} />
          {isStrength ? (
            <>
              <StatCard label="Exercises" value={w.exercise_count ?? '—'} />
              <StatCard label="Sets" value={w.set_count ?? '—'} />
              <StatCard label="Total Volume" value={fmtVolume(w.total_volume, lu)} />
            </>
          ) : (
            <>
              <StatCard label="Distance" value={fmtDistance(w.distance, du)} />
              <StatCard label="Avg HR" value={w.average_heart_rate ? `${Math.round(w.average_heart_rate)} bpm` : '—'} />
              <StatCard label="Max HR" value={w.max_heart_rate ? `${w.max_heart_rate} bpm` : '—'} />
            </>
          )}
          {w.calories != null && (
            <StatCard label="Calories" value={`${Math.round(w.calories).toLocaleString()} kcal`} />
          )}
          {w.strain != null && (
            <StatCard label="Strain" value={w.strain.toFixed(1)} />
          )}
        </div>
      </section>
      )}

      {/* Exercises (strength workouts) */}
      {isStrength && data.exercises && data.exercises.length > 0 && (
        <section>
          <h2 className="text-lg font-semibold text-neutral-900 dark:text-white mb-3">
            Exercises
            <span className="ml-2 text-sm font-normal text-neutral-500 dark:text-neutral-400">
              {data.exercises.length}
            </span>
          </h2>
          <div className="space-y-3">
            {videoError && (
              <p className="text-xs text-red-600 dark:text-red-400">{videoError}</p>
            )}
            {data.exercises.map((ex) => {
              const exVideos = exerciseVideosMap.get(ex.name.toLowerCase()) ?? []
              return (
              <div
                key={ex.name}
                className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-4"
              >
                <div className="flex items-start justify-between gap-3 mb-3">
                  <Link
                    to={`/workouts/exercise/${encodeURIComponent(ex.name)}`}
                    className="font-medium text-neutral-900 dark:text-white underline decoration-dotted underline-offset-2 hover:decoration-solid"
                  >
                    {ex.name}
                  </Link>
                  <div className="text-xs text-neutral-500 dark:text-neutral-400 flex flex-wrap items-center gap-2 justify-end">
                    {manualWorkoutId != null && videoData?.configured === true && (
                      <VideoUploadTrigger
                        workoutId={manualWorkoutId}
                        setId={null}
                        exerciseName={ex.name}
                        variant="text"
                        label="+ Video"
                        onError={setVideoError}
                      />
                    )}
                    {ex.max_weight != null && <span>max {formatLift(ex.max_weight, lu)}</span>}
                    {ex.total_volume != null && ex.total_volume > 0 && (
                      <span>· {fmtVolume(ex.total_volume, lu)} volume</span>
                    )}
                  </div>
                </div>
                {ex.notes && (
                  <p className="prose-body text-[15px] text-neutral-600 dark:text-neutral-400 mb-3 whitespace-pre-wrap">
                    {ex.notes}
                  </p>
                )}
                {exVideos.length > 0 && (
                  <div className="flex items-center gap-1.5 flex-wrap mb-3">
                    {exVideos.map((v) => (
                      <VideoThumbChip key={v.id} video={v} onOpen={setPlayingVideo} />
                    ))}
                  </div>
                )}
                <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-1 text-sm font-mono">
                  {ex.sets.filter(s => s.set_order !== 'Rest Timer').map((s, i) => {
                    const isWarmup = s.set_type === 'warmup'
                    const setVideos = typeof s.id === 'number' ? (videosBySet.get(s.id) ?? []) : []
                    const parts: string[] = []
                    if (s.weight_kg != null && s.reps != null) parts.push(`${formatLift(s.weight_kg, lu)} × ${s.reps}`)
                    else if (s.reps != null) parts.push(`${s.reps} reps`)
                    if (s.duration_seconds != null) parts.push(`${s.duration_seconds}s`)
                    if (s.distance_meters != null) parts.push(fmtDistance(s.distance_meters, du))
                    if (s.rpe != null) parts.push(`RPE ${s.rpe}`)
                    return (
                      <div
                        key={s.id ?? i}
                        className={`px-2 py-1 rounded ${
                          isWarmup
                            ? 'text-neutral-500 dark:text-neutral-400 italic'
                            : 'text-neutral-800 dark:text-neutral-200'
                        }`}
                      >
                        <div className="flex items-center justify-between gap-1.5">
                          <span>
                            <span className="text-xs text-neutral-400 mr-2">
                              {isWarmup ? 'W' : i + 1}.
                            </span>
                            {parts.length ? parts.join(' · ') : '—'}
                          </span>
                          {manualWorkoutId != null && videoData?.configured === true && typeof s.id === 'number' && (
                            <VideoUploadTrigger
                              workoutId={manualWorkoutId}
                              setId={s.id}
                              exerciseName={ex.name}
                              variant="icon"
                              onError={setVideoError}
                            />
                          )}
                        </div>
                        {s.notes && (
                          <span className="block ml-6 text-xs font-sans text-neutral-500 dark:text-neutral-400">
                            {s.notes}
                          </span>
                        )}
                        {setVideos.length > 0 && (
                          <div className="ml-6 mt-1 flex items-center gap-1.5 flex-wrap font-sans not-italic">
                            {setVideos.map((v) => (
                              <VideoThumbChip key={v.id} video={v} onOpen={setPlayingVideo} />
                            ))}
                          </div>
                        )}
                      </div>
                    )
                  })}
                </div>
              </div>
              )
            })}
          </div>
        </section>
      )}

      {/* Wiki backlinks */}
      {backlinksData && backlinksData.backlinks.length > 0 && (
        <section>
          <h2 className="text-lg font-semibold text-neutral-900 dark:text-white mb-3">
            From your wiki
            <span className="ml-2 text-sm font-normal text-neutral-500 dark:text-neutral-400">
              {backlinksData.backlinks.length}
            </span>
          </h2>
          <div className="space-y-1">
            {backlinksData.backlinks.map((b, i) => (
              <Link
                key={i}
                to={`/wiki/${encodeURIComponent(b.page_title)}`}
                className="block bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-3 hover:border-neutral-900 dark:hover:border-white transition-colors"
              >
                <div className="text-sm font-medium text-neutral-900 dark:text-white underline decoration-dotted underline-offset-2">
                  {b.page_title}
                </div>
                <div className="prose-body text-[15px] text-neutral-700 dark:text-neutral-300 mt-1 line-clamp-2">
                  {b.content}
                </div>
              </Link>
            ))}
          </div>
        </section>
      )}

      <div className="text-xs">
        <Link to="/workouts" className="text-neutral-600 dark:text-neutral-400 underline decoration-dotted underline-offset-2 hover:text-neutral-900 dark:hover:text-white hover:decoration-solid">
          ← Back to workouts
        </Link>
      </div>

      <WorkoutVideoPlayerModal
        video={playingVideo}
        setOptions={playingSetOptions}
        onClose={() => setPlayingVideo(null)}
        onUpdated={(updated) => setPlayingVideo(updated)}
      />
    </div>
  )
}
