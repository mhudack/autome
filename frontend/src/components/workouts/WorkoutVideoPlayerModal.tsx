import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { ModalDialog } from '../common/ModalDialog'
import {
  useDeleteWorkoutVideo,
  useReassignWorkoutVideo,
  type WorkoutVideo,
} from '../../hooks/useWorkoutVideos'
import { formatFileSize, formatVideoDuration } from '../../lib/workoutVideos'
import { formatDay } from '../../lib/datetime'
import { formatLift, type LiftingUnit } from '../../lib/units'
import { useUnits } from '../../hooks/useUnits'

export interface SetOption {
  id: number
  label: string
}

function describeContext(video: WorkoutVideo, lu: LiftingUnit): string {
  const parts: string[] = []
  if (video.workout_date) {
    parts.push(formatDay(video.workout_date, { month: 'short', day: 'numeric', year: 'numeric' }))
  }
  if (video.set_id != null) {
    if (video.weight_kg != null && video.reps != null) {
      parts.push(`${formatLift(video.weight_kg, lu)} × ${video.reps}`)
    } else if (video.reps != null) {
      parts.push(`${video.reps} reps`)
    } else if (video.set_order != null) {
      parts.push(video.set_type === 'warmup' ? 'Warmup set' : `Set ${video.set_order}`)
    }
  } else {
    parts.push('Exercise clip')
  }
  const dur = formatVideoDuration(video.duration_seconds)
  if (dur) parts.push(dur)
  const sz = formatFileSize(video.size_bytes)
  if (sz) parts.push(sz)
  return parts.join(' · ')
}

export function WorkoutVideoPlayerModal({
  video,
  setOptions,
  onClose,
  onUpdated,
}: {
  video: WorkoutVideo | null
  setOptions?: SetOption[]
  onClose: () => void
  onUpdated?: (updated: WorkoutVideo) => void
}) {
  const lu = useUnits().lifting
  const deleteVideo = useDeleteWorkoutVideo()
  const reassignVideo = useReassignWorkoutVideo()
  const [confirmDelete, setConfirmDelete] = useState(false)
  const [playbackError, setPlaybackError] = useState(false)
  const [actionError, setActionError] = useState<string | null>(null)

  useEffect(() => {
    setConfirmDelete(false)
    setPlaybackError(false)
    setActionError(null)
  }, [video?.id])

  if (!video) return null

  const handleDelete = async () => {
    setActionError(null)
    try {
      await deleteVideo.mutateAsync({ workoutId: video.workout_id, videoId: video.id })
      setConfirmDelete(false)
      onClose()
    } catch (e) {
      setActionError(e instanceof Error ? e.message : 'Failed to delete video')
    }
  }

  const handleReassign = async (rawValue: string) => {
    setActionError(null)
    const nextSetId = rawValue === '' ? null : parseInt(rawValue, 10)
    try {
      const updated = await reassignVideo.mutateAsync({
        workoutId: video.workout_id,
        videoId: video.id,
        setId: Number.isNaN(nextSetId as number) ? null : nextSetId,
      })
      onUpdated?.(updated)
    } catch (e) {
      setActionError(e instanceof Error ? e.message : 'Failed to reassign video')
    }
  }

  return (
    <ModalDialog
      onClose={onClose}
      ariaLabel={`${video.exercise_name} video`}
      className="w-[calc(100%-1rem)] sm:w-[calc(100%-2rem)] max-w-2xl"
    >
      <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 overflow-hidden flex flex-col max-h-[92vh]">
        {/* Header */}
        <div className="px-4 py-3 border-b border-neutral-200 dark:border-neutral-800 flex items-start justify-between gap-3">
          <div className="min-w-0">
            <h3 className="text-sm font-semibold text-neutral-900 dark:text-white truncate">
              {video.exercise_name}
            </h3>
            <p className="text-[11px] tabular-nums text-neutral-500 dark:text-neutral-400 mt-0.5">
              {describeContext(video, lu)}
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close video"
            className="text-neutral-400 hover:text-neutral-900 dark:hover:text-white text-2xl leading-none shrink-0 px-1"
          >
            &times;
          </button>
        </div>

        {/* Player */}
        <div className="bg-black flex items-center justify-center relative">
          {video.video_url && !playbackError ? (
            <video
              key={video.id}
              src={video.video_url}
              poster={video.thumbnail_url ?? undefined}
              controls
              playsInline
              preload="metadata"
              onError={() => setPlaybackError(true)}
              className="w-full max-h-[62vh] bg-black"
            />
          ) : (
            <div className="py-12 px-6 text-center space-y-3">
              <p className="text-sm text-neutral-300">
                {playbackError
                  ? "This browser couldn't decode the video format directly."
                  : 'Video playback URL is unavailable.'}
              </p>
              {video.video_url && (
                <a
                  href={video.video_url}
                  target="_blank"
                  rel="noopener noreferrer"
                  download={video.original_filename || 'workout-video'}
                  className="inline-flex items-center px-3 py-1.5 rounded-full border border-neutral-600 text-xs text-white hover:border-white transition-colors"
                >
                  Open / download clip
                </a>
              )}
            </div>
          )}
        </div>

        {/* Footer: reassign set / link to workout / delete */}
        <div className="px-4 py-3 border-t border-neutral-200 dark:border-neutral-800 flex items-center justify-between gap-3 flex-wrap">
          <div className="flex items-center gap-2 min-w-0 flex-wrap">
            {setOptions && setOptions.length > 0 ? (
              <label className="flex items-center gap-1.5 text-xs text-neutral-500 dark:text-neutral-400">
                <span className="text-[10px] uppercase tracking-[0.12em]">Attached to</span>
                <select
                  value={video.set_id == null ? '' : String(video.set_id)}
                  disabled={reassignVideo.isPending}
                  onChange={(e) => handleReassign(e.target.value)}
                  className="px-2 py-1 text-xs rounded-lg border border-neutral-200 dark:border-neutral-800 bg-white dark:bg-black text-neutral-900 dark:text-white"
                >
                  <option value="">Exercise (general)</option>
                  {setOptions.map((opt) => (
                    <option key={opt.id} value={String(opt.id)}>
                      {opt.label}
                    </option>
                  ))}
                </select>
              </label>
            ) : video.workout_date ? (
              <Link
                to={`/workouts/manual/${video.workout_id}`}
                onClick={onClose}
                className="text-xs text-neutral-600 dark:text-neutral-400 underline decoration-dotted underline-offset-2 hover:text-neutral-900 dark:hover:text-white"
              >
                Open workout →
              </Link>
            ) : null}
          </div>

          <div className="flex items-center gap-2">
            {confirmDelete ? (
              <>
                <button
                  type="button"
                  onClick={() => setConfirmDelete(false)}
                  disabled={deleteVideo.isPending}
                  className="px-2.5 py-1 text-xs text-neutral-500 dark:text-neutral-400 hover:text-neutral-900 dark:hover:text-white"
                >
                  Cancel
                </button>
                <button
                  type="button"
                  onClick={handleDelete}
                  disabled={deleteVideo.isPending}
                  className="px-3 py-1 rounded-full bg-red-600 text-white text-[11px] uppercase tracking-[0.12em] font-medium hover:opacity-85 disabled:opacity-50"
                >
                  {deleteVideo.isPending ? 'Deleting…' : 'Confirm delete'}
                </button>
              </>
            ) : (
              <button
                type="button"
                onClick={() => setConfirmDelete(true)}
                className="px-2.5 py-1 rounded-full border border-neutral-200 dark:border-neutral-800 text-[11px] uppercase tracking-[0.12em] text-neutral-500 dark:text-neutral-400 hover:border-red-600 hover:text-red-600 dark:hover:border-red-400 dark:hover:text-red-400 transition-colors"
              >
                Delete
              </button>
            )}
          </div>
        </div>

        {actionError && (
          <div className="px-4 pb-3 text-xs text-red-600 dark:text-red-400">
            {actionError}
          </div>
        )}
      </div>
    </ModalDialog>
  )
}
