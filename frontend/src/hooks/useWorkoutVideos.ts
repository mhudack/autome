import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  MAX_VIDEO_BYTES,
  extractVideoMetadata,
  putBlobToSignedUrl,
  resolveVideoContentType,
} from '../lib/workoutVideos'

const API_BASE = '/api/workouts'

export interface WorkoutVideo {
  id: string
  workout_id: number
  set_id: number | null
  exercise_name: string
  content_type: string
  size_bytes: number | null
  duration_seconds: number | null
  width: number | null
  height: number | null
  original_filename: string | null
  created_at: string | null
  video_url: string | null
  thumbnail_url: string | null
  url_expires_in: number | null
  // Present on /exercises/:name/videos
  workout_date?: string | null
  workout_name?: string | null
  set_order?: number | null
  set_type?: string | null
  weight_kg?: number | null
  reps?: number | null
  set_duration_seconds?: number | null
  rpe?: number | null
}

export interface WorkoutVideosResponse {
  configured: boolean
  videos: WorkoutVideo[]
}

interface PrepareResponse {
  video_id: string
  upload_url: string
  upload_headers: Record<string, string>
  thumb_upload_url?: string
  thumb_upload_headers?: Record<string, string>
  expires_in: number
}

async function fetchJson<T>(url: string): Promise<T> {
  const res = await fetch(url, { credentials: 'include' })
  if (!res.ok) {
    const err = await res.json().catch(() => ({ detail: `API error: ${res.status}` }))
    throw new Error(err.detail || `API error: ${res.status}`)
  }
  return res.json()
}

async function mutateJson<T>(url: string, method: string, body?: unknown): Promise<T> {
  const res = await fetch(url, {
    method,
    credentials: 'include',
    headers: body !== undefined ? { 'Content-Type': 'application/json' } : {},
    body: body !== undefined ? JSON.stringify(body) : undefined,
  })
  if (!res.ok) {
    const err = await res.json().catch(() => ({ detail: `API error: ${res.status}` }))
    throw new Error(err.detail || `API error: ${res.status}`)
  }
  return res.json()
}

/** Presigned playback URLs live 15 min; refresh after 10 min so links never expire mid-session. */
const VIDEO_URL_STALE_MS = 10 * 60 * 1000

export function useWorkoutVideos(workoutId: number | null | undefined) {
  return useQuery<WorkoutVideosResponse>({
    queryKey: ['workout-videos', workoutId],
    queryFn: () => fetchJson(`${API_BASE}/log/${workoutId}/videos`),
    enabled: workoutId != null && Number.isFinite(workoutId),
    staleTime: VIDEO_URL_STALE_MS,
  })
}

export function useExerciseVideos(exerciseName: string | null | undefined) {
  return useQuery<WorkoutVideosResponse>({
    queryKey: ['exercise-videos', exerciseName],
    queryFn: () => fetchJson(`${API_BASE}/exercises/${encodeURIComponent(exerciseName!)}/videos`),
    enabled: Boolean(exerciseName),
    staleTime: VIDEO_URL_STALE_MS,
  })
}

export interface UploadWorkoutVideoArgs {
  workoutId: number
  setId?: number | null
  exerciseName: string
  file: File
  onProgress?: (percent: number) => void
}

export function useUploadWorkoutVideo() {
  const qc = useQueryClient()
  return useMutation<WorkoutVideo, Error, UploadWorkoutVideoArgs>({
    mutationFn: async ({ workoutId, setId, exerciseName, file, onProgress }) => {
      const contentType = resolveVideoContentType(file)
      if (!contentType) {
        throw new Error('Unsupported video format. Please choose an MP4, MOV, or WebM clip.')
      }
      if (file.size <= 0 || file.size > MAX_VIDEO_BYTES) {
        throw new Error('Video must be under 250 MB.')
      }

      onProgress?.(2)
      const meta = await extractVideoMetadata(file)

      const prepared = await mutateJson<PrepareResponse>(
        `${API_BASE}/log/${workoutId}/videos/prepare`,
        'POST',
        {
          set_id: setId ?? null,
          exercise_name: exerciseName,
          content_type: contentType,
          size_bytes: file.size,
          original_filename: file.name,
          thumb_size_bytes: meta.thumbnailBlob ? meta.thumbnailBlob.size : null,
        },
      )

      await putBlobToSignedUrl(
        prepared.upload_url,
        prepared.upload_headers,
        file,
        (pct) => onProgress?.(Math.max(5, Math.min(92, Math.round(5 + pct * 0.87)))),
      )

      let uploadedThumb = false
      if (meta.thumbnailBlob && prepared.thumb_upload_url && prepared.thumb_upload_headers) {
        try {
          await putBlobToSignedUrl(
            prepared.thumb_upload_url,
            prepared.thumb_upload_headers,
            meta.thumbnailBlob,
          )
          uploadedThumb = true
        } catch {
          // Thumbnail is optional — keep going even if it fails.
        }
      }

      onProgress?.(96)
      const completed = await mutateJson<WorkoutVideo>(
        `${API_BASE}/log/${workoutId}/videos/${encodeURIComponent(prepared.video_id)}/complete`,
        'POST',
        {
          duration_seconds: meta.durationSeconds,
          width: meta.width,
          height: meta.height,
          has_thumbnail: uploadedThumb,
        },
      )
      onProgress?.(100)
      return completed
    },
    onSuccess: (video) => {
      qc.invalidateQueries({ queryKey: ['workout-videos', video.workout_id] })
      qc.invalidateQueries({ queryKey: ['exercise-videos'] })
    },
  })
}

export function useReassignWorkoutVideo() {
  const qc = useQueryClient()
  return useMutation<WorkoutVideo, Error, { workoutId: number; videoId: string; setId: number | null }>({
    mutationFn: ({ workoutId, videoId, setId }) =>
      mutateJson(
        `${API_BASE}/log/${workoutId}/videos/${encodeURIComponent(videoId)}`,
        'PATCH',
        { set_id: setId },
      ),
    onSuccess: (video) => {
      qc.invalidateQueries({ queryKey: ['workout-videos', video.workout_id] })
      qc.invalidateQueries({ queryKey: ['exercise-videos'] })
    },
  })
}

export function useDeleteWorkoutVideo() {
  const qc = useQueryClient()
  return useMutation<{ status: string }, Error, { workoutId: number; videoId: string }>({
    mutationFn: ({ workoutId, videoId }) =>
      mutateJson(`${API_BASE}/log/${workoutId}/videos/${encodeURIComponent(videoId)}`, 'DELETE'),
    onSuccess: (_, { workoutId }) => {
      qc.invalidateQueries({ queryKey: ['workout-videos', workoutId] })
      qc.invalidateQueries({ queryKey: ['exercise-videos'] })
    },
  })
}
