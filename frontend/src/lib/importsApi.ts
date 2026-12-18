/**
 * Unified Imports v2 API client & shared chunked upload transport (HUD-513/515/516).
 */

import { api, ApiRequestError } from './api'
import { xhrSend, UploadAborted } from './importUpload'

export type ImportDomain = 'genome' | 'array' | 'lab' | 'food' | 'workouts' | 'imaging' | 'depth'
export type ImportStatus = 'queued' | 'running' | 'awaiting_confirmation' | 'completed' | 'failed' | 'canceled'
export type StageStatus = 'pending' | 'running' | 'completed' | 'failed' | 'skipped' | 'canceled'

export interface ImportStage {
  key: string
  label: string
  status: StageStatus
  started_at: string | null
  completed_at: string | null
  detail: string | null
  current: number | null
  total: number | null
}

export interface FoodConflictDay {
  date: string
  existing_kcal: number | null
  file_kcal: number | null
  existing_sources?: string[]
}

export interface FoodPreviewSummary {
  vendor?: string
  vendor_label?: string
  container?: string | null
  granularity?: string | string[]
  granularity_label?: string | string[]
  date_from?: string | null
  date_to?: string | null
  days?: number
  rows?: number
  skipped?: Record<string, number>
  energy_unit?: string
  energy_unit_source?: string
  median_day_kcal?: number | null
  conflicts?: FoodConflictDay[]
  conflicts_message?: string | null
}

export interface ImportJob {
  id: string
  source: 'import_jobs' | 'upload_jobs'
  legacy_id?: string
  domain: ImportDomain
  job_type: string
  status: ImportStatus
  filename: string
  secondary_filename: string | null
  stages: ImportStage[]
  current_stage: string | null
  progress_current: number
  progress_total: number
  status_line: string | null
  error_code: string | null
  can_retry: boolean
  can_cancel: boolean
  cancel_requested: boolean
  data_ready_at: string | null
  result_summary: Record<string, unknown> | null
  heartbeat_at: string | null
  created_at: string | null
  started_at: string | null
  completed_at: string | null
  updated_at: string | null
}

export interface UnifiedImportsResponse {
  imports: ImportJob[]
  active_count: number
}

export const ACTIVE_IMPORT_STATUSES = new Set<ImportStatus>(['queued', 'running', 'awaiting_confirmation'])

export function isImportActive(job: Pick<ImportJob, 'status'>): boolean {
  return ACTIVE_IMPORT_STATUSES.has(job.status)
}

export const DOMAIN_LABEL: Record<ImportDomain, string> = {
  genome: 'Whole genome',
  array: 'DNA array',
  lab: 'Lab report',
  food: 'Food log',
  workouts: 'Strong workouts',
  imaging: 'Imaging',
  depth: 'Read depth',
}

export const DOMAIN_ROUTE: Record<ImportDomain, { path: string; label: string }> = {
  genome: { path: '/dna', label: 'Open DNA' },
  array: { path: '/dna', label: 'Open DNA' },
  depth: { path: '/dna', label: 'Open DNA' },
  lab: { path: '/blood', label: 'Open Labs' },
  food: { path: '/food', label: 'Open Food' },
  workouts: { path: '/workouts', label: 'Open Workouts' },
  imaging: { path: '/imaging', label: 'Open Imaging' },
}

export async function fetchImports(limit = 50): Promise<UnifiedImportsResponse> {
  const data = await api.get<Partial<UnifiedImportsResponse>>(`/api/imports?limit=${limit}`)
  const imports = Array.isArray(data?.imports) ? data.imports : []
  const active_count = typeof data?.active_count === 'number'
    ? data.active_count
    : imports.filter(isImportActive).length
  return { imports, active_count }
}

export async function cancelImportJob(jobId: string): Promise<ImportJob> {
  return api.post<ImportJob>(`/api/imports/${encodeURIComponent(jobId)}/cancel`, {})
}

export async function retryImportJob(jobId: string): Promise<ImportJob> {
  return api.post<ImportJob>(`/api/imports/${encodeURIComponent(jobId)}/retry`, {})
}

export async function confirmFoodImportJob(
  jobId: string,
  payload: { choices: Record<string, 'skip' | 'alongside'>; energy_unit?: 'kcal' | 'kj' | 'kJ' },
): Promise<ImportJob> {
  return api.post<ImportJob>(`/api/imports/${encodeURIComponent(jobId)}/confirm`, payload)
}

const PIECE_ATTEMPTS = 3
const RETRY_DELAY_MS = [1000, 3000]

const sleep = (ms: number, signal?: AbortSignal) => new Promise<void>((resolve, reject) => {
  if (signal?.aborted) { reject(new UploadAborted()); return }
  const t = setTimeout(resolve, ms)
  signal?.addEventListener('abort', () => { clearTimeout(t); reject(new UploadAborted()) }, { once: true })
})

async function uploadOneChunkedSession(
  file: File,
  meta: { domain: ImportDomain; jobType?: string; options?: Record<string, unknown> },
  onBytes: (sent: number) => void,
  signal?: AbortSignal,
): Promise<string> {
  if (signal?.aborted) throw new UploadAborted()
  const start = await api.post<{ session_id: string; chunk_size: number; received?: number }>(
    '/api/imports/chunked',
    {
      domain: meta.domain,
      filename: file.name,
      size: file.size,
      ...(meta.jobType ? { job_type: meta.jobType } : {}),
      ...(meta.options ? { options: meta.options } : {}),
    },
  )
  const sid = start.session_id
  const chunkSize = start.chunk_size || 32 * 1024 * 1024
  let offset = start.received || 0
  onBytes(offset)

  try {
    while (offset < file.size) {
      const end = Math.min(offset + chunkSize, file.size)
      const piece = file.slice(offset, end)
      let done = false
      let lastErr: unknown
      for (let attempt = 0; attempt < PIECE_ATTEMPTS && !done; attempt++) {
        if (attempt > 0) await sleep(RETRY_DELAY_MS[attempt - 1] ?? 3000, signal)
        try {
          const put = await xhrSend({
            method: 'PUT',
            url: `/api/imports/chunked/${encodeURIComponent(sid)}?offset=${offset}`,
            body: piece,
            contentType: 'application/octet-stream',
            signal,
            accept: [409],
            onProgress: (loaded) => onBytes(Math.min(file.size, offset + loaded)),
          })
          const body = put.body as { received?: number; detail?: { received?: number } } | null
          if (put.status === 409) {
            const serverOff = body?.detail?.received ?? body?.received
            if (typeof serverOff === 'number' && serverOff > offset && serverOff <= file.size) {
              offset = serverOff
              onBytes(offset)
              done = true
              break
            }
            throw new ApiRequestError(409, 'upload_interrupted', 'Upload offset mismatch.')
          }
          const received = body?.received
          if (typeof received !== 'number' || received <= offset) {
            throw new ApiRequestError(0, 'upload_interrupted', null)
          }
          offset = received
          onBytes(offset)
          done = true
        } catch (err) {
          if (err instanceof UploadAborted) throw err
          lastErr = err
          const retryable = err instanceof TypeError || (err instanceof ApiRequestError && err.status >= 500)
          if (!retryable) throw err
        }
      }
      if (!done) throw lastErr
    }
    return sid
  } catch (err) {
    // Best-effort abort cleanup on server.
    void api.delete(`/api/imports/chunked/${encodeURIComponent(sid)}`).catch(() => {})
    throw err
  }
}

export interface StartChunkedImportOptions {
  domain: ImportDomain
  jobType?: string
  options?: Record<string, unknown>
  secondaryFile?: File
  onProgress?: (sentBytes: number, totalBytes: number) => void
  signal?: AbortSignal
}

/**
 * Upload one file (or a paired primary + secondary file, e.g. DICOM ZIP + report PDF)
 * through the shared `/api/imports/chunked` transport and return the queued `ImportJob`.
 */
export async function uploadFileChunked(
  file: File,
  opts: StartChunkedImportOptions,
): Promise<ImportJob> {
  const totalBytes = file.size + (opts.secondaryFile?.size ?? 0)
  let primarySent = 0
  let secondarySent = 0
  const emit = () => opts.onProgress?.(primarySent + secondarySent, totalBytes)

  const primarySid = await uploadOneChunkedSession(
    file,
    { domain: opts.domain, jobType: opts.jobType, options: opts.options },
    (sent) => { primarySent = sent; emit() },
    opts.signal,
  )

  let secondarySid: string | undefined
  if (opts.secondaryFile) {
    try {
      secondarySid = await uploadOneChunkedSession(
        opts.secondaryFile,
        { domain: opts.domain, jobType: opts.jobType },
        (sent) => { secondarySent = sent; emit() },
        opts.signal,
      )
    } catch (err) {
      void api.delete(`/api/imports/chunked/${encodeURIComponent(primarySid)}`).catch(() => {})
      throw err
    }
  }

  try {
    if (opts.signal?.aborted) throw new UploadAborted()
    return await api.post<ImportJob>(
      `/api/imports/chunked/${encodeURIComponent(primarySid)}/finish`,
      secondarySid ? { secondary_session_id: secondarySid } : undefined,
    )
  } catch (err) {
    void api.delete(`/api/imports/chunked/${encodeURIComponent(primarySid)}`).catch(() => {})
    if (secondarySid) {
      void api.delete(`/api/imports/chunked/${encodeURIComponent(secondarySid)}`).catch(() => {})
    }
    throw err
  }
}
