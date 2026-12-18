import { lazy, Suspense, useMemo, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { usePriorPhenotype } from '../common/PriorPhenotype'
import { useUnits } from '../../hooks/useUnits'
import { formatBodyWeight, type BodyWeightUnit } from '../../lib/units'
import { formatDay } from '../../lib/datetime'
import { formatResultValue } from '../../hooks/useBloodTests'
import type { PriorPhenotypeEntry } from '../../types'
import { tonePillCls } from './tonePill'
import { buildGvrBrief, buildGvrExecutiveSummary } from '../../lib/dnaGvrBrief'
import { ModuleSkeleton } from '../common/ModuleSkeleton'

const GvrDrawer = lazy(() =>
  import('./DnaDrawer').then((m) => ({
    default: function GvrDrawerLoaded({ row, onClose }: { row: RealityRow; onClose: () => void }) {
      return (
        <m.DnaSlideOver open={true} onClose={onClose}>
          <m.GvrDrawerBody row={row} onClose={onClose} />
        </m.DnaSlideOver>
      )
    },
  })),
)

export type RealityBucket =
  | 'actionable-med'
  | 'not-the-genes'
  | 'confirmed-high'
  | 'explains-lab'
  | 'monitor'
  | 'outperforming'
  | 'untested'
  | 'baseline'

export interface RealityRow {
  entry: PriorPhenotypeEntry
  bucket: RealityBucket
  statusLabel: string
  priorSummary: string
  priorPath: string | null
  observedLabel: string | null
  observedPath: string | null
  observedFlagged: boolean
  contextNote: string | null
  actionLabel: string | null
  actionPath: string | null
}

const BUCKET_ORDER: Record<RealityBucket, number> = {
  'actionable-med': 0,
  'not-the-genes': 1,
  'confirmed-high': 2,
  'explains-lab': 3,
  monitor: 4,
  outperforming: 5,
  untested: 6,
  baseline: 7,
}

const DATE_OPTS: Intl.DateTimeFormatOptions = { month: 'short', year: 'numeric' }

/** Map known prior-phenotype observed keys to exact `/blood?biomarker=...`
 *  display names matching `backend/services/biomarker_registry.py`. */
const BLOOD_LINK_BY_KEY: Record<string, string> = {
  'LDL-C': 'LDL Cholesterol',
  ApoB: 'Apolipoprotein B',
  'non-HDL': 'Non-HDL Cholesterol',
  'Lp(a)': 'Lipoprotein(a)',
  'Lp(a) mass': 'Lipoprotein(a) mass',
  'hs-CRP': 'hs-CRP',
  HbA1c: 'HbA1c',
  'fasting glucose': 'Glucose',
  'fasting insulin': 'Insulin',
  ferritin: 'Ferritin',
  'transferrin saturation': 'Transferrin Saturation',
  'D-dimer': 'D-dimer',
  'total bilirubin': 'Bilirubin',
  homocysteine: 'Homocysteine',
  folate: 'Folate',
  ALT: 'ALT',
  AST: 'AST',
  GGT: 'GGT',
  'Vitamin D': 'Vitamin D',
  'Vitamin B12': 'Vitamin B12',
}

function bloodLinkFor(key: string): string | null {
  if (Object.prototype.hasOwnProperty.call(BLOOD_LINK_BY_KEY, key)) {
    return `/blood?biomarker=${encodeURIComponent(BLOOD_LINK_BY_KEY[key])}`
  }
  if (key.includes('BP')) return '/oura'
  return null
}

function hasReferenceRange(v: { low: number | null; high: number | null }): boolean {
  return v.low != null || v.high != null
}

function isMeasurementOutOfRange(v: { value: number; low: number | null; high: number | null }): boolean {
  if (typeof v.value !== 'number') return false
  if (v.high != null && v.value > v.high) return true
  if (v.low != null && v.value < v.low) return true
  return false
}

function isOutInDirection(
  v: { value: number; low: number | null; high: number | null },
  direction: string,
): boolean {
  if (typeof v.value !== 'number') return false
  if (direction === 'lower') return v.low != null && v.value < v.low
  return v.high != null && v.value > v.high
}

function isMildBilirubinElevation(v: { value: number; unit?: string | null; high: number | null }): boolean {
  if (typeof v.value !== 'number') return false
  if (v.high != null && v.value > v.high * 3) return false
  const u = (v.unit ?? '').trim().toLowerCase()
  if (u === 'umol/l' || u === 'µmol/l') return v.value <= 68
  if (u === 'mg/dl') return v.value <= 4.0
  return true
}

function datesWithinDays(a: string | null | undefined, b: string | null | undefined, maxDays: number): boolean {
  if (!a || !b) return false
  const ta = Date.parse(a)
  const tb = Date.parse(b)
  if (!Number.isFinite(ta) || !Number.isFinite(tb)) return false
  return Math.abs(ta - tb) <= maxDays * 86_400_000
}

function isHighPrior(entry: PriorPhenotypeEntry): boolean {
  // Authoritative backend classification (persisted in prior_value.level).
  const level = entry.prior_value?.level
  if (level === 'high') return true
  if (level === 'low' || level === 'mid') return false
  // Legacy fallback for rows evaluated before prior_value.level existed.
  if (entry.rule && entry.rule.startsWith('prior low')) return false
  if (entry.prior_percentile != null && entry.prior_percentile >= 90) return true
  const pheno = (entry.prior_value?.pgx?.phenotype ?? '').toLowerCase()
  if (pheno) {
    if (pheno.includes('poor') || pheno.includes('decreased') || pheno.includes('abnormal')) return true
    return false
  }
  const sites = entry.prior_value?.sites ?? []
  const copies = sites.reduce((n, s) => n + (s.copies ?? 0), 0)
  return copies >= 1
}

function priorLinkFor(entry: PriorPhenotypeEntry): string | null {
  if (entry.prior_value?.pgx) return '/dna?tab=medications'
  if (entry.prior_value?.prs) return '/dna?tab=scores'
  const sites = entry.prior_value?.sites ?? []
  const carried = sites.find((s) => (s.copies ?? 0) >= 1) ?? sites[0]
  if (carried?.rsid) return `/variant/${encodeURIComponent(carried.rsid)}`
  return null
}

function formatSiteCall(s: {
  rsid: string
  name?: string | null
  genotype?: string | null
  alleles?: string | null
  copies?: number | null
}): string {
  const label = s.name ?? s.rsid
  if (s.alleles) return `${label} ${s.alleles}`
  const gt = (s.genotype ?? '').trim()
  // Never show raw numeric VCF genotypes (0/1, 1/1) on the page (THEME.md).
  if (gt && !/^[0-9./|]+$/.test(gt)) return `${label} ${gt}`
  if (s.copies === 2) return `${label} (2 copies)`
  if (s.copies === 1) return `${label} (1 copy)`
  return label
}

function formatPriorSummary(entry: PriorPhenotypeEntry): string {
  const pgx = entry.prior_value?.pgx
  if (pgx) {
    return `${pgx.gene} ${pgx.diplotype}${pgx.phenotype ? ` · ${pgx.phenotype}` : ''}`
  }
  const prs = entry.prior_value?.prs
  const sites = entry.prior_value?.sites ?? []
  const parts: string[] = []
  if (prs && typeof prs.percentile === 'number') {
    const p = Math.round(prs.percentile)
    const r100 = p % 100
    const suf = r100 >= 11 && r100 <= 13 ? 'th' : ({ 1: 'st', 2: 'nd', 3: 'rd' } as Record<number, string>)[p % 10] ?? 'th'
    parts.push(`${p}${suf} pct`)
  }
  const carriedSites = sites.filter((s) => (s.copies ?? 0) >= 1)
  if (carriedSites.length > 0) {
    parts.push(carriedSites.map((s) => formatSiteCall(s)).join(', '))
  } else if (!prs && sites.length > 0) {
    parts.push('no risk allele')
  }
  return parts.join(' · ') || 'No prior'
}

function formatObservedValue(
  key: string,
  v: { value: number | string; unit?: string | null; date?: string | null },
  wu: BodyWeightUnit,
): string {
  let numStr: string
  if (v.unit === 'kg' && typeof v.value === 'number') {
    numStr = formatBodyWeight(v.value, wu)
  } else if (typeof v.value === 'number') {
    numStr = `${formatResultValue(v.value)}${v.unit ? ` ${v.unit}` : ''}`
  } else {
    numStr = `${v.value}${v.unit ? ` ${v.unit}` : ''}`
  }
  const dayStr = v.date ? formatDay(v.date, DATE_OPTS) : null
  return `${key} ${numStr}${dayStr ? ` (${dayStr})` : ''}`
}

/** Classify `/api/genome/prior-phenotype` entries into actionable "Genes vs.
 *  Reality" buckets plus baseline in-range rows. Thresholds align strictly
 *  with backend `prior_phenotype.py` (`high = 90` percentile, risk site, or
 *  non-normal PGx call) so status badges never invert or falsely attribute
 *  non-genetic flags to genes. */
export function classifyRealityRows(
  entries: PriorPhenotypeEntry[],
  wu: BodyWeightUnit = 'kg',
): RealityRow[] {
  const rows: RealityRow[] = []
  for (const entry of entries) {
    if (!entry.prior_available) continue
    const latestMap = entry.latest_observed ?? {}
    const allPairs = Object.entries(latestMap)
    const primaryPairs = allPairs.filter(([, v]) => !v.context_only)
    const contextPairs = allPairs.filter(([, v]) => !!v.context_only)
    const direction = entry.prior_value?.direction ?? 'higher'
    const anyPrimaryOutInDir = primaryPairs.some(([, v]) => isOutInDirection(v, direction))
    const anyPrimaryFlagged = primaryPairs.some(([, v]) => isMeasurementOutOfRange(v))
    const judgedContextPairs = contextPairs.filter(([, v]) => hasReferenceRange(v))
    const highPrior = isHighPrior(entry)
    const entryKind = entry.prior_value?.kind

    // Prefer a primary measurement flagged in the predicted direction, else any flagged, else first.
    const primaryPair =
      primaryPairs.find(([, v]) => isOutInDirection(v, direction)) ??
      primaryPairs.find(([, v]) => isMeasurementOutOfRange(v)) ??
      primaryPairs[0] ??
      null

    // Clinical safety guard for `explains` (e.g. UGT1A1 + bilirubin): require
    // at least one recent (<= 90d), range-bounded normal liver enzyme (with no
    // recent liver enzyme flagged out of range) and mild elevation (<= 3x ULN /
    // <= 68 umol/L / <= 4 mg/dL) before emitting green "Explains lab".
    const recentJudgedContextPairs = primaryPair
      ? judgedContextPairs.filter(([, cv]) => datesWithinDays(primaryPair[1].date, cv.date, 90))
      : judgedContextPairs
    const anyRecentContextFlagged = recentJudgedContextPairs.some(([, v]) => isMeasurementOutOfRange(v))
    const hasConfirmedNormalContext =
      recentJudgedContextPairs.length > 0 && !anyRecentContextFlagged
    const mildElevation = !primaryPair || isMildBilirubinElevation(primaryPair[1])

    let bucket: RealityBucket
    let statusLabel: string
    let actionLabel: string | null = null
    let actionPath: string | null = null

    if (entryKind === 'medication' && highPrior) {
      // Pharmacogenomic relevance overlay (e.g. SLCO1B1): actionable whether
      // lipids are elevated, controlled on a statin, or not yet uploaded.
      bucket = 'actionable-med'
      statusLabel = 'Actionable · check med'
      actionLabel = 'Check a medication →'
      actionPath = '/dna?tab=medications'
    } else if (entry.status === 'discordant-low') {
      bucket = 'not-the-genes'
      statusLabel = 'Not the genes'
    } else if (entry.status === 'discordant-high') {
      bucket = 'outperforming'
      statusLabel =
        entry.prior_type === 'variants' || entry.prior_type === 'pgx+variants'
          ? 'Not expressed'
          : 'Outperforming genes'
    } else if (entry.status === 'concordant') {
      if (highPrior && anyPrimaryOutInDir) {
        if (entryKind === 'explains' && hasConfirmedNormalContext && mildElevation) {
          bucket = 'explains-lab'
          statusLabel = 'Explains lab'
        } else {
          bucket = 'confirmed-high'
          statusLabel = 'Confirmed · monitor'
        }
      } else if (!highPrior && anyPrimaryOutInDir) {
        bucket = 'not-the-genes'
        statusLabel = direction === 'lower' ? 'Low · monitor' : 'Elevated · monitor'
      } else if (highPrior && primaryPairs.length > 0) {
        bucket = 'monitor'
        statusLabel = 'Monitor'
      } else {
        bucket = 'baseline'
        statusLabel = 'In range'
      }
    } else if (entry.status === 'insufficient-data') {
      if (!highPrior) continue
      bucket = 'untested'
      statusLabel = primaryPairs.length === 0 ? 'Untested · high prior' : 'Needs repeat · high prior'
      if (primaryPairs.length === 0) {
        actionLabel = 'Upload lab PDF →'
        actionPath = '/upload?type=lab'
      }
    } else {
      bucket = 'baseline'
      statusLabel = 'In range'
    }

    const observedLabel = primaryPair ? formatObservedValue(primaryPair[0], primaryPair[1], wu) : null
    const observedPath = primaryPair ? bloodLinkFor(primaryPair[0]) : null

    let contextNote: string | null = null
    if (judgedContextPairs.length > 0) {
      const ctxList = recentJudgedContextPairs.length > 0 ? recentJudgedContextPairs : judgedContextPairs
      const ctxFlagged = ctxList.some(([, v]) => isMeasurementOutOfRange(v))
      if (!ctxFlagged) {
        contextNote = `${ctxList.map(([k]) => k).join('/')} normal`
      } else {
        const flaggedNames = ctxList.filter(([, v]) => isMeasurementOutOfRange(v)).map(([k]) => k)
        contextNote = `${flaggedNames.join('/')} also flagged`
      }
    } else if (bucket === 'untested' && primaryPairs.length === 0 && entry.prior_value?.recommended_test) {
      contextNote = `Check: ${entry.prior_value.recommended_test}`
    }

    rows.push({
      entry,
      bucket,
      statusLabel,
      priorSummary: formatPriorSummary(entry),
      priorPath: priorLinkFor(entry),
      observedLabel,
      observedPath,
      observedFlagged: anyPrimaryOutInDir || (anyPrimaryFlagged && bucket === 'actionable-med'),
      contextNote,
      actionLabel,
      actionPath,
    })
  }

  return rows.sort(
    (a, b) =>
      BUCKET_ORDER[a.bucket] - BUCKET_ORDER[b.bucket] ||
      (b.entry.prior_percentile ?? 0) - (a.entry.prior_percentile ?? 0) ||
      (a.entry.prior_label ?? '').localeCompare(b.entry.prior_label ?? ''),
  )
}

export type RealityBandKey =
  | 'underperforming'
  | 'overperforming'
  | 'monitor'
  | 'explains-lab'
  | 'actionable-med'
  | 'baseline'
  | 'untested'

export interface RealityBand {
  key: RealityBandKey
  title: string
  subtitle: string
  tone: 'amber' | 'pine' | 'neutral'
  rows: RealityRow[]
}

/**
 * Group classified Genes vs. Reality rows into plain-English narrative bands
 * anchored on Underperforming vs. Overperforming your genes, while keeping
 * routine-watch high baselines (`monitor`), benign genetic explanations,
 * actionable medication rules, on-track baseline rows, and untested high
 * priors cleanly separated.
 */
export function groupRealityBands(
  rows: RealityRow[],
  extraUntestedRows: RealityRow[] = [],
): RealityBand[] {
  const underperforming = rows.filter(
    (r) => r.bucket === 'not-the-genes' || r.bucket === 'confirmed-high',
  )
  const overperforming = rows.filter((r) => r.bucket === 'outperforming')
  const monitor = rows.filter((r) => r.bucket === 'monitor')
  const explainsLab = rows.filter((r) => r.bucket === 'explains-lab')
  const actionableMed = rows.filter((r) => r.bucket === 'actionable-med')
  const baseline = rows.filter((r) => r.bucket === 'baseline')
  const untested = [...rows.filter((r) => r.bucket === 'untested'), ...extraUntestedRows]

  const bands: RealityBand[] = [
    {
      key: 'underperforming',
      title: 'Underperforming your genes',
      subtitle: 'Worse than your genetic baseline predicts, or high genetic risk confirmed out of range.',
      tone: 'amber',
      rows: underperforming,
    },
    {
      key: 'overperforming',
      title: 'Overperforming your genes',
      subtitle: 'Beating a high genetic headwind — your measured labs or vitals are cleanly in range.',
      tone: 'pine',
      rows: overperforming,
    },
    {
      key: 'monitor',
      title: 'High genetic baseline · monitor',
      subtitle: 'Elevated genetic prior with mixed recent readings, controlled history, or opposite-direction values — keep on routine watch.',
      tone: 'neutral',
      rows: monitor,
    },
    {
      key: 'explains-lab',
      title: 'Genes explaining a lab',
      subtitle: 'Benign inherited explanation consistent with your lab alongside normal supporting markers.',
      tone: 'pine',
      rows: explainsLab,
    },
    {
      key: 'actionable-med',
      title: 'Actionable medication genetics',
      subtitle: 'Pharmacogenomic rules that guide drug choice and dosing regardless of current lab values.',
      tone: 'amber',
      rows: actionableMed,
    },
    {
      key: 'baseline',
      title: 'On track with genes',
      subtitle: 'Measured labs and vitals sitting comfortably in range alongside your genetic baseline.',
      tone: 'neutral',
      rows: baseline,
    },
    {
      key: 'untested',
      title: 'Still untested',
      subtitle: 'Genetic priors without a matching recent blood test or repeat reading on file yet.',
      tone: 'neutral',
      rows: untested,
    },
  ]

  return bands.filter((b) => b.rows.length > 0)
}

function underperformingReason(row: RealityRow): string | null {
  if (row.bucket === 'not-the-genes') {
    const dir = row.entry.prior_value?.direction === 'lower' ? 'low' : 'elevated'
    return `Low genetic risk, yet lab is ${dir} — likely lifestyle, environment, or non-genetic drivers`
  }
  if (row.bucket === 'confirmed-high') {
    return 'High genetic risk confirmed in your latest lab'
  }
  return null
}

const STATUS_CLS: Record<RealityBucket, string> = {
  'actionable-med': 'font-semibold text-amber-600 dark:text-amber-400',
  'not-the-genes': 'font-semibold text-amber-600 dark:text-amber-400',
  'confirmed-high': 'font-semibold text-red-600 dark:text-red-400',
  'explains-lab': 'font-semibold text-green-600 dark:text-green-400',
  monitor: 'font-semibold text-neutral-900 dark:text-white',
  outperforming: 'font-medium text-emerald-600 dark:text-emerald-400',
  untested: 'font-medium text-neutral-700 dark:text-neutral-300',
  baseline: 'text-neutral-500 dark:text-neutral-400',
}

const DEFAULT_VISIBLE_LIMIT = 5

/**
 * Genes vs. Reality scorecard: contrasts genetic predisposition against real
 * measurements (labs, blood pressure, body comp, wearables) organized around
 * Underperforming vs. Overperforming your genes.
 */
export function GenesVsRealityCard({
  compact = false,
  limit = DEFAULT_VISIBLE_LIMIT,
}: {
  compact?: boolean
  limit?: number
} = {}) {
  const { data, isLoading } = usePriorPhenotype()
  const wu = useUnits().body_weight
  const [searchParams, setSearchParams] = useSearchParams()
  const [showUntested, setShowUntested] = useState(false)
  const [localSelectedKey, setLocalSelectedKey] = useState<string | null>(null)

  const rows = useMemo(() => classifyRealityRows(data?.entries ?? [], wu), [data?.entries, wu])
  const signalRows = useMemo(() => rows.filter((r) => r.bucket !== 'baseline'), [rows])
  const baselineRows = useMemo(() => rows.filter((r) => r.bucket === 'baseline'), [rows])
  const evaluatedRows = useMemo(
    () => [...signalRows, ...baselineRows],
    [signalRows, baselineRows],
  )
  const extraUntestedRows = useMemo<RealityRow[]>(() => {
    const shownKeys = new Set(rows.map((r) => r.entry.entry_key))
    return (data?.entries ?? [])
      .filter((e) => !shownKeys.has(e.entry_key) && e.status === 'insufficient-data')
      .map((entry) => ({
        entry,
        bucket: 'untested' as const,
        statusLabel: 'Needs lab check',
        priorSummary: formatPriorSummary(entry),
        priorPath: priorLinkFor(entry),
        observedLabel: null,
        observedPath: null,
        observedFlagged: false,
        contextNote: entry.prior_value?.recommended_test
          ? `Check: ${entry.prior_value.recommended_test}`
          : null,
        actionLabel: 'Upload lab PDF →',
        actionPath: '/upload?type=lab',
      }))
  }, [data?.entries, rows])

  const bands = useMemo(
    () => groupRealityBands(evaluatedRows, showUntested ? extraUntestedRows : []),
    [evaluatedRows, extraUntestedRows, showUntested],
  )
  const executiveSummary = useMemo(
    () => buildGvrExecutiveSummary(evaluatedRows, extraUntestedRows.length),
    [evaluatedRows, extraUntestedRows.length],
  )

  const gvrParam = !compact ? searchParams.get('gvr') : null
  const activeKey = compact ? localSelectedKey : gvrParam
  const selectedRow = useMemo(
    () =>
      activeKey
        ? [...evaluatedRows, ...extraUntestedRows].find((r) => r.entry.entry_key === activeKey) ?? null
        : null,
    [activeKey, evaluatedRows, extraUntestedRows],
  )

  const selectRow = (r: RealityRow) => {
    if (compact) {
      setLocalSelectedKey(r.entry.entry_key)
      return
    }
    const next = new URLSearchParams(searchParams)
    next.set('gvr', r.entry.entry_key)
    setSearchParams(next)
  }

  const closeRow = () => {
    if (compact) {
      setLocalSelectedKey(null)
      return
    }
    if (!searchParams.has('gvr')) return
    const next = new URLSearchParams(searchParams)
    next.delete('gvr')
    setSearchParams(next, { replace: true })
  }

  // Compact preview prioritizes underperforming & overperforming first, then explains/meds/untested
  const compactOrderedSignal = useMemo(() => {
    const order: Record<RealityBucket, number> = {
      'not-the-genes': 0,
      'confirmed-high': 1,
      outperforming: 2,
      'explains-lab': 3,
      'actionable-med': 4,
      monitor: 5,
      untested: 6,
      baseline: 7,
    }
    return [...signalRows].sort(
      (a, b) =>
        order[a.bucket] - order[b.bucket] ||
        (b.entry.prior_percentile ?? 0) - (a.entry.prior_percentile ?? 0),
    )
  }, [signalRows])

  if (!compact && isLoading && rows.length === 0) {
    return (
      <ModuleSkeleton
        title="Genes vs. Reality"
        minHeightClass="min-h-[340px]"
        lines={5}
      />
    )
  }
  if (rows.length === 0) return null
  if (compact && signalRows.length === 0) return null

  const counts = {
    underperforming: signalRows.filter(
      (r) => r.bucket === 'confirmed-high' || r.bucket === 'not-the-genes',
    ).length,
    overperforming: signalRows.filter((r) => r.bucket === 'outperforming').length,
    monitor: signalRows.filter((r) => r.bucket === 'monitor').length,
    explains: signalRows.filter((r) => r.bucket === 'explains-lab').length,
    actionable: signalRows.filter((r) => r.bucket === 'actionable-med').length,
    untested: signalRows.filter((r) => r.bucket === 'untested').length,
    baseline: baselineRows.length,
  }
  const summaryParts = [
    counts.underperforming > 0 ? `${counts.underperforming} underperforming` : null,
    counts.overperforming > 0 ? `${counts.overperforming} overperforming` : null,
    counts.monitor > 0 ? `${counts.monitor} monitor` : null,
    counts.explains > 0 ? `${counts.explains} explains lab` : null,
    counts.actionable > 0 ? `${counts.actionable} medication` : null,
    counts.untested > 0 ? `${counts.untested} untested` : null,
  ].filter(Boolean)

  const displayedSignal = compactOrderedSignal.slice(0, limit)
  const hasMoreSignal = signalRows.length > limit

  if (!compact) {
    const primaryBands = bands.filter((b) => b.key !== 'baseline' && b.key !== 'untested')
    const baselineBand = bands.find((b) => b.key === 'baseline') ?? null
    const untestedBand = bands.find((b) => b.key === 'untested') ?? null
    const hasPrimaryBands = primaryBands.length > 0

    return (
      <section data-module="genes-vs-reality" className="space-y-4">
        <div className="flex items-baseline justify-between gap-3 flex-wrap">
          <div>
            <h2 className="font-body text-[20px] font-bold tracking-tight text-neutral-900 dark:text-white">
              Genes vs. Reality
            </h2>
            <p className="mt-0.5 font-body text-[14px] text-neutral-500 dark:text-neutral-400">
              How your real blood tests and vitals perform against your genetic baseline — tap any marker for full history and next steps.
            </p>
          </div>
        </div>

        {/* Dynamic 2–3 sentence Executive Narrative + Band Counters */}
        {executiveSummary && (
          <div
            data-gvr-executive-summary=""
            className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 px-5 py-4 space-y-3"
          >
            <p className="prose-body !max-w-none text-[15px] text-neutral-800 dark:text-neutral-200">
              {executiveSummary}
            </p>
            <div className="flex items-center gap-2 flex-wrap pt-0.5">
              {counts.underperforming > 0 && (
                <span className={tonePillCls('amber')}>
                  {counts.underperforming} underperforming
                </span>
              )}
              {counts.overperforming > 0 && (
                <span className={tonePillCls('pine')}>
                  {counts.overperforming} overperforming
                </span>
              )}
              {counts.monitor > 0 && (
                <span className={tonePillCls('neutral')}>
                  {counts.monitor} monitor
                </span>
              )}
              {counts.explains > 0 && (
                <span className={tonePillCls('pine')}>
                  {counts.explains} explains lab
                </span>
              )}
              {counts.actionable > 0 && (
                <span className={tonePillCls('amber')}>
                  {counts.actionable} medication rule{counts.actionable === 1 ? '' : 's'}
                </span>
              )}
              {counts.baseline > 0 && (
                <span className={tonePillCls('neutral')}>
                  {counts.baseline} on track
                </span>
              )}
              {counts.untested > 0 && (
                <span className={tonePillCls('neutral')}>
                  {counts.untested} untested high prior{counts.untested === 1 ? '' : 's'}
                </span>
              )}
            </div>
          </div>
        )}

        {/* Primary performance & clinical narrative bands */}
        <div className="space-y-4">
          {primaryBands.map((band) => (
            <RealityBandCard key={band.key} band={band} onSelect={selectRow} />
          ))}

          {/* On track with genes — secondary collapsible band when primary signals exist */}
          {baselineBand && (
            hasPrimaryBands ? (
              <details
                data-gvr-band="baseline"
                className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 overflow-hidden group"
              >
                <summary className="px-5 py-3.5 cursor-pointer flex items-center justify-between gap-3 flex-wrap hover:bg-neutral-50 dark:hover:bg-neutral-950 transition-colors list-none">
                  <div className="flex items-center gap-2.5 flex-wrap">
                    <span className="font-body text-[15px] font-semibold text-neutral-900 dark:text-white">
                      {baselineBand.title}
                    </span>
                    <span className={tonePillCls('neutral')}>
                      {baselineBand.rows.length} in range
                    </span>
                  </div>
                  <span className="text-[10.5px] uppercase tracking-[0.12em] text-neutral-500 dark:text-neutral-400">
                    Expand / collapse
                  </span>
                </summary>
                <div className="border-t border-neutral-100 dark:border-neutral-800 divide-y divide-neutral-100 dark:divide-neutral-800">
                  {baselineBand.rows.map((r) => (
                    <FullRealityBandRow key={r.entry.entry_key} row={r} onSelect={selectRow} />
                  ))}
                </div>
              </details>
            ) : (
              <RealityBandCard band={baselineBand} onSelect={selectRow} />
            )
          )}

          {/* Still untested band */}
          {untestedBand && (
            <RealityBandCard band={untestedBand} onSelect={selectRow} />
          )}
        </div>

        <div className="flex items-center justify-between gap-3 flex-wrap">
          <span className="text-[10px] uppercase tracking-[0.13em] text-neutral-500 dark:text-neutral-400">
            Tap any marker for plain-English context, trend history, and next steps
          </span>
          {extraUntestedRows.length > 0 && (
            <button
              type="button"
              aria-expanded={showUntested}
              onClick={() => setShowUntested((v) => !v)}
              className="text-[11px] text-neutral-500 dark:text-neutral-400 underline decoration-dotted underline-offset-2 hover:text-neutral-900 dark:hover:text-white hover:decoration-solid"
            >
              {showUntested
                ? `Hide ${extraUntestedRows.length} untested priors`
                : `Show ${extraUntestedRows.length} additional markers without matching labs`}
            </button>
          )}
        </div>

        {selectedRow && (
          <Suspense fallback={null}>
            <GvrDrawer row={selectedRow} onClose={closeRow} />
          </Suspense>
        )}
      </section>
    )
  }

  return (
    <section
      data-module="genes-vs-reality"
      className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 overflow-hidden"
    >
      <div className="px-4 py-2 border-b border-neutral-100 dark:border-neutral-800 flex items-center justify-between gap-3 flex-wrap">
        <div className="flex items-baseline gap-2.5 flex-wrap">
          <h2 className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white">
            Genes vs. reality
          </h2>
          {summaryParts.length > 0 && (
            <span className="text-[10px] uppercase tracking-[0.14em] tabular-nums text-neutral-500 dark:text-neutral-400">
              {summaryParts.join(' · ')}
            </span>
          )}
        </div>
        <Link
          to="/insights?tab=dna"
          className="inline-flex items-center min-h-8 text-[10px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400 underline decoration-dotted underline-offset-2 hover:text-neutral-900 dark:hover:text-white hover:decoration-solid"
        >
          DNA insights →
        </Link>
      </div>

      {displayedSignal.length > 0 ? (
        <div className="divide-y divide-neutral-100 dark:divide-neutral-800">
          {displayedSignal.map((r) => (
            <RealityTableRow key={r.entry.entry_key} row={r} onSelect={selectRow} />
          ))}
        </div>
      ) : (
        <p className="px-4 py-3 text-xs text-neutral-500 dark:text-neutral-400">
          All evaluated genetic priors are currently in range.
        </p>
      )}

      {hasMoreSignal && (
        <div className="px-4 py-1.5 border-t border-neutral-100 dark:border-neutral-800 text-[11px] text-neutral-500 dark:text-neutral-400">
          <Link
            to="/insights?tab=dna"
            className="inline-flex items-center min-h-8 tabular-nums underline decoration-dotted underline-offset-2 hover:text-neutral-900 dark:hover:text-white hover:decoration-solid"
          >
            View {signalRows.length - limit} more in Insights →
          </Link>
        </div>
      )}

      <div className="px-4 py-2 border-t border-neutral-100 dark:border-neutral-800 text-[11px] leading-relaxed text-neutral-500 dark:text-neutral-400">
        Informational reference only — always review with your physician.
      </div>

      {selectedRow && (
        <Suspense fallback={null}>
          <GvrDrawer row={selectedRow} onClose={closeRow} />
        </Suspense>
      )}
    </section>
  )
}

function RealityBandCard({
  band,
  onSelect,
}: {
  band: RealityBand
  onSelect: (r: RealityRow) => void
}) {
  const isOver = band.key === 'overperforming'
  const isUnder = band.key === 'underperforming'
  const isExplains = band.key === 'explains-lab'
  const isMed = band.key === 'actionable-med'

  const frameCls = isOver
    ? 'bg-white dark:bg-black rounded-2xl border border-emerald-200 dark:border-emerald-900/60 border-t-[3px] border-t-emerald-700 dark:border-t-emerald-400 overflow-hidden'
    : isUnder
      ? 'bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 border-t-[3px] border-t-amber-500 dark:border-t-amber-400 overflow-hidden'
      : isExplains
        ? 'bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 border-t-[3px] border-t-emerald-700 dark:border-t-emerald-400 overflow-hidden'
        : isMed
          ? 'bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 border-t-[3px] border-t-amber-500 dark:border-t-amber-400 overflow-hidden'
          : 'bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 overflow-hidden'

  const headerBgCls = isOver
    ? 'bg-emerald-50/45 dark:bg-emerald-950/20'
    : 'bg-neutral-50/50 dark:bg-neutral-950/50'

  return (
    <div data-gvr-band={band.key} className={frameCls}>
      <div className={`px-5 py-3 border-b border-neutral-100 dark:border-neutral-800 flex items-baseline justify-between gap-3 flex-wrap ${headerBgCls}`}>
        <div className="min-w-0">
          <div className="flex items-center gap-2 flex-wrap">
            <h3 className="font-body text-[15.5px] font-bold tracking-tight text-neutral-900 dark:text-white">
              {band.title}
            </h3>
            <span className={tonePillCls(band.tone)}>
              {band.rows.length} {band.rows.length === 1 ? 'marker' : 'markers'}
            </span>
          </div>
          <p className="mt-0.5 font-body text-[13px] text-neutral-500 dark:text-neutral-400">
            {band.subtitle}
          </p>
        </div>
      </div>

      <div className="divide-y divide-neutral-100 dark:divide-neutral-800">
        {band.rows.map((r) => (
          <FullRealityBandRow key={r.entry.entry_key} row={r} onSelect={onSelect} />
        ))}
      </div>
    </div>
  )
}

function FullRealityBandRow({
  row,
  onSelect,
}: {
  row: RealityRow
  onSelect: (r: RealityRow) => void
}) {
  const { entry, bucket, statusLabel, priorSummary, contextNote, actionLabel, actionPath } = row
  const brief = useMemo(() => buildGvrBrief(entry, bucket, statusLabel), [entry, bucket, statusLabel])
  const driverNote = underperformingReason(row)
  const latestPairs = Object.entries(entry.latest_observed ?? {}).filter(([, v]) => !v.context_only)
  const shownPairs = (latestPairs.length ? latestPairs : Object.entries(entry.latest_observed ?? {})).slice(0, 2)
  const latestDate = shownPairs[0]?.[1]?.date ? formatDay(shownPairs[0][1].date, DATE_OPTS) : null

  const pillTone: 'red' | 'amber' | 'pine' | 'neutral' =
    bucket === 'confirmed-high'
      ? 'red'
      : bucket === 'actionable-med' || bucket === 'not-the-genes'
        ? 'amber'
        : bucket === 'explains-lab' || bucket === 'outperforming' || bucket === 'baseline'
          ? 'pine'
          : 'neutral'

  return (
    <div
      data-reality-row={entry.entry_key}
      onClick={() => onSelect(row)}
      className="px-5 py-3.5 cursor-pointer hover:bg-neutral-50 dark:hover:bg-neutral-950 transition-colors group grid grid-cols-1 md:grid-cols-[minmax(0,1fr)_minmax(210px,260px)] gap-3 md:gap-5 items-start"
    >
      <div className="min-w-0 space-y-1">
        <div className="flex items-center gap-2 flex-wrap">
          <button
            type="button"
            onClick={(e) => {
              e.stopPropagation()
              onSelect(row)
            }}
            className="text-left font-body text-[15px] font-semibold text-neutral-900 dark:text-white leading-snug focus-visible:outline-none focus-visible:underline"
          >
            {entry.prior_label || entry.entry_key}
          </button>
          <span className={tonePillCls(pillTone)}>{statusLabel}</span>
          <span className="text-[11px] tabular-nums text-neutral-500 dark:text-neutral-400">
            {priorSummary}
          </span>
        </div>

        {/* Inline 1-line narrative story immediately visible without opening the drawer */}
        <p className="font-body text-[13.5px] leading-snug text-neutral-700 dark:text-neutral-300">
          {brief.headline}
        </p>

        {driverNote && (
          <div className="text-[11px] text-neutral-500 dark:text-neutral-400">
            {driverNote}
          </div>
        )}

        <div className="pt-0.5 flex items-center gap-3 flex-wrap">
          {actionLabel && actionPath && (
            <Link
              to={actionPath}
              onClick={(e) => e.stopPropagation()}
              className="text-[11px] font-medium text-neutral-700 dark:text-neutral-300 underline decoration-dotted underline-offset-2 hover:text-neutral-900 dark:hover:text-white hover:decoration-solid"
            >
              {actionLabel}
            </Link>
          )}
          <span className="text-[10.5px] text-neutral-400 dark:text-neutral-500 group-hover:text-neutral-900 dark:group-hover:text-white transition-colors">
            Advice &amp; history →
          </span>
        </div>
      </div>

      <div className="md:text-right flex flex-col md:items-end gap-1">
        {shownPairs.length > 0 ? (
          <div className="flex flex-wrap md:justify-end gap-1.5">
            {shownPairs.map(([k, v]) => {
              const flagged = (v.high != null && v.value > v.high) || (v.low != null && v.value < v.low)
              const link = bloodLinkFor(k)
              const cls = tonePillCls(flagged ? 'red' : bucket === 'outperforming' ? 'pine' : 'neutral')
              const label = `${k}: ${formatResultValue(v.value)}${v.unit ? ` ${v.unit}` : ''}`
              return link ? (
                <Link
                  key={k}
                  to={link}
                  onClick={(e) => e.stopPropagation()}
                  className={`${cls} hover:border-neutral-900 dark:hover:border-white`}
                >
                  {label}
                </Link>
              ) : (
                <span key={k} className={cls}>
                  {label}
                </span>
              )
            })}
          </div>
        ) : (
          <span className="text-xs text-neutral-400 dark:text-neutral-500">No measurement yet</span>
        )}
        <div className="text-[11px] tabular-nums text-neutral-500 dark:text-neutral-400">
          {[latestDate, contextNote].filter(Boolean).join(' · ')}
        </div>
      </div>
    </div>
  )
}

function RealityTableRow({
  row,
  onSelect,
}: {
  row: RealityRow
  onSelect: (r: RealityRow) => void
}) {
  const {
    entry, bucket, statusLabel, priorSummary,
    observedLabel, observedPath, observedFlagged, contextNote, actionLabel, actionPath,
  } = row
  const brief = useMemo(() => buildGvrBrief(entry, bucket, statusLabel), [entry, bucket, statusLabel])
  return (
    <div
      data-reality-row={entry.entry_key}
      onClick={() => onSelect(row)}
      className="px-4 py-2.5 space-y-1 text-xs cursor-pointer hover:bg-neutral-50 dark:hover:bg-neutral-950 transition-colors group"
      title={entry.framing || entry.rule || undefined}
    >
      <div className="flex flex-col md:grid md:grid-cols-[minmax(0,13rem)_minmax(0,10.5rem)_minmax(0,1fr)_auto] gap-y-0.5 md:gap-x-4 items-start md:items-baseline">
        <button
          type="button"
          onClick={(e) => {
            e.stopPropagation()
            onSelect(row)
          }}
          className="font-medium text-left text-neutral-900 dark:text-white min-w-0 break-words focus-visible:outline-none focus-visible:underline"
        >
          {entry.prior_label || entry.entry_key}
        </button>
        <span className="tabular-nums text-neutral-500 dark:text-neutral-400 min-w-0 break-words">
          {priorSummary}
        </span>
        <span className="tabular-nums min-w-0 break-words flex flex-wrap items-baseline gap-x-2 gap-y-0.5">
          {observedLabel ? (
            observedPath ? (
              <Link
                to={observedPath}
                onClick={(e) => e.stopPropagation()}
                className={`underline decoration-dotted underline-offset-2 hover:decoration-solid ${
                  observedFlagged
                    ? 'font-medium text-red-600 dark:text-red-400'
                    : 'text-neutral-700 dark:text-neutral-300 hover:text-neutral-900 dark:hover:text-white'
                }`}
              >
                {observedLabel}
              </Link>
            ) : (
              <span className={observedFlagged ? 'font-medium text-red-600 dark:text-red-400' : 'text-neutral-700 dark:text-neutral-300'}>
                {observedLabel}
              </span>
            )
          ) : (
            <span className="text-neutral-500 dark:text-neutral-400">No recent data</span>
          )}
          {contextNote && (
            <span className="text-[11px] text-neutral-500 dark:text-neutral-400">· {contextNote}</span>
          )}
          {actionLabel && actionPath && (
            <Link
              to={actionPath}
              onClick={(e) => e.stopPropagation()}
              className="text-[11px] text-neutral-700 dark:text-neutral-300 underline decoration-dotted underline-offset-2 hover:text-neutral-900 dark:hover:text-white hover:decoration-solid"
            >
              {actionLabel}
            </Link>
          )}
        </span>
        <span className="flex items-center gap-2 shrink-0 md:justify-end">
          <span className={`text-[10px] uppercase tracking-[0.12em] ${STATUS_CLS[bucket]}`}>
            {statusLabel}
          </span>
          <span
            aria-hidden="true"
            className="text-[11px] text-neutral-400 dark:text-neutral-500 group-hover:text-neutral-900 dark:group-hover:text-white transition-colors"
          >
            →
          </span>
        </span>
      </div>
      <div className="font-body text-[12.5px] leading-snug text-neutral-500 dark:text-neutral-400">
        {brief.headline}
      </div>
    </div>
  )
}
