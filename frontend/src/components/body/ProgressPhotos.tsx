import { useEffect, useMemo, useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { LoadingSpinner } from '../common/LoadingSpinner'
import { AuthedImage } from '../common/AuthedImage'
import { ModalDialog } from '../common/ModalDialog'
import { CardAddButton } from '../common/CardAddButton'
import { ACTION_PILL_CLS, FIELD_CLS, SECONDARY_PILL_CLS, togglePillCls } from '../common/controls'
import { localDay } from '../../hooks/useToday'
import { formatDay } from '../../lib/datetime'
import { withUnit } from '../../lib/bodyTrend'
import { chartBodyWeightToKg, formatBodyWeightDelta, type BodyWeightUnit } from '../../lib/units'

/**
 * Progress photos, take two. The first attempt stored one body-fat number
 * per photo and died of its own noise — visual estimation is honestly
 * ±2–3%, so per-photo points read as random jumps and the feature lost
 * trust before the table had a single row in it.
 *
 * v3 makes photo estimates an independent visual body-composition indicator:
 *   * The photos are the product — the timeline and the A/B compare are the
 *     value, and they need no model at all.
 *   * The estimate is an independent visual RANGE with visible markers,
 *     never anchored on scale bioimpedance, using prior photos for continuity
 *     to filter short-term bloating, hydration, and lighting swings.
 *   * Capture consistency beats model quality: the camera modal overlays the
 *     previous photo as a ghost so pose and framing match shot to shot.
 */

export interface ProgressPhoto {
  id: number
  photo_date: string
  estimated_bf_pct?: number | null
  bf_low: number | null
  bf_high: number | null
  markers: string[]
  claude_analysis: string | null
}

export interface PhotoTrendLookup {
  weight: Map<string, number>
  fat: Map<string, number>
  wu: BodyWeightUnit
}

export function useProgressPhotosList() {
  return useQuery({
    queryKey: ['progress-photos'],
    queryFn: async (): Promise<ProgressPhoto[]> => {
      const r = await fetch('/api/progress-photos', { credentials: 'include' })
      if (!r.ok) throw new Error(`photos ${r.status}`)
      return r.json()
    },
  })
}

function rangeLabel(p: ProgressPhoto): string | null {
  if (p.bf_low != null && p.bf_high != null) {
    const lo = Math.min(p.bf_low, p.bf_high).toFixed(0)
    const hi = Math.max(p.bf_low, p.bf_high).toFixed(0)
    return lo === hi ? `${lo}%` : `${lo}–${hi}%`
  }
  if (p.estimated_bf_pct != null) return `${p.estimated_bf_pct.toFixed(0)}%`
  return null
}

function fmtPhotoDate(day: string, thisYear: string): string {
  const sameYear = day.slice(0, 4) === thisYear
  return formatDay(day, sameYear ? { month: 'short', day: 'numeric' } : { month: 'short', day: 'numeric', year: '2-digit' })
}

function dayDiff(a: string, b: string): number {
  return Math.round((Date.parse(`${a}T00:00:00Z`) - Date.parse(`${b}T00:00:00Z`)) / 86_400_000)
}

/** Pick quick compare shortcuts (~30d, ~90d, earliest/latest) from all other photos. */
export function compareShortcuts(selected: ProgressPhoto, all: ProgressPhoto[]): { label: string; photo: ProgressPhoto }[] {
  const others = all.filter((p) => p.id !== selected.id)
  if (!others.length) return []
  const seen = new Set<number>()
  const out: { label: string; photo: ProgressPhoto }[] = []
  const pickNearest = (targetDays: number, label: string) => {
    let best: ProgressPhoto | null = null
    let bestErr = Infinity
    for (const p of others) {
      const diff = dayDiff(selected.photo_date, p.photo_date)
      if (diff < targetDays * 0.5 || diff > targetDays * 1.75) continue
      const err = Math.abs(diff - targetDays)
      if (err < bestErr) {
        bestErr = err
        best = p
      }
    }
    if (best && !seen.has(best.id)) {
      seen.add(best.id)
      out.push({ label, photo: best })
    }
  }
  pickNearest(30, 'vs ~30d')
  pickNearest(90, 'vs ~90d')
  const oldest = others[others.length - 1]
  if (oldest && oldest.photo_date < selected.photo_date && !seen.has(oldest.id)) {
    seen.add(oldest.id)
    out.push({ label: 'vs earliest', photo: oldest })
  }
  const newest = others[0]
  if (newest && newest.photo_date > selected.photo_date && !seen.has(newest.id)) {
    seen.add(newest.id)
    out.push({ label: 'vs latest', photo: newest })
  }
  // If all photos are on the same day or close together, offer the most recent other shot.
  if (!out.length && others[0]) {
    out.push({ label: `vs ${fmtPhotoDate(others[0].photo_date, localDay().slice(0, 4))}`, photo: others[0] })
  }
  return out
}

// ── Capture modal: camera + ghost of the previous photo + library upload ─────

function CaptureModal({
  ghostId,
  onClose,
  onCaptured,
}: {
  ghostId: number | null
  onClose: () => void
  onCaptured: (blob: Blob, photoDate: string) => void
}) {
  const videoRef = useRef<HTMLVideoElement>(null)
  const streamRef = useRef<MediaStream | null>(null)
  const [cameraFailed, setCameraFailed] = useState(false)
  const [photoDate, setPhotoDate] = useState(localDay())
  const fileRef = useRef<HTMLInputElement>(null)

  useEffect(() => {
    let cancelled = false
    navigator.mediaDevices
      // Rear camera: these are mirror shots, so the phone faces the mirror
      // and the selfie cam would film the bathroom wall. `ideal` (not
      // `exact`) so a laptop with only a front camera still gets a stream.
      ?.getUserMedia({ video: { facingMode: { ideal: 'environment' } }, audio: false })
      .then((stream) => {
        if (cancelled) {
          stream.getTracks().forEach((t) => t.stop())
          return
        }
        streamRef.current = stream
        if (videoRef.current) videoRef.current.srcObject = stream
      })
      .catch(() => setCameraFailed(true))
    return () => {
      cancelled = true
      streamRef.current?.getTracks().forEach((t) => t.stop())
    }
  }, [])

  const shoot = () => {
    const video = videoRef.current
    if (!video || !video.videoWidth) return
    const canvas = document.createElement('canvas')
    canvas.width = video.videoWidth
    canvas.height = video.videoHeight
    canvas.getContext('2d')!.drawImage(video, 0, 0)
    canvas.toBlob((blob) => blob && onCaptured(blob, photoDate), 'image/jpeg', 0.9)
  }

  return (
    <ModalDialog
      mobileSheet
      onClose={onClose}
      ariaLabel="New Progress Photo"
      className="sm:max-w-md backdrop:bg-black/80"
    >
      <div className="bg-white dark:bg-black rounded-t-2xl sm:rounded-2xl border border-neutral-200 dark:border-neutral-800 overflow-hidden w-full max-h-[calc(100dvh-2rem-env(safe-area-inset-top,0px)-env(safe-area-inset-bottom,0px))] flex flex-col pb-[env(safe-area-inset-bottom,0px)] sm:pb-0">
        <div className="sm:hidden flex justify-center pt-2 pb-1 shrink-0" aria-hidden="true">
          <div className="w-8 h-1 rounded-full bg-neutral-200 dark:bg-neutral-800" />
        </div>
        <div className="px-4 py-2.5 border-b border-neutral-100 dark:border-neutral-800 flex items-center justify-between gap-2 shrink-0">
          <div className="min-w-0">
            <h3 className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white">
              New Progress Photo
            </h3>
            <span className="block text-[10px] uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500">
              match the ghost · morning, before food
            </span>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close"
            className="shrink-0 inline-flex items-center justify-center min-h-[36px] sm:min-h-0 rounded-full border border-neutral-200 dark:border-neutral-800 px-3 py-1 text-[10px] uppercase tracking-[0.14em] text-neutral-700 dark:text-neutral-200 hover:border-neutral-900 dark:hover:border-white transition-colors"
          >
            Close ✕
          </button>
        </div>

        <input
          ref={fileRef}
          type="file"
          accept="image/*"
          className="hidden"
          onChange={(e) => {
            const f = e.target.files?.[0]
            if (f) onCaptured(f, photoDate)
          }}
        />

        {!cameraFailed ? (
          <div className="relative bg-black flex-1 min-h-0 aspect-[3/4] max-h-[60dvh] mx-auto w-full">
            {/* No preview mirroring: the bathroom mirror already flips the
                image, and the rear camera sees exactly that. Flipping here
                would double-reverse the pose against the ghost overlay. */}
            <video
              ref={videoRef}
              autoPlay
              playsInline
              muted
              className="absolute inset-0 w-full h-full object-cover"
            />
            {/* The previous photo, faint, for framing consistency. */}
            {ghostId != null && (
              <AuthedImage
                src={`/api/progress-photos/${ghostId}/image`}
                alt=""
                className="absolute inset-0 w-full h-full object-cover opacity-30 pointer-events-none"
                fallback={null}
              />
            )}
            <button
              type="button"
              aria-label="Capture photo"
              onClick={shoot}
              className="absolute bottom-4 left-1/2 -translate-x-1/2 w-14 h-14 rounded-full bg-white border-4 border-neutral-300 hover:scale-105 transition-transform"
              title="Capture"
            />
          </div>
        ) : (
          <div className="p-6 text-center space-y-3">
            <p className="text-sm text-neutral-500 dark:text-neutral-400">
              Camera unavailable — upload a photo instead.
            </p>
            <button
              type="button"
              onClick={() => fileRef.current?.click()}
              className={ACTION_PILL_CLS}
            >
              Choose photo
            </button>
          </div>
        )}

        <div className="px-4 py-2.5 border-t border-neutral-100 dark:border-neutral-800 flex items-center justify-between gap-3 shrink-0">
          <label className="flex items-center gap-2 text-[10px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
            <span>Date</span>
            <input
              type="date"
              value={photoDate}
              max={localDay()}
              onChange={(e) => e.target.value && setPhotoDate(e.target.value)}
              className={`${FIELD_CLS} py-1 px-2 text-xs tabular-nums`}
            />
          </label>
          {!cameraFailed && (
            <button
              type="button"
              onClick={() => fileRef.current?.click()}
              className={SECONDARY_PILL_CLS}
            >
              Upload file
            </button>
          )}
        </div>
      </div>
    </ModalDialog>
  )
}

// ── Compare: A/B slider OR side-by-side between any two dates ───────────────

function CompareModal({
  a,
  b,
  trendByDate,
  onClose,
}: {
  a: ProgressPhoto
  b: ProgressPhoto
  trendByDate?: PhotoTrendLookup
  onClose: () => void
}) {
  const [pos, setPos] = useState(50)
  const [mode, setMode] = useState<'slider' | 'side'>('side')
  const thisYear = localDay().slice(0, 4)
  // Older on the left, newer on the right.
  const [left, right] = a.photo_date <= b.photo_date ? [a, b] : [b, a]

  const lw = trendByDate?.weight.get(left.photo_date) ?? null
  const rw = trendByDate?.weight.get(right.photo_date) ?? null
  const lf = trendByDate?.fat.get(left.photo_date) ?? null
  const rf = trendByDate?.fat.get(right.photo_date) ?? null
  const wu = trendByDate?.wu ?? 'kg'
  const bfDiffRaw = lf != null && rf != null ? rf - lf : null
  const bfDiffText =
    bfDiffRaw == null
      ? null
      : Math.abs(bfDiffRaw) < 0.05
        ? 'scale BF 0.0 pts'
        : `scale BF ${bfDiffRaw > 0 ? '+' : '−'}${Math.abs(bfDiffRaw).toFixed(1)} pts`
  const deltaParts = [
    lw != null && rw != null && `scale ${formatBodyWeightDelta(chartBodyWeightToKg(rw - lw, wu), wu)}`,
    bfDiffText,
  ].filter(Boolean)

  return (
    <ModalDialog
      mobileSheet
      onClose={onClose}
      ariaLabel={`Compare progress photos ${left.photo_date} and ${right.photo_date}`}
      className="sm:max-w-2xl backdrop:bg-black/80"
    >
      <div className="bg-white dark:bg-black rounded-t-2xl sm:rounded-2xl border border-neutral-200 dark:border-neutral-800 overflow-hidden w-full max-h-[calc(100dvh-2rem-env(safe-area-inset-top,0px)-env(safe-area-inset-bottom,0px))] flex flex-col pb-[env(safe-area-inset-bottom,0px)] sm:pb-0">
        <div className="sm:hidden flex justify-center pt-2 pb-1 shrink-0" aria-hidden="true">
          <div className="w-8 h-1 rounded-full bg-neutral-200 dark:bg-neutral-800" />
        </div>
        <div className="px-4 py-2.5 border-b border-neutral-100 dark:border-neutral-800 flex items-center justify-between gap-3 shrink-0 flex-wrap">
          <div className="min-w-0">
            <div className="flex items-center gap-2 flex-wrap text-[10px] uppercase tracking-[0.14em] tabular-nums text-neutral-500 dark:text-neutral-400">
              <span>
                {fmtPhotoDate(left.photo_date, thisYear)}
                {lw != null && ` · ${withUnit(lw, 'mass', wu)}`}
                {rangeLabel(left) && ` · photo ${rangeLabel(left)}`}
              </span>
              <span className="text-neutral-300 dark:text-neutral-700">→</span>
              <span>
                {fmtPhotoDate(right.photo_date, thisYear)}
                {rw != null && ` · ${withUnit(rw, 'mass', wu)}`}
                {rangeLabel(right) && ` · photo ${rangeLabel(right)}`}
              </span>
            </div>
            {deltaParts.length > 0 && (
              <div className="mt-0.5 text-[10px] uppercase tracking-[0.14em] tabular-nums text-neutral-900 dark:text-white font-semibold">
                {deltaParts.join(' · ')}
              </div>
            )}
          </div>
          <div className="flex items-center gap-1.5 shrink-0">
            <button
              type="button"
              onClick={() => setMode('side')}
              aria-pressed={mode === 'side'}
              className={togglePillCls(mode === 'side')}
            >
              Side by side
            </button>
            <button
              type="button"
              onClick={() => setMode('slider')}
              aria-pressed={mode === 'slider'}
              className={togglePillCls(mode === 'slider')}
            >
              Slider
            </button>
            <button
              type="button"
              autoFocus
              onClick={onClose}
              aria-label="Close"
              className="shrink-0 inline-flex items-center justify-center min-h-[36px] sm:min-h-0 rounded-full border border-neutral-200 dark:border-neutral-800 px-3 py-1 text-[10px] uppercase tracking-[0.14em] text-neutral-700 dark:text-neutral-200 hover:border-neutral-900 dark:hover:border-white transition-colors"
            >
              Close ✕
            </button>
          </div>
        </div>

        {mode === 'side' ? (
          <div className="flex-1 min-h-0 bg-neutral-950 grid grid-cols-2 gap-px overflow-hidden">
            {[left, right].map((p) => (
              <div key={p.id} className="relative bg-neutral-950 flex flex-col items-center justify-center p-2 min-h-0">
                <AuthedImage
                  src={`/api/progress-photos/${p.id}/image`}
                  alt={p.photo_date}
                  className="max-w-full max-h-[58dvh] w-auto h-auto object-contain rounded"
                  fallback={null}
                />
                <div className="mt-1.5 text-[10px] uppercase tracking-[0.14em] tabular-nums text-neutral-400">
                  {fmtPhotoDate(p.photo_date, thisYear)}
                  {rangeLabel(p) ? ` · ${rangeLabel(p)}` : ''}
                </div>
              </div>
            ))}
          </div>
        ) : (
          <>
            <div className="relative flex-1 min-h-0 bg-neutral-950 select-none overflow-hidden flex items-center justify-center">
              <div className="relative w-full h-[58dvh] max-h-[560px]">
                <AuthedImage
                  src={`/api/progress-photos/${left.id}/image`}
                  alt={left.photo_date}
                  className="absolute inset-0 w-full h-full object-contain"
                  fallback={null}
                />
                <AuthedImage
                  src={`/api/progress-photos/${right.id}/image`}
                  alt={right.photo_date}
                  className="absolute inset-0 w-full h-full object-contain"
                  fallback={null}
                  style={{ clipPath: `inset(0 0 0 ${pos}%)` }}
                />
                <div
                  className="absolute top-0 bottom-0 w-px bg-white/80 pointer-events-none"
                  style={{ left: `${pos}%` }}
                />
              </div>
            </div>
            <div className="p-3 shrink-0 border-t border-neutral-100 dark:border-neutral-800">
              <input
                type="range"
                min={0}
                max={100}
                value={pos}
                onChange={(e) => setPos(Number(e.target.value))}
                aria-label="Before and after comparison position"
                className="w-full accent-neutral-900 dark:accent-white"
              />
            </div>
          </>
        )}
      </div>
    </ModalDialog>
  )
}

// ── The section ──────────────────────────────────────────────────────────────

export function ProgressPhotosSection({
  trendByDate,
  selectedPhotoId = null,
  onClearSelectedPhoto,
}: {
  trendByDate?: PhotoTrendLookup
  selectedPhotoId?: number | null
  onClearSelectedPhoto?: () => void
} = {}) {
  const queryClient = useQueryClient()
  const { data: photos, isLoading } = useProgressPhotosList()
  const [capturing, setCapturing] = useState(false)
  const [selected, setSelected] = useState<ProgressPhoto | null>(null)
  const [compareWith, setCompareWith] = useState<ProgressPhoto | null>(null)
  const [confirmDelete, setConfirmDelete] = useState(false)
  const thisYear = localDay().slice(0, 4)

  // Open a photo clicked from the chart spine.
  useEffect(() => {
    if (selectedPhotoId == null || !photos) return
    const hit = photos.find((p) => p.id === selectedPhotoId)
    if (hit) {
      setCompareWith(null)
      setConfirmDelete(false)
      setSelected(hit)
    }
    onClearSelectedPhoto?.()
  }, [selectedPhotoId, photos, onClearSelectedPhoto])

  const upload = useMutation({
    mutationFn: async ({ blob, photoDate }: { blob: Blob; photoDate: string }) => {
      const form = new FormData()
      const filename = blob instanceof File && blob.name ? blob.name : 'progress.jpg'
      form.append('file', blob, filename)
      // A photo taken at 9pm in New York is not tomorrow's photo.
      form.append('photo_date', photoDate)
      const r = await fetch('/api/progress-photos/upload', {
        method: 'POST',
        body: form,
        credentials: 'include',
      })
      if (!r.ok) {
        const err = await r.json().catch(() => null)
        throw new Error(err?.detail || `Upload failed (${r.status})`)
      }
      return r.json()
    },
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ['progress-photos'] }),
  })

  const remove = useMutation({
    mutationFn: async (id: number) => {
      const r = await fetch(`/api/progress-photos/${id}`, {
        method: 'DELETE',
        credentials: 'include',
      })
      if (!r.ok) {
        const err = await r.json().catch(() => null)
        throw new Error(err?.detail || `Delete failed (${r.status})`)
      }
      return r.json()
    },
    onSuccess: () => {
      setConfirmDelete(false)
      setSelected(null)
      queryClient.invalidateQueries({ queryKey: ['progress-photos'] })
    },
  })

  const reanalyze = useMutation({
    mutationFn: async (id: number): Promise<ProgressPhoto> => {
      const r = await fetch(`/api/progress-photos/${id}/reanalyze`, {
        method: 'POST',
        credentials: 'include',
      })
      if (!r.ok) {
        const err = await r.json().catch(() => null)
        throw new Error(err?.detail || `Re-analysis failed (${r.status})`)
      }
      return r.json()
    },
    onSuccess: (updated) => {
      setSelected((cur) => (cur && cur.id === updated.id ? { ...cur, ...updated } : cur))
      queryClient.invalidateQueries({ queryKey: ['progress-photos'] })
    },
  })

  const latest = photos?.[0] ?? null
  const earliest = photos && photos.length > 1 ? photos[photos.length - 1] : null
  const shortcuts = useMemo(
    () => (selected && photos ? compareShortcuts(selected, photos) : []),
    [selected, photos],
  )

  const closeDetail = () => {
    if (remove.isPending || reanalyze.isPending) return
    remove.reset()
    reanalyze.reset()
    setSelected(null)
    setConfirmDelete(false)
  }

  return (
    <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 overflow-hidden">
      <div className="px-4 py-2.5 border-b border-neutral-100 dark:border-neutral-800 flex items-center justify-between gap-2">
        <h2 className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white whitespace-nowrap">
          Progress Photos
        </h2>
        <div className="flex items-center gap-2.5 shrink-0">
          {latest && earliest && (
            <button
              type="button"
              onClick={() => {
                setSelected(latest)
                setCompareWith(earliest)
              }}
              className="text-[10px] uppercase tracking-[0.14em] whitespace-nowrap text-neutral-500 dark:text-neutral-400 hover:text-neutral-900 dark:hover:text-white transition-colors"
            >
              Compare<span className="hidden sm:inline"> first &amp; latest</span>
            </button>
          )}
          <span className="text-[10px] uppercase tracking-[0.14em] tabular-nums whitespace-nowrap text-neutral-500 dark:text-neutral-400">
            {photos?.length ?? 0}<span className="hidden sm:inline"> photos</span>
          </span>
          <CardAddButton label="New progress photo" onClick={() => setCapturing(true)} />
        </div>
      </div>

      {upload.isPending && (
        <div className="px-4 py-2 border-b border-neutral-100 dark:border-neutral-800 flex items-center gap-2 text-xs text-neutral-500 dark:text-neutral-400">
          <LoadingSpinner size="sm" />
          Uploading and estimating…
        </div>
      )}
      {upload.isError && (
        <div role="alert" className="px-4 py-2 border-b border-neutral-100 dark:border-neutral-800 flex items-center justify-between gap-2 text-xs text-red-600 dark:text-red-400">
          <span>{(upload.error as Error)?.message || 'Upload failed.'}</span>
          <button
            type="button"
            onClick={() => upload.reset()}
            className="text-[10px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400 hover:text-neutral-900 dark:hover:text-white"
          >
            Dismiss
          </button>
        </div>
      )}

      {isLoading ? (
        <div className="p-6"><LoadingSpinner size="sm" /></div>
      ) : !photos || photos.length === 0 ? (
        <div className="p-6 text-center">
          <p className="text-sm text-neutral-500 dark:text-neutral-400 max-w-md mx-auto">
            No photos yet. Same mirror, same pose, morning before food — monthly is plenty.
            The camera will overlay your previous photo as a ghost so framing stays consistent.
          </p>
        </div>
      ) : (
        <div className="p-3">
          <div className="flex gap-2.5 overflow-x-auto pb-1">
            {photos.map((p) => {
              const wt = trendByDate?.weight.get(p.photo_date)
              return (
                <button
                  key={p.id}
                  onClick={() => {
                    remove.reset()
                    reanalyze.reset()
                    setConfirmDelete(false)
                    setSelected(p)
                  }}
                  className="shrink-0 text-left group w-24"
                >
                  <AuthedImage
                    src={`/api/progress-photos/${p.id}/image`}
                    alt={p.photo_date}
                    className="w-24 h-32 object-cover rounded-lg border border-neutral-200 dark:border-neutral-800 group-hover:border-neutral-900 dark:group-hover:border-white transition-colors"
                  />
                  <div className="mt-1 text-[10px] tabular-nums text-neutral-500 dark:text-neutral-400 truncate">
                    {fmtPhotoDate(p.photo_date, thisYear)}
                  </div>
                  <div className="text-[10px] tabular-nums text-neutral-900 dark:text-white truncate">
                    {[wt != null && withUnit(wt, 'mass', trendByDate?.wu ?? 'kg'), rangeLabel(p)]
                      .filter(Boolean)
                      .join(' · ') || '—'}
                  </div>
                </button>
              )
            })}
          </div>
        </div>
      )}

      {/* Detail: markers, analysis, delete, and compare against any photo. */}
      {selected && !compareWith && (
        <ModalDialog
          mobileSheet
          closedby={remove.isPending || reanalyze.isPending ? 'none' : 'any'}
          onClose={closeDetail}
          ariaLabel={`Progress photo ${selected.photo_date}`}
          className="sm:max-w-lg backdrop:bg-black/80"
        >
          <div className="bg-white dark:bg-black rounded-t-2xl sm:rounded-2xl border border-neutral-200 dark:border-neutral-800 overflow-hidden w-full max-h-[calc(100dvh-2rem-env(safe-area-inset-top,0px)-env(safe-area-inset-bottom,0px))] flex flex-col pb-[env(safe-area-inset-bottom,0px)] sm:pb-0">
            <div className="sm:hidden flex justify-center pt-2 pb-1 shrink-0" aria-hidden="true">
              <div className="w-8 h-1 rounded-full bg-neutral-200 dark:bg-neutral-800" />
            </div>
            <div className="px-4 py-2.5 border-b border-neutral-100 dark:border-neutral-800 flex items-center justify-between gap-3 shrink-0">
              <div className="flex items-baseline gap-2.5 min-w-0 flex-wrap">
                <span className="text-xs font-semibold uppercase tracking-[0.18em] tabular-nums text-neutral-900 dark:text-white">
                  {fmtPhotoDate(selected.photo_date, thisYear)}
                </span>
                {trendByDate?.weight.get(selected.photo_date) != null && (
                  <span className="text-xs tabular-nums text-neutral-500 dark:text-neutral-400">
                    {withUnit(trendByDate.weight.get(selected.photo_date)!, 'mass', trendByDate.wu)}
                  </span>
                )}
                {rangeLabel(selected) && (
                  <span className="text-xs tabular-nums font-semibold text-neutral-500 dark:text-neutral-400">
                    {rangeLabel(selected)}
                  </span>
                )}
              </div>
              <button
                type="button"
                autoFocus
                disabled={remove.isPending || reanalyze.isPending}
                onClick={closeDetail}
                aria-label="Close"
                className="shrink-0 inline-flex items-center justify-center min-h-[36px] sm:min-h-0 rounded-full border border-neutral-200 dark:border-neutral-800 px-3 py-1 text-[10px] uppercase tracking-[0.14em] text-neutral-700 dark:text-neutral-200 hover:border-neutral-900 dark:hover:border-white transition-colors disabled:opacity-50"
              >
                Close ✕
              </button>
            </div>
            <div className="flex-1 min-h-0 bg-neutral-950 flex items-center justify-center overflow-hidden p-2">
              <AuthedImage
                src={`/api/progress-photos/${selected.id}/image`}
                alt={selected.photo_date}
                className="max-w-full max-h-[54dvh] w-auto h-auto object-contain rounded"
              />
            </div>
            <div className="p-4 space-y-2.5 shrink-0 border-t border-neutral-100 dark:border-neutral-800 overflow-y-auto max-h-[32dvh]">
              {selected.markers.length > 0 && (
                <p className="text-xs leading-relaxed text-neutral-600 dark:text-neutral-400">
                  {selected.markers.join(' · ')}
                </p>
              )}
              {selected.claude_analysis && (
                <p className="text-xs leading-relaxed text-neutral-500 dark:text-neutral-400">
                  {selected.claude_analysis}
                </p>
              )}
              {(photos?.length ?? 0) > 1 && (
                <div className="flex flex-wrap items-center gap-1.5">
                  <span className="text-[10px] uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500 mr-1">
                    Compare
                  </span>
                  {shortcuts.map(({ label, photo }) => (
                    <button
                      key={photo.id}
                      type="button"
                      disabled={remove.isPending || reanalyze.isPending}
                      onClick={() => setCompareWith(photo)}
                      className="inline-flex items-center justify-center min-h-[36px] sm:min-h-0 px-2.5 py-1 rounded-full text-[10px] uppercase tracking-[0.12em] border border-neutral-200 dark:border-neutral-800 text-neutral-600 dark:text-neutral-300 hover:border-neutral-900 dark:hover:border-white transition-colors disabled:opacity-50"
                    >
                      {label}
                    </button>
                  ))}
                  <select
                    aria-label="Compare with any photo"
                    disabled={remove.isPending || reanalyze.isPending}
                    defaultValue=""
                    onChange={(e) => {
                      const hit = photos?.find((p) => String(p.id) === e.target.value)
                      if (hit) setCompareWith(hit)
                    }}
                    className={`${FIELD_CLS} py-1 px-2 text-[10px] uppercase tracking-[0.12em] tabular-nums disabled:opacity-50`}
                  >
                    <option value="" disabled>
                      Any date…
                    </option>
                    {photos!
                      .filter((p) => p.id !== selected.id)
                      .map((p) => (
                        <option key={p.id} value={p.id}>
                          {p.photo_date}{rangeLabel(p) ? ` (${rangeLabel(p)})` : ''}
                        </option>
                      ))}
                  </select>
                </div>
              )}
              {remove.isError && (
                <p role="alert" className="text-xs text-red-600 dark:text-red-400">
                  {(remove.error as Error)?.message || 'Could not delete photo.'}
                </p>
              )}
              {reanalyze.isError && (
                <p role="alert" className="text-xs text-red-600 dark:text-red-400">
                  {(reanalyze.error as Error)?.message || 'Could not re-analyze photo.'}
                </p>
              )}
              <div className="pt-1 flex items-center justify-between gap-2">
                <button
                  type="button"
                  disabled={reanalyze.isPending || remove.isPending}
                  onClick={() => {
                    reanalyze.reset()
                    reanalyze.mutate(selected.id)
                  }}
                  className="inline-flex items-center justify-center gap-1.5 min-h-[36px] sm:min-h-0 px-2.5 py-1 text-[10px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400 hover:text-neutral-900 dark:hover:text-white transition-colors disabled:opacity-50"
                >
                  {reanalyze.isPending && <LoadingSpinner size="sm" />}
                  {reanalyze.isPending ? 'Re-analyzing…' : 'Re-analyze'}
                </button>
                <div className="flex items-center gap-2">
                {!confirmDelete ? (
                  <button
                    type="button"
                    disabled={reanalyze.isPending}
                    onClick={() => {
                      remove.reset()
                      setConfirmDelete(true)
                    }}
                    className="inline-flex items-center justify-center min-h-[36px] sm:min-h-0 px-2.5 py-1 text-[10px] uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500 hover:text-red-600 dark:hover:text-red-400 transition-colors disabled:opacity-50"
                  >
                    Delete photo
                  </button>
                ) : (
                  <>
                    <button
                      type="button"
                      disabled={remove.isPending}
                      onClick={() => {
                        remove.reset()
                        setConfirmDelete(false)
                      }}
                      className={`${SECONDARY_PILL_CLS} disabled:opacity-50`}
                    >
                      Cancel
                    </button>
                    <button
                      type="button"
                      disabled={remove.isPending}
                      onClick={() => remove.mutate(selected.id)}
                      className="inline-flex items-center justify-center min-h-[36px] sm:min-h-0 px-3 py-1 rounded-full text-[10px] uppercase tracking-[0.14em] border border-red-300 dark:border-red-800 text-red-600 dark:text-red-400 hover:border-red-600 dark:hover:border-red-400 transition-colors disabled:opacity-50"
                    >
                      {remove.isPending ? 'Deleting…' : 'Confirm delete'}
                    </button>
                  </>
                )}
                </div>
              </div>
            </div>
          </div>
        </ModalDialog>
      )}

      {selected && compareWith && (
        <CompareModal
          a={selected}
          b={compareWith}
          trendByDate={trendByDate}
          onClose={() => {
            remove.reset()
            reanalyze.reset()
            setCompareWith(null)
            setSelected(null)
          }}
        />
      )}

      {capturing && (
        <CaptureModal
          ghostId={latest?.id ?? null}
          onClose={() => setCapturing(false)}
          onCaptured={(blob, photoDate) => {
            setCapturing(false)
            upload.mutate({ blob, photoDate })
          }}
        />
      )}
    </div>
  )
}
