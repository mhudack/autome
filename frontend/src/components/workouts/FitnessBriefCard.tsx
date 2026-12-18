import { useEffect, useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import { formatServerDate } from '../../lib/dnaInsights'
import { ACTION_PILL_CLS, SECONDARY_PILL_CLS } from '../common/controls'
import {
  BriefInsightDialog,
  type BriefInsightExplanation,
} from '../dna/BriefInsightDialog'
import {
  collectLinkedInsightIds,
  InlineInfoGlyph,
  SafeMarkdownBody,
  safeHref,
} from '../dna/GenomeLabsBriefCard'
import {
  useFitnessInsightsBrief,
  useGenerateFitnessInsightsBrief,
  type FitnessBriefCitation,
  type FitnessBriefCoverage,
  type FitnessBriefHighlight,
  type FitnessInsightsBriefResponse,
} from '../../hooks/useWorkouts'

export const FITNESS_BRIEF_DISCLAIMER =
  'For informational purposes only — not medical or clinical coaching advice. Adjust training load and nutrition gradually, and check with a qualified clinician if you have an injury or medical condition.'

export function safeFitnessErrorCopy(code?: string | null): string {
  if (!code) return 'Could not generate your fitness brief right now.'
  const normalized = code.trim().toLowerCase()
  if (normalized === 'no_data' || normalized === 'http_422') {
    return 'Log at least one workout, body composition reading, or nutrition day first so there is recent data to synthesize.'
  }
  if (normalized === 'no_engine_configured' || normalized === 'engine_disabled' || normalized === 'http_503') {
    return 'Brief synthesis is not configured on this server yet.'
  }
  if (normalized === 'already_generating' || normalized === 'http_409') {
    return 'A fitness brief refresh is already in progress.'
  }
  if (normalized === 'http_429' || normalized.includes('rate')) {
    return 'Too many refresh requests right now. Please try again in a few minutes.'
  }
  return 'Could not refresh your fitness brief right now. Please try again in a moment.'
}

export interface CoverageDomainItem {
  key: 'workouts' | 'cardio' | 'body' | 'nutrition'
  label: string
  value: string
  present: boolean
  href: string
  ctaLabel?: string
}

export function buildCoverageItems(coverage?: FitnessBriefCoverage | null): CoverageDomainItem[] {
  const c: FitnessBriefCoverage = coverage ?? {
    workouts_90d: 0,
    strength_sessions_90d: 0,
    muscles_worked_14d: 0,
    body_comp_points_90d: 0,
    dexa_scans: 0,
    nutrition_days_30d: 0,
    cardio_weeks_12w: 0,
    recovery_days_14d: 0,
    has_any_data: false,
  }

  const workoutsItem: CoverageDomainItem =
    c.workouts_90d > 0
      ? {
          key: 'workouts',
          label: 'Workouts',
          value:
            c.muscles_worked_14d > 0
              ? `${c.workouts_90d} ${c.workouts_90d === 1 ? 'session' : 'sessions'} (90d) · ${c.muscles_worked_14d} muscles (14d)`
              : `${c.workouts_90d} ${c.workouts_90d === 1 ? 'session' : 'sessions'} (90d)`,
          present: true,
          href: '/workouts?tab=strength',
        }
      : {
          key: 'workouts',
          label: 'Workouts',
          value: 'No recent workouts',
          present: false,
          href: '/workouts/log',
          ctaLabel: 'Log workout',
        }

  const cardioParts: string[] = []
  if (c.cardio_weeks_12w > 0) {
    cardioParts.push(`${c.cardio_weeks_12w} ${c.cardio_weeks_12w === 1 ? 'wk' : 'wks'} cardio`)
  }
  if (c.recovery_days_14d > 0) {
    cardioParts.push(`${c.recovery_days_14d}d recovery`)
  }
  const cardioItem: CoverageDomainItem =
    cardioParts.length > 0
      ? {
          key: 'cardio',
          label: 'Cardio & recovery',
          value: cardioParts.join(' · '),
          present: true,
          href: '/workouts?tab=cardio',
        }
      : {
          key: 'cardio',
          label: 'Cardio & recovery',
          value: 'No recent wearable data',
          present: false,
          href: '/oura',
          ctaLabel: 'Connect Oura',
        }

  const bodyParts: string[] = []
  if (c.body_comp_points_90d > 0) {
    bodyParts.push(
      `${c.body_comp_points_90d} ${c.body_comp_points_90d === 1 ? 'reading' : 'readings'} (90d)`,
    )
  }
  if (c.dexa_scans > 0) {
    bodyParts.push(`${c.dexa_scans} DEXA`)
  }
  const bodyItem: CoverageDomainItem =
    bodyParts.length > 0
      ? {
          key: 'body',
          label: 'Body comp',
          value: bodyParts.join(' · '),
          present: true,
          href: '/scales',
        }
      : {
          key: 'body',
          label: 'Body comp',
          value: 'No recent readings',
          present: false,
          href: '/scales',
          ctaLabel: 'Add scale',
        }

  const nutritionItem: CoverageDomainItem =
    c.nutrition_days_30d > 0
      ? {
          key: 'nutrition',
          label: 'Nutrition',
          value: `${c.nutrition_days_30d} ${c.nutrition_days_30d === 1 ? 'day' : 'days'} (30d)`,
          present: true,
          href: '/food',
        }
      : {
          key: 'nutrition',
          label: 'Nutrition',
          value: 'No recent food logs',
          present: false,
          href: '/food',
          ctaLabel: 'Log food',
        }

  return [workoutsItem, cardioItem, bodyItem, nutritionItem]
}

function FitnessCoverageStrip({
  coverage,
  heading,
}: {
  coverage?: FitnessBriefCoverage | null
  heading: string
}) {
  const items = buildCoverageItems(coverage)
  return (
    <div
      data-fitness-brief-section="coverage"
      className="pt-4 border-t border-neutral-100 dark:border-neutral-800 space-y-2.5"
    >
      <div className="text-[10px] font-semibold uppercase tracking-[0.12em] text-neutral-400 dark:text-neutral-500">
        {heading}
      </div>
      <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-2.5">
        {items.map((item) => {
          const safe = safeHref(item.href)
          return (
            <div
              key={item.key}
              className="rounded-xl border border-neutral-100 dark:border-neutral-800/80 px-3 py-2.5 flex items-center justify-between gap-3 sm:flex-col sm:items-start sm:justify-start sm:gap-1"
            >
              <div className="min-w-0">
                <div className="text-[10px] font-semibold uppercase tracking-[0.12em] text-neutral-500 dark:text-neutral-400">
                  {item.label}
                </div>
                <div
                  className={`mt-0.5 text-[12px] tabular-nums ${
                    item.present
                      ? 'text-neutral-800 dark:text-neutral-200'
                      : 'text-neutral-500 dark:text-neutral-400'
                  }`}
                >
                  {item.value}
                </div>
              </div>
              {!item.present && item.ctaLabel && safe?.kind === 'internal' && (
                <Link
                  to={safe.href}
                  className="shrink-0 inline-flex items-center min-h-[44px] sm:min-h-0 text-[11px] underline decoration-dotted underline-offset-2 text-neutral-700 dark:text-neutral-300 hover:text-neutral-900 dark:hover:text-white hover:decoration-solid transition-colors"
                >
                  {item.ctaLabel} →
                </Link>
              )}
            </div>
          )
        })}
      </div>
    </div>
  )
}

export interface FitnessBriefCardViewProps {
  data: FitnessInsightsBriefResponse
  isMutating?: boolean
  mutationError?: string | null
  onGenerate?: () => void
  initialExpanded?: boolean
  initialActiveExplanationId?: string | null
}

export function FitnessBriefCardView({
  data,
  isMutating = false,
  mutationError = null,
  onGenerate,
  initialExpanded = true,
  initialActiveExplanationId = null,
}: FitnessBriefCardViewProps) {
  const [expanded, setExpanded] = useState(initialExpanded)
  const [activeExplanationId, setActiveExplanationId] = useState<string | null>(
    initialActiveExplanationId,
  )

  const brief = data.brief ?? null

  const explanations = useMemo<BriefInsightExplanation[]>(() => {
    const raw = brief?.explanations
    if (!Array.isArray(raw)) return []
    return raw.filter(
      (item): item is BriefInsightExplanation =>
        Boolean(item && typeof item.id === 'string' && item.id.trim() && item.title),
    )
  }, [brief?.explanations])

  const explanationsById = useMemo(() => {
    const map = new Map<string, BriefInsightExplanation>()
    for (const exp of explanations) {
      map.set(exp.id.trim(), exp)
    }
    return map
  }, [explanations])

  const activeExplanation = activeExplanationId
    ? (explanationsById.get(activeExplanationId) ?? null)
    : null

  useEffect(() => {
    if (activeExplanationId && !explanationsById.has(activeExplanationId)) {
      setActiveExplanationId(null)
    }
  }, [activeExplanationId, explanationsById])

  const unlinkedExplanations = useMemo(() => {
    if (!explanations.length || !brief?.summary_md) return []
    const linkedIds = collectLinkedInsightIds(brief.summary_md)
    return explanations.filter((exp) => !linkedIds.has(exp.id.trim()))
  }, [explanations, brief?.summary_md])

  const validHighlights = useMemo<FitnessBriefHighlight[]>(() => {
    const raw = brief?.highlights
    if (!Array.isArray(raw)) return []
    return raw.filter(
      (h): h is FitnessBriefHighlight =>
        Boolean(
          h &&
            typeof h.headline === 'string' &&
            h.headline.trim() &&
            typeof h.detail === 'string' &&
            h.detail.trim(),
        ),
    )
  }, [brief?.highlights])

  const validCitations = useMemo(
    () =>
      (brief?.citations ?? [])
        .map((c) => ({ ...c, safe: safeHref(c.url) }))
        .filter(
          (c): c is FitnessBriefCitation & { safe: { kind: 'external' | 'internal'; href: string } } =>
            Boolean(c.label && c.label.trim() && c.safe !== null),
        ),
    [brief?.citations],
  )

  const { status, stale, can_generate, error, coverage } = data
  const isGenerating = status === 'generating' || isMutating
  const hasBrief = Boolean(brief && brief.summary_md && brief.summary_md.trim())
  const activeErrorCode = mutationError || (status === 'error' ? error : null)
  const hasErrorBanner = Boolean(mutationError || (status === 'error' && !hasBrief))
  const showBodyBelowHeader = isGenerating || hasErrorBanner || !hasBrief || expanded
  const generatedOn = formatServerDate(brief?.generated_at ?? null)
  const activeCoverage = hasBrief && brief?.coverage ? brief.coverage : coverage
  const hasAnyData = Boolean(coverage?.has_any_data || brief?.coverage?.has_any_data)

  const handleGenerate = () => {
    setExpanded(true)
    onGenerate?.()
  }

  return (
    <section
      aria-label="Fitness Brief"
      data-workouts-section="fitness-insights-brief"
      className="rounded-2xl border border-neutral-200 dark:border-neutral-800 bg-white dark:bg-black overflow-hidden"
    >
      {/* Header */}
      <div
        className={`px-5 py-4 sm:px-6 sm:py-5 flex flex-wrap items-start justify-between gap-3 ${
          showBodyBelowHeader ? 'border-b border-neutral-100 dark:border-neutral-800/80' : ''
        }`}
      >
        <div className="min-w-0 space-y-1">
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-[10px] font-semibold uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
              Fitness Brief
            </span>
            {stale && !isGenerating && (
              <span className="inline-flex items-center px-2 py-0.5 rounded-full text-[10px] font-medium bg-amber-50 dark:bg-amber-950/50 text-amber-800 dark:text-amber-200 border border-amber-200/80 dark:border-amber-800/60">
                Update available
              </span>
            )}
          </div>
          <h2 className="font-body text-lg sm:text-[20px] font-semibold tracking-tight text-neutral-900 dark:text-white">
            {hasBrief ? brief!.title : 'Your Fitness Brief'}
          </h2>
          {generatedOn && hasBrief && (
            <p className="text-xs text-neutral-500 dark:text-neutral-400">
              Updated {generatedOn}
            </p>
          )}
        </div>

        <div className="flex items-center gap-2 shrink-0 print:hidden">
          {can_generate && (hasBrief || isGenerating) && (
            <button
              type="button"
              onClick={handleGenerate}
              disabled={isGenerating || !hasAnyData}
              className={`${SECONDARY_PILL_CLS} !min-h-[44px] sm:!min-h-0 disabled:opacity-50 disabled:cursor-not-allowed`}
            >
              {isGenerating ? 'Generating…' : 'Refresh brief'}
            </button>
          )}
          {hasBrief && (
            <button
              type="button"
              onClick={() => setExpanded((v) => !v)}
              aria-expanded={expanded}
              className="inline-flex items-center justify-center !min-h-[44px] sm:!min-h-0 px-2.5 py-1.5 rounded-full text-[10px] uppercase tracking-[0.12em] font-medium text-neutral-500 dark:text-neutral-400 hover:text-neutral-900 dark:hover:text-white transition-colors"
            >
              {expanded ? 'Collapse' : 'Expand'}
            </button>
          )}
        </div>
      </div>

      {/* Generating banner */}
      {isGenerating && (
        <div
          role="status"
          aria-live="polite"
          className="px-5 py-2.5 sm:px-6 bg-neutral-50 dark:bg-neutral-950 border-b border-neutral-100 dark:border-neutral-800 text-xs text-neutral-600 dark:text-neutral-300 flex items-center gap-2"
        >
          <span className="inline-block h-2 w-2 rounded-full bg-neutral-900 dark:bg-white animate-pulse shrink-0" />
          <span>Synthesizing your workouts, body composition, and nutrition brief…</span>
        </div>
      )}

      {/* Safe error banner with Retry */}
      {hasErrorBanner && (
        <div
          role="alert"
          className="px-5 py-3 sm:px-6 bg-red-50/70 dark:bg-red-950/30 border-b border-red-200/70 dark:border-red-900/50 text-xs text-red-700 dark:text-red-300 flex flex-wrap items-center justify-between gap-3"
        >
          <span>{safeFitnessErrorCopy(activeErrorCode)}</span>
          {can_generate && !isGenerating && hasAnyData && (
            <button
              type="button"
              onClick={handleGenerate}
              className={`${SECONDARY_PILL_CLS} !min-h-[44px] sm:!min-h-0`}
            >
              Retry
            </button>
          )}
        </div>
      )}

      {/* Empty CTA when no brief exists yet */}
      {!hasBrief && !isGenerating && (
        <div className="px-5 py-6 sm:px-6 space-y-5">
          <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4">
            <p className="prose-body text-[15px] text-neutral-600 dark:text-neutral-400">
              {hasAnyData
                ? 'Generate a plain-English fitness brief synthesizing your workouts, muscle balance, cardio, body composition, and nutrition — with practical ideas for the next 2–4 weeks.'
                : 'Log a workout, body composition reading, or nutrition day to generate a plain-English brief connecting your training, recovery, body composition, and nutrition.'}
            </p>
            {can_generate && hasAnyData ? (
              <button
                type="button"
                onClick={handleGenerate}
                className={`${ACTION_PILL_CLS} self-start sm:self-center !min-h-[44px] sm:!min-h-0`}
              >
                Generate Fitness Brief
              </button>
            ) : !hasAnyData ? (
              <Link
                to="/workouts/log"
                className={`${ACTION_PILL_CLS} self-start sm:self-center !min-h-[44px] sm:!min-h-0`}
              >
                New workout
              </Link>
            ) : (
              <span className="text-xs text-neutral-500 dark:text-neutral-400 shrink-0">
                Brief synthesis is unavailable right now.
              </span>
            )}
          </div>
          <FitnessCoverageStrip coverage={coverage} heading="Available data" />
        </div>
      )}

      {/* Expanded Brief Content */}
      {hasBrief && expanded && (
        <div className="px-5 py-5 sm:px-6 sm:py-6 space-y-6">
          {/* Structured editorial prose with inline clickable #insight:<slug> triggers */}
          <SafeMarkdownBody
            markdown={brief!.summary_md}
            explanationsById={explanationsById}
            onSelectInsight={(exp) => setActiveExplanationId(exp.id.trim())}
          />

          {/* Key Takeaways card grid */}
          {validHighlights.length > 0 && (
            <div
              data-fitness-brief-section="highlights"
              className="pt-5 border-t border-neutral-100 dark:border-neutral-800/80 space-y-3"
            >
              <h3 className="text-[11px] font-semibold uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
                Key Takeaways
              </h3>
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                {validHighlights.map((h, idx) => (
                  <div
                    key={`hl-${idx}`}
                    className="rounded-xl border border-neutral-200 dark:border-neutral-800 bg-neutral-50/50 dark:bg-neutral-950/60 px-4 py-3.5 space-y-1.5 min-w-0"
                  >
                    {h.category && (
                      <div className="text-[10px] font-semibold uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
                        {h.category}
                      </div>
                    )}
                    <div className="font-body text-[15px] font-semibold text-neutral-900 dark:text-white leading-snug">
                      {h.headline}
                    </div>
                    <p className="prose-body !max-w-none text-[13px] text-neutral-600 dark:text-neutral-400">
                      {h.detail}
                    </p>
                  </div>
                ))}
              </div>
            </div>
          )}

          {/* Fallback deep-dive triggers for explanations not already linked inline */}
          {unlinkedExplanations.length > 0 && (
            <div className="pt-4 border-t border-neutral-100 dark:border-neutral-800 flex flex-wrap items-center gap-2 print:hidden">
              <span className="text-[10px] font-semibold uppercase tracking-[0.12em] text-neutral-400 dark:text-neutral-500 mr-1">
                Explain
              </span>
              {unlinkedExplanations.map((exp) => (
                <button
                  key={`exp-${exp.id}`}
                  type="button"
                  aria-haspopup="dialog"
                  data-insight-id={exp.id}
                  onClick={() => setActiveExplanationId(exp.id.trim())}
                  className="inline-flex items-center min-h-[44px] sm:min-h-0 px-3 py-1.5 sm:px-2.5 sm:py-1 rounded-full font-body text-[13px] max-w-full break-words border border-neutral-200 dark:border-neutral-800 text-neutral-800 dark:text-neutral-200 hover:border-neutral-900 dark:hover:border-white transition-colors"
                >
                  <span>{exp.title}</span>
                  <InlineInfoGlyph />
                </button>
              ))}
            </div>
          )}

          {/* Quick-Jump Links (strictly validated via safeHref) */}
          {validCitations.length > 0 && (
            <div
              data-fitness-brief-section="citations"
              className="pt-4 border-t border-neutral-100 dark:border-neutral-800 flex flex-wrap items-center gap-2 print:hidden"
            >
              <span className="text-[10px] font-semibold uppercase tracking-[0.12em] text-neutral-400 dark:text-neutral-500 mr-1">
                Explore
              </span>
              {validCitations.map((c, idx) =>
                c.safe.kind === 'external' ? (
                  <a
                    key={`cit-${idx}`}
                    href={c.safe.href}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="inline-flex items-center min-h-[44px] sm:min-h-0 px-3 py-1.5 sm:px-2.5 sm:py-0.5 rounded-full text-[11px] max-w-full break-words border border-neutral-200 dark:border-neutral-800 text-neutral-700 dark:text-neutral-300 hover:border-neutral-900 dark:hover:border-white transition-colors"
                  >
                    {c.label} ↗
                  </a>
                ) : (
                  <Link
                    key={`cit-${idx}`}
                    to={c.safe.href}
                    className="inline-flex items-center min-h-[44px] sm:min-h-0 px-3 py-1.5 sm:px-2.5 sm:py-0.5 rounded-full text-[11px] max-w-full break-words border border-neutral-200 dark:border-neutral-800 text-neutral-700 dark:text-neutral-300 hover:border-neutral-900 dark:hover:border-white transition-colors"
                  >
                    {c.label}
                  </Link>
                ),
              )}
            </div>
          )}

          {/* Subtle Data-Coverage Footer */}
          <FitnessCoverageStrip coverage={activeCoverage} heading="Data synthesized" />

          {/* Non-diagnostic informational disclaimer */}
          <p className="pt-3 border-t border-neutral-100 dark:border-neutral-800 prose-body !max-w-none text-[13px] text-neutral-500 dark:text-neutral-400">
            {FITNESS_BRIEF_DISCLAIMER}
          </p>
        </div>
      )}

      {/* Insight Explanation Dialog */}
      {activeExplanation && (
        <BriefInsightDialog
          explanation={activeExplanation}
          disclaimer={FITNESS_BRIEF_DISCLAIMER}
          onClose={() => setActiveExplanationId(null)}
        />
      )}
    </section>
  )
}

export function FitnessBriefCard() {
  const [mutationError, setMutationError] = useState<string | null>(null)
  const query = useFitnessInsightsBrief()
  const generate = useGenerateFitnessInsightsBrief()

  if (query.isLoading) {
    return (
      <section
        aria-label="Fitness Brief"
        className="rounded-2xl border border-neutral-200 dark:border-neutral-800 bg-white dark:bg-black p-5 sm:p-6 animate-pulse"
      >
        <div className="h-3 w-28 bg-neutral-200 dark:bg-neutral-800 rounded" />
        <div className="mt-3 h-5 w-56 bg-neutral-200 dark:bg-neutral-800 rounded" />
        <div className="mt-4 space-y-2.5">
          <div className="h-3.5 w-full bg-neutral-100 dark:bg-neutral-800/70 rounded" />
          <div className="h-3.5 w-11/12 bg-neutral-100 dark:bg-neutral-800/70 rounded" />
          <div className="h-3.5 w-4/5 bg-neutral-100 dark:bg-neutral-800/70 rounded" />
        </div>
      </section>
    )
  }

  if (query.isError || !query.data) {
    return (
      <section
        aria-label="Fitness Brief"
        className="rounded-2xl border border-neutral-200 dark:border-neutral-800 bg-white dark:bg-black p-5 flex items-center justify-between gap-3 flex-wrap"
      >
        <p className="text-sm text-neutral-500 dark:text-neutral-400">
          Couldn&apos;t load your Fitness Brief.
        </p>
        <button
          type="button"
          onClick={() => void query.refetch()}
          className={`${SECONDARY_PILL_CLS} !min-h-[44px] sm:!min-h-0`}
        >
          Retry
        </button>
      </section>
    )
  }

  return (
    <FitnessBriefCardView
      data={query.data}
      isMutating={generate.isPending}
      mutationError={mutationError}
      onGenerate={() => {
        setMutationError(null)
        generate.mutate(undefined, {
          onError: (err) => {
            setMutationError(err.message || 'failed')
          },
        })
      }}
    />
  )
}

export default FitnessBriefCard
