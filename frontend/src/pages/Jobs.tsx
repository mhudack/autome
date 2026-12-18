import { useState, useEffect, useCallback } from 'react'
import { LoadingSpinner } from '../components/common/LoadingSpinner'
import { EmptyState } from '../components/common/EmptyState'
import { Switch } from '../components/common/Switch'

interface CronJob {
  id: string
  name: string
  enabled: boolean
  schedule: string
  description: string
  status: 'recurring' | 'one-shot'
  last_run_at: number | null
  last_status: string | null
  last_duration_ms: number | null
  next_run_at: number | null
  consecutive_errors: number
  delete_after_run: boolean
}

function formatTime(ms: number | null): string {
  if (!ms) return '--'
  const d = new Date(ms)
  const now = new Date()
  const diffMs = now.getTime() - d.getTime()
  const diffMin = Math.floor(diffMs / 60000)
  const diffHrs = Math.floor(diffMs / 3600000)

  if (diffMs < 0) {
    // Future
    const absDiffMin = Math.abs(diffMin)
    if (absDiffMin < 60) return `in ${absDiffMin}m`
    const absDiffHrs = Math.abs(diffHrs)
    if (absDiffHrs < 24) return `in ${absDiffHrs}h ${absDiffMin % 60}m`
    const days = Math.floor(absDiffHrs / 24)
    return `in ${days}d`
  }

  if (diffMin < 1) return 'just now'
  if (diffMin < 60) return `${diffMin}m ago`
  if (diffHrs < 24) return `${diffHrs}h ago`
  const days = Math.floor(diffHrs / 24)
  return `${days}d ago`
}

function formatDuration(ms: number | null): string {
  if (!ms) return '--'
  if (ms < 1000) return `${ms}ms`
  return `${(ms / 1000).toFixed(1)}s`
}

function StatusBadge({ status, errors }: { status: string | null; errors: number }) {
  if (errors > 0) {
    return (
      <span className="inline-flex items-center gap-1 px-2 py-0.5 text-xs font-medium rounded-full bg-red-100 dark:bg-red-900/30 text-red-700 dark:text-red-300">
        ✕ {errors} error{errors > 1 ? 's' : ''}
      </span>
    )
  }
  if (status === 'ok') {
    return (
      <span className="inline-flex items-center gap-1 px-2 py-0.5 text-xs font-medium rounded-full bg-green-100 dark:bg-green-900/30 text-green-700 dark:text-green-300">
        ✓ OK
      </span>
    )
  }
  if (!status) {
    return (
      <span className="inline-flex items-center px-2 py-0.5 text-xs font-medium rounded-full bg-neutral-100 dark:bg-neutral-700 text-neutral-500 dark:text-neutral-400">
        Never run
      </span>
    )
  }
  return (
    <span className="inline-flex items-center px-2 py-0.5 text-xs font-medium rounded-full bg-yellow-100 dark:bg-yellow-900/30 text-yellow-700 dark:text-yellow-300">
      {status}
    </span>
  )
}

export default function Jobs() {
  const [jobs, setJobs] = useState<CronJob[]>([])
  const [loading, setLoading] = useState(true)
  const [runningJobs, setRunningJobs] = useState<Set<string>>(new Set())
  const [togglingJobs, setTogglingJobs] = useState<Set<string>>(new Set())

  const fetchJobs = useCallback(async () => {
    try {
      const r = await fetch('/api/cron-jobs', { credentials: 'include' })
      if (r.ok) {
        const d = await r.json()
        setJobs(Array.isArray(d) ? d : [])
      }
    } catch {}
    setLoading(false)
  }, [])

  useEffect(() => { fetchJobs() }, [fetchJobs])

  // Auto-refresh every 30s
  useEffect(() => {
    const interval = setInterval(fetchJobs, 30000)
    return () => clearInterval(interval)
  }, [fetchJobs])

  const handleToggle = async (job: CronJob) => {
    setTogglingJobs(prev => new Set(prev).add(job.id))
    try {
      const r = await fetch(`/api/cron-jobs/${job.id}`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        credentials: 'include',
        body: JSON.stringify({ enabled: !job.enabled }),
      })
      if (r.ok) {
        // Wait a moment for the file to update, then refresh
        setTimeout(fetchJobs, 500)
      }
    } catch {}
    setTogglingJobs(prev => { const s = new Set(prev); s.delete(job.id); return s })
  }

  const handleRun = async (job: CronJob) => {
    setRunningJobs(prev => new Set(prev).add(job.id))
    try {
      await fetch(`/api/cron-jobs/${job.id}/run`, {
        method: 'POST',
        credentials: 'include',
      })
      // Refresh after a short delay to show updated last_run
      setTimeout(fetchJobs, 3000)
    } catch {}
    setTimeout(() => {
      setRunningJobs(prev => { const s = new Set(prev); s.delete(job.id); return s })
    }, 3000)
  }

  if (loading) return <LoadingSpinner />

  const recurringJobs = jobs.filter(j => j.status === 'recurring')
  const oneShotJobs = jobs.filter(j => j.status === 'one-shot')

  return (
    <div className="max-w-4xl mx-auto">
      <div className="flex items-center justify-between mb-6">
        <div>
          <h1 className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white">Scheduled Jobs</h1>
          <p className="text-sm text-neutral-500 dark:text-neutral-400 mt-1">
            {recurringJobs.length} recurring · {oneShotJobs.length} one-shot · {jobs.filter(j => !j.enabled).length} disabled
          </p>
        </div>
        <button
          onClick={fetchJobs}
          className="p-2 text-neutral-400 hover:text-neutral-600 dark:hover:text-neutral-300 rounded-lg hover:bg-neutral-100 dark:hover:bg-neutral-700 transition-colors"
          title="Refresh"
        >
          <svg className="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
            <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M4 4v5h.582m15.356 2A8.001 8.001 0 004.582 9m0 0H9m11 11v-5h-.581m0 0a8.003 8.003 0 01-15.357-2m15.357 2H15" />
          </svg>
        </button>
      </div>

      {/* Recurring Jobs */}
      {recurringJobs.length > 0 && (
        <div className="mb-8">
          <h2 className="text-sm font-medium text-neutral-500 dark:text-neutral-400 uppercase tracking-wider mb-3">Recurring</h2>
          <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 divide-y divide-neutral-100 dark:divide-neutral-700">
            {recurringJobs.map((job) => (
              <JobRow
                key={job.id}
                job={job}
                isRunning={runningJobs.has(job.id)}
                isToggling={togglingJobs.has(job.id)}
                onToggle={() => handleToggle(job)}
                onRun={() => handleRun(job)}
              />
            ))}
          </div>
        </div>
      )}

      {/* One-shot Jobs */}
      {oneShotJobs.length > 0 && (
        <div>
          <h2 className="text-sm font-medium text-neutral-500 dark:text-neutral-400 uppercase tracking-wider mb-3">One-Shot Reminders</h2>
          <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 divide-y divide-neutral-100 dark:divide-neutral-700">
            {oneShotJobs.map((job) => (
              <JobRow
                key={job.id}
                job={job}
                isRunning={runningJobs.has(job.id)}
                isToggling={togglingJobs.has(job.id)}
                onToggle={() => handleToggle(job)}
                onRun={() => handleRun(job)}
              />
            ))}
          </div>
        </div>
      )}

      {jobs.length === 0 && (
        <EmptyState
          title="No scheduled jobs"
          body="Jobs the assistant schedules, recurring or one-off, show here with their next run, and can be paused or run now."
        />
      )}
    </div>
  )
}

function JobRow({
  job,
  isRunning,
  isToggling,
  onToggle,
  onRun,
}: {
  job: CronJob
  isRunning: boolean
  isToggling: boolean
  onToggle: () => void
  onRun: () => void
}) {
  return (
    <div className={`p-4 transition-colors ${!job.enabled ? 'opacity-50' : ''}`}>
      <div className="flex items-start gap-4">
        {/* Enable/Disable Toggle */}
        <div className={`mt-0.5 flex-shrink-0 ${isToggling ? 'animate-pulse' : ''}`}>
          <Switch
            checked={job.enabled}
            onChange={() => onToggle()}
            disabled={isToggling}
            label={job.enabled ? `Disable ${job.name}` : `Enable ${job.name}`}
          />
        </div>

        {/* Job Info */}
        <div className="flex-1 min-w-0">
          <div className="flex items-center gap-2 flex-wrap">
            <h3 className="font-medium text-neutral-900 dark:text-neutral-100">{job.name}</h3>
            <StatusBadge status={job.last_status} errors={job.consecutive_errors} />
            {job.delete_after_run && (
              <span className="text-xs px-1.5 py-0.5 rounded bg-neutral-100 dark:bg-neutral-700 text-neutral-500 dark:text-neutral-400">
                auto-delete
              </span>
            )}
          </div>

          <div className="text-sm text-neutral-500 dark:text-neutral-400 mt-1 font-mono">{job.schedule}</div>

          <p className="text-sm text-neutral-400 dark:text-neutral-500 mt-1 line-clamp-2">{job.description}</p>

          {/* Last run details */}
          <div className="flex items-center gap-4 mt-2 text-xs text-neutral-400 dark:text-neutral-500">
            {job.last_run_at && (
              <span>Last: {formatTime(job.last_run_at)} ({formatDuration(job.last_duration_ms)})</span>
            )}
            {job.next_run_at && (
              <span>Next: {formatTime(job.next_run_at)}</span>
            )}
          </div>
        </div>

        {/* Run Now Button */}
        <button
          onClick={onRun}
          disabled={isRunning || !job.enabled}
          className={`flex-shrink-0 px-3 py-1.5 text-sm font-medium rounded-lg transition-colors ${
            isRunning
              ? 'bg-neutral-100 dark:bg-neutral-900  text-neutral-900 dark:text-white animate-pulse'
              : job.enabled
                ? 'bg-neutral-100 dark:bg-neutral-700 text-neutral-700 dark:text-neutral-300 hover:bg-neutral-100 dark:bg-neutral-900 dark:hover:bg-neutral-100 dark:hover:bg-neutral-900 hover:opacity-60'
                : 'bg-neutral-100 dark:bg-neutral-700 text-neutral-400 cursor-not-allowed'
          }`}
          title="Run now"
        >
          {isRunning ? '⏳ Running...' : '▶ Run'}
        </button>
      </div>
    </div>
  )
}
