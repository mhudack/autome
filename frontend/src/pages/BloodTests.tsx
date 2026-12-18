import { useState, useMemo, useEffect, useRef, type KeyboardEvent } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { usePriorPhenotype } from '../components/common/PriorPhenotype'
import { ReportProblem } from '../components/support/SupportKit'
import { DomainImportStrip } from '../components/import/DomainImportStrip'
import {
  useBloodTestSummary,
  useBloodTestReports,
  useBloodTestTrends,
  useFlaggedResults,
  useDeleteBloodTestReport,
  reportProvenanceLabels,
  formatResultValue,
  type BloodTestReport,
} from '../hooks/useBloodTests'
import { EmptyState } from '../components/common/EmptyState'
import { ModuleSkeleton, SkeletonBlock } from '../components/common/ModuleSkeleton'
import { formatRange } from '../components/charts/labRange'
import { ACTION_PILL_CLS } from '../components/common/controls'
import { formatDay } from '../lib/datetime'
import { isOutOfDate } from '../lib/freshness'
import {
  fetchInsights,
  HEALTH_ACTIONS_QUERY_KEY,
  INSIGHTS_QUERY_KEY,
  type TrackedHealthAction,
} from '../lib/dnaInsights'
import {
  CATEGORY_ORDER,
  enrichBiomarkers,
  type EnrichedBiomarker,
} from '../lib/labsBrief'
import { CalmTrendChart, InlineRangeSpark } from '../components/labs/LabsVisuals'
import {
  BiomarkerDrawerBody,
  LabsSlideOver,
  ReportDrawerBody,
} from '../components/labs/LabsDrawer'

type LabsTab = 'overview' | 'all' | 'reports'
type AllViewMode = 'rows' | 'charts'

interface HealthActionsPayload {
  open: TrackedHealthAction[]
  snoozed: TrackedHealthAction[]
  done: TrackedHealthAction[]
}

function SimpleBiomarkerRow({
  item,
  onOpen,
}: {
  item: EnrichedBiomarker
  onOpen: (item: EnrichedBiomarker) => void
}) {
  const { trend, latest, unitDisplay } = item
  return (
    <button
      type="button"
      onClick={() => onOpen(item)}
      className="cv-auto w-full border-0 border-b border-neutral-100 dark:border-neutral-800/80 last:border-b-0 bg-transparent px-4 sm:px-5 py-3.5 flex items-center justify-between gap-4 text-left hover:bg-neutral-50/80 dark:hover:bg-neutral-900/50 transition-colors"
    >
      <span className="min-w-0 flex-1 flex items-baseline gap-2.5 flex-wrap">
        <span className="font-body text-[15px] font-medium text-neutral-900 dark:text-white">
          {trend.biomarker_name}
        </span>
        <span className="hidden sm:inline font-body text-[13.5px] text-neutral-500 dark:text-neutral-400">
          {item.role}
        </span>
      </span>
      <span className="flex items-center gap-3.5 sm:gap-4 shrink-0">
        {item.rowNote && (
          <span
            className={`hidden sm:inline text-[11px] whitespace-nowrap ${
              item.isActiveFlag
                ? 'text-red-600 dark:text-red-400'
                : 'text-neutral-500 dark:text-neutral-400'
            }`}
          >
            {item.rowNote}
          </span>
        )}
        <span
          className="hidden md:flex items-center justify-center w-[88px] h-[22px] shrink-0"
          title={`Trend & range (${formatRange(item.range.low, item.range.high, item.range.comparator)}${unitDisplay ? ` ${unitDisplay}` : ''})`}
        >
          <InlineRangeSpark item={item} />
        </span>
        <span
          className={`text-sm tabular-nums whitespace-nowrap min-w-[80px] text-right ${
            item.isActiveFlag
              ? 'text-red-600 dark:text-red-400 font-semibold'
              : 'text-neutral-900 dark:text-neutral-100 font-medium'
          }`}
        >
          {formatResultValue(latest.value)}
          {unitDisplay && (
            <span className="text-[11px] font-normal text-neutral-500 dark:text-neutral-400">
              {' '}
              {unitDisplay}
            </span>
          )}
        </span>
        <span className="text-neutral-400 dark:text-neutral-600 text-xs" aria-hidden="true">
          ›
        </span>
      </span>
    </button>
  )
}

function GroupedBiomarkers({
  items,
  mode,
  onOpen,
}: {
  items: EnrichedBiomarker[]
  mode: AllViewMode
  onOpen: (item: EnrichedBiomarker) => void
}) {
  const groups = useMemo(() => {
    const map = new Map<string, EnrichedBiomarker[]>()
    for (const item of items) {
      const cat = item.category || 'Other'
      const arr = map.get(cat)
      if (arr) arr.push(item)
      else map.set(cat, [item])
    }
    return [...map.entries()].sort(([a], [b]) => {
      const ia = CATEGORY_ORDER.indexOf(a)
      const ib = CATEGORY_ORDER.indexOf(b)
      if (ia === -1 && ib === -1) return a.localeCompare(b)
      if (ia === -1) return 1
      if (ib === -1) return -1
      return ia - ib
    })
  }, [items])

  if (!items.length) {
    return (
      <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 px-5 py-8 text-center text-xs text-neutral-500 dark:text-neutral-400">
        No biomarkers match these filters.
      </div>
    )
  }

  if (mode === 'charts') {
    return (
      <div className="space-y-7">
        {groups.map(([category, list]) => (
          <div key={category}>
            <div className="mb-2.5 flex items-baseline justify-between gap-2">
              <h3 className="text-[10px] font-semibold uppercase tracking-[0.15em] text-neutral-600 dark:text-neutral-400">
                {category} · {list.length}
              </h3>
            </div>
            <div className="grid grid-cols-1 md:grid-cols-2 gap-3.5">
              {list.map((item) => {
                const refStr = formatRange(item.range.low, item.range.high, item.range.comparator)
                return (
                  <button
                    key={item.trend.biomarker_name}
                    type="button"
                    onClick={() => onOpen(item)}
                    className="cv-auto-chart bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 hover:border-neutral-900 dark:hover:border-white p-4 text-left flex flex-col gap-2.5 transition-colors"
                  >
                    <div className="flex items-baseline justify-between gap-3">
                      <div className="min-w-0">
                        <div className="font-body text-[15px] font-medium text-neutral-900 dark:text-white truncate">
                          {item.trend.biomarker_name}
                        </div>
                        <div className="font-body text-[12.5px] text-neutral-500 dark:text-neutral-400 truncate">
                          {item.role}
                        </div>
                      </div>
                      <div
                        className={`text-sm tabular-nums whitespace-nowrap shrink-0 ${
                          item.isActiveFlag
                            ? 'text-red-600 dark:text-red-400 font-semibold'
                            : 'text-neutral-900 dark:text-white font-medium'
                        }`}
                      >
                        {formatResultValue(item.latest.value)}
                        {item.unitDisplay && (
                          <span className="text-[11px] font-normal text-neutral-500 dark:text-neutral-400">
                            {' '}
                            {item.unitDisplay}
                          </span>
                        )}
                      </div>
                    </div>
                    <CalmTrendChart item={item} compact />
                    <div className="flex items-baseline justify-between gap-2 text-[10.5px] text-neutral-500 dark:text-neutral-400">
                      <span>
                        {refStr !== '—' ? `Ref ${refStr}` : 'No range'}
                        {item.rowNote ? ` · ${item.rowNote}` : ''}
                      </span>
                      <span>Details →</span>
                    </div>
                  </button>
                )
              })}
            </div>
          </div>
        ))}
      </div>
    )
  }

  return (
    <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 overflow-hidden">
      {groups.map(([category, list]) => (
        <div key={category}>
          <div className="px-4 sm:px-5 py-2.5 bg-neutral-50 dark:bg-neutral-950 border-b border-neutral-100 dark:border-neutral-800/80 flex items-center justify-between text-[10px] uppercase tracking-[0.15em] text-neutral-500 dark:text-neutral-400">
            <span>{category}</span>
            <span className="tabular-nums">{list.length}</span>
          </div>
          {list.map((item) => (
            <SimpleBiomarkerRow
              key={item.trend.biomarker_name}
              item={item}
              onOpen={onOpen}
            />
          ))}
        </div>
      ))}
    </div>
  )
}

export function BloodTestsPanel() {
  const [searchParams, setSearchParams] = useSearchParams()
  const queryClient = useQueryClient()

  const { data: summary } = useBloodTestSummary()
  const { data: trends, isLoading: trendsLoading, isError: trendsError } = useBloodTestTrends()
  const { data: flaggedData, isLoading: flaggedLoading } = useFlaggedResults()
  const { data: reportsData, isLoading: reportsLoading } = useBloodTestReports()
  const deleteReport = useDeleteBloodTestReport()
  const { data: prior } = usePriorPhenotype()
  const { data: insightsData } = useQuery({
    queryKey: INSIGHTS_QUERY_KEY,
    queryFn: fetchInsights,
    retry: false,
    staleTime: 5 * 60_000,
  })
  const { data: actionsData } = useQuery<HealthActionsPayload>({
    queryKey: HEALTH_ACTIONS_QUERY_KEY,
    queryFn: async () => {
      const r = await fetch('/api/actions', { credentials: 'include' })
      if (!r.ok) throw new Error(`actions ${r.status}`)
      return r.json()
    },
    retry: false,
    staleTime: 60_000,
  })

  const urlBiomarker = searchParams.get('biomarker') || searchParams.get('q') || ''
  const urlReportId = Number(searchParams.get('report')) || null

  const [activeTab, setActiveTab] = useState<LabsTab>(() =>
    urlReportId ? 'reports' : urlBiomarker ? 'all' : 'overview',
  )
  const [allViewMode, setAllViewMode] = useState<AllViewMode>('rows')
  const [checkedPrep, setCheckedPrep] = useState<Set<string>>(() => new Set())
  const [copiedPrep, setCopiedPrep] = useState(false)
  const [deletingId, setDeletingId] = useState<number | null>(null)
  const [trackNoteByName, setTrackNoteByName] = useState<Record<string, string>>({})
  const [drawerState, setDrawerState] = useState<
    | null
    | { kind: 'biomarker'; name: string }
    | { kind: 'report'; reportId: number }
  >(null)

  const deepLinkedRef = useRef<string>('')
  const switchedReportRef = useRef<number | null>(null)
  const scrolledReportRef = useRef<number | null>(null)
  const tabRefs = useRef<(HTMLButtonElement | null)[]>([])

  const criticalSets = useMemo(() => {
    const ids = new Set<number>()
    const names = new Set<string>()
    for (const r of flaggedData?.flagged_results ?? []) {
      if (r.critical) ids.add(r.id)
    }
    for (const r of flaggedData?.current_flagged ?? []) {
      if (r.critical) {
        ids.add(r.id)
        names.add(r.biomarker_name.trim().toLowerCase())
      }
    }
    return { criticalResultIds: ids, criticalBiomarkerNames: names }
  }, [flaggedData])

  const brief = useMemo(
    () => enrichBiomarkers(trends ?? [], prior?.entries ?? [], insightsData, summary?.last_test, criticalSets),
    [trends, prior?.entries, insightsData, summary?.last_test, criticalSets],
  )

  const itemByName = useMemo(() => {
    const map = new Map<string, EnrichedBiomarker>()
    for (const it of brief.items) {
      map.set(it.trend.biomarker_name.toLowerCase(), it)
    }
    return map
  }, [brief.items])

  // 1. Sync ?biomarker= and ?q= URL changes to the All markers tab
  useEffect(() => {
    if (urlBiomarker) {
      setActiveTab('all')
    } else {
      deepLinkedRef.current = ''
    }
  }, [urlBiomarker])

  // 2. Auto-open the drawer once when a deep-linked biomarker resolves in itemByName
  useEffect(() => {
    if (!urlBiomarker || deepLinkedRef.current === urlBiomarker) return
    const key = urlBiomarker.trim().toLowerCase()
    const aliases: Record<string, string[]> = {
      'hs-crp': ['hs-crp', 'crp', 'c-reactive protein', 'high-sensitivity crp'],
      crp: ['hs-crp', 'crp', 'c-reactive protein'],
      alp: ['alp', 'alkaline phosphatase'],
      mcv: ['mcv', 'mean corpuscular volume'],
      rdw: ['rdw', 'red cell distribution width'],
      'lymphocyte %': ['lymphocyte %', 'lymphocytes %', 'lymphocyte percent', 'lymphocytes', 'lymphocyte count', 'lymphocyte'],
      'white cell count': ['white cell count', 'white blood cells', 'white blood cell count', 'wbc', 'leukocytes'],
      glucose: ['glucose', 'glucose (fasting)', 'fasting glucose'],
    }
    const candidates = aliases[key] ?? [key]
    let matched: EnrichedBiomarker | undefined
    for (const c of candidates) {
      matched = itemByName.get(c)
      if (matched) break
    }
    if (!matched) {
      matched = brief.items.find(
        (item) =>
          item.trend.biomarker_name.toLowerCase().includes(key) ||
          (item.trend.canonical_id || '').toLowerCase().replace(/_/g, ' ') === key,
      )
    }
    if (matched) {
      deepLinkedRef.current = urlBiomarker
      setDrawerState({ kind: 'biomarker', name: matched.trend.biomarker_name })
    }
  }, [urlBiomarker, itemByName, brief.items])

  // Sync ?report={id} deep-link (from Add data) once per report ID
  useEffect(() => {
    if (!urlReportId) {
      switchedReportRef.current = null
      scrolledReportRef.current = null
      return
    }
    if (switchedReportRef.current === urlReportId) return
    if (!reportsData?.reports.some((r) => r.id === urlReportId)) return
    switchedReportRef.current = urlReportId
    setActiveTab('reports')
  }, [urlReportId, reportsData])

  useEffect(() => {
    if (
      activeTab !== 'reports' ||
      reportsLoading ||
      !urlReportId ||
      scrolledReportRef.current === urlReportId
    ) {
      return
    }
    const el = document.getElementById(`report-${urlReportId}`)
    if (el) {
      scrolledReportRef.current = urlReportId
      el.scrollIntoView({ block: 'center', behavior: 'smooth' })
    }
  }, [activeTab, reportsLoading, urlReportId, reportsData])

  const allTrackedActions = useMemo<TrackedHealthAction[]>(() => {
    if (!actionsData) return []
    return [...(actionsData.open ?? []), ...(actionsData.snoozed ?? []), ...(actionsData.done ?? [])]
  }, [actionsData])

  const isTracked = (item: EnrichedBiomarker) => {
    const target = item.trend.biomarker_name.trim().toLowerCase()
    if (!target) return false
    const expectedTitle = `follow up on ${target}`
    return allTrackedActions.some((a) => {
      const insightTitle = (a.insight_title || '').trim().toLowerCase()
      const actionTitle = (a.title || '').trim().toLowerCase()
      return insightTitle === target || actionTitle === expectedTitle
    })
  }

  const trackAction = useMutation({
    mutationFn: async (item: EnrichedBiomarker) => {
      const detail = item.advice.join(' ')
      const r = await fetch('/api/actions', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        credentials: 'include',
        body: JSON.stringify({
          title: `Follow up on ${item.trend.biomarker_name}`,
          detail,
          insight_title: item.trend.biomarker_name,
          domain: item.category.toLowerCase(),
          priority: item.isActiveFlag ? 'high' : 'normal',
        }),
      })
      if (r.status === 409) return { alreadyExists: true }
      if (!r.ok) throw new Error(`Couldn't add action (${r.status})`)
      return r.json()
    },
    onSuccess: (res, item) => {
      const key = item.trend.biomarker_name
      if (res && typeof res === 'object' && 'alreadyExists' in res) {
        setTrackNoteByName((p) => ({ ...p, [key]: 'Already in your Actions list.' }))
      } else {
        setTrackNoteByName((p) => ({ ...p, [key]: 'Added to Actions.' }))
      }
      void queryClient.invalidateQueries({ queryKey: HEALTH_ACTIONS_QUERY_KEY })
    },
    onError: (err: Error, item) => {
      setTrackNoteByName((p) => ({
        ...p,
        [item.trend.biomarker_name]: err.message || "Couldn't add action.",
      }))
    },
  })

  const handleDeleteReport = async (reportId: number) => {
    if (!confirm('Are you sure you want to delete this lab report? This cannot be undone.')) {
      return
    }
    setDeletingId(reportId)
    try {
      await deleteReport.mutateAsync(reportId)
      if (drawerState?.kind === 'report' && drawerState.reportId === reportId) {
        setDrawerState(null)
      }
    } finally {
      setDeletingId(null)
    }
  }

  const handleTogglePrep = (id: string) => {
    setCheckedPrep((prev) => {
      const next = new Set(prev)
      if (next.has(id)) next.delete(id)
      else next.add(id)
      return next
    })
  }

  const handleCopyPrep = () => {
    const clean = (s: string) => s.replace(/[\r\n]+/g, ' ').trim()
    const lines = [
      'Next blood draw reminders:',
      ...brief.nextDraw.map((item, i) => `${i + 1}. ${clean(item.title)} — ${clean(item.why)}`),
    ].join('\n')
    if (navigator.clipboard?.writeText) {
      void navigator.clipboard
        .writeText(lines)
        .then(() => {
          setCopiedPrep(true)
          setTimeout(() => setCopiedPrep(false), 2000)
        })
        .catch(() => {})
    }
  }

  const openBiomarker = (item: EnrichedBiomarker) => {
    setDrawerState({ kind: 'biomarker', name: item.trend.biomarker_name })
  }

  const closeDrawer = () => {
    setDrawerState(null)
    if (searchParams.has('biomarker') || searchParams.has('q')) {
      const next = new URLSearchParams(searchParams)
      next.delete('biomarker')
      next.delete('q')
      setSearchParams(next, { replace: true })
    }
  }

  const openBiomarkerByName = (name: string) => {
    const match = itemByName.get(name.trim().toLowerCase())
    if (match) {
      setDrawerState({ kind: 'biomarker', name: match.trend.biomarker_name })
    }
  }

  const hasTrendByName = (name: string) => itemByName.has(name.trim().toLowerCase())

  const activeDrawerItem =
    drawerState?.kind === 'biomarker'
      ? itemByName.get(drawerState.name.toLowerCase()) ?? null
      : null

  const activeDrawerReport: BloodTestReport | null =
    drawerState?.kind === 'report'
      ? reportsData?.reports.find((r) => r.id === drawerState.reportId) ?? null
      : null

  const drawerResetKey =
    drawerState?.kind === 'biomarker'
      ? `b:${drawerState.name}`
      : drawerState?.kind === 'report'
        ? `r:${drawerState.reportId}`
        : ''

  // No reports: one clean empty state
  if (summary && summary.total_reports === 0) {
    return (
      <EmptyState
        title="No labs yet"
        body="Upload a lab report PDF and each marker is read out, charted over time and checked against its reference range."
        actions={[{ label: 'Upload a lab report', to: '/upload?type=lab&from=empty_state' }]}
      />
    )
  }

  const reports = reportsData?.reports ?? []
  const tabs: { id: LabsTab; label: string }[] = [
    { id: 'overview', label: 'Overview' },
    { id: 'all', label: `All markers (${brief.items.length})` },
    { id: 'reports', label: `Reports (${reports.length || summary?.total_reports || 0})` },
  ]

  const onTabKeyDown = (e: KeyboardEvent<HTMLDivElement>) => {
    if (!['ArrowRight', 'ArrowLeft', 'Home', 'End'].includes(e.key)) return
    const idx = tabs.findIndex((t) => t.id === activeTab)
    if (idx === -1) return
    e.preventDefault()
    const nextIdx =
      e.key === 'ArrowRight'
        ? (idx + 1) % tabs.length
        : e.key === 'ArrowLeft'
          ? (idx - 1 + tabs.length) % tabs.length
          : e.key === 'Home'
            ? 0
            : tabs.length - 1
    setActiveTab(tabs[nextIdx].id)
    tabRefs.current[nextIdx]?.focus()
  }

  return (
    <div className="space-y-8">
      {/* Calm underline tabs matching DNA Clinical Brief & approved Labs mockup */}
      <div
        role="tablist"
        aria-label="Labs views"
        onKeyDown={onTabKeyDown}
        className="flex items-center gap-5 border-b border-neutral-200 dark:border-neutral-800 overflow-x-auto overflow-y-hidden [scrollbar-width:none] print:hidden"
      >
        {tabs.map((tab, idx) => {
          const selected = activeTab === tab.id
          return (
            <button
              key={tab.id}
              ref={(el) => {
                tabRefs.current[idx] = el
              }}
              type="button"
              role="tab"
              tabIndex={selected ? 0 : -1}
              aria-selected={selected}
              onClick={() => setActiveTab(tab.id)}
              className={`relative shrink-0 py-2.5 text-[11px] font-medium uppercase tracking-[0.14em] whitespace-nowrap transition-colors ${
                selected
                  ? "text-neutral-900 dark:text-white after:content-[''] after:absolute after:inset-x-0 after:bottom-0 after:border-b-2 after:border-neutral-900 dark:after:border-white"
                  : 'text-neutral-500 dark:text-neutral-400 hover:text-neutral-900 dark:hover:text-white'
              }`}
            >
              {tab.label}
            </button>
          )
        })}
      </div>

      {activeTab === 'reports' ? (
        /* Reports tab loads independently of trends */
        <div className="space-y-3">
          {reportsLoading ? (
            <div
              aria-busy="true"
              aria-label="Loading lab reports"
              className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 divide-y divide-neutral-100 dark:divide-neutral-800/80 overflow-hidden"
            >
              {Array.from({ length: 5 }, (_, i) => (
                <div key={i} className="px-4 sm:px-5 py-3.5 flex items-center justify-between gap-4" aria-hidden="true">
                  <div className="flex items-center gap-3 flex-1 min-w-0">
                    <SkeletonBlock className="h-4 w-36" />
                    <SkeletonBlock className="h-3.5 w-28" />
                  </div>
                  <SkeletonBlock className="h-3.5 w-16" />
                </div>
              ))}
            </div>
          ) : !reports.length ? (
            <div className="text-center py-12 text-xs text-neutral-500 dark:text-neutral-400">
              No lab reports uploaded yet.
            </div>
          ) : (
            <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 divide-y divide-neutral-100 dark:divide-neutral-800/80 overflow-hidden">
              {reports.map((report) => {
                const isTarget = report.id === urlReportId
                const meta = [report.lab_name, ...reportProvenanceLabels(report)]
                  .filter(Boolean)
                  .join(' · ')
                return (
                  <div
                    key={report.id}
                    id={`report-${report.id}`}
                    aria-current={isTarget || undefined}
                    className={`px-4 sm:px-5 py-3.5 flex items-center justify-between gap-4 hover:bg-neutral-50/80 dark:hover:bg-neutral-900/50 transition-colors ${
                      isTarget ? 'border-l-2 border-neutral-900 dark:border-white' : ''
                    }`}
                  >
                    <button
                      type="button"
                      onClick={() => setDrawerState({ kind: 'report', reportId: report.id })}
                      className="min-w-0 flex-1 text-left"
                    >
                      <div className="flex items-baseline gap-2.5 flex-wrap">
                        <span className="font-body text-[15px] font-medium text-neutral-900 dark:text-white">
                          {formatDay(report.test_date, { month: 'long', day: 'numeric', year: 'numeric' })}
                        </span>
                        {meta && (
                          <span className="font-body text-[13.5px] text-neutral-500 dark:text-neutral-400 truncate">
                            {meta}
                          </span>
                        )}
                      </div>
                    </button>
                    <div className="flex items-center gap-3 shrink-0">
                      <span className="text-[11px] tabular-nums text-neutral-500 dark:text-neutral-400 whitespace-nowrap">
                        {report.biomarker_count} markers
                      </span>
                      <ReportProblem
                        table="blood_test_reports"
                        id={report.id}
                        label={`Lab report from ${formatDay(report.test_date, { month: 'short', day: 'numeric', year: 'numeric' })}`}
                        className="hidden sm:inline-block"
                      />
                      <button
                        type="button"
                        onClick={() => setDrawerState({ kind: 'report', reportId: report.id })}
                        aria-label={`Inspect report from ${report.test_date}`}
                        className="text-neutral-400 dark:text-neutral-600 hover:text-neutral-900 dark:hover:text-white text-xs px-1"
                      >
                        ›
                      </button>
                    </div>
                  </div>
                )
              })}
            </div>
          )}
        </div>
      ) : trendsLoading || (flaggedLoading && !flaggedData) ? (
        <div className="space-y-8" aria-busy="true" aria-label="Loading lab results">
          <ModuleSkeleton title="Needs attention" minHeightClass="min-h-[180px]" lines={3} />
          <ModuleSkeleton title="Explained by DNA & history" minHeightClass="min-h-[160px]" lines={3} />
          <ModuleSkeleton title="Next draw" minHeightClass="min-h-[140px]" lines={2} />
        </div>
      ) : trendsError ? (
        <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 px-5 py-6 text-center">
          <p className="prose-body text-[15px] text-neutral-600 dark:text-neutral-400 mx-auto">
            Couldn&apos;t load your lab trends. Refresh the page to try again.
          </p>
        </div>
      ) : activeTab === 'overview' ? (
        <div className="space-y-9">
          {/* 1. Needs attention */}
          <section className="space-y-3" data-labs-section="attention">
            <div className="flex items-baseline justify-between gap-3 flex-wrap">
              <h2 className="text-[11px] font-semibold uppercase tracking-[0.16em] text-neutral-900 dark:text-white">
                Needs attention · {brief.attention.length}
              </h2>
              {brief.attention.length > 0 && (
                <span className="text-[10px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
                  Tap any item to read why &amp; see full history
                </span>
              )}
            </div>

            {brief.attention.length === 0 ? (
              <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 px-5 py-4">
                <p className="prose-body text-[15px] text-neutral-600 dark:text-neutral-400">
                  {brief.items.length === 0
                    ? 'No numeric lab trends are available to summarize yet. Open the Reports tab to inspect your uploaded panels.'
                    : brief.explained.length > 0
                      ? 'No active out-of-range flags need follow-up; see contextual flags below.'
                      : 'Every marker in your latest blood work is inside its reference range with no concerning drift.'}
                </p>
              </div>
            ) : (
              <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 divide-y divide-neutral-100 dark:divide-neutral-800/80 overflow-hidden">
                {brief.attention.map((item) => {
                  const refStr = formatRange(item.range.low, item.range.high, item.range.comparator)
                  return (
                    <button
                      key={item.trend.biomarker_name}
                      type="button"
                      onClick={() => openBiomarker(item)}
                      className="w-full px-5 py-5 text-left block hover:bg-neutral-50/80 dark:hover:bg-neutral-900/50 transition-colors"
                    >
                      <div className="flex items-baseline justify-between gap-4">
                        <div className="min-w-0">
                          <span className="font-body text-[17px] font-semibold text-neutral-900 dark:text-white">
                            {item.trend.biomarker_name}
                          </span>
                          <span className="hidden sm:inline font-body text-[14px] text-neutral-500 dark:text-neutral-400 ml-2.5">
                            {item.role}
                          </span>
                        </div>
                        <div className="flex items-center gap-4 shrink-0">
                          {item.isCritical && (
                            <span className="text-[10px] font-semibold uppercase tracking-[0.14em] text-red-600 dark:text-red-400">
                              Critical
                            </span>
                          )}
                          <span className="hidden md:flex items-center justify-center w-[88px] h-[22px]">
                            <InlineRangeSpark item={item} />
                          </span>
                          <span
                            className={`text-base font-semibold tabular-nums whitespace-nowrap ${
                              item.isActiveFlag
                                ? 'text-red-600 dark:text-red-400'
                                : 'text-neutral-900 dark:text-white'
                            }`}
                          >
                            {formatResultValue(item.latest.value)}
                            {item.unitDisplay && (
                              <span className="text-[11.5px] font-normal text-neutral-500 dark:text-neutral-400">
                                {' '}
                                {item.unitDisplay}
                              </span>
                            )}
                          </span>
                        </div>
                      </div>

                      <p className="mt-2 prose-body text-[15px] text-neutral-600 dark:text-neutral-300">
                        {item.briefSummary}
                      </p>

                      <div className="mt-2.5 flex items-baseline justify-between gap-3 flex-wrap text-[11px] text-neutral-500 dark:text-neutral-400">
                        <span className="tabular-nums">
                          {formatDay(item.latest.date, { month: 'short', day: 'numeric', year: 'numeric' })}
                          {refStr !== '—' ? ` · Ref ${refStr}` : ''}
                          {item.dna ? ' · DNA context inside' : ''}
                        </span>
                        <span>Read more →</span>
                      </div>
                    </button>
                  )
                })}
              </div>
            )}
          </section>

          {/* 2. Flagged, with context */}
          {brief.explained.length > 0 && (
            <section className="space-y-3" data-labs-section="benign">
              <div className="flex items-baseline justify-between gap-3 flex-wrap">
                <h2 className="text-[11px] font-semibold uppercase tracking-[0.16em] text-neutral-900 dark:text-white">
                  Flagged, with context · {brief.explained.length}
                </h2>
                <span className="text-[10px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
                  Lower urgency
                </span>
              </div>
              <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 overflow-hidden">
                {brief.explained.map((item) => (
                  <SimpleBiomarkerRow
                    key={item.trend.biomarker_name}
                    item={item}
                    onOpen={openBiomarker}
                  />
                ))}
              </div>
            </section>
          )}

          {/* 3. For your next blood draw */}
          {brief.nextDraw.length > 0 && (
            <section className="space-y-3" data-labs-section="next-draw">
              <div className="flex items-baseline justify-between gap-3 flex-wrap">
                <h2 className="text-[11px] font-semibold uppercase tracking-[0.16em] text-neutral-900 dark:text-white">
                  For your next blood draw
                </h2>
                <button
                  type="button"
                  onClick={handleCopyPrep}
                  className="text-[10.5px] uppercase tracking-[0.13em] text-neutral-500 dark:text-neutral-400 underline decoration-dotted underline-offset-2 hover:text-neutral-900 dark:hover:text-white hover:decoration-solid"
                >
                  {copiedPrep ? 'Copied ✓' : 'Copy list'}
                </button>
              </div>
              <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 divide-y divide-neutral-100 dark:divide-neutral-800/80 overflow-hidden">
                {brief.nextDraw.map((prep) => {
                  const done = checkedPrep.has(prep.id)
                  return (
                    <div key={prep.id} className="px-4 sm:px-5 py-3.5 flex items-start gap-3">
                      <input
                        type="checkbox"
                        id={prep.id}
                        checked={done}
                        onChange={() => handleTogglePrep(prep.id)}
                        className="mt-1 h-4 w-4 accent-neutral-900 dark:accent-white cursor-pointer shrink-0"
                      />
                      <div className="min-w-0 flex-1">
                        <label
                          htmlFor={prep.id}
                          className={`block font-body text-[15px] font-medium cursor-pointer ${
                            done
                              ? 'line-through text-neutral-400 dark:text-neutral-500'
                              : 'text-neutral-900 dark:text-white'
                          }`}
                        >
                          {prep.title}
                        </label>
                        <p className="mt-0.5 prose-body text-[13.5px] text-neutral-500 dark:text-neutral-400">
                          {prep.why}
                        </p>
                      </div>
                      <button
                        type="button"
                        onClick={() => openBiomarkerByName(prep.biomarkerName)}
                        className="shrink-0 text-[10.5px] uppercase tracking-[0.13em] text-neutral-500 dark:text-neutral-400 underline decoration-dotted underline-offset-2 hover:text-neutral-900 dark:hover:text-white hover:decoration-solid"
                      >
                        Why →
                      </button>
                    </div>
                  )
                })}
              </div>
            </section>
          )}

          {/* 4. In range */}
          {brief.inRange.length > 0 && (
            <section className="space-y-3" data-labs-section="in-range">
              <div className="flex items-baseline justify-between gap-3 flex-wrap">
                <h2 className="text-[11px] font-semibold uppercase tracking-[0.16em] text-neutral-900 dark:text-white">
                  In range · {brief.inRange.length}
                </h2>
                <span className="text-[10px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
                  Click any row for explanation &amp; history
                </span>
              </div>
              <GroupedBiomarkers items={brief.inRange} mode="rows" onOpen={openBiomarker} />
            </section>
          )}
        </div>
      ) : (
        /* All markers tab */
        <div className="space-y-4">
          <div className="flex items-center justify-end">
            <div
              role="group"
              aria-label="List layout"
              className="inline-flex items-center rounded-full border border-neutral-200 dark:border-neutral-800 bg-white dark:bg-black p-0.5 gap-0.5"
            >
              <button
                type="button"
                onClick={() => setAllViewMode('rows')}
                aria-pressed={allViewMode === 'rows'}
                className={`px-2.5 py-1 rounded-full text-[10px] uppercase tracking-[0.12em] transition-colors ${
                  allViewMode === 'rows'
                    ? 'bg-neutral-900 dark:bg-white text-white dark:text-black'
                    : 'text-neutral-500 dark:text-neutral-400 hover:text-neutral-900 dark:hover:text-white'
                }`}
              >
                Rows
              </button>
              <button
                type="button"
                onClick={() => setAllViewMode('charts')}
                aria-pressed={allViewMode === 'charts'}
                className={`px-2.5 py-1 rounded-full text-[10px] uppercase tracking-[0.12em] transition-colors ${
                  allViewMode === 'charts'
                    ? 'bg-neutral-900 dark:bg-white text-white dark:text-black'
                    : 'text-neutral-500 dark:text-neutral-400 hover:text-neutral-900 dark:hover:text-white'
                }`}
              >
                Charts
              </button>
            </div>
          </div>

          <GroupedBiomarkers
            items={brief.items}
            mode={allViewMode}
            onOpen={openBiomarker}
          />
        </div>
      )}

      {/* Slide-over detail drawer for biomarkers and reports */}
      <LabsSlideOver
        open={Boolean(activeDrawerItem || activeDrawerReport)}
        resetKey={drawerResetKey}
        onClose={closeDrawer}
      >
        {activeDrawerItem ? (
          <BiomarkerDrawerBody
            item={activeDrawerItem}
            onClose={closeDrawer}
            tracked={isTracked(activeDrawerItem)}
            trackingPending={trackAction.isPending}
            trackNote={trackNoteByName[activeDrawerItem.trend.biomarker_name]}
            onTrackAction={() => trackAction.mutate(activeDrawerItem)}
          />
        ) : activeDrawerReport ? (
          <ReportDrawerBody
            report={activeDrawerReport}
            onClose={closeDrawer}
            onSelectBiomarker={(name) => openBiomarkerByName(name)}
            hasTrend={hasTrendByName}
            onDelete={(id) => void handleDeleteReport(id)}
            deleting={deletingId === activeDrawerReport.id}
          />
        ) : null}
      </LabsSlideOver>
    </div>
  )
}

export function BloodTests() {
  const { data: summary } = useBloodTestSummary()
  const { data: prior } = usePriorPhenotype()
  const latest = summary?.last_test
    ? formatDay(summary.last_test, {
        month: 'short',
        day: 'numeric',
        year: 'numeric',
      })
    : null
  const hasDna = (prior?.entries ?? []).some((e) => e.prior_available)

  return (
    <div className="space-y-6">
      <div className="flex items-start justify-between gap-4 flex-wrap">
        <div>
          <h1 className="font-body text-2xl sm:text-[28px] font-semibold tracking-tight leading-tight text-neutral-900 dark:text-white">
            Labs
          </h1>
          <p className="mt-1 min-h-[17px] text-[11px] tabular-nums text-neutral-500 dark:text-neutral-400">
            {latest || summary?.total_reports ? (
              <>
                {latest ? `Latest ${latest}` : ''}
                {latest && isOutOfDate('labs', summary?.last_test) ? ' · out of date' : ''}
                {summary?.total_reports ? `${latest ? ' · ' : ''}${summary.total_reports} ${summary.total_reports === 1 ? 'panel' : 'panels'}` : ''}
                {hasDna ? ' · DNA linked' : ''}
              </>
            ) : (
              '\u00A0'
            )}
          </p>
        </div>
        <Link
          to="/upload?type=lab"
          className={`${ACTION_PILL_CLS} print:hidden`}
        >
          Upload PDF
        </Link>
      </div>

      <div className="print:hidden"><DomainImportStrip domains="lab" /></div>

      <BloodTestsPanel />
    </div>
  )
}
