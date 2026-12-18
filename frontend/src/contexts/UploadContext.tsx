import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useAuth } from './AuthContext'
import {
  cancelImportJob,
  confirmFoodImportJob,
  fetchImports,
  isImportActive,
  retryImportJob,
  uploadFileChunked,
  type ImportDomain,
  type ImportJob,
} from '../lib/importsApi'
import { UploadAborted } from '../lib/importUpload'
import { ApiRequestError } from '../lib/api'
import { transportText } from '../lib/importErrors'
import { INSIGHTS_QUERY_KEY } from '../lib/queryKeys'

export interface ClientUploadItem {
  id: string
  domain: ImportDomain
  filename: string
  secondaryFilename: string | null
  bytesSent: number
  totalBytes: number
  percent: number
  status: 'uploading' | 'error'
  errorText: string | null
  startedAt: string
}

export interface StartUploadRequest {
  file: File
  domain: ImportDomain
  jobType?: string
  options?: Record<string, unknown>
  secondaryFile?: File
}

interface UploadContextValue {
  clientUploads: ClientUploadItem[]
  imports: ImportJob[]
  activeImports: ImportJob[]
  activeCount: number
  isLoading: boolean
  trayOpen: boolean
  setTrayOpen: (open: boolean) => void
  focusedJobId: string | null
  openTray: (jobId?: string) => void
  reviewJobId: string | null
  openFoodReview: (jobId: string | null) => void
  startUpload: (req: StartUploadRequest) => Promise<ImportJob | null>
  abortClientUpload: (clientId: string) => void
  dismissClientUpload: (clientId: string) => void
  cancelServerJob: (jobId: string) => Promise<void>
  retryServerJob: (jobId: string) => Promise<void>
  confirmFoodJob: (
    jobId: string,
    payload: { choices: Record<string, 'skip' | 'alongside'>; energy_unit?: 'kcal' | 'kj' | 'kJ' },
  ) => Promise<void>
  activeForDomain: (domains: ImportDomain | ImportDomain[]) => {
    client: ClientUploadItem[]
    server: ImportJob[]
    total: number
  }
}

const UploadContext = createContext<UploadContextValue | null>(null)

export const IMPORTS_QUERY_KEY = ['imports', 'list'] as const

function invalidateDomainQueries(qc: ReturnType<typeof useQueryClient>, domain: ImportDomain) {
  if (domain === 'genome' || domain === 'array' || domain === 'depth') {
    qc.invalidateQueries({ queryKey: ['genomeSource'] })
    qc.invalidateQueries({ queryKey: ['genome'] })
    qc.invalidateQueries({ queryKey: ['genome-connect'] })
    qc.invalidateQueries({ queryKey: ['dna'] })
    qc.invalidateQueries({ queryKey: ['uploadJobs'] })
    qc.invalidateQueries({ queryKey: ['health-actions'] })
    qc.invalidateQueries({ queryKey: ['supplements'] })
    qc.invalidateQueries({ queryKey: ['onboarding'] })
  } else if (domain === 'lab') {
    qc.invalidateQueries({ queryKey: ['blood-test-reports'] })
    qc.invalidateQueries({ queryKey: ['blood-test-summary'] })
    qc.invalidateQueries({ queryKey: ['blood-test-trends'] })
    qc.invalidateQueries({ queryKey: ['blood-test-failures'] })
    qc.invalidateQueries({ queryKey: ['flagged-blood-results'] })
    qc.invalidateQueries({ queryKey: ['latest-blood-test'] })
    qc.invalidateQueries({ queryKey: ['blood-test-categories'] })
    qc.invalidateQueries({ queryKey: ['biomarker-trend'] })
    qc.invalidateQueries({ queryKey: ['phenoage'] })
    qc.invalidateQueries({ queryKey: ['health-actions'] })
    qc.invalidateQueries({ queryKey: ['onboarding'] })
    qc.invalidateQueries({ queryKey: INSIGHTS_QUERY_KEY })
    qc.invalidateQueries({ queryKey: ['genome', 'brief'] })
    qc.invalidateQueries({ queryKey: ['genome', 'prior-phenotype'] })
  } else if (domain === 'food') {
    qc.invalidateQueries({ queryKey: ['food-import'] })
    qc.invalidateQueries({ queryKey: ['food-log'] })
    qc.invalidateQueries({ queryKey: ['daily-nutrition'] })
    qc.invalidateQueries({ queryKey: ['caffeine'] })
    qc.invalidateQueries({ queryKey: ['alcohol'] })
    qc.invalidateQueries({ queryKey: ['energy-balance'] })
    qc.invalidateQueries({ queryKey: ['weekly-nutrition'] })
    qc.invalidateQueries({ queryKey: ['calorie-balance'] })
    qc.invalidateQueries({ queryKey: ['onboarding'] })
  } else if (domain === 'workouts') {
    qc.invalidateQueries({ queryKey: ['workouts'] })
    qc.invalidateQueries({ queryKey: ['workout-summary'] })
  } else if (domain === 'imaging') {
    qc.invalidateQueries({ queryKey: ['imaging-studies'] })
    qc.invalidateQueries({ queryKey: ['imaging-summary'] })
  }
}

export function UploadProvider({ children }: { children: ReactNode }) {
  const { isAuthenticated } = useAuth()
  const qc = useQueryClient()

  const [clientUploads, setClientUploads] = useState<ClientUploadItem[]>([])
  const [trayOpen, setTrayOpen] = useState(false)
  const [focusedJobId, setFocusedJobId] = useState<string | null>(null)
  const [reviewJobId, setReviewJobId] = useState<string | null>(null)

  const controllersRef = useRef<Map<string, AbortController>>(new Map())
  const seqRef = useRef(0)
  const invalidatedReadyRef = useRef<Set<string>>(new Set())
  const invalidatedDoneRef = useRef<Set<string>>(new Set())

  const uploadingCount = useMemo(
    () => clientUploads.filter(c => c.status === 'uploading').length,
    [clientUploads],
  )

  const query = useQuery({
    queryKey: IMPORTS_QUERY_KEY,
    queryFn: () => fetchImports(50),
    enabled: isAuthenticated,
    staleTime: 30_000,
    refetchOnWindowFocus: true,
    refetchInterval: (q) => {
      if (uploadingCount > 0) return 2_000
      const active = q.state.data?.active_count ?? 0
      return active > 0 ? 2_000 : false
    },
  })

  const imports = useMemo(() => query.data?.imports ?? [], [query.data])
  const activeImports = useMemo(() => imports.filter(isImportActive), [imports])
  const activeCount = uploadingCount + activeImports.length

  // Automatically invalidate destination domain caches when jobs reach `data_ready_at` or `completed`.
  const seededRef = useRef(false)

  // Reset all client state & abort in-flight uploads on sign-out or unmount (session hygiene).
  useEffect(() => {
    if (isAuthenticated) return
    controllersRef.current.forEach(c => c.abort())
    controllersRef.current.clear()
    setClientUploads([])
    setTrayOpen(false)
    setFocusedJobId(null)
    setReviewJobId(null)
    seededRef.current = false
    invalidatedReadyRef.current.clear()
    invalidatedDoneRef.current.clear()
  }, [isAuthenticated])

  useEffect(() => {
    const controllers = controllersRef.current
    return () => {
      controllers.forEach(c => c.abort())
      controllers.clear()
    }
  }, [])

  useEffect(() => {
    if (!query.data) return
    if (!seededRef.current) {
      // Seed already-finished jobs on initial mount so we don't needlessly refetch on page load.
      for (const j of imports) {
        if (j.data_ready_at) invalidatedReadyRef.current.add(j.id)
        if (j.status === 'completed') invalidatedDoneRef.current.add(j.id)
      }
      seededRef.current = true
      return
    }
    const domainsToInvalidate = new Set<ImportDomain>()
    for (const j of imports) {
      if (j.data_ready_at && !invalidatedReadyRef.current.has(j.id)) {
        invalidatedReadyRef.current.add(j.id)
        domainsToInvalidate.add(j.domain)
      }
      if (j.status === 'completed' && !invalidatedDoneRef.current.has(j.id)) {
        invalidatedDoneRef.current.add(j.id)
        domainsToInvalidate.add(j.domain)
      }
    }
    domainsToInvalidate.forEach(d => invalidateDomainQueries(qc, d))
  }, [imports, query.data, qc])

  const openTray = useCallback((jobId?: string) => {
    setFocusedJobId(jobId ?? null)
    setTrayOpen(true)
    void qc.invalidateQueries({ queryKey: IMPORTS_QUERY_KEY })
  }, [qc])

  const openFoodReview = useCallback((jobId: string | null) => {
    setReviewJobId(jobId)
  }, [])

  const startUpload = useCallback(async (req: StartUploadRequest): Promise<ImportJob | null> => {
    const clientId = `client-${Date.now()}-${++seqRef.current}`
    const controller = new AbortController()
    controllersRef.current.set(clientId, controller)
    const totalBytes = req.file.size + (req.secondaryFile?.size ?? 0)

    const initial: ClientUploadItem = {
      id: clientId,
      domain: req.domain,
      filename: req.file.name,
      secondaryFilename: req.secondaryFile?.name ?? null,
      bytesSent: 0,
      totalBytes,
      percent: 0,
      status: 'uploading',
      errorText: null,
      startedAt: new Date().toISOString(),
    }
    setClientUploads(prev => [initial, ...prev])
    setFocusedJobId(clientId)
    setTrayOpen(true)

    try {
      const job = await uploadFileChunked(req.file, {
        domain: req.domain,
        jobType: req.jobType,
        options: req.options,
        secondaryFile: req.secondaryFile,
        signal: controller.signal,
        onProgress: (sent, total) => {
          const pct = total > 0 ? Math.min(100, Math.round((sent / total) * 100)) : 0
          setClientUploads(prev => {
            const cur = prev.find(item => item.id === clientId)
            if (!cur || (cur.percent === pct && cur.totalBytes === total)) return prev
            return prev.map(item =>
              item.id === clientId ? { ...item, bytesSent: sent, totalBytes: total, percent: pct } : item,
            )
          })
        },
      })
      controllersRef.current.delete(clientId)
      setClientUploads(prev => prev.filter(item => item.id !== clientId))
      setFocusedJobId(job.id)
      // Optimistically prepend queued job and trigger immediate refresh.
      qc.setQueryData(IMPORTS_QUERY_KEY, (prev: { imports: ImportJob[]; active_count: number } | undefined) => {
        const list = prev?.imports ?? []
        const next = [job, ...list.filter(x => x.id !== job.id)]
        return { imports: next, active_count: next.filter(isImportActive).length }
      })
      void qc.invalidateQueries({ queryKey: IMPORTS_QUERY_KEY })
      return job
    } catch (err) {
      controllersRef.current.delete(clientId)
      if (err instanceof UploadAborted) {
        setClientUploads(prev => prev.filter(item => item.id !== clientId))
        return null
      }
      const text = err instanceof ApiRequestError
        ? (typeof err.detail === 'string' ? err.detail : transportText(err))
        : transportText(err)
      setClientUploads(prev => prev.map(item =>
        item.id === clientId ? { ...item, status: 'error', errorText: text } : item,
      ))
      return null
    }
  }, [qc])

  const abortClientUpload = useCallback((clientId: string) => {
    const ctrl = controllersRef.current.get(clientId)
    if (ctrl) {
      ctrl.abort()
      controllersRef.current.delete(clientId)
    }
    setClientUploads(prev => prev.filter(item => item.id !== clientId))
  }, [])

  const dismissClientUpload = useCallback((clientId: string) => {
    setClientUploads(prev => prev.filter(item => item.id !== clientId))
  }, [])

  const cancelServerJob = useCallback(async (jobId: string) => {
    await cancelImportJob(jobId)
    await qc.invalidateQueries({ queryKey: IMPORTS_QUERY_KEY })
  }, [qc])

  const retryServerJob = useCallback(async (jobId: string) => {
    await retryImportJob(jobId)
    await qc.invalidateQueries({ queryKey: IMPORTS_QUERY_KEY })
  }, [qc])

  const confirmFoodJob = useCallback(async (
    jobId: string,
    payload: { choices: Record<string, 'skip' | 'alongside'>; energy_unit?: 'kcal' | 'kj' | 'kJ' },
  ) => {
    await confirmFoodImportJob(jobId, payload)
    setReviewJobId(null)
    await qc.invalidateQueries({ queryKey: IMPORTS_QUERY_KEY })
  }, [qc])

  const activeForDomain = useCallback((domains: ImportDomain | ImportDomain[]) => {
    const set = new Set(Array.isArray(domains) ? domains : [domains])
    const client = clientUploads.filter(c => c.status === 'uploading' && set.has(c.domain))
    const server = activeImports.filter(j => set.has(j.domain))
    return { client, server, total: client.length + server.length }
  }, [clientUploads, activeImports])

  const value = useMemo<UploadContextValue>(() => ({
    clientUploads,
    imports,
    activeImports,
    activeCount,
    isLoading: query.isLoading,
    trayOpen,
    setTrayOpen,
    focusedJobId,
    openTray,
    reviewJobId,
    openFoodReview,
    startUpload,
    abortClientUpload,
    dismissClientUpload,
    cancelServerJob,
    retryServerJob,
    confirmFoodJob,
    activeForDomain,
  }), [
    clientUploads, imports, activeImports, activeCount, query.isLoading,
    trayOpen, focusedJobId, openTray, reviewJobId, openFoodReview,
    startUpload, abortClientUpload, dismissClientUpload,
    cancelServerJob, retryServerJob, confirmFoodJob, activeForDomain,
  ])

  return <UploadContext.Provider value={value}>{children}</UploadContext.Provider>
}

export function useUploads(): UploadContextValue {
  const ctx = useContext(UploadContext)
  if (!ctx) {
    throw new Error('useUploads must be used inside UploadProvider')
  }
  return ctx
}

/** Optional variant for components that may render outside UploadProvider (e.g. standalone tests). */
export function useUploadsOptional(): UploadContextValue | null {
  return useContext(UploadContext)
}
