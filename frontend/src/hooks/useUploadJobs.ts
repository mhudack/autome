import { useQuery } from '@tanstack/react-query'
import { api } from '../lib/api'

export interface UploadJob {
  id: string
  job_type: string
  status: 'pending' | 'processing' | 'completed' | 'failed' | string
  filename: string
  file_path?: string | null
  progress_current: number
  progress_total: number
  /** While running, older servers put the status line here; on a failure it
   *  may be exception text, so it is never shown for one. */
  error_message: string | null
  /** HUD-78 Phase 0b: a closed code for a failure. Missing on older servers. */
  error_code?: string | null
  /** HUD-78 Phase 0b: the server's status line ("23andMe v5: loading 612,000
   *  calls…"). Missing on older servers, which use error_message. */
  status_line?: string | null
  created_at: string
  started_at: string | null
  completed_at: string | null
}

export const GENOME_JOB_TYPES = new Set(['vcf', 'genome', 'array'])

export function isRunning(j: UploadJob): boolean {
  return j.status === 'processing' || j.status === 'pending'
}

/** The status line of a running job, from whichever field the server sends. */
export function statusLine(j: UploadJob): string | null {
  if (!isRunning(j)) return null
  return j.status_line || j.error_message
}

/** Every import job (genome, array, VCF), newest first. Polls every 2 s
 *  while one is running (or while a newly dispatched job hasn't settled yet),
 *  and stops as soon as all jobs — including any watched job — finish. */
export function useUploadJobs(watchJobId?: string | null) {
  return useQuery<UploadJob[]>({
    queryKey: ['uploadJobs'],
    queryFn: () => api.get<UploadJob[]>('/api/upload/jobs'),
    refetchInterval: (q) => {
      const rows = q.state.data ?? []
      if (rows.some(isRunning)) return 2000
      if (watchJobId) {
        const w = rows.find(j => j.id === watchJobId)
        if (!w || isRunning(w)) return 2000
      }
      return false
    },
  })
}
