import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Link } from 'react-router-dom'

/**
 * The follow-up layer, on the dashboard where mornings happen.
 *
 * Insights generate good action lines and they used to evaporate into
 * paragraph text — "get a baseline ECG" is only useful if something tracks
 * whether it happened. Actions are extracted from insights by one curated
 * channel call (deduped, max 12, dismissals permanent), screenings carry a
 * recurrence and reopen themselves when the interval lapses, and anything
 * can be added by hand.
 */

interface HealthAction {
  id: number
  title: string
  detail: string | null
  source: string
  insight_title: string | null
  domain: string | null
  priority: 'high' | 'normal'
  status: string
  recurrence_months: number | null
  due_again: boolean
}

interface ActionsResponse {
  open: HealthAction[]
  snoozed: HealthAction[]
  done: HealthAction[]
  dismissed_count: number
}

export function ActionsSection() {
  const queryClient = useQueryClient()
  const [showDone, setShowDone] = useState(false)

  const { data, isLoading } = useQuery({
    queryKey: ['health-actions'],
    queryFn: async (): Promise<ActionsResponse> => {
      const r = await fetch('/api/actions', { credentials: 'include' })
      if (!r.ok) throw new Error(`actions ${r.status}`)
      return r.json()
    },
  })

  const invalidate = () => queryClient.invalidateQueries({ queryKey: ['health-actions'] })

  const update = useMutation({
    mutationFn: async (args: { id: number; status?: string; snooze_days?: number }) => {
      const r = await fetch(`/api/actions/${args.id}`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        credentials: 'include',
        body: JSON.stringify(args.status ? { status: args.status } : { snooze_days: args.snooze_days }),
      })
      if (!r.ok) throw new Error(`update ${r.status}`)
      return r.json()
    },
    onSuccess: invalidate,
  })

  // The extraction runs on the server for a couple of minutes, so the
  // route answers 202 at once and we poll its status until it settles.
  const extract = useMutation({
    mutationFn: async () => {
      const r = await fetch('/api/actions/extract', { method: 'POST', credentials: 'include' })
      if (!r.ok && r.status !== 409) throw new Error(`extract ${r.status}`)
      const deadline = Date.now() + 6 * 60_000
      while (Date.now() < deadline) {
        await new Promise(res => setTimeout(res, 3000))
        const s = await fetch('/api/actions/extract/status', { credentials: 'include' })
        if (!s.ok) throw new Error(`extract status ${s.status}`)
        const state = await s.json()
        if (state.status === 'done') return state.result
        if (state.status === 'failed') throw new Error(state.error || 'extraction failed')
      }
      throw new Error('extraction timed out')
    },
    onSuccess: invalidate,
  })

  if (isLoading) {
    return (
      <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-4">
        <div className="mb-3">
          <span className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white">Actions</span>
        </div>
      </div>
    )
  }

  const open = data?.open ?? []

  return (
    <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-4">
      <div className="flex items-center justify-between mb-3">
        <span className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white">
          Actions
        </span>
        <div className="flex items-center gap-3">
          <span className="text-[10px] uppercase tracking-[0.14em] tabular-nums text-neutral-500 dark:text-neutral-400">
            {open.length} open
            {(data?.snoozed.length ?? 0) > 0 && ` · ${data!.snoozed.length} snoozed`}
            {(data?.done.length ?? 0) > 0 && (
              <>
                {' · '}
                <button
                  onClick={() => setShowDone(!showDone)}
                  className="underline decoration-dotted underline-offset-2 hover:decoration-solid"
                >
                  {data!.done.length} done
                </button>
              </>
            )}
          </span>
          <button
            onClick={() => extract.mutate()}
            disabled={extract.isPending}
            className="px-2.5 py-1 rounded-full text-[10px] uppercase tracking-[0.12em] border border-neutral-200 dark:border-neutral-800 text-neutral-500 dark:text-neutral-400 hover:border-neutral-900 dark:hover:border-white transition-colors disabled:opacity-50"
            title="Extract trackable actions from your DNA insights"
          >
            {extract.isPending ? 'Extracting…' : 'From insights'}
          </button>
        </div>
      </div>

      {open.length === 0 ? (
        <p className="text-sm text-neutral-500 dark:text-neutral-400 py-1">
          Nothing open.{' '}
          {(data?.done.length ?? 0) === 0 &&
            'Pull the trackable items out of your insights with "From insights".'}
        </p>
      ) : (
        <div>
          {open.map((a) => (
            <div
              key={a.id}
              className="flex items-start gap-3 py-2 border-b border-neutral-100 dark:border-neutral-800 last:border-b-0"
            >
              <button
                onClick={() => update.mutate({ id: a.id, status: 'done' })}
                className="mt-0.5 w-4 h-4 shrink-0 rounded border border-neutral-300 dark:border-neutral-600 hover:border-neutral-900 dark:hover:border-white transition-colors"
                title="Mark done"
              />
              <div className="flex-1 min-w-0">
                <div className="flex items-baseline gap-2 flex-wrap">
                  <span
                    className={`text-sm ${
                      a.priority === 'high'
                        ? 'font-semibold text-neutral-900 dark:text-white'
                        : 'text-neutral-800 dark:text-neutral-200'
                    }`}
                  >
                    {a.title}
                  </span>
                  {a.due_again && (
                    <span className="text-[10px] uppercase tracking-[0.12em] text-amber-600 dark:text-amber-400">
                      due again
                    </span>
                  )}
                  {a.recurrence_months && (
                    <span className="text-[10px] tabular-nums text-neutral-400 dark:text-neutral-500">
                      every {a.recurrence_months}mo
                    </span>
                  )}
                </div>
                {a.detail && (
                  <p className="prose-body text-[13px] text-neutral-500 dark:text-neutral-400 mt-0.5">
                    {a.detail}
                  </p>
                )}
              </div>
              <div className="flex gap-1 shrink-0">
                <button
                  onClick={() => update.mutate({ id: a.id, snooze_days: 30 })}
                  className="px-2 py-0.5 text-[10px] uppercase tracking-[0.12em] text-neutral-400 dark:text-neutral-500 hover:text-neutral-900 dark:hover:text-white transition-colors"
                  title="Snooze 30 days"
                >
                  Snooze
                </button>
                <button
                  onClick={() => update.mutate({ id: a.id, status: 'dismissed' })}
                  className="px-2 py-0.5 text-[10px] uppercase tracking-[0.12em] text-neutral-400 dark:text-neutral-500 hover:text-neutral-900 dark:hover:text-white transition-colors"
                  title="Dismiss permanently"
                >
                  Dismiss
                </button>
              </div>
            </div>
          ))}
        </div>
      )}

      {showDone && (data?.done.length ?? 0) > 0 && (
        <div className="mt-2 pt-2 border-t border-neutral-100 dark:border-neutral-800">
          {data!.done.map((a) => (
            <div key={a.id} className="flex items-center gap-3 py-1">
              <span className="w-4 h-4 shrink-0 rounded bg-neutral-900 dark:bg-white flex items-center justify-center text-white dark:text-black text-[10px]">
                ·
              </span>
              <span className="text-xs text-neutral-400 dark:text-neutral-500 line-through">
                {a.title}
              </span>
            </div>
          ))}
        </div>
      )}
    </div>
  )
}


/**
 * The dashboard's entire footprint for actions: one quiet line, only when
 * something is open. The full list lives at /actions — deliberately visited,
 * not morning-greeting material.
 */
export function ActionsLine() {
  const { data } = useQuery({
    queryKey: ['health-actions'],
    queryFn: async (): Promise<ActionsResponse> => {
      const r = await fetch('/api/actions', { credentials: 'include' })
      if (!r.ok) throw new Error(`actions ${r.status}`)
      return r.json()
    },
  })

  const open = data?.open?.length ?? 0
  if (open === 0) return null
  const high = data!.open.filter((a) => a.priority === 'high').length

  // Sits inline beside the insights sentence rather than owning a row, so
  // shorten the wording to match: "6 open · 5 high" next to a sentence reads
  // as a footnote; "6 health actions open" next to it reads as a competing
  // headline.
  return (
    <Link
      to="/actions"
      className="shrink-0 text-[10px] uppercase tracking-[0.14em] tabular-nums text-neutral-400 dark:text-neutral-500 hover:text-neutral-900 dark:hover:text-white transition-colors"
    >
      {open} open{high > 0 && ` · ${high} high`} →
    </Link>
  )
}
