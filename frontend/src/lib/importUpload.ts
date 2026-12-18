/**
 * Sending import files with progress. XMLHttpRequest, because fetch has no
 * upload progress; on iOS nativeFetch patches XHR to add the origin and the
 * bearer token, the same as fetch.
 *
 * Failures reject with ApiRequestError (status, code, detail), the same
 * shape the api client throws, so the coded copy in importErrors applies to
 * both. A request that never got an answer rejects with a TypeError, which
 * reads as "the connection dropped".
 */
import { api, ApiRequestError } from './api'

export class UploadAborted extends Error {
  constructor() { super('aborted'); this.name = 'UploadAborted' }
}

interface Sent { status: number; body: unknown }

export function xhrSend(opts: {
  method: 'POST' | 'PUT'
  url: string
  body: Blob | FormData
  contentType?: string
  onProgress?: (loaded: number, total: number) => void
  signal?: AbortSignal
  /** Statuses that resolve rather than reject (the chunked upload's 409). */
  accept?: number[]
}): Promise<Sent> {
  return new Promise((resolve, reject) => {
    if (opts.signal?.aborted) return reject(new UploadAborted())
    const xhr = new XMLHttpRequest()
    xhr.upload.addEventListener('progress', (e) => {
      if (e.lengthComputable) opts.onProgress?.(e.loaded, e.total)
    })
    xhr.addEventListener('load', () => {
      let body: unknown = null
      try { body = JSON.parse(xhr.responseText) } catch { /* not JSON */ }
      if ((xhr.status >= 200 && xhr.status < 300) || opts.accept?.includes(xhr.status)) {
        resolve({ status: xhr.status, body })
        return
      }
      const b = body as { code?: unknown; detail?: unknown } | null
      reject(new ApiRequestError(xhr.status,
        typeof b?.code === 'string' ? b.code : null,
        typeof b?.detail === 'string' ? b.detail : null))
    })
    xhr.addEventListener('error', () => reject(new TypeError('Network error during upload')))
    xhr.addEventListener('abort', () => reject(new UploadAborted()))
    opts.signal?.addEventListener('abort', () => xhr.abort(), { once: true })
    xhr.open(opts.method, opts.url)
    if (opts.contentType) xhr.setRequestHeader('Content-Type', opts.contentType)
    xhr.setRequestHeader('Accept', 'application/json')
    xhr.withCredentials = true
    xhr.send(opts.body)
  })
}

/** What finishing a genome upload returns. */
export interface DispatchResult {
  job_id: string
  status: string
  duplicate: boolean
  message?: string
}

/** Send a genome to the server in pieces.
 *
 *  Cloudflare refuses any single request over 100 MB at the edge, before the
 *  app sees it, and under HTTP/2 the browser reports that with no reason at
 *  all — a genome upload simply did nothing. So the file goes up as a series
 *  of PUTs of the size the server asks for, each appended to a part file the
 *  server keeps under a session id, and a final call turns that into the
 *  same job a one-shot upload would have started.
 *
 *  A piece that fails is retried; a piece the server already has comes back
 *  as a 409 carrying the server's offset, and the loop resumes from there.
 *  Aborting deletes the session.
 */
export async function uploadGenomeInPieces(
  file: File, onProgress: (percent: number) => void, signal?: AbortSignal,
): Promise<DispatchResult> {
  const session = await api.post<{ session_id: string; chunk_size: number }>(
    '/api/upload/dna/chunked',
    { filename: file.name, size: file.size },
  )
  const { session_id: id, chunk_size: chunkSize } = session
  const drop = () => api.delete(`/api/upload/dna/chunked/${id}`).catch(() => undefined)

  let offset = 0
  try {
    while (offset < file.size) {
      const end = Math.min(offset + chunkSize, file.size)
      let attempts = 0
      for (;;) {
        try {
          const r = await xhrSend({
            method: 'PUT', url: `/api/upload/dna/chunked/${id}?offset=${offset}`,
            body: file.slice(offset, end), contentType: 'application/octet-stream', signal,
            accept: [409],
            onProgress: (loaded) => onProgress(Math.round(((offset + loaded) / file.size) * 100)),
          })
          const b = r.body as { received?: number; detail?: { received?: number } } | null
          const received = r.status === 409 ? b?.detail?.received : b?.received
          // A reply that moves nothing forward (a 409 at the same offset, a
          // server that kept none of the bytes) is a failed attempt, or this
          // loop would send the same piece forever.
          if (typeof received !== 'number' || received <= offset) {
            throw new ApiRequestError(0, 'upload_interrupted', null)
          }
          offset = received
          break
        } catch (err) {
          if (err instanceof UploadAborted) throw err
          if (err instanceof ApiRequestError && err.status === 413) throw err
          if (++attempts >= 3) throw err
        }
      }
    }
  } catch (err) {
    await drop()
    throw err
  }
  onProgress(100)
  return api.post<DispatchResult>(`/api/upload/dna/chunked/${id}/finish`)
}
