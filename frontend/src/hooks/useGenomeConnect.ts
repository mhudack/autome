import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { GENOME_CONNECT_QUERY_KEY, fetchGenomeConnect } from '../lib/dnaPrefetch'

/** Ordering (or connecting) a genome through Genome Computer — see
 *  docs/plans/genome-computer-ordering.md and routers/genome_connect.py. */

export type GenomeStage =
  | 'awaiting_customer' | 'order_confirmed' | 'outbound_to_customer' | 'with_customer'
  | 'inbound_to_lab' | 'at_lab' | 'processing' | 'ready'

export interface GenomeConnection {
  connected: boolean
  status?: 'awaiting_customer' | 'connected' | 'expired' | null
  access_status?: 'pending_genome' | 'active' | 'revoked' | null
  journey?: 'existing_genome' | 'new_order' | null
  stage: GenomeStage | null
  stage_text?: string | null
  stage_index?: number
  stages?: { stage: GenomeStage; text: string }[]
  stage_updated_at?: string | null
  downloads_allowed?: boolean
  revoked?: boolean
  imported_at?: string | null
  import_job_id?: string | null
  newer_bundle?: boolean
  last_error?: string | null
}

export interface GenomeConnectStatus {
  available: boolean
  environment?: 'staging' | 'production'
  has_genome?: boolean
  can_order?: boolean
  connection?: GenomeConnection
}

async function call<T>(url: string, method = 'GET'): Promise<T> {
  const res = await fetch(url, { method, credentials: 'include' })
  if (!res.ok) {
    const err = await res.json().catch(() => ({ detail: `Request failed (${res.status})` }))
    throw new Error(err.detail || `Request failed (${res.status})`)
  }
  return res.json()
}

// When this tab first saw the order waiting on the person. Fast polling is
// for someone just back from checkout; an abandoned one shouldn't ask GC every
// few seconds for as long as the tab stays open.
let waitingSince: number | null = null
const FAST_POLL_FOR_MS = 10 * 60_000

export function useGenomeConnect() {
  return useQuery<GenomeConnectStatus>({
    queryKey: GENOME_CONNECT_QUERY_KEY,
    queryFn: fetchGenomeConnect,
    // While GC is waiting on the person — usually just back from its
    // checkout — look every few seconds, so "Order confirmed" appears without
    // a reload. While a genome is on its way or importing, every minute;
    // otherwise nothing changes without the person doing something.
    refetchInterval: (q) => {
      const c = q.state.data?.connection
      if (!c?.connected || c.imported_at || c.status === 'expired') return false
      if (c.stage == null || c.stage === 'awaiting_customer') {
        waitingSince ??= Date.now()
        return Date.now() - waitingSince < FAST_POLL_FOR_MS ? 4_000 : 60_000
      }
      waitingSince = null
      return 60_000
    },
    refetchOnWindowFocus: true,
  })
}

/** Start the hosted flow. The URL is a short-lived secret for this person:
 *  it's used once, here, and never stored. */
export function useStartGenomeOrder() {
  return useMutation({
    meta: { event: 'genome_order_started' },
    mutationFn: () => call<{ customer_url: string; expires_at?: string }>('/api/genome/connect', 'POST'),
  })
}

export function useRequestGenomePermissions() {
  return useMutation({
    mutationFn: () => call<{ customer_url: string }>('/api/genome/connect/permissions', 'POST'),
  })
}

export function useImportGenome() {
  const qc = useQueryClient()
  return useMutation({
    meta: { event: 'genome_import_started', props: () => ({ source: 'genome_computer' }) },
    mutationFn: () => call<{ started: boolean }>('/api/genome/connect/import', 'POST'),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['genome-connect'] })
      qc.invalidateQueries({ queryKey: ['uploadJobs'] })
    },
  })
}
