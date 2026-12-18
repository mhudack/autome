/**
 * Client-side helpers for workout exercise & set video uploads (HUD-504).
 *
 * Videos upload directly from the browser to private Cloudflare R2 via
 * short-lived SigV4 presigned PUT URLs so clips >100 MB bypass Cloudflare's
 * proxy limit and never buffer in FastAPI RAM.
 */

export const MAX_VIDEO_BYTES = 250 * 1024 * 1024 // 250 MB
export const MAX_THUMB_BYTES = 2 * 1024 * 1024   // 2 MB
export const ALLOWED_VIDEO_ACCEPT = 'video/mp4,video/quicktime,video/webm,.mp4,.m4v,.mov,.webm'

const MIME_ALIASES: Record<string, string> = {
  'video/x-m4v': 'video/mp4',
  'video/m4v': 'video/mp4',
}

const ALLOWED_MIMES = new Set(['video/mp4', 'video/quicktime', 'video/webm'])

const EXT_TO_MIME: Record<string, string> = {
  '.mp4': 'video/mp4',
  '.m4v': 'video/mp4',
  '.mov': 'video/quicktime',
  '.webm': 'video/webm',
}

/** Resolve a browser File's MIME type to an allowlisted video MIME, or null. */
export function resolveVideoContentType(file: Pick<File, 'type' | 'name'>): string | null {
  const raw = (file.type || '').split(';')[0].trim().toLowerCase()
  const mapped = MIME_ALIASES[raw] ?? raw
  if (ALLOWED_MIMES.has(mapped)) return mapped
  const dot = file.name.lastIndexOf('.')
  if (dot >= 0) {
    const ext = file.name.slice(dot).toLowerCase()
    return EXT_TO_MIME[ext] ?? null
  }
  return null
}

export function formatVideoDuration(seconds: number | null | undefined): string {
  if (seconds == null || !Number.isFinite(seconds) || seconds <= 0) return ''
  const total = Math.round(seconds)
  const hrs = Math.floor(total / 3600)
  const mins = Math.floor((total % 3600) / 60)
  const secs = total % 60
  if (hrs > 0) {
    return `${hrs}:${String(mins).padStart(2, '0')}:${String(secs).padStart(2, '0')}`
  }
  return `${mins}:${String(secs).padStart(2, '0')}`
}

export function formatFileSize(bytes: number | null | undefined): string {
  if (bytes == null || !Number.isFinite(bytes) || bytes <= 0) return ''
  if (bytes < 1024 * 1024) return `${Math.max(1, Math.round(bytes / 1024))} KB`
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`
}

export interface ExtractedVideoMeta {
  durationSeconds: number | null
  width: number | null
  height: number | null
  thumbnailBlob: Blob | null
}

/**
 * Best-effort client-side metadata and JPEG poster-frame extraction.
 * Never rejects: if a browser cannot decode the video codec (for example HEVC
 * on desktop Linux), returns nulls so the raw video upload still proceeds.
 */
export function extractVideoMetadata(file: File, timeoutMs = 6000): Promise<ExtractedVideoMeta> {
  return new Promise((resolve) => {
    const empty: ExtractedVideoMeta = {
      durationSeconds: null,
      width: null,
      height: null,
      thumbnailBlob: null,
    }
    if (typeof document === 'undefined' || typeof URL === 'undefined') {
      resolve(empty)
      return
    }
    const objectUrl = URL.createObjectURL(file)
    const video = document.createElement('video')
    video.preload = 'metadata'
    video.muted = true
    video.playsInline = true
    let settled = false
    let capturedDuration: number | null = null
    let capturedWidth: number | null = null
    let capturedHeight: number | null = null

    const finish = (meta: ExtractedVideoMeta) => {
      if (settled) return
      settled = true
      clearTimeout(timer)
      video.removeAttribute('src')
      video.load()
      URL.revokeObjectURL(objectUrl)
      resolve(meta)
    }

    const partial = (): ExtractedVideoMeta => ({
      durationSeconds: capturedDuration,
      width: capturedWidth,
      height: capturedHeight,
      thumbnailBlob: null,
    })

    const timer = window.setTimeout(() => finish(partial()), timeoutMs)

    const captureFrame = (durationSeconds: number | null, width: number | null, height: number | null) => {
      try {
        const vw = video.videoWidth || 0
        const vh = video.videoHeight || 0
        if (!vw || !vh) {
          finish({ durationSeconds, width, height, thumbnailBlob: null })
          return
        }
        const maxSide = 640
        const scale = Math.min(1, maxSide / Math.max(vw, vh))
        const cw = Math.max(1, Math.round(vw * scale))
        const ch = Math.max(1, Math.round(vh * scale))
        const canvas = document.createElement('canvas')
        canvas.width = cw
        canvas.height = ch
        const ctx = canvas.getContext('2d')
        if (!ctx) {
          finish({ durationSeconds, width, height, thumbnailBlob: null })
          return
        }
        ctx.drawImage(video, 0, 0, cw, ch)
        canvas.toBlob(
          (blob) => {
            const validBlob = blob && blob.size > 0 && blob.size <= MAX_THUMB_BYTES ? blob : null
            finish({ durationSeconds, width, height, thumbnailBlob: validBlob })
          },
          'image/jpeg',
          0.78,
        )
      } catch {
        finish({ durationSeconds, width, height, thumbnailBlob: null })
      }
    }

    video.onerror = () => finish(partial())

    video.onloadedmetadata = () => {
      const dur = Number.isFinite(video.duration) && video.duration > 0 ? video.duration : null
      const w = video.videoWidth > 0 ? video.videoWidth : null
      const h = video.videoHeight > 0 ? video.videoHeight : null
      capturedDuration = dur
      capturedWidth = w
      capturedHeight = h
      const seekTo = dur != null ? Math.min(0.5, dur * 0.1) : 0
      video.onseeked = () => captureFrame(dur, w, h)
      try {
        if (seekTo > 0) {
          video.currentTime = seekTo
        } else {
          // Some browsers fire loadeddata without seeking from 0
          video.onloadeddata = () => captureFrame(dur, w, h)
          if (video.readyState >= 2) captureFrame(dur, w, h)
        }
      } catch {
        finish({ durationSeconds: dur, width: w, height: h, thumbnailBlob: null })
      }
    }

    video.src = objectUrl
  })
}

/** Direct PUT upload to a presigned R2 URL with real upload progress (0..100). */
export function putBlobToSignedUrl(
  url: string,
  headers: Record<string, string>,
  body: Blob,
  onProgress?: (percent: number) => void,
): Promise<void> {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest()
    xhr.open('PUT', url, true)
    for (const [k, v] of Object.entries(headers)) {
      xhr.setRequestHeader(k, v)
    }
    xhr.upload.onprogress = (ev) => {
      if (ev.lengthComputable && ev.total > 0 && onProgress) {
        onProgress(Math.min(99, Math.round((ev.loaded / ev.total) * 100)))
      }
    }
    xhr.onload = () => {
      if (xhr.status >= 200 && xhr.status < 300) {
        onProgress?.(100)
        resolve()
      } else {
        reject(new Error(`Storage upload failed (${xhr.status})`))
      }
    }
    xhr.onerror = () => reject(new Error('Network error while uploading video'))
    xhr.onabort = () => reject(new Error('Video upload cancelled'))
    xhr.send(body)
  })
}
