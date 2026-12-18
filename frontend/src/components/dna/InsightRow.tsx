import { useEffect, useRef } from 'react'
import { Link, useLocation } from 'react-router-dom'
import { ReportProblem } from '../support/SupportKit'
import { TIER_LABEL, TierBadge, normalizeTier } from '../common/TierBadge'
import { FactList, Fact } from '../genome/FindingCard'
import { backState, citationBackPath } from '../../lib/backLink'
import { depthWarning, rowQualifiers, type Insight, type TrackedHealthAction } from '../../lib/dnaInsights'
import { flagLabel, formatResultValue, type BloodFlag } from '../../hooks/useBloodTests'
import { formatDay } from '../../lib/datetime'

const LIVE_DATE_OPTS: Intl.DateTimeFormatOptions = { month: 'short', day: 'numeric', year: 'numeric' }

/**
 * Confidence is weight, not hue — same rule as magnitude and evidence levels.
 * "Established" is the only tier a reader should take at face value, so it's
 * the only one at full strength. "Preliminary" is neutral-500, regular: the
 * lightest of the three, but still a result, not a disabled control (it was
 * neutral-400 under a row at 80% opacity until HUD-367).
 */
export const CONFIDENCE_CLS: Record<Insight['confidence'], string> = {
  established: 'text-neutral-900 dark:text-white font-semibold',
  likely: 'text-neutral-600 dark:text-neutral-300 font-medium',
  preliminary: 'text-neutral-500 dark:text-neutral-400',
}

/** Clears the sticky app header (h-14, h-16 from sm, plus the iOS safe
 *  area) when a highlighted row scrolls to its top, with 12px to spare. */
export const ROW_SCROLL_MT = 'scroll-mt-[calc(3.5rem+env(safe-area-inset-top)+12px)] sm:scroll-mt-[calc(4rem+env(safe-area-inset-top)+12px)]'

/** A qualifier line under the verdict: the depth caveat's style. */
const QUALIFIER_CLS = 'text-[11px] tabular-nums text-neutral-500 dark:text-neutral-400'
const QUALIFIER_INK = 'font-semibold text-neutral-900 dark:text-white'

/** Small-caps label for a line inside an insight. */
export const ROW_LABEL = 'text-[10px] uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500'
const SEP = <span className="mx-1 text-neutral-300 dark:text-neutral-700">·</span>

/**
 * One insight as a collapsed finding row (THEME.md "Genetic findings",
 * HUD-367): a native <details> whose summary is the title, the verdict,
 * every mark that qualifies the verdict, the lead, and compact non-interactive
 * live-lab / tracked-action / metadata signals so high-signal rows stand out
 * at a glance. Opening it shows the body, the facts (with 1-click "+ Track
 * action"), technical detail, the citations, "Mark reviewed", and "Report a
 * problem".
 */
export function InsightRow({
  insight,
  highlighted,
  muted,
  technicalMode = false,
  domainLabel,
  trackedAction,
  onTrackAction,
  trackingPending = false,
  onCompleteAction,
  completingPending = false,
  actionNote,
  reviewed = false,
  onToggleReviewed,
}: {
  insight: Insight
  highlighted?: boolean
  muted?: boolean
  technicalMode?: boolean
  domainLabel?: string
  trackedAction?: TrackedHealthAction | null
  onTrackAction?: (insight: Insight) => void
  trackingPending?: boolean
  onCompleteAction?: (actionId: number) => void
  completingPending?: boolean
  actionNote?: string | null
  reviewed?: boolean
  onToggleReviewed?: (insight: Insight) => void
}) {
  const ref = useRef<HTMLDetailsElement>(null)
  const techRef = useRef<HTMLDetailsElement>(null)
  const location = useLocation()
  // A citation opens the variant page with the way back to this insight:
  // the same view, with this insight marked (THEME.md "Genetic findings").
  const citationState = backState(citationBackPath(location.pathname, location.search, insight.id), 'Insights')

  // Arriving from search or a back link: open the insight, bring its top
  // into view under the sticky header (`scroll-mt` on the row) and mark it.
  // Its top, not its middle: an opened insight can be taller than the
  // screen, and centring it put the title above the fold. Opened through
  // the DOM, not a controlled `open`, so the reader can still close it.
  useEffect(() => {
    if (highlighted && ref.current) {
      ref.current.open = true
      ref.current.scrollIntoView({ behavior: 'smooth', block: 'start' })
    }
  }, [highlighted])

  // Technical mode opens/closes the Technical detail disclosure imperatively
  // through its ref rather than a controlled `open` prop, so a reader can
  // still toggle an individual row manually.
  useEffect(() => {
    if (techRef.current) techRef.current.open = technicalMode
  }, [technicalMode])

  const liveLabs = insight.live_measurements ?? []
  const hasLiveLabs = liveLabs.length > 0
  // Sort flagged live labs ahead of in-range labs so the collapsed row never
  // hides an abnormal reading behind two normal ones.
  const orderedSummaryLabs = hasLiveLabs
    ? [...liveLabs].sort((a, b) => Number(Boolean(b.flag)) - Number(Boolean(a.flag)))
    : []
  const summaryLabs = orderedSummaryLabs.slice(0, 2)
  const extraSummaryLabs = Math.max(0, orderedSummaryLabs.length - 2)
  const livePaths = new Set(liveLabs.map((m) => m.path))
  const visibleDataRefs = (insight.data_refs ?? []).filter((r) => !livePaths.has(r.path))
  const hasFacts = !!insight.action || visibleDataRefs.length > 0 || hasLiveLabs || !!insight.what_would_change
  const caveat = insight.min_depth != null ? depthWarning(insight.min_depth) : null
  const qualifiers = rowQualifiers(insight.sources)

  const hasUntrackedAction = Boolean(insight.action && insight.action.trim()) && !trackedAction
  const metaLabels = [
    hasUntrackedAction && !domainLabel ? 'Action' : null,
    domainLabel || null,
    reviewed ? 'Reviewed ✓' : null,
  ].filter((x): x is string => Boolean(x))
  const showSummarySignals = summaryLabs.length > 0 || Boolean(trackedAction) || metaLabels.length > 0

  return (
    // The heading sits outside the <summary>: a summary is a button to
    // assistive tech, and a heading inside it is flattened away, which took
    // heading navigation off every insight. The visible title stays in the
    // summary, so it is still what you tap.
    <div>
    <h3 className="sr-only">{insight.title}</h3>
    <details
      ref={ref}
      data-insight-id={insight.id}
      data-early={muted ? 'true' : undefined}
      data-reviewed={reviewed ? 'true' : undefined}
      className={`group ${ROW_SCROLL_MT} ${highlighted ? 'ring-1 ring-inset ring-neutral-900 dark:ring-white' : ''}`}
    >
      <summary
        data-row="summary"
        className="list-none [&::-webkit-details-marker]:hidden cursor-pointer px-4 sm:px-5 py-4 hover:bg-neutral-50 dark:hover:bg-neutral-900/60 focus-visible:outline focus-visible:outline-1 focus-visible:outline-neutral-900 dark:focus-visible:outline-white grid grid-cols-[minmax(0,1fr)_auto] lg:grid-cols-[minmax(0,26rem)_minmax(0,1fr)_auto_auto] items-baseline gap-x-3 lg:gap-x-6 gap-y-0.5"
      >
        {/* Topic. */}
        <span data-row="title" className="col-start-1 row-start-1 text-[17px] leading-snug font-semibold text-neutral-900 dark:text-white min-w-0">
          {insight.title}
        </span>
        {/* The disclosure mark. */}
        <span aria-hidden="true" className="col-start-2 row-start-1 lg:col-start-4 justify-self-end text-neutral-400 dark:text-neutral-500 transition-transform group-open:rotate-90">▸</span>
        {/* The evidence, between the topic and the verdict it qualifies. */}
        <span className="col-span-2 row-start-2 lg:col-span-1 lg:col-start-3 lg:row-start-1 lg:justify-self-end flex flex-wrap items-baseline gap-x-1.5 gap-y-0.5">
          <TierBadge tier={insight.evidence_tier} rule={insight.tier_rule} variant="label" />
          {muted && (
            <>
              <span aria-hidden="true" className="text-neutral-300 dark:text-neutral-700">·</span>
              <span className={ROW_LABEL}>Early research</span>
            </>
          )}
          <span aria-hidden="true" className="text-neutral-300 dark:text-neutral-700">·</span>
          <span className={`text-[10px] uppercase tracking-[0.12em] ${CONFIDENCE_CLS[insight.confidence]}`}>
            {insight.confidence}
          </span>
        </span>
        {/* The verdict, weighted by confidence. */}
        {insight.verdict && (
          <p className={`col-span-2 row-start-3 lg:col-span-1 lg:col-start-2 lg:row-start-1 text-[15px] ${CONFIDENCE_CLS[insight.confidence]}`}>
            {insight.verdict}
          </p>
        )}
        {/* The qualifier slot: what limits the verdict, under it. */}
        {(caveat || qualifiers.length > 0) && (
          <div data-qualifier-slot className="col-span-2 row-start-4 lg:col-span-1 lg:col-start-2 lg:row-start-2 mt-0.5 space-y-0.5">
            {qualifiers.map((q, i) => (
              <p key={`${i}:${q}`} data-qualifier="call" className={QUALIFIER_CLS}>
                <span className={QUALIFIER_INK}>{q}</span>
              </p>
            ))}
            {caveat && (
              <p
                data-qualifier="depth"
                className={QUALIFIER_CLS}
                title={`Read depth over the cited calls: shallowest ${insight.min_depth}×, mean ${insight.mean_depth}×`}
              >
                shallowest call {insight.min_depth}×
                <span className={QUALIFIER_INK}> · {caveat}</span>
              </p>
            )}
          </div>
        )}
        {/* The lead, whole: it carries hedges the verdict doesn't. */}
        {insight.summary && (
          <p data-row="lead" className="col-span-2 row-start-5 lg:col-span-4 lg:col-start-1 lg:row-start-3 mt-1.5 prose-body text-[15px] text-neutral-700 dark:text-neutral-300">{insight.summary}</p>
        )}
        {/* Scannable live-lab pills, tracked-action badge, and quiet metadata on the collapsed row (non-interactive spans inside <summary>). */}
        {showSummarySignals && (
          <div
            data-row="signals"
            className="col-span-2 row-start-6 lg:col-span-4 lg:col-start-1 lg:row-start-4 mt-2 flex flex-wrap items-center gap-x-2 gap-y-1 text-[11px] tabular-nums"
          >
            {summaryLabs.map((m) => {
              const flagText = m.flag ? flagLabel(m.flag as Exclude<BloodFlag, null>) : null
              return (
                <span
                  key={m.marker}
                  data-summary-lab
                  className={`inline-flex items-baseline gap-1 px-2 py-0.5 rounded-full border ${
                    flagText
                      ? 'border-red-300 dark:border-red-800/80 bg-red-50/70 dark:bg-red-950/30 text-red-700 dark:text-red-300 font-medium'
                      : 'border-neutral-200 dark:border-neutral-800 bg-neutral-50 dark:bg-neutral-900/60 text-neutral-700 dark:text-neutral-300'
                  }`}
                >
                  <span>{m.marker}</span>
                  <span className="font-semibold">
                    {formatResultValue(m.value)}
                    {m.unit ? ` ${m.unit}` : ''}
                    {flagText ? ` · ${flagText}` : ''}
                  </span>
                </span>
              )
            })}
            {extraSummaryLabs > 0 && (
              <span className="text-[10px] text-neutral-500 dark:text-neutral-400">
                +{extraSummaryLabs} more
              </span>
            )}
            {trackedAction && (
              <span
                data-summary-tracked={trackedAction.status}
                className={`inline-flex items-baseline px-2 py-0.5 rounded-full border text-[10px] uppercase tracking-[0.12em] ${
                  trackedAction.status === 'done'
                    ? 'border-emerald-300 dark:border-emerald-800/80 text-emerald-700 dark:text-emerald-400 font-medium'
                    : 'border-neutral-900 dark:border-white text-neutral-900 dark:text-white font-semibold'
                }`}
              >
                {trackedAction.status === 'done'
                  ? 'Tracked · Done'
                  : trackedAction.status === 'snoozed'
                    ? 'Tracked · Snoozed'
                    : 'Tracked · Open'}
              </span>
            )}
            {metaLabels.length > 0 && (
              <span
                data-summary-meta
                className="text-[10px] uppercase tracking-[0.12em] text-neutral-500 dark:text-neutral-400"
              >
                {metaLabels.join(' · ')}
              </span>
            )}
          </div>
        )}
      </summary>

      <div data-row="detail" className="px-4 sm:px-5 pb-5">
        {/* The body under the lead; the technical detail one click away
            rather than in the first sentence. */}
        <div className="prose-body text-[15px] text-neutral-600 dark:text-neutral-400 whitespace-pre-line">
          {insight.body}
        </div>

        {hasFacts && (
          <FactList className="mt-4">
            {insight.action && (
              <Fact prose label="What you can do">
                <div>{insight.action}</div>
                {(trackedAction || onTrackAction) && (
                  <div className="mt-2 flex items-center gap-3 flex-wrap font-mono text-[11px]" data-action-controls>
                    {trackedAction ? (
                      <>
                        <Link
                          to="/actions"
                          className="inline-flex items-center min-h-8 text-[10px] uppercase tracking-[0.12em] font-semibold text-neutral-900 dark:text-white underline decoration-dotted underline-offset-2 hover:decoration-solid"
                        >
                          {trackedAction.status === 'done'
                            ? 'Completed on Actions →'
                            : trackedAction.status === 'snoozed'
                              ? 'Snoozed on Actions →'
                              : 'On your action list →'}
                        </Link>
                        {trackedAction.status === 'open' && onCompleteAction && (
                          <button
                            type="button"
                            disabled={completingPending}
                            onClick={() => onCompleteAction(trackedAction.id)}
                            className="inline-flex items-center min-h-8 px-2.5 py-1 rounded-full text-[10px] uppercase tracking-[0.12em] border border-neutral-300 dark:border-neutral-700 text-neutral-700 dark:text-neutral-200 hover:border-neutral-900 dark:hover:border-white transition-colors disabled:opacity-50"
                          >
                            {completingPending ? 'Saving…' : 'Mark done'}
                          </button>
                        )}
                      </>
                    ) : onTrackAction ? (
                      <button
                        type="button"
                        disabled={trackingPending}
                        onClick={() => onTrackAction(insight)}
                        data-track-action-btn
                        className="inline-flex items-center min-h-8 px-2.5 py-1 rounded-full text-[10px] uppercase tracking-[0.12em] font-medium border border-neutral-900 dark:border-white text-neutral-900 dark:text-white hover:bg-neutral-100 dark:hover:bg-neutral-900 transition-colors disabled:opacity-50"
                      >
                        {trackingPending ? 'Adding…' : '+ Track action'}
                      </button>
                    ) : null}
                    {actionNote && (
                      <span className="text-[11px] text-neutral-500 dark:text-neutral-400">{actionNote}</span>
                    )}
                  </div>
                )}
              </Fact>
            )}
            {/* Live lab measurements matched to this insight at read time,
                deep-linked directly to the biomarker's trend chart. */}
            {hasLiveLabs && (
              <Fact label="Latest labs">
                <span className="inline-flex flex-wrap items-baseline gap-y-1 tabular-nums" data-live-labs>
                  {liveLabs.map((m, i) => {
                    const flagText = m.flag ? flagLabel(m.flag as Exclude<BloodFlag, null>) : null
                    const valCls = flagText
                      ? 'font-semibold text-red-600 dark:text-red-400'
                      : 'font-semibold text-neutral-900 dark:text-white'
                    const dayText = m.date ? formatDay(m.date, LIVE_DATE_OPTS) : null
                    return (
                      <span key={m.marker}>
                        {i > 0 && SEP}
                        <Link
                          to={m.path}
                          className="underline decoration-dotted underline-offset-2 hover:decoration-solid hover:text-neutral-900 dark:hover:text-white"
                        >
                          <span>{m.marker}</span>{' '}
                          <span className={valCls}>
                            {formatResultValue(m.value)}
                            {m.unit ? ` ${m.unit}` : ''}
                            {flagText ? ` · ${flagText}` : ''}
                          </span>
                        </Link>
                        {dayText && (
                          <span className="ml-1 text-[11px] text-neutral-500 dark:text-neutral-400">
                            ({dayText}{m.newer_than_insight ? ' · updated' : ''})
                          </span>
                        )}
                      </span>
                    )
                  })}
                </span>
              </Fact>
            )}
            {/* The measured data the insight leans on — deep links, not
                citations: "your LDL is 4.1" should take one click to verify. */}
            {visibleDataRefs.length > 0 && (
              <Fact label="Your data">
                {visibleDataRefs.map((r, i) => (
                  <span key={r.path + r.label}>
                    {i > 0 && SEP}
                    <Link
                      to={r.path}
                      className="underline decoration-dotted underline-offset-2 hover:decoration-solid hover:text-neutral-900 dark:hover:text-white"
                    >
                      {r.label}
                    </Link>
                  </span>
                ))}
              </Fact>
            )}
            {insight.what_would_change && <Fact prose label="What would change this">{insight.what_would_change}</Fact>}
          </FactList>
        )}

        {insight.technical_detail && (
          <details ref={techRef} className="mt-3" data-tech-detail>
            <summary className={`cursor-pointer ${ROW_LABEL} hover:text-neutral-900 dark:hover:text-white`}>
              Technical detail
            </summary>
            <p className="prose-body mt-1.5 text-[13px] text-neutral-600 dark:text-neutral-400 whitespace-pre-line">
              {insight.technical_detail}
            </p>
          </details>
        )}

        {/* Filing information: where this came from. The depth figure is
            here when it carries no caveat; with one it is on the row. */}
        <div className="mt-4 pt-3 border-t border-neutral-100 dark:border-neutral-800">
          <p className="text-[11px] leading-relaxed tabular-nums text-neutral-500 dark:text-neutral-400 break-words">
            {insight.sources.map((s, i) => (
              <span key={`${s.rsid ?? ''}|${s.source}|${s.detail ?? ''}`}>
                {i > 0 && SEP}
                {s.rsid ? (
                  <Link
                    to={`/variant/${s.rsid}`}
                    state={citationState}
                    className="text-neutral-700 dark:text-neutral-300 underline decoration-dotted underline-offset-2 hover:decoration-solid hover:text-neutral-900 dark:hover:text-white"
                  >
                    {s.rsid}
                  </Link>
                ) : (
                  <span>{s.detail || 'aggregate'}</span>
                )}
                <span className="ml-1" title={s.tier ? `Evidence: ${TIER_LABEL[normalizeTier(s.tier)]} (${s.tier})` : undefined}>
                  ({s.source}
                  {s.tier ? `, ${TIER_LABEL[normalizeTier(s.tier)].toLowerCase()}` : ''})
                </span>
              </span>
            ))}
            {insight.min_depth != null && !caveat && (
              <span title={`Read depth over the cited calls: shallowest ${insight.min_depth}×, mean ${insight.mean_depth}×`}>
                {SEP}
                shallowest call {insight.min_depth}×
              </span>
            )}
          </p>
          <div className="mt-1 flex items-center gap-4 flex-wrap">
            {onToggleReviewed && (
              <button
                type="button"
                aria-pressed={reviewed}
                onClick={() => onToggleReviewed(insight)}
                data-review-toggle
                className="inline-flex items-center min-h-8 text-[10px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400 underline decoration-dotted underline-offset-2 hover:text-neutral-900 dark:hover:text-white hover:decoration-solid"
              >
                {reviewed ? 'Reviewed ✓ (unmark)' : 'Mark reviewed'}
              </button>
            )}
            <ReportProblem table="dna_insights" id={insight.id} label={`Insight: ${insight.title}`} className="inline-block" />
          </div>
        </div>
      </div>
    </details>
    </div>
  )
}
