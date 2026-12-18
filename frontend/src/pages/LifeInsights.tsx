import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from 'react'
import { Link, useLocation, useSearchParams } from 'react-router-dom'
import { scrollIntoViewSettled } from '../lib/scrollSettled'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { api } from '../lib/api'
import { ModuleSkeleton, SkeletonBlock } from '../components/common/ModuleSkeleton'
import {
  ACTION_PILL_CLS,
  SECONDARY_PILL_CLS,
  togglePillCls,
} from '../components/common/controls'
import { EmptyState } from '../components/common/EmptyState'
import { RunErrorLine } from '../components/common/RunErrorLine'
import { UnifiedFindingCard } from '../components/insights/UnifiedFindingCard'
import {
  useCorrelations,
  useRefreshCorrelations,
  useUpdateCorrelationState,
} from '../hooks/useCorrelations'
import { splitParagraphs } from '../lib/correlations'
import {
  resolveFindingsFilter,
  resolveFindingsWindow,
  shouldScrollToFindings,
  type FindingsFilter,
  type FindingsWindow,
} from '../lib/insightsNav'
import {
  buildUnifiedFindings,
  countFindingsByFilter,
  hasGeneticsCorrelation,
  matchesFindingsFilter,
  type FindingStateAction,
  type LifeInsightsResponse,
  type UnifiedFinding,
} from '../lib/unifiedFindings'

const WINDOWS: readonly FindingsWindow[] = [90, 180, 365]

const BASE_FILTERS: readonly { id: FindingsFilter; label: string }[] = [
  { id: 'all', label: 'All' },
  { id: 'actionable', label: 'Actionable' },
  { id: 'statistical', label: 'Statistical' },
  { id: 'labs_longitudinal', label: 'Labs & Interventions' },
  { id: 'genetics_clinical', label: 'Genetics × Record' },
]

function useLifeInsights(includeDismissed = false) {
  return useQuery({
    queryKey: ['life-insights', includeDismissed],
    queryFn: () =>
      api.get<LifeInsightsResponse>(
        `/api/insights/life?include_dismissed=${includeDismissed ? 'true' : 'false'}`,
      ),
    // While a generation is in flight the same endpoint carries its progress,
    // so polling the data is polling the job.
    refetchInterval: (q) =>
      q.state.data?.run.status === 'generating' ? 4000 : false,
  })
}

function useUpdateLifeInsightState() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (payload: { key: string; action: FindingStateAction }) =>
      api.post<{ ok: boolean; key: string; pinned: boolean; dismissed: boolean }>(
        '/api/insights/life/state',
        payload,
      ),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['life-insights'] })
    },
  })
}

const SAFE_NARRATIVE_PREFIXES = [
  '/blood',
  '/dna',
  '/oura',
  '/scales',
  '/food',
  '/goals',
  '/mood',
  '/supplements',
  '/habits',
  '/workouts',
  '/imaging',
  '/biological-age',
  '/health-history',
  '/wiki',
  '/actions',
  '/insights',
] as const

const NARRATIVE_LINK_RE = /\[([^[\]\n]{1,120})\]\(([^()\s]+(?:\([^()\s]*\)[^()\s]*)*)\)/g

function isSafeNarrativePath(path: string): boolean {
  if (!path.startsWith('/') || path.startsWith('//')) return false
  for (let i = 0; i < path.length; i++) {
    const code = path.charCodeAt(i)
    if (code < 0x20 || code === 0x7f || code === 0x5c) return false
  }
  const [pathname] = path.split(/[?#]/)
  return SAFE_NARRATIVE_PREFIXES.some(
    (prefix) => pathname === prefix || pathname.startsWith(`${prefix}/`),
  )
}

function renderNarrativeParagraph(text: string): ReactNode {
  const nodes: ReactNode[] = []
  let lastIndex = 0
  let match: RegExpExecArray | null
  NARRATIVE_LINK_RE.lastIndex = 0
  while ((match = NARRATIVE_LINK_RE.exec(text)) !== null) {
    if (match.index > lastIndex) {
      nodes.push(text.slice(lastIndex, match.index))
    }
    const [, label, href] = match
    if (isSafeNarrativePath(href)) {
      nodes.push(
        <Link
          key={`${match.index}-${href}`}
          to={href}
          className="underline decoration-neutral-400 dark:decoration-neutral-600 underline-offset-4 hover:text-neutral-900 dark:hover:text-white hover:decoration-neutral-900 dark:hover:decoration-white transition-colors"
        >
          {label}
        </Link>,
      )
    } else {
      nodes.push(label)
    }
    lastIndex = match.index + match[0].length
  }
  if (lastIndex === 0) return text
  if (lastIndex < text.length) {
    nodes.push(text.slice(lastIndex))
  }
  return nodes
}

export default function LifeInsights({
  afterNarrative,
}: {
  /** The Daily Brief's Training and Genome & Labs sections (HUD-548). */
  afterNarrative?: ReactNode
} = {}) {
  const [searchParams, setSearchParams] = useSearchParams()
  const { hash, search } = useLocation()
  const queryClient = useQueryClient()

  const activeFilter = resolveFindingsFilter(searchParams)
  const windowDays = resolveFindingsWindow(searchParams)
  const [showDismissed, setShowDismissed] = useState(false)

  const { data, isLoading: lifeLoading } = useLifeInsights(showDismissed)
  const {
    data: corrData,
    isLoading: corrLoading,
    isError: corrError,
    refetch: refetchCorrelations,
  } = useCorrelations(windowDays, showDismissed)

  const refreshCorrelations = useRefreshCorrelations(windowDays, showDismissed)
  const updateLifeState = useUpdateLifeInsightState()
  const updateCorrState = useUpdateCorrelationState()

  const cancel = useMutation({
    mutationFn: () => api.post('/api/insights/life/cancel', {}),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ['life-insights'] }),
  })

  const regenerate = useMutation({
    mutationFn: () => api.post('/api/insights/life/regenerate', {}),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ['life-insights'] }),
  })

  const handleFindingAction = useCallback(
    (kind: UnifiedFinding['kind'], key: string, action: FindingStateAction) => {
      if (kind === 'synthesized') {
        updateLifeState.mutate({ key, action })
      } else {
        updateCorrState.mutate({ key, action })
      }
    },
    [updateLifeState, updateCorrState],
  )

  const findingsSectionRef = useRef<HTMLElement | null>(null)
  const skipNextScrollRef = useRef(false)
  const lastScrollTriggerRef = useRef<string | null>(null)

  const setFilter = (filter: FindingsFilter) => {
    const next = new URLSearchParams(searchParams)
    if (next.get('tab') === 'correlations') next.delete('tab')
    next.delete('view')
    next.delete('category')
    if (
      filter === 'fast_moving' ||
      filter === 'labs_longitudinal' ||
      filter === 'genetics_clinical'
    ) {
      next.set('category', filter)
    } else if (filter !== 'all') {
      next.set('view', filter)
    }
    skipNextScrollRef.current = true
    setSearchParams(next, { replace: true })
  }

  const setWindow = (w: FindingsWindow) => {
    const next = new URLSearchParams(searchParams)
    if (next.get('tab') === 'correlations') {
      next.delete('tab')
      if (!next.has('category') && !next.has('view')) {
        next.set('view', 'statistical')
      }
    }
    if (w === 180) next.delete('window')
    else next.set('window', String(w))
    skipNextScrollRef.current = true
    setSearchParams(next, { replace: true })
  }

  const running = data?.run.status === 'generating'

  // A percentage says how far along; elapsed says whether to keep waiting.
  // Ticks locally rather than waiting on the 4s poll, so the clock doesn't
  // stutter between refetches.
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    if (!running) return
    const id = setInterval(() => setNow(Date.now()), 1000)
    return () => clearInterval(id)
  }, [running])

  const startedAt = data?.run.started_at
  const elapsed = (() => {
    if (!running || !startedAt) return null
    // Postgres hands back a naive UTC timestamp; without the Z it would be
    // read as local and the clock would start life an hour out.
    const started = new Date(startedAt.replace(' ', 'T') + 'Z').getTime()
    const secs = Math.max(0, Math.floor((now - started) / 1000))
    return `${Math.floor(secs / 60)}m ${String(secs % 60).padStart(2, '0')}s`
  })()

  // Keep the tab title honest during a long generation — it runs for minutes.
  useEffect(() => {
    if (!running) return
    const original = document.title
    document.title = `Generating… · ${original}`
    return () => {
      document.title = original
    }
  }, [running])

  const unifiedAll = useMemo(
    () => buildUnifiedFindings(data?.domains, corrData?.findings),
    [data?.domains, corrData?.findings],
  )

  const filterCounts = useMemo(
    () => countFindingsByFilter(unifiedAll),
    [unifiedAll],
  )

  const filteredFindings = useMemo(
    () => unifiedAll.filter((item) => matchesFindingsFilter(item, activeFilter)),
    [unifiedAll, activeFilter],
  )

  const combinedDismissedCount =
    (data?.dismissed_count ?? 0) + (corrData?.summary.dismissed_count ?? 0)

  const initialLoading = lifeLoading && corrLoading

  // Smoothly scroll to the Findings section when arriving from a Correlations
  // link (`?view=statistical`, `?category=...`, `?tab=correlations`, or `#findings`).
  const wantScroll = shouldScrollToFindings(searchParams, hash)
  useEffect(() => {
    if (initialLoading) return
    if (skipNextScrollRef.current) {
      skipNextScrollRef.current = false
      return
    }
    if (!wantScroll) {
      lastScrollTriggerRef.current = null
      return
    }
    const triggerKey = `${search}|${hash}`
    if (lastScrollTriggerRef.current === triggerKey) return
    const target = findingsSectionRef.current
    if (!target) return
    lastScrollTriggerRef.current = triggerKey
    // Re-aimed while the Daily Brief sections above it load (HUD-548).
    return scrollIntoViewSettled(target)
  }, [initialLoading, wantScroll, search, hash])

  if (initialLoading) {
    return (
      <div className="space-y-4">
        <ModuleSkeleton title="Today" minHeightClass="min-h-[220px]" lines={4} />
        <ModuleSkeleton title="Findings" minHeightClass="min-h-[320px]" lines={5} />
      </div>
    )
  }

  const filterOptions: { id: FindingsFilter; label: string }[] = [...BASE_FILTERS]
  if (activeFilter === 'fast_moving') {
    filterOptions.push({ id: 'fast_moving', label: 'Fast-moving' })
  }
  if (filterCounts.pinned > 0 || activeFilter === 'pinned') {
    filterOptions.push({ id: 'pinned', label: 'Pinned' })
  }

  const hasNarrative = Boolean(data?.narrative)
  const hasAnyFindings = unifiedAll.length > 0
  const completelyEmpty =
    !hasNarrative &&
    !hasAnyFindings &&
    !running &&
    !corrLoading &&
    combinedDismissedCount === 0 &&
    !showDismissed &&
    !corrError
  const showGeneticsDisclaimer = filteredFindings.some(hasGeneticsCorrelation)

  const narrativeActionButton = running ? (
    <button
      type="button"
      onClick={() => cancel.mutate()}
      disabled={cancel.isPending}
      className={`${ACTION_PILL_CLS} min-h-[44px] sm:min-h-0 disabled:opacity-50 disabled:cursor-not-allowed`}
    >
      {cancel.isPending || cancel.isSuccess ? 'Stopping…' : 'Cancel'}
    </button>
  ) : (
    <button
      type="button"
      onClick={() => regenerate.mutate()}
      disabled={regenerate.isPending}
      className={`${ACTION_PILL_CLS} min-h-[44px] sm:min-h-0 disabled:opacity-50 disabled:cursor-not-allowed`}
    >
      Regenerate
    </button>
  )

  return (
    <div className="space-y-4">
      {running && (
        <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-3 sm:p-4">
          <div className="flex items-center justify-between gap-3 mb-2 flex-wrap">
            <span className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white">
              Reading the record
            </span>
            <div className="flex items-center gap-3 ml-auto">
              <span className="text-[10px] uppercase tracking-[0.14em] tabular-nums text-neutral-500 dark:text-neutral-400">
                {elapsed && <span className="mr-3">{elapsed}</span>}
                {data?.run.progress ?? 0}%
              </span>
              {!hasNarrative && narrativeActionButton}
            </div>
          </div>
          <div className="h-1.5 rounded-full bg-neutral-100 dark:bg-neutral-900 overflow-hidden">
            <div
              className="h-full rounded-full bg-neutral-900 dark:bg-white transition-all"
              style={{ width: `${data?.run.progress ?? 0}%` }}
            />
          </div>
          {data?.run.message && (
            <p className="mt-2 text-[11px] text-neutral-500 dark:text-neutral-400">
              {data.run.message}
            </p>
          )}
          {(cancel.isPending || cancel.isSuccess) && (
            <p className="mt-1 text-[11px] text-neutral-500 dark:text-neutral-400">
              Stopping after the current step — it can&rsquo;t be interrupted
              mid-step, so this may take a minute.
            </p>
          )}
        </div>
      )}

      {/* A fixed sentence keyed on the code; a cancel shows nothing. */}
      {data?.run.status === 'failed' && <RunErrorLine code={data.run.error_code ?? 'failed'} />}

      {completelyEmpty && (
        <EmptyState
          title="No narrative yet"
          body="Generating reads everything here — genome, labs, sleep, training, food, mood and habits — and takes a few minutes."
          actions={[
            {
              label: regenerate.isPending ? 'Starting…' : 'Generate',
              onClick: () => regenerate.mutate(),
            },
          ]}
        />
      )}

      {/* Top section: Big Daily Narrative card with Regenerate / Cancel cleanly scoped to Narrative. */}
      {data?.narrative ? (
        <section className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-4 sm:p-6">
          <div className="mb-4 flex items-center justify-between gap-3 flex-wrap">
            <div className="flex items-baseline gap-3 flex-wrap min-w-0">
              <h2 className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white">
                Today
              </h2>
              {data.narrative.generated_at && (
                <span className="text-[10px] uppercase tracking-[0.14em] tabular-nums text-neutral-500 dark:text-neutral-400">
                  Generated{' '}
                  {new Date(data.narrative.generated_at).toLocaleString('en-US', {
                    month: 'short',
                    day: 'numeric',
                    hour: 'numeric',
                    minute: '2-digit',
                  })}
                </span>
              )}
            </div>
            <div className="flex items-center gap-2 ml-auto shrink-0">
              {narrativeActionButton}
            </div>
          </div>

          <div className="lg:columns-2 lg:gap-12">
            {splitParagraphs(data.narrative.content).map((para, i) => (
              <p
                key={i}
                className="prose-body mb-5 last:mb-0 break-inside-avoid text-[15px] sm:text-[16px] !leading-[1.65] text-neutral-700 dark:text-neutral-300 text-pretty"
              >
                {renderNarrativeParagraph(para)}
              </p>
            ))}
          </div>
        </section>
      ) : !completelyEmpty && !running ? (
        <section className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 px-4 py-3 sm:px-6 sm:py-4 flex items-center justify-between gap-3 flex-wrap">
          <div className="min-w-0">
            <h2 className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white">
              Today
            </h2>
            <p className="mt-1 text-[11px] text-neutral-500 dark:text-neutral-400">
              Generate a cross-record synthesis across genome, labs, sleep, training, food, and habits.
            </p>
          </div>
          <button
            type="button"
            onClick={() => regenerate.mutate()}
            disabled={regenerate.isPending}
            className={`${ACTION_PILL_CLS} min-h-[44px] sm:min-h-0 disabled:opacity-50 disabled:cursor-not-allowed`}
          >
            {regenerate.isPending ? 'Starting…' : 'Generate'}
          </button>
        </section>
      ) : null}

      {afterNarrative}

      {/* Unified Findings feed combining synthesized life_insights and live statistical correlations. */}
      {!completelyEmpty && (
        <section
          id="findings"
          ref={findingsSectionRef}
          className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-4 sm:p-6 space-y-3.5"
        >
          {/* Section header + statistical window selector + Refresh stats */}
          <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2.5 sm:gap-3">
            <div className="flex items-baseline gap-2.5 min-w-0">
              <h2 className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white">
                Findings
              </h2>
              {unifiedAll.length > 0 && (
                <span className="text-[10px] uppercase tracking-[0.14em] tabular-nums text-neutral-500 dark:text-neutral-400">
                  {filteredFindings.length === unifiedAll.length
                    ? unifiedAll.length
                    : `${filteredFindings.length} of ${unifiedAll.length}`}
                </span>
              )}
            </div>

            <div className="flex items-center gap-1.5 sm:gap-2 shrink-0 flex-wrap sm:flex-nowrap">
              <div
                role="group"
                aria-label="Statistical window"
                className="flex items-center gap-1.5"
              >
                {WINDOWS.map((w) => (
                  <button
                    key={w}
                    type="button"
                    aria-pressed={windowDays === w}
                    onClick={() => setWindow(w)}
                    className={`${togglePillCls(windowDays === w)} min-h-[44px] sm:min-h-0 tabular-nums`}
                  >
                    {w}d
                  </button>
                ))}
              </div>
              <button
                type="button"
                onClick={() => refreshCorrelations.mutate()}
                disabled={refreshCorrelations.isPending}
                className={`${SECONDARY_PILL_CLS} min-h-[44px] sm:min-h-0 ml-auto sm:ml-0 disabled:opacity-50`}
              >
                {refreshCorrelations.isPending ? 'Updating…' : 'Refresh stats'}
              </button>
            </div>
          </div>

          {/* Single-row scrollable filter rail + dismissed toggle */}
          <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2 pb-3 border-b border-neutral-200 dark:border-neutral-800">
            <div
              role="group"
              aria-label="Filter findings"
              className="flex flex-nowrap items-center gap-1.5 overflow-x-auto no-scrollbar min-w-0"
            >
              {filterOptions.map((opt) => {
                const isActive = activeFilter === opt.id
                const count = filterCounts[opt.id]
                return (
                  <button
                    key={opt.id}
                    type="button"
                    aria-pressed={isActive}
                    onClick={() => setFilter(opt.id)}
                    className={`${togglePillCls(isActive)} min-h-[44px] sm:min-h-0 shrink-0 tabular-nums`}
                  >
                    {opt.label}
                    {count > 0 && <span className="ml-1.5 opacity-60">{count}</span>}
                  </button>
                )
              })}
            </div>

            {(combinedDismissedCount > 0 || showDismissed) && (
              <button
                type="button"
                onClick={() => setShowDismissed((v) => !v)}
                className="min-h-[44px] sm:min-h-0 self-end sm:self-auto shrink-0 inline-flex items-center text-[10px] uppercase tracking-[0.14em] tabular-nums text-neutral-500 dark:text-neutral-400 hover:text-neutral-900 dark:hover:text-white underline underline-offset-4 decoration-dotted"
              >
                {showDismissed
                  ? 'Hide dismissed'
                  : `Show dismissed (${combinedDismissedCount})`}
              </button>
            )}
          </div>

          {/* Unified Findings list */}
          {corrLoading && !hasAnyFindings ? (
            <div className="space-y-3 py-2 min-h-[200px]" aria-busy="true" aria-label="Loading findings">
              <SkeletonBlock className="h-14 w-full rounded-xl" />
              <SkeletonBlock className="h-14 w-full rounded-xl" />
              <SkeletonBlock className="h-14 w-full rounded-xl" />
            </div>
          ) : corrError && !hasAnyFindings ? (
            <EmptyState
              bare
              title="Couldn't load statistical findings"
              body="Something went wrong while computing correlations from your record."
              actions={[{ label: 'Retry', onClick: () => void refetchCorrelations() }]}
            />
          ) : filteredFindings.length === 0 ? (
            activeFilter !== 'all' ? (
              <EmptyState
                bare
                title="No matching findings"
                body="No findings match this filter in the selected window."
                actions={[
                  {
                    label: 'Show all',
                    onClick: () => setFilter('all'),
                    outline: true,
                  },
                ]}
              />
            ) : combinedDismissedCount > 0 && !showDismissed ? (
              <EmptyState
                bare
                title="All findings dismissed"
                body="You dismissed the findings in this window. Restore any of them at any time."
                actions={[
                  {
                    label: `Show dismissed (${combinedDismissedCount})`,
                    onClick: () => setShowDismissed(true),
                    outline: true,
                  },
                ]}
              />
            ) : (
              <EmptyState
                bare
                title="Not enough paired data yet"
                body="Findings appear once Autome generates a Daily Brief or has at least two weeks of overlapping daily streams, longitudinal blood panels, or genome data alongside your labs."
              />
            )
          ) : (
            <div className="divide-y divide-neutral-200 dark:divide-neutral-800">
              {filteredFindings.map((item) => (
                <UnifiedFindingCard
                  key={item.uid}
                  item={item}
                  onAction={handleFindingAction}
                />
              ))}
            </div>
          )}

          {corrError && hasAnyFindings && (
            <div className="pt-2 border-t border-neutral-100 dark:border-neutral-900 flex items-center justify-between gap-3 text-[11px] text-neutral-500 dark:text-neutral-400">
              <span>Live statistical correlations couldn&rsquo;t load right now.</span>
              <button
                type="button"
                onClick={() => void refetchCorrelations()}
                className="min-h-[44px] sm:min-h-0 inline-flex items-center text-[10px] uppercase tracking-[0.14em] text-neutral-700 dark:text-neutral-300 hover:text-neutral-900 dark:hover:text-white underline underline-offset-4 decoration-dotted"
              >
                Retry
              </button>
            </div>
          )}

          {showGeneticsDisclaimer && (
            <p className="pt-2.5 border-t border-neutral-100 dark:border-neutral-900 text-[10px] text-neutral-400 dark:text-neutral-500">
              Genetic correlations are informational, not clinical diagnoses.
            </p>
          )}
        </section>
      )}

      {(data?.generated_at || corrData?.generated_at) && (
        <p className="text-[10px] uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500 tabular-nums">
          {data?.generated_at && (
            <>
              Today{' '}
              {new Date(data.generated_at).toLocaleString('en-US', {
                month: 'short',
                day: 'numeric',
                hour: 'numeric',
                minute: '2-digit',
              })}
            </>
          )}
          {data?.generated_at && corrData?.generated_at ? ' · ' : ''}
          {corrData?.generated_at && (
            <>
              Stats{' '}
              {new Date(corrData.generated_at).toLocaleString('en-US', {
                month: 'short',
                day: 'numeric',
                hour: 'numeric',
                minute: '2-digit',
              })}
              {corrData.summary.streams_analyzed.length > 0 &&
                ` · ${corrData.summary.streams_analyzed.length} streams analyzed`}
            </>
          )}
        </p>
      )}
    </div>
  )
}
