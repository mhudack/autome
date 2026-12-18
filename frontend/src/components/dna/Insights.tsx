import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { EmailNotice } from '../import/EmailNotice'
import { EmptyState } from '../common/EmptyState'
import { ModuleSkeleton } from '../common/ModuleSkeleton'
import { RunErrorLine } from '../common/RunErrorLine'
import { DrugLookupCard, resolveDrugQuery } from './DrugLookupCard'
import { GenesVsRealityCard } from './GenesVsRealityCard'
import {
  buildTrackedActionTitle,
  DNA_INSIGHTS_STALE_MS,
  fetchInsights,
  findTrackedAction,
  HEALTH_ACTIONS_QUERY_KEY,
  insightReviewKey,
  INSIGHTS_QUERY_KEY,
  isT3,
  parseHighlight,
  REVIEWED_PREF_KEY,
  type Insight,
  type InsightsResponse,
  type TrackedHealthAction,
} from '../../lib/dnaInsights'
import { GENOME_QC_QUERY_KEY, fetchGenomeQc, fetchPreferences } from '../../lib/dnaPrefetch'
import { PHARMCAT_QUERY_KEY } from '../genome/CpicDiplotypes'
import { APOE_QUERY_KEY } from '../genome/ApoeResult'
import { ApoeHidden } from '../genome/ApoeChoice'
import { CoverageLabel, NotTested } from '../genome/CoverageLabel'
import { ARRAY_ROW_LABEL } from '../../hooks/useGenomeSource'
import { useApoePreference } from '../../hooks/useApoePreference'
import { formatResultValue } from '../../hooks/useBloodTests'
import {
  classifyInsightSignal,
  formatStarAllele,
  pickStandoutInsights,
  rankInsightSignal,
} from '../../lib/dnaUi'
import { buildMedicationProfiles, type MedicationProfile } from '../../lib/dnaMedBrief'
import {
  apoeCardMeta,
  ApoeDrawerBody,
  BodySystemDrawerBody,
  DnaSlideOver,
  InsightDrawerBody,
  MedicationProfileDrawerBody,
  ReconciliationDrawerBody,
  tonePillCls,
} from './DnaDrawer'
import type { ApoeResponse, PharmCatResponse } from '../../types'

/**
 * The DNA Brief and Medications views (Option A — Clinical Brief).
 *
 * - Brief (`mode="insights"`):
 *   - Band 1: What stands out for you (reconciled cards, APOE card gated by
 *     user preference, and top standout findings in a 3-column grid).
 *   - Band 2: Genes vs. Reality scorecard (tappable rows with drawer & advice).
 *   - Band 3: Explore by body system (4-column directory opening a slide-over
 *     drawer with every finding in that system, including early research).
 * - Medications (`mode="medications"`): unified drug/gene lookup + quiet
 *   Clinician PGx card toggle, plain-English drug-first medication profile
 *   cards, clean medication findings list, and one collapsed technical
 *   reference disclosure for all called CPIC pharmacogenes.
 *
 * Every card, finding, body system, APOE call, and medication profile syncs
 * cleanly to URL query params (`?finding=`, `?system=`, `?rec=`, `?apoe=1`,
 * `?tab=medications&med=`) so every item has a clean, copyable permalink and
 * legacy `?highlight=` / `?domain=` links open the right drawer automatically.
 */

const INSIGHTS_COPY = {
  loadFailed: "Insights didn't load.",
  retry: 'Try again',
  retrying: 'Loading…',
  emptyTitle: 'No insights yet',
  emptyBody: 'Generation takes a few minutes.',
  generate: 'Generate insights',
  starting: 'Starting…',
} as const

interface HealthActionsPayload {
  open: TrackedHealthAction[]
  snoozed: TrackedHealthAction[]
  done: TrackedHealthAction[]
}

function useInsights() {
  return useQuery({
    queryKey: INSIGHTS_QUERY_KEY,
    queryFn: fetchInsights,
    staleTime: DNA_INSIGHTS_STALE_MS,
  })
}

function useHealthActions(enabled: boolean) {
  return useQuery<HealthActionsPayload>({
    queryKey: HEALTH_ACTIONS_QUERY_KEY,
    queryFn: async ({ signal }) => {
      const r = await fetch('/api/actions', { credentials: 'include', signal })
      if (!r.ok) throw new Error(`actions ${r.status}`)
      return r.json()
    },
    enabled,
    staleTime: 60_000,
  })
}

async function postControl(path: string): Promise<unknown> {
  const r = await fetch(path, { method: 'POST', credentials: 'include' })
  if (!r.ok) {
    let detail = `${r.status}`
    try {
      const body = await r.json()
      if (body && typeof body.detail === 'string') detail = body.detail
    } catch {
      /* no JSON body */
    }
    throw new Error(detail)
  }
  return r.json()
}

const PILL_CLS =
  'shrink-0 px-2.5 py-1 rounded-full text-[10px] uppercase tracking-[0.12em] border border-neutral-200 dark:border-neutral-800 text-neutral-700 dark:text-neutral-200 hover:border-neutral-900 dark:hover:border-white transition-colors disabled:opacity-50 disabled:cursor-not-allowed'

const QUIET_BTN_CLS =
  'inline-flex items-center min-h-8 px-2 text-[10px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400 ' +
  'underline decoration-dotted underline-offset-2 hover:text-neutral-900 dark:hover:text-white hover:decoration-solid ' +
  'disabled:opacity-50 disabled:cursor-not-allowed'

export const MEDICATIONS_DOMAIN = 'medications'
export const APOE_DOMAIN = 'brain'

const DRAWER_PARAM_KEYS = ['finding', 'highlight', 'system', 'domain', 'from', 'rec', 'apoe', 'med'] as const

export function MedicationsInsightsSection() {
  return <InsightsSection mode="medications" />
}

export function InsightsSection({
  mode = 'insights',
}: {
  mode?: 'insights' | 'medications'
} = {}) {
  const isBrief = mode === 'insights'
  const isMedications = mode === 'medications'
  const queryClient = useQueryClient()
  const { data, isLoading, isError, isFetching, refetch } = useInsights()
  const [searchParams, setSearchParams] = useSearchParams()
  const [controlError, setControlError] = useState<string | null>(null)
  const [trackingIds, setTrackingIds] = useState<Set<number>>(() => new Set())
  const [completingIds, setCompletingIds] = useState<Set<number>>(() => new Set())
  const [retrying, setRetrying] = useState(false)
  useEffect(() => {
    if (!isFetching) setRetrying(false)
  }, [isFetching])

  const [clinicianCardOpen, setClinicianCardOpen] = useState(false)

  const { data: prefs, isSuccess: prefsLoaded, isError: prefsError } = useQuery<Record<string, unknown>>({
    queryKey: ['preferences'],
    queryFn: fetchPreferences,
    staleTime: 5 * 60_000,
  })
  const { value: apoePreference } = useApoePreference()
  const { data: apoeData, isError: apoeError } = useQuery<ApoeResponse>({
    queryKey: APOE_QUERY_KEY,
    queryFn: async ({ signal }) => {
      const r = await fetch('/api/genome/apoe', { credentials: 'include', signal })
      if (!r.ok) throw new Error(`apoe ${r.status}`)
      return r.json()
    },
    enabled: isBrief && apoePreference === 'show',
    staleTime: 60 * 60 * 1000,
  })
  const {
    data: pharmcatData,
    isLoading: pharmcatLoading,
    isError: pharmcatError,
  } = useQuery<PharmCatResponse>({
    queryKey: PHARMCAT_QUERY_KEY,
    queryFn: async ({ signal }) => {
      const r = await fetch('/api/genome/pharmcat', { credentials: 'include', signal })
      if (!r.ok) throw new Error(`pharmcat ${r.status}`)
      return r.json()
    },
    enabled: isMedications,
    staleTime: 60 * 60 * 1000,
  })
  const findingParam = parseHighlight(searchParams.get('finding') ?? searchParams.get('highlight'))
  const hasInsightsLoaded = (data?.domains.length ?? 0) > 0
  // Only fetch tracked actions when an insight drawer is actually open (the
  // only place tracked action badges/buttons are rendered).
  const { data: actionsData } = useHealthActions(hasInsightsLoaded && findingParam != null)

  const allTrackedActions = useMemo<TrackedHealthAction[]>(() => {
    if (!actionsData) return []
    return [...(actionsData.open ?? []), ...(actionsData.snoozed ?? []), ...(actionsData.done ?? [])]
  }, [actionsData])

  const reviewedList = useMemo<string[]>(() => {
    const raw = prefs?.[REVIEWED_PREF_KEY]
    return Array.isArray(raw) ? raw.filter((x): x is string => typeof x === 'string') : []
  }, [prefs])
  const reviewedKeys = useMemo(() => new Set(reviewedList), [reviewedList])

  const canReview = prefsLoaded && !prefsError && prefs != null
  const reviewedRef = useRef<string[]>(reviewedList)
  useEffect(() => {
    reviewedRef.current = reviewedList
  }, [reviewedList])
  const reviewQueueRef = useRef<Promise<void>>(Promise.resolve())
  const reviewSeqRef = useRef(0)

  const toggleReviewed = (insight: Insight) => {
    if (!canReview) return
    const key = insightReviewKey(insight.title)
    const current = reviewedRef.current
    const next = current.includes(key)
      ? current.filter((k) => k !== key)
      : [...current, key].slice(-150)
    reviewedRef.current = next
    const seq = ++reviewSeqRef.current
    const prevSnapshot = current

    queryClient.setQueryData<Record<string, unknown>>(['preferences'], (old) =>
      old ? { ...old, [REVIEWED_PREF_KEY]: next } : old,
    )

    reviewQueueRef.current = reviewQueueRef.current
      .catch(() => undefined)
      .then(async () => {
        try {
          const r = await fetch('/api/preferences', {
            method: 'PUT',
            headers: { 'Content-Type': 'application/json' },
            credentials: 'include',
            body: JSON.stringify({ values: { [REVIEWED_PREF_KEY]: next } }),
          })
          if (!r.ok) throw new Error(`preferences ${r.status}`)
          const updated = await r.json()
          if (seq === reviewSeqRef.current) {
            const saved = Array.isArray(updated?.[REVIEWED_PREF_KEY])
              ? updated[REVIEWED_PREF_KEY]
              : next
            reviewedRef.current = saved
            queryClient.setQueryData<Record<string, unknown>>(['preferences'], (old) =>
              old ? { ...old, [REVIEWED_PREF_KEY]: saved } : old,
            )
          }
        } catch {
          if (seq === reviewSeqRef.current) {
            reviewedRef.current = prevSnapshot
            queryClient.setQueryData<Record<string, unknown>>(['preferences'], (old) =>
              old ? { ...old, [REVIEWED_PREF_KEY]: prevSnapshot } : old,
            )
            void queryClient.invalidateQueries({ queryKey: ['preferences'] })
          }
        }
      })
  }

  const trackAction = useMutation({
    mutationFn: async ({ insight, domain }: { insight: Insight; domain: string }) => {
      const r = await fetch('/api/actions', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        credentials: 'include',
        body: JSON.stringify({
          title: buildTrackedActionTitle(insight),
          detail: insight.action,
          insight_title: insight.title,
          domain,
          priority: insight.evidence_tier === 'T1' ? 'high' : 'normal',
        }),
      })
      if (r.status === 409) return { alreadyExists: true }
      if (!r.ok) throw new Error(`Couldn't add action (${r.status})`)
      return r.json()
    },
    onMutate: ({ insight }) => {
      setTrackingIds((prev) => new Set(prev).add(insight.id))
    },
    onSettled: (_data, _err, { insight }) => {
      setTrackingIds((prev) => {
        const next = new Set(prev)
        next.delete(insight.id)
        return next
      })
      void queryClient.invalidateQueries({ queryKey: HEALTH_ACTIONS_QUERY_KEY })
    },
  })

  const completeAction = useMutation({
    mutationFn: async ({ actionId }: { actionId: number; insightId: number }) => {
      const r = await fetch(`/api/actions/${actionId}`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        credentials: 'include',
        body: JSON.stringify({ status: 'done' }),
      })
      if (!r.ok) throw new Error(`Couldn't mark done (${r.status})`)
      return r.json()
    },
    onMutate: ({ actionId }) => {
      setCompletingIds((prev) => new Set(prev).add(actionId))
    },
    onSettled: (_data, _err, { actionId }) => {
      setCompletingIds((prev) => {
        const next = new Set(prev)
        next.delete(actionId)
        return next
      })
      void queryClient.invalidateQueries({ queryKey: HEALTH_ACTIONS_QUERY_KEY })
    },
  })

  const invalidate = () => queryClient.invalidateQueries({ queryKey: INSIGHTS_QUERY_KEY })

  const regenerate = useMutation({
    mutationFn: () => postControl('/api/dna/insights/regenerate'),
    onMutate: () => setControlError(null),
    onSuccess: invalidate,
    onError: (e: Error) => setControlError(e.message),
  })

  const cancel = useMutation({
    mutationFn: () => postControl('/api/dna/insights/cancel'),
    onMutate: () => setControlError(null),
    onSuccess: invalidate,
    onError: (e: Error) => setControlError(e.message),
  })

  const generating = data?.status === 'generating' || data?.status === 'pending'
  const stopping = generating && (cancel.isPending || cancel.isSuccess || data?.cancel_requested)

  useEffect(() => {
    if (!generating) return
    const t = setInterval(invalidate, 4000)
    return () => clearInterval(t)
  }, [generating, queryClient])

  useEffect(() => {
    if (!generating && cancel.isSuccess) cancel.reset()
  }, [generating])

  const scopedData = useMemo<InsightsResponse | undefined>(() => {
    if (!data) return undefined
    const domains = data.domains.filter((d) =>
      isMedications ? d.domain === MEDICATIONS_DOMAIN : d.domain !== MEDICATIONS_DOMAIN,
    )
    if (isMedications) {
      return { ...data, domains, reconciliations: [] }
    }
    const scopedIds = new Set(domains.flatMap((d) => d.insights.map((i) => i.id)))
    const reconciliations = (data.reconciliations ?? []).filter(
      (c) => c.findings.length > 0 && c.findings.every((f) => scopedIds.has(f.insight_id)),
    )
    return { ...data, domains, reconciliations }
  }, [data, isMedications])

  const insightById = useMemo(() => {
    const map = new Map<number, { insight: Insight; domain: string; domainLabel: string }>()
    for (const d of scopedData?.domains ?? []) {
      for (const ins of d.insights) {
        map.set(ins.id, { insight: ins, domain: d.domain, domainLabel: d.label })
      }
    }
    return map
  }, [scopedData])

  const trackedByTitle = useMemo(() => {
    const map = new Map<string, TrackedHealthAction>()
    if (!scopedData || !allTrackedActions.length) return map
    for (const d of scopedData.domains) {
      for (const ins of d.insights) {
        const hit = findTrackedAction(ins, allTrackedActions)
        if (hit) map.set(ins.title.trim().toLowerCase(), hit)
      }
    }
    return map
  }, [scopedData, allTrackedActions])

  const standoutInsights = useMemo(
    () =>
      isBrief && scopedData
        ? pickStandoutInsights(scopedData.domains, scopedData.reconciliations ?? [], 7)
        : [],
    [isBrief, scopedData],
  )

  const domainSummaries = useMemo(() => {
    if (!isBrief || !scopedData) return []
    return scopedData.domains.map((d) => {
      const strongSorted = d.insights
        .filter((i) => !isT3(i))
        .sort((a, b) => rankInsightSignal(b) - rankInsightSignal(a))
      const flaggedCount = d.insights.filter((i) =>
        (i.live_measurements ?? []).some((m) => Boolean(m.flag)),
      ).length
      const preview = strongSorted
        .slice(0, 2)
        .map((i) => i.title)
        .join(', ')
      return {
        domain: d.domain,
        label: d.label,
        totalCount: d.insights.length,
        notableCount: strongSorted.length,
        flaggedCount,
        preview,
      }
    })
  }, [isBrief, scopedData])

  const medicationProfiles = useMemo(
    () =>
      isMedications
        ? buildMedicationProfiles(
            pharmcatData?.genes ?? [],
            pharmcatData?.recommendations ?? [],
            scopedData?.domains.flatMap((d) => d.insights) ?? [],
          )
        : [],
    [isMedications, pharmcatData, scopedData],
  )

  const medicationFindings = useMemo(() => {
    if (!isMedications || !scopedData) return []
    const allMeds = scopedData.domains.flatMap((d) =>
      d.insights.map((ins) => ({ ...ins, domain: d.domain, domainLabel: d.label })),
    )
    const confRank = (c?: string | null) =>
      c === 'established' ? 0 : c === 'likely' ? 1 : 2
    return allMeds.sort(
      (a, b) =>
        confRank(a.confidence) - confRank(b.confidence) ||
        a.title.localeCompare(b.title),
    )
  }, [isMedications, scopedData])

  const cpicGenes = useMemo(
    () => (isMedications ? (pharmcatData?.genes ?? []) : []),
    [isMedications, pharmcatData?.genes],
  )

  // Permalink-driven slide-over drawer helpers: clicking any card/system/med
  // updates the URL query param so every view is directly linkable and Browser
  // Back closes the drawer cleanly.
  const openDrawerParams = (updates: Record<string, string>) => {
    const next = new URLSearchParams(searchParams)
    for (const k of DRAWER_PARAM_KEYS) next.delete(k)
    next.delete('gvr')
    if (isMedications) next.set('tab', 'medications')
    else if (next.get('tab') === 'findings') next.delete('tab')
    for (const [k, v] of Object.entries(updates)) next.set(k, v)
    setSearchParams(next)
  }

  const closeDrawer = () => {
    const next = new URLSearchParams(searchParams)
    let changed = false
    for (const k of DRAWER_PARAM_KEYS) {
      if (next.has(k)) {
        next.delete(k)
        changed = true
      }
    }
    if (changed) setSearchParams(next, { replace: true })
  }

  // Derive active drawer strictly from URL params (supporting both clean
  // ?finding= / ?system= / ?med= / ?rec= / ?apoe=1 and legacy ?highlight= / ?domain=).
  const systemParam = searchParams.get('system') ?? (isBrief ? searchParams.get('domain') : null)
  const fromParam = searchParams.get('from')
  const recParam = searchParams.get('rec')
  const medParam = searchParams.get('med')
  const apoeParam = searchParams.get('apoe')

  const drawerState = useMemo<
    | null
    | { kind: 'insight'; insight: Insight; domain: string; domainLabel: string; fromDomain?: string }
    | { kind: 'system'; domain: string }
    | { kind: 'rec'; topic: string }
    | { kind: 'med'; profile: MedicationProfile }
    | { kind: 'apoe'; data: ApoeResponse }
  >(() => {
    if (findingParam != null) {
      const hit = insightById.get(findingParam)
      if (hit) {
        return {
          kind: 'insight',
          insight: hit.insight,
          domain: hit.domain,
          domainLabel: hit.domainLabel,
          fromDomain: fromParam || undefined,
        }
      }
    }
    if (isBrief && apoeParam === '1' && apoePreference === 'show' && apoeData && apoeData.status !== 'hidden_by_preference' && apoeData.status !== 'no_genome') {
      return { kind: 'apoe', data: apoeData }
    }
    if (isBrief && recParam) {
      const rec = (scopedData?.reconciliations ?? []).find((r) => r.topic === recParam)
      if (rec) return { kind: 'rec', topic: rec.topic }
    }
    if (isMedications && medParam) {
      const prof = medicationProfiles.find((p) => p.id === medParam)
      if (prof) return { kind: 'med', profile: prof }
      const qRaw = medParam.trim().toLowerCase()
      const qEff = resolveDrugQuery(medParam).effective.trim().toLowerCase()
      const fuzzy = medicationProfiles.find((p) => {
        const hay = `${p.id} ${p.drugHeadline} ${p.specificDrugs} ${p.genes.map((g) => g.gene).join(' ')}`.toLowerCase()
        return (qRaw && hay.includes(qRaw)) || (qEff && hay.includes(qEff))
      })
      if (fuzzy) return { kind: 'med', profile: fuzzy }
    }
    if (isBrief && systemParam && systemParam !== MEDICATIONS_DOMAIN) {
      const dom = scopedData?.domains.find((d) => d.domain === systemParam)
      if (dom) return { kind: 'system', domain: dom.domain }
    }
    return null
  }, [
    findingParam,
    insightById,
    fromParam,
    isBrief,
    isMedications,
    apoeParam,
    apoePreference,
    apoeData,
    recParam,
    scopedData,
    medParam,
    medicationProfiles,
    systemParam,
  ])

  const drawerSystemLists = useMemo(() => {
    if (drawerState?.kind !== 'system') return null
    const dom = scopedData?.domains.find((d) => d.domain === drawerState.domain)
    if (!dom) return null
    const strong = dom.insights
      .filter((i) => !isT3(i))
      .sort((a, b) => rankInsightSignal(b) - rankInsightSignal(a))
    const early = dom.insights
      .filter((i) => isT3(i))
      .sort((a, b) => rankInsightSignal(b) - rankInsightSignal(a))
    return { dom, strong, early }
  }, [drawerState, scopedData])

  const hideForPrint = isMedications && clinicianCardOpen ? 'print:hidden' : ''

  if (isLoading && !retrying) {
    if (!isMedications) {
      return (
        <div className="space-y-8" aria-busy="true" aria-label="Loading DNA insights">
          <ModuleSkeleton title="What stands out for you" minHeightClass="min-h-[260px]" lines={5} />
          <ModuleSkeleton title="Genes vs. Reality" minHeightClass="min-h-[340px]" lines={5} />
          <ModuleSkeleton title="Explore by body system" minHeightClass="min-h-[240px]" lines={4} />
        </div>
      )
    }
  }

  let insightsErrorBlock: ReactNode = null
  if ((isError || retrying) && !data) {
    const errState = (
      <EmptyState
        bare
        title={INSIGHTS_COPY.loadFailed}
        actions={[{
          label: retrying ? INSIGHTS_COPY.retrying : INSIGHTS_COPY.retry,
          onClick: () => { setRetrying(true); void refetch() },
          outline: true,
          disabled: retrying,
        }]}
      />
    )
    if (!isMedications) return errState
    insightsErrorBlock = errState
  }

  const hasInsights = (data?.domains.length ?? 0) > 0
  const hasScopedInsights = (scopedData?.domains.length ?? 0) > 0
  const hasPharmcatOutput =
    pharmcatError ||
    (pharmcatData?.genes?.length ?? 0) > 0 ||
    (pharmcatData?.not_callable?.length ?? 0) > 0
  const shownReconciliations = isMedications ? [] : (scopedData?.reconciliations ?? [])
  const totalNonMedCount = (scopedData?.domains ?? []).reduce((n, d) => n + d.insights.length, 0)

  // APOE regular card inside Band 1 ("What stands out for you"):
  // Strictly gated by saved preference before reading any cached data so a
  // hidden or unchosen result can never leak onto the page. Never on Medications.
  const apoeStandoutCard: ReactNode = (() => {
    if (!isBrief) return null
    if (apoeData?.status === 'no_genome') return null
    if (apoePreference === 'hide') {
      return (
        <section
          data-module="apoe"
          className="bg-neutral-50/70 dark:bg-neutral-950/70 rounded-2xl border border-neutral-200 dark:border-neutral-800 p-5 flex flex-col gap-2.5 opacity-75"
        >
          <div className="flex items-center justify-between gap-2 w-full">
            <span className="text-[10px] font-semibold uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
              Brain &amp; Nervous System
            </span>
            <span className={tonePillCls('neutral')}>Hidden</span>
          </div>
          <h3 className="font-body text-[16.5px] font-semibold text-neutral-700 dark:text-neutral-300 leading-snug">
            APOE
          </h3>
          <ApoeHidden className="font-body text-[13.5px] leading-relaxed" />
        </section>
      )
    }
    if (apoePreference !== 'show') return null
    if (apoeError && !apoeData) {
      return (
        <section
          data-module="apoe"
          className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-5 flex flex-col gap-2.5"
        >
          <div className="flex items-center justify-between gap-2 w-full">
            <span className="text-[10px] font-semibold uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
              Brain &amp; Nervous System
            </span>
            <span className={tonePillCls('neutral')}>Unavailable</span>
          </div>
          <h3 className="font-body text-[16.5px] font-semibold text-neutral-900 dark:text-white leading-snug">
            APOE
          </h3>
          <p className="font-body text-[14px] text-neutral-500 dark:text-neutral-400">
            APOE didn&apos;t load.
          </p>
        </section>
      )
    }
    if (!apoeData) return null
    if (apoeData.status === 'hidden_by_preference') {
      if (apoeData.disclosure === 'ask') return null
      return (
        <section
          data-module="apoe"
          className="bg-neutral-50/70 dark:bg-neutral-950/70 rounded-2xl border border-neutral-200 dark:border-neutral-800 p-5 flex flex-col gap-2.5 opacity-75"
        >
          <div className="flex items-center justify-between gap-2 w-full">
            <span className="text-[10px] font-semibold uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
              Brain &amp; Nervous System
            </span>
            <span className={tonePillCls('neutral')}>Hidden</span>
          </div>
          <h3 className="font-body text-[16.5px] font-semibold text-neutral-700 dark:text-neutral-300 leading-snug">
            APOE
          </h3>
          <ApoeHidden className="font-body text-[13.5px] leading-relaxed" />
        </section>
      )
    }

    const sites = Object.entries(apoeData.sites ?? {})
    const chip = apoeData.genome?.source === 'array'
    const missing = sites.filter(([, s]) => s.status === 'not_assayed').map(([r]) => r)
    const chipLine = !chip
      ? null
      : apoeData.state === 'called'
        ? 'rs429358 and rs7412 assayed'
        : missing.length
          ? `${missing.join(' and ')} not assayed; APOE not determined`
          : null
    const meta = apoeCardMeta(apoeData.status === 'called' ? apoeData.diplotype : null)

    return (
      <section data-module="apoe" className="contents">
        <button
          type="button"
          onClick={() => openDrawerParams({ apoe: '1' })}
          className="text-left bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-5 flex flex-col gap-2.5 hover:border-neutral-900 dark:hover:border-white transition-all hover:-translate-y-px"
        >
          <div className="flex items-center justify-between gap-2 w-full">
            <span className="text-[10px] font-semibold uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
              Brain &amp; Nervous System
            </span>
            <span className={tonePillCls(meta.tone)}>{meta.label}</span>
          </div>
          <h3 className="font-body text-[16.5px] font-semibold text-neutral-900 dark:text-white leading-snug">
            APOE {apoeData.status === 'called' && apoeData.diplotype ? apoeData.diplotype : '— not determined'}
          </h3>
          <p className="font-body text-[14px] leading-relaxed text-neutral-600 dark:text-neutral-400">
            {chipLine || meta.summary}
          </p>
          <div className="mt-auto pt-1 flex flex-wrap gap-1.5">
            {missing.length > 0 && chip ? (
              <span className={tonePillCls('neutral')}><NotTested /></span>
            ) : (
              sites.map(([rsid, s]) => (
                <span key={rsid} className={tonePillCls('neutral')}>
                  {rsid}
                  {!chip && s.depth != null ? ` · ${s.depth}×` : ''}
                </span>
              ))
            )}
          </div>
        </button>
      </section>
    )
  })()

  return (
    <div className={isBrief ? 'space-y-8' : 'space-y-5'}>
      {generating && (
        <div className={`bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-4 ${hideForPrint}`}>
          <div className="flex items-center justify-between gap-3 text-xs text-neutral-600 dark:text-neutral-400 mb-2">
            <span className="min-w-0">{data?.progress_message || 'Working…'}</span>
            <span className="flex items-center gap-3 shrink-0">
              <span className="tabular-nums">{data?.progress ?? 0}%</span>
              <button
                onClick={() => cancel.mutate()}
                disabled={cancel.isPending || !!stopping}
                className={PILL_CLS}
              >
                {stopping ? 'Stopping…' : 'Cancel'}
              </button>
            </span>
          </div>
          <div className="h-1 rounded-full bg-neutral-100 dark:bg-neutral-800 overflow-hidden">
            <div
              className="h-full bg-neutral-900 dark:bg-white transition-all duration-700"
              style={{ width: `${data?.progress ?? 0}%` }}
            />
          </div>
          {data?.email_pending && (
            <EmailNotice className="mt-2 text-[11px] text-neutral-500 dark:text-neutral-400" />
          )}
          {stopping && (
            <p className="mt-2 text-[11px] text-neutral-500 dark:text-neutral-400">
              Stopping after the current batch.
            </p>
          )}
          {controlError && <p className="mt-2 text-xs text-red-600 dark:text-red-400">{controlError}</p>}
        </div>
      )}

      {(data?.status === 'failed' || (!hasInsights && !generating && !isLoading && !insightsErrorBlock)) && (
      <div className={`space-y-4 ${hideForPrint}`}>
      {data?.status === 'failed' && <RunErrorLine code={data.error_code ?? 'failed'} />}
      {!hasInsights && !generating && (
        <EmptyState
          bare
          title={INSIGHTS_COPY.emptyTitle}
          body={INSIGHTS_COPY.emptyBody}
          actions={[{
            label: regenerate.isPending ? INSIGHTS_COPY.starting : INSIGHTS_COPY.generate,
            onClick: () => regenerate.mutate(),
            disabled: regenerate.isPending,
          }]}
        />
      )}
      {!hasInsights && !generating && controlError && (
        <p className="text-xs text-red-600 dark:text-red-400">{controlError}</p>
      )}
      </div>
      )}

      <QcGateBanner className={hideForPrint} />

      {/* =====================================================================
          BRIEF TAB (Option A — Clinical Brief, 1-for-1 with mockup)
         ===================================================================== */}
      {isBrief && (
        <>
          {/* Band 1: What stands out for you */}
          {(standoutInsights.length > 0 || shownReconciliations.length > 0 || apoeStandoutCard) && (
            <section className="space-y-3.5" data-module="clinical-brief-standouts">
              <div>
                <h2 className="font-body text-[20px] font-bold tracking-tight text-neutral-900 dark:text-white">
                  What stands out for you
                </h2>
                {hasScopedInsights && (
                  <p className="mt-0.5 font-body text-[14px] text-neutral-500 dark:text-neutral-400">
                    The highest-signal findings from your genome — lab-confirmed, actionable, or notable — pulled out from{' '}
                    {totalNonMedCount} total findings.
                  </p>
                )}
              </div>

                <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-3.5">
                  {shownReconciliations.map((rec) => {
                    const flagged = rec.labs.find((l) => l.status === 'high' || l.status === 'low')
                    const chips = rec.labs.slice(0, 2)
                    return (
                      <button
                        key={`rec-${rec.topic}`}
                        type="button"
                        onClick={() => openDrawerParams({ rec: rec.topic })}
                        className="text-left bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 border-l-[3px] border-l-amber-500 dark:border-l-amber-400 p-5 flex flex-col gap-2.5 hover:border-neutral-900 dark:hover:border-white transition-all hover:-translate-y-px"
                      >
                        <div className="flex items-center justify-between gap-2 w-full">
                          <span className="text-[10px] font-semibold uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
                            Reconciled · Labs settle it
                          </span>
                          <span className={tonePillCls('amber')}>Watch</span>
                        </div>
                        <h3 className="font-body text-[16.5px] font-semibold text-neutral-900 dark:text-white leading-snug">
                          {rec.label || rec.topic}
                          {flagged?.marker ? ` — ${flagged.status} ${flagged.marker.toLowerCase()}` : ''}
                        </h3>
                        <p className="font-body text-[14px] leading-relaxed text-neutral-600 dark:text-neutral-400">
                          {rec.next_step || rec.explanation}
                        </p>
                        {chips.length > 0 && (
                          <div className="mt-auto pt-1 flex flex-wrap gap-1.5">
                            {chips.map((l, idx) => {
                              const isFlag = l.status === 'high' || l.status === 'low'
                              return (
                                <span key={idx} className={tonePillCls(isFlag ? 'red' : 'neutral')}>
                                  {l.marker} {l.value != null ? formatResultValue(l.value) : ''}
                                  {l.unit ? (l.unit === '%' ? '%' : ` ${l.unit}`) : ''}
                                  {isFlag ? ` · ${l.status}` : ''}
                                </span>
                              )
                            })}
                          </div>
                        )}
                      </button>
                    )
                  })}

                  {standoutInsights.map((ins) => {
                    const sig = classifyInsightSignal(ins)
                    const labs = (ins.live_measurements ?? []).slice(0, 2)
                    return (
                      <button
                        key={ins.id}
                        type="button"
                        onClick={() => openDrawerParams({ finding: String(ins.id) })}
                        className="text-left bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-5 flex flex-col gap-2.5 hover:border-neutral-900 dark:hover:border-white transition-all hover:-translate-y-px"
                      >
                        <div className="flex items-center justify-between gap-2 w-full">
                          <span className="text-[10px] font-semibold uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
                            {ins.domainLabel}
                          </span>
                          <span className={tonePillCls(sig.key)}>{sig.label}</span>
                        </div>
                        <h3 className="font-body text-[16.5px] font-semibold text-neutral-900 dark:text-white leading-snug">
                          {ins.title}
                        </h3>
                        <p className="font-body text-[14px] leading-relaxed text-neutral-600 dark:text-neutral-400">
                          {ins.summary || ins.verdict}
                        </p>
                        {labs.length > 0 && (
                          <div className="mt-auto pt-1 flex flex-wrap gap-1.5">
                            {labs.map((m, idx) => (
                              <span key={idx} className={tonePillCls(m.flag ? 'red' : 'neutral')}>
                                {m.marker} {formatResultValue(m.value)}
                                {m.unit ? ` ${m.unit}` : ''}
                                {m.flag ? ` · ${m.flag}` : ''}
                              </span>
                            ))}
                          </div>
                        )}
                      </button>
                    )
                  })}

                  {apoeStandoutCard}
                </div>
              </section>
            )}

            {/* Band 2: Genes vs. Reality */}
            {hasScopedInsights && <GenesVsRealityCard />}

            {/* Band 3: Explore by body system */}
            {domainSummaries.length > 0 && (
              <section className="space-y-3.5" data-module="body-system-directory">
                <div>
                  <h2 className="font-body text-[20px] font-bold tracking-tight text-neutral-900 dark:text-white">
                    Explore by body system
                  </h2>
                  <p className="mt-0.5 font-body text-[14px] text-neutral-500 dark:text-neutral-400">
                    Click any system to read its findings in a calm, distraction-free drawer.
                  </p>
                </div>
                <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3">
                  {domainSummaries.map((d) => (
                    <section
                      key={d.domain}
                      className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 hover:border-neutral-900 dark:hover:border-white transition-all hover:-translate-y-px"
                    >
                      <button
                        type="button"
                        onClick={() => openDrawerParams({ system: d.domain })}
                        className="w-full h-full text-left p-4 flex flex-col gap-2"
                      >
                        <div className="flex items-baseline justify-between gap-2 w-full">
                          <h3 className="font-body text-[16px] font-semibold text-neutral-900 dark:text-white">
                            {d.label}
                          </h3>
                          <span className="text-[10px] uppercase tracking-[0.12em] tabular-nums text-neutral-500 dark:text-neutral-400 shrink-0">
                            {d.notableCount} notable
                          </span>
                        </div>
                        <p className="font-body text-[13.5px] leading-snug text-neutral-500 dark:text-neutral-400">
                          {d.preview || 'Baseline genetic profile'}
                        </p>
                        <div className="mt-auto pt-2 flex items-center justify-between gap-2 w-full">
                          {d.flaggedCount > 0 ? (
                            <span className={tonePillCls('red')}>{d.flaggedCount} lab-flagged</span>
                          ) : (
                            <span className="text-[10px] uppercase tracking-[0.12em] tabular-nums text-neutral-400 dark:text-neutral-500">
                              {d.totalCount} total
                            </span>
                          )}
                          <span className="text-[11px] text-neutral-500 dark:text-neutral-400">Open →</span>
                        </div>
                      </button>
                    </section>
                  ))}
                </div>
              </section>
            )}

            {hasInsights && !hasScopedInsights && !generating && (
              <p className="text-sm text-neutral-500 dark:text-neutral-400">
                Medication findings are on the{' '}
                <Link
                  to="/dna?tab=medications"
                  className="underline decoration-dotted underline-offset-2 hover:text-neutral-900 dark:hover:text-white hover:decoration-solid"
                >
                  Medications
                </Link>{' '}
                tab.
              </p>
            )}
          </>
      )}

      {/* =====================================================================
          MEDICATIONS TAB (1-for-1 with mockup)
         ===================================================================== */}
      {isMedications && (
        <div className="space-y-6">
          <div className={`flex flex-col sm:flex-row sm:items-end justify-between gap-3 ${hideForPrint}`}>
            <div>
              <h2 className="font-body text-[20px] font-bold tracking-tight text-neutral-900 dark:text-white">
                Medications you process differently
              </h2>
              <p className="mt-0.5 font-body text-[14px] text-neutral-500 dark:text-neutral-400">
                Grouped by real medications and what to tell your doctor — tap any card for exact CPIC/FDA dosing guidance.
              </p>
            </div>
            {(pharmcatData?.genes?.length ?? 0) > 0 && (
              <div className="flex items-center gap-2.5 flex-wrap sm:flex-nowrap shrink-0">
                <button
                  type="button"
                  onClick={() => setClinicianCardOpen((v) => !v)}
                  aria-pressed={clinicianCardOpen}
                  className={QUIET_BTN_CLS}
                >
                  Clinician PGx card
                </button>
              </div>
            )}
          </div>

          <DrugLookupCard
            embedded
            showClinicianCard={clinicianCardOpen}
            onClinicianCardChange={setClinicianCardOpen}
          />

          <div className={`space-y-6 ${hideForPrint}`}>
            {medicationProfiles.length > 0 && (
              <section data-module="medication-profiles">
                <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-3.5">
                  {medicationProfiles.map((prof) => {
                    const geneSummary = prof.genes
                      .map((g) => `${g.gene} ${formatStarAllele(g.diplotype)}`)
                      .join(' · ')
                    return (
                      <button
                        key={prof.id}
                        type="button"
                        onClick={() => openDrawerParams({ med: prof.id })}
                        className={`text-left bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-5 flex flex-col gap-2.5 hover:border-neutral-900 dark:hover:border-white transition-all hover:-translate-y-px ${
                          prof.priority ? 'border-l-[3px] border-l-amber-500 dark:border-l-amber-400' : ''
                        } ${prof.historical ? 'opacity-80' : ''}`}
                      >
                        <div className="flex items-center justify-between gap-2 w-full">
                          <span className={tonePillCls(prof.tone)}>{prof.severity}</span>
                          <span className="text-[11px] text-neutral-400 dark:text-neutral-500">Dosing guide →</span>
                        </div>
                        <h3 className="font-body text-[17px] font-semibold text-neutral-900 dark:text-white leading-snug">
                          {prof.drugHeadline}
                        </h3>
                        <p className="font-body text-[14px] leading-relaxed text-neutral-600 dark:text-neutral-400">
                          {prof.shortSummary}
                        </p>
                        <div className="mt-auto pt-2.5 border-t border-neutral-100 dark:border-neutral-800 text-[10px] uppercase tracking-[0.12em] text-neutral-400 dark:text-neutral-500">
                          {geneSummary}
                        </div>
                      </button>
                    )
                  })}
                </div>
              </section>
            )}

            {isLoading && !retrying && (
              <div className="text-sm text-neutral-500 dark:text-neutral-400">Loading insights…</div>
            )}
            {insightsErrorBlock}

            {hasScopedInsights && (
              <section className="space-y-3" data-module="medication-findings">
                <h3 className="font-body text-[17px] font-bold tracking-tight text-neutral-900 dark:text-white">
                  All medication findings ({medicationFindings.length})
                </h3>
                <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 divide-y divide-neutral-100 dark:divide-neutral-800 overflow-hidden">
                  {medicationFindings.map((ins) => {
                    const sig = classifyInsightSignal(ins)
                    const isHighlighted = ins.id === findingParam
                    return (
                      <button
                        key={ins.id}
                        type="button"
                        onClick={() => openDrawerParams({ finding: String(ins.id) })}
                        className={`w-full text-left px-4 sm:px-5 py-3.5 hover:bg-neutral-50 dark:hover:bg-neutral-950 transition-colors flex items-baseline justify-between gap-3 ${
                          isHighlighted ? 'bg-amber-50/70 dark:bg-amber-950/30' : ''
                        }`}
                      >
                        <div className="min-w-0 flex-1">
                          <div className="font-body text-[15px] font-semibold text-neutral-900 dark:text-white">
                            {ins.title}
                          </div>
                          <div className="mt-0.5 font-body text-[13.5px] text-neutral-500 dark:text-neutral-400">
                            {ins.verdict || ins.summary}
                          </div>
                        </div>
                        <span className={tonePillCls(sig.key)}>{ins.confidence}</span>
                      </button>
                    )
                  })}
                </div>
              </section>
            )}

            {pharmcatError && !pharmcatData ? (
              <div
                data-module="cpic-technical-reference"
                className="rounded-2xl border border-neutral-200 dark:border-neutral-800 bg-white dark:bg-black px-4 py-3 text-xs text-neutral-500 dark:text-neutral-400"
              >
                CPIC diplotypes didn&apos;t load.
              </div>
            ) : (pharmcatData?.genes?.length ?? 0) > 0 && (
              <details data-module="cpic-technical-reference" className="group">
                <summary className="cursor-pointer select-none py-1.5 text-[10px] font-semibold uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400 hover:text-neutral-900 dark:hover:text-white transition-colors">
                  Technical reference: all {cpicGenes.length} called CPIC pharmacogenes (including normal metabolizers)
                </summary>
                <div className="mt-2.5 bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 divide-y divide-neutral-100 dark:divide-neutral-800 overflow-hidden">
                  {cpicGenes.map((g) => (
                    <div
                      key={g.gene}
                      className="px-4 py-3 flex items-baseline justify-between gap-3 flex-wrap text-xs"
                    >
                      <span className="tabular-nums">
                        <strong className="font-semibold text-neutral-900 dark:text-white">{g.gene}</strong>
                        <span className="ml-2 text-neutral-500 dark:text-neutral-400">
                          {formatStarAllele(g.diplotype)}
                        </span>
                        {g.bundle_diplotype && g.bundle_diplotype !== g.diplotype && (
                          <span className="ml-2 text-[11px] text-amber-600 dark:text-amber-400">
                            ≠ bundle {g.bundle_diplotype}
                          </span>
                        )}
                        {(g.n_positions_missing ?? 0) > 0 && g.missing_depth_ok === false && (
                          <span className="ml-2 text-[11px] font-medium text-neutral-900 dark:text-white">
                            {g.n_positions_missing} filled as reference, not confirmed by read depth
                          </span>
                        )}
                      </span>
                      <span className="text-neutral-600 dark:text-neutral-300 text-right">
                        {g.phenotype || '—'}
                        {g.confirmation === 'array_unconfirmed' && (
                          <CoverageLabel className="mt-0.5 whitespace-normal">
                            {g.confirmation_label || ARRAY_ROW_LABEL}
                          </CoverageLabel>
                        )}
                      </span>
                    </div>
                  ))}
                  {(pharmcatData?.not_callable?.length ?? 0) > 0 && (
                    <div className="px-4 py-3 text-[11px] text-neutral-500 dark:text-neutral-400">
                      Not called from current genome:{' '}
                      {(pharmcatData?.not_callable ?? []).join(', ')}.
                    </div>
                  )}
                </div>
              </details>
            )}

            {hasInsights && !hasScopedInsights && !generating && !hasPharmcatOutput && (
              pharmcatLoading ? (
                <div className="text-sm text-neutral-500 dark:text-neutral-400">
                  Loading medication genetics…
                </div>
              ) : (
                <EmptyState bare title="No medication findings or CPIC calls on record." />
              )
            )}
          </div>
        </div>
      )}

      {/* Permalink-synced slide-over reader drawer */}
      <DnaSlideOver open={drawerState !== null} onClose={closeDrawer}>
        {drawerState?.kind === 'insight' && (() => {
          const ins = drawerState.insight
          const tracked = trackedByTitle.get(ins.title.trim().toLowerCase()) ?? null
          const fromDom = drawerState.fromDomain
            ? scopedData?.domains.find((d) => d.domain === drawerState.fromDomain)
            : null
          return (
            <InsightDrawerBody
              insight={ins}
              domainLabel={drawerState.domainLabel}
              onClose={closeDrawer}
              backLabel={fromDom?.label ?? null}
              onBack={
                fromDom
                  ? () => openDrawerParams({ system: fromDom.domain })
                  : undefined
              }
              trackedAction={tracked}
              onTrackAction={(i) => trackAction.mutate({ insight: i, domain: drawerState.domain })}
              trackingPending={trackingIds.has(ins.id)}
              onCompleteAction={(actionId) => completeAction.mutate({ actionId, insightId: ins.id })}
              completingPending={tracked ? completingIds.has(tracked.id) : false}
              reviewed={reviewedKeys.has(insightReviewKey(ins.title))}
              onToggleReviewed={canReview ? toggleReviewed : undefined}
            />
          )
        })()}
        {drawerState?.kind === 'rec' && (() => {
          const rec = (scopedData?.reconciliations ?? []).find((r) => r.topic === drawerState.topic)
          if (!rec) return null
          return <ReconciliationDrawerBody rec={rec} onClose={closeDrawer} />
        })()}
        {drawerState?.kind === 'system' && drawerSystemLists && (
          <BodySystemDrawerBody
            domainLabel={drawerSystemLists.dom.label}
            strong={drawerSystemLists.strong}
            early={drawerSystemLists.early}
            onSelectInsight={(ins) =>
              openDrawerParams({ finding: String(ins.id), from: drawerSystemLists.dom.domain })
            }
            onClose={closeDrawer}
          />
        )}
        {drawerState?.kind === 'med' && (
          <MedicationProfileDrawerBody
            profile={drawerState.profile}
            onClose={closeDrawer}
          />
        )}
        {drawerState?.kind === 'apoe' && (
          <ApoeDrawerBody
            data={drawerState.data}
            onClose={closeDrawer}
          />
        )}
      </DnaSlideOver>
    </div>
  )
}

/** When the loaded genome failed QC, say so where the insights would be. */
function QcGateBanner({ className = '' }: { className?: string }) {
  const { data } = useQuery<{ status: string; failures: string[] }>({
    queryKey: GENOME_QC_QUERY_KEY,
    queryFn: fetchGenomeQc,
    staleTime: DNA_INSIGHTS_STALE_MS,
  })
  if (!data || data.status !== 'fail') return null
  return (
    <div className={`rounded-2xl border border-neutral-900 dark:border-white bg-white dark:bg-black p-4 text-sm text-neutral-900 dark:text-white ${className}`}>
      The loaded genome failed QC, so these insights were not regenerated from it: {data.failures.join('; ')}.
      <Link to="/upload?type=genome&from=other#genotype-qc" className="ml-1 underline decoration-dotted underline-offset-2">See the report.</Link>
    </div>
  )
}
