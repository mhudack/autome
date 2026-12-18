import { useRef, useState } from 'react'
import { useUploadWorkoutVideo, type WorkoutVideo } from '../../hooks/useWorkoutVideos'
import { ALLOWED_VIDEO_ACCEPT, formatVideoDuration } from '../../lib/workoutVideos'

/**
 * Compact video upload trigger (set-level icon button or exercise-level text
 * pill) that uploads directly to R2 with inline percentage progress.
 */
export function VideoUploadTrigger({
  workoutId,
  setId,
  exerciseName,
  variant = 'icon',
  label = '+ Add video',
  onError,
}: {
  workoutId: number
  setId?: number | null
  exerciseName: string
  variant?: 'icon' | 'text'
  label?: string
  onError?: (msg: string | null) => void
}) {
  const inputRef = useRef<HTMLInputElement>(null)
  const upload = useUploadWorkoutVideo()
  const [progress, setProgress] = useState<number | null>(null)
  const [localError, setLocalError] = useState<string | null>(null)

  const handleFileChange = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0]
    e.target.value = ''
    if (!file) return
    setLocalError(null)
    onError?.(null)
    setProgress(1)
    try {
      await upload.mutateAsync({
        workoutId,
        setId: setId ?? null,
        exerciseName,
        file,
        onProgress: (pct) => setProgress(pct),
      })
    } catch (err) {
      const msg = err instanceof Error ? err.message : 'Video upload failed'
      setLocalError(msg)
      onError?.(msg)
    } finally {
      setProgress(null)
    }
  }

  return (
    <>
      <input
        ref={inputRef}
        type="file"
        accept={ALLOWED_VIDEO_ACCEPT}
        className="hidden"
        onChange={handleFileChange}
      />
      {variant === 'icon' ? (
        <button
          type="button"
          onClick={() => inputRef.current?.click()}
          disabled={upload.isPending}
          title={upload.isPending ? `Uploading ${progress ?? 0}%` : 'Attach video to this set'}
          aria-label={upload.isPending ? `Uploading video ${progress ?? 0}%` : 'Attach video to this set'}
          className="p-1.5 sm:p-1 text-neutral-400 hover:text-neutral-900 dark:hover:text-white transition-colors disabled:opacity-60 shrink-0"
        >
          {upload.isPending ? (
            <span className="text-[10px] tabular-nums font-medium text-neutral-700 dark:text-neutral-200">
              {progress ?? 0}%
            </span>
          ) : (
            <svg className="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24">
              <path
                strokeLinecap="round"
                strokeLinejoin="round"
                strokeWidth={1.8}
                d="M15 10l4.553-2.276A1 1 0 0121 8.618v6.764a1 1 0 01-1.447.894L15 14M5 18h8a2 2 0 002-2V8a2 2 0 00-2-2H5a2 2 0 00-2 2v8a2 2 0 002 2z"
              />
            </svg>
          )}
        </button>
      ) : (
        <button
          type="button"
          onClick={() => inputRef.current?.click()}
          disabled={upload.isPending}
          className="text-xs text-neutral-400 dark:text-neutral-500 hover:text-neutral-900 dark:hover:text-white disabled:opacity-60 transition-colors"
        >
          {upload.isPending ? `Uploading ${progress ?? 0}%…` : label}
        </button>
      )}
      {localError && !onError && (
        <span className="text-[11px] text-red-600 dark:text-red-400">{localError}</span>
      )}
    </>
  )
}

/**
 * Compact monochrome thumbnail chip representing one attached video clip.
 */
export function VideoThumbChip({
  video,
  onOpen,
}: {
  video: WorkoutVideo
  onOpen: (video: WorkoutVideo) => void
}) {
  const dur = formatVideoDuration(video.duration_seconds)
  return (
    <button
      type="button"
      onClick={() => onOpen(video)}
      className="inline-flex items-center gap-1.5 pr-2 pl-0.5 py-0.5 rounded-lg border border-neutral-200 dark:border-neutral-800 bg-neutral-50 dark:bg-neutral-950 hover:border-neutral-900 dark:hover:border-white transition-colors group"
      title={`Play ${video.exercise_name} video${dur ? ` (${dur})` : ''}`}
    >
      <span className="relative w-8 h-5 rounded overflow-hidden bg-neutral-900 flex items-center justify-center shrink-0">
        {video.thumbnail_url && (
          <img
            src={video.thumbnail_url}
            alt=""
            className="w-full h-full object-cover opacity-85 group-hover:opacity-100 transition-opacity"
          />
        )}
        <svg
          className="w-2.5 h-2.5 text-white drop-shadow absolute"
          fill="currentColor"
          viewBox="0 0 24 24"
        >
          <path d="M8 5v14l11-7z" />
        </svg>
      </span>
      <span className="text-[11px] tabular-nums text-neutral-600 dark:text-neutral-300">
        {dur || 'Video'}
      </span>
    </button>
  )
}
