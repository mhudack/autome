import { memo, useState } from 'react'
import { Link } from 'react-router-dom'
import {
  CORRELATION_PROSE_COLUMN_CLS,
  FindingMetadataStrip,
  formatSampleMeta,
  getFindingParagraphs,
  GroupBarVisual,
  isSafeInternalLink,
  ScatterVisual,
  shouldShowStatusBadge,
  splitParagraphs,
  statusBadgeLabel,
  toneTextClass,
} from '../dashboard/CorrelationsCard'
import {
  CATEGORY_LABELS,
  type CorrelationFinding,
} from '../../hooks/useCorrelations'
import type {
  FindingStateAction,
  UnifiedFinding,
} from '../../lib/unifiedFindings'

const METHOD_LABELS: Record<CorrelationFinding['method'], string> = {
  mann_whitney: 'Mann-Whitney U',
  spearman: 'Spearman rank',
  period_delta: 'Before vs. on regimen',
  gene_reconcile: 'Genotype × record',
}

function formatQ(q: number): string {
  return q < 0.001 ? 'q<0.001' : `q=${q.toFixed(3)}`
}

function FoldedCorrelationBlock({ finding }: { finding: CorrelationFinding }) {
  return (
    <div
      data-folded-correlation={finding.key}
      className="pt-3 border-t border-neutral-100 dark:border-neutral-900 space-y-2.5"
    >
      <div className="flex flex-col sm:flex-row sm:items-baseline sm:justify-between gap-1.5 sm:gap-4">
        <div className="min-w-0 flex-1 space-y-1">
          <div className="flex flex-wrap items-center gap-1.5 text-[10px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
            <span>{CATEGORY_LABELS[finding.category]}</span>
            <span className="text-neutral-300 dark:text-neutral-700">·</span>
            <span>{finding.lag_label}</span>
            {finding.freshness_label && (
              <>
                <span className="text-neutral-300 dark:text-neutral-700">·</span>
                <span>{finding.freshness_label}</span>
              </>
            )}
          </div>
          <p className="font-body normal-nums text-[14px] sm:text-[15px] font-medium leading-snug text-neutral-900 dark:text-white">
            {finding.headline}
          </p>
        </div>

        <div className="min-w-0 sm:shrink-0 sm:text-right tabular-nums flex flex-wrap sm:block items-baseline gap-x-2 gap-y-0.5">
          <div className={`text-xs sm:text-sm font-semibold ${toneTextClass(finding.tone)}`}>
            {finding.effect_label}
          </div>
          <div className="text-[10px] uppercase tracking-[0.12em] text-neutral-400 dark:text-neutral-500 sm:mt-0.5">
            {METHOD_LABELS[finding.method]} · {formatSampleMeta(finding)}
            {finding.p_adjusted !== null ? ` · ${formatQ(finding.p_adjusted)}` : ''}
          </div>
        </div>
      </div>

      <FindingMetadataStrip finding={finding} />

      {(finding.comparison || finding.caveat) && (
        <div className={`${CORRELATION_PROSE_COLUMN_CLS} space-y-3`}>
          {finding.comparison?.kind === 'groups' && (
            <div className="w-full pt-0.5">
              <GroupBarVisual comp={finding.comparison} tone={finding.tone} />
            </div>
          )}
          {finding.comparison?.kind === 'scatter' && (
            <div className="w-full pt-0.5">
              <ScatterVisual comp={finding.comparison} tone={finding.tone} />
            </div>
          )}

          {finding.caveat && (
            <p className="prose-body text-[13px] text-neutral-500 dark:text-neutral-400">
              {finding.caveat}
            </p>
          )}
        </div>
      )}
    </div>
  )
}

export interface UnifiedFindingCardProps {
  item: UnifiedFinding
  onAction: (
    kind: UnifiedFinding['kind'],
    key: string,
    action: FindingStateAction,
  ) => void
}

export const UnifiedFindingCard = memo(function UnifiedFindingCard({
  item,
  onAction,
}: UnifiedFindingCardProps) {
  const [showEvidence, setShowEvidence] = useState(false)

  if (item.kind === 'statistical') {
    const finding = item.correlation
    const badge = statusBadgeLabel(finding.status)
    const showBadge = shouldShowStatusBadge(badge, finding.freshness_label)
    const qualifiers = finding.qualifiers ?? []
    const paragraphs = getFindingParagraphs(finding)

    return (
      <article
        data-finding-kind="statistical"
        className="cv-auto py-6 first:pt-1 last:pb-1 space-y-3.5"
      >
        <div className="flex flex-col sm:flex-row sm:items-start sm:justify-between gap-2 sm:gap-4">
          <div className="min-w-0 flex-1 space-y-1.5">
            <div className="flex flex-wrap items-center gap-2 text-[10px] uppercase tracking-[0.14em]">
              <span className="text-neutral-400 dark:text-neutral-500">
                {CATEGORY_LABELS[finding.category]}
              </span>
              <span className="text-neutral-300 dark:text-neutral-700">·</span>
              <span className="text-neutral-500 dark:text-neutral-400">
                {finding.lag_label}
              </span>
              {finding.freshness_label && (
                <>
                  <span className="text-neutral-300 dark:text-neutral-700">·</span>
                  <span
                    className={
                      finding.status === 'reversed'
                        ? 'font-semibold text-red-600 dark:text-red-400'
                        : finding.status === 'new' || finding.status === 'strengthened'
                          ? 'font-semibold text-neutral-900 dark:text-white'
                          : 'text-neutral-500 dark:text-neutral-400'
                    }
                  >
                    {finding.freshness_label}
                  </span>
                </>
              )}
              {finding.pinned && (
                <>
                  <span className="text-neutral-300 dark:text-neutral-700">·</span>
                  <span className="font-semibold text-neutral-900 dark:text-white">
                    Pinned
                  </span>
                </>
              )}
              {finding.dismissed && (
                <>
                  <span className="text-neutral-300 dark:text-neutral-700">·</span>
                  <span className="text-neutral-400 dark:text-neutral-500">
                    Dismissed
                  </span>
                </>
              )}
              {showBadge && badge && (
                <>
                  <span className="text-neutral-300 dark:text-neutral-700">·</span>
                  <span
                    className={`font-semibold ${
                      finding.status === 'reversed'
                        ? 'text-red-600 dark:text-red-400'
                        : 'text-neutral-900 dark:text-white'
                    }`}
                  >
                    {badge}
                  </span>
                </>
              )}
              {qualifiers.map((q) => (
                <span key={q} className="text-neutral-500 dark:text-neutral-400">
                  · {q}
                </span>
              ))}
            </div>

            <h3 className="font-body normal-nums max-w-[68ch] text-[16px] sm:text-[17px] font-semibold leading-snug text-neutral-900 dark:text-white text-balance">
              {finding.headline}
            </h3>

            <FindingMetadataStrip finding={finding} />
          </div>

          <div className="min-w-0 sm:shrink-0 sm:text-right tabular-nums flex flex-wrap sm:block items-baseline gap-x-2 gap-y-0.5">
            <div className={`text-sm font-semibold ${toneTextClass(finding.tone)}`}>
              {finding.effect_label}
            </div>
            <div className="text-[10px] uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500 sm:mt-0.5">
              {finding.confidence}
            </div>
          </div>
        </div>

        {(paragraphs.length > 0 || finding.comparison || finding.caveat) && (
          <div className={`${CORRELATION_PROSE_COLUMN_CLS} space-y-3.5`}>
            {paragraphs.length > 0 && (
              <div className="space-y-3">
                {paragraphs.map((corrPara, idx) => (
                  <p
                    key={idx}
                    className="prose-body text-[15px] text-neutral-700 dark:text-neutral-300 text-pretty"
                  >
                    {corrPara}
                  </p>
                ))}
              </div>
            )}

            {finding.comparison?.kind === 'groups' && (
              <div className="w-full pt-0.5">
                <GroupBarVisual comp={finding.comparison} tone={finding.tone} />
              </div>
            )}
            {finding.comparison?.kind === 'scatter' && (
              <div className="w-full pt-0.5">
                <ScatterVisual comp={finding.comparison} tone={finding.tone} />
              </div>
            )}

            {finding.caveat && (
              <p className="prose-body text-[13px] text-neutral-500 dark:text-neutral-400">
                {finding.caveat}
              </p>
            )}
          </div>
        )}

        <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-1 pt-0.5">
          <div className="flex flex-wrap items-center gap-x-4 gap-y-1">
            {finding.links
              .filter((l) => isSafeInternalLink(l.path))
              .map((l) => (
                <Link
                  key={l.path}
                  to={l.path}
                  className="min-h-[44px] sm:min-h-0 inline-flex items-center text-[10px] uppercase tracking-[0.12em] text-neutral-500 dark:text-neutral-400 hover:text-neutral-900 dark:hover:text-white underline decoration-dotted underline-offset-4"
                >
                  {l.label}
                </Link>
              ))}
            <span className="text-[10px] uppercase tracking-[0.12em] text-neutral-400 dark:text-neutral-500 tabular-nums">
              {METHOD_LABELS[finding.method]} · {formatSampleMeta(finding)}
              {finding.p_adjusted !== null ? ` · ${formatQ(finding.p_adjusted)}` : ''}
              {finding.stability === 'consistent' ? ' · split-half consistent' : ''}
              {finding.stability === 'shifting' ? ' · split-half shifting' : ''}
            </span>
          </div>

          <div className="flex items-center gap-4 shrink-0">
            <button
              type="button"
              onClick={() =>
                onAction('statistical', finding.key, finding.pinned ? 'unpin' : 'pin')
              }
              className="min-h-[44px] sm:min-h-0 inline-flex items-center text-[10px] uppercase tracking-[0.12em] text-neutral-500 dark:text-neutral-400 hover:text-neutral-900 dark:hover:text-white"
            >
              {finding.pinned ? 'Unpin' : 'Pin'}
            </button>
            <button
              type="button"
              onClick={() =>
                onAction(
                  'statistical',
                  finding.key,
                  finding.dismissed ? 'undismiss' : 'dismiss',
                )
              }
              className="min-h-[44px] sm:min-h-0 inline-flex items-center text-[10px] uppercase tracking-[0.12em] text-neutral-500 dark:text-neutral-400 hover:text-neutral-900 dark:hover:text-white"
            >
              {finding.dismissed ? 'Restore' : 'Dismiss'}
            </button>
          </div>
        </div>
      </article>
    )
  }

  // Synthesized finding (optionally backed by folded live statistical correlations)
  const { insight, backedCorrelations } = item
  const bodyParagraphs = splitParagraphs(insight.body)

  // Merge safe data_refs with any extra safe links from folded correlations (deduped by path).
  const seenPaths = new Set<string>()
  const footerLinks: { key: string; label: string; path: string }[] = []
  for (const ref of insight.data_refs) {
    if (!isSafeInternalLink(ref.path) || seenPaths.has(ref.path)) continue
    seenPaths.add(ref.path)
    footerLinks.push(ref)
  }
  for (const corr of backedCorrelations) {
    for (const l of corr.links) {
      if (!isSafeInternalLink(l.path) || seenPaths.has(l.path)) continue
      seenPaths.add(l.path)
      footerLinks.push({ key: `${corr.key}:${l.path}`, label: l.label, path: l.path })
    }
  }

  return (
    <article
      data-finding-kind="synthesized"
      className="cv-auto py-6 first:pt-1 last:pb-1 space-y-3.5"
    >
      <div className="flex flex-col sm:flex-row sm:items-start sm:justify-between gap-2 sm:gap-4">
        <div className="min-w-0 flex-1 space-y-1.5">
          <div className="flex flex-wrap items-center gap-2 text-[10px] uppercase tracking-[0.14em]">
            <span className="text-neutral-400 dark:text-neutral-500">
              {item.domainLabel}
            </span>
            {backedCorrelations.length > 0 && (
              <>
                <span className="text-neutral-300 dark:text-neutral-700">·</span>
                <span className="text-neutral-500 dark:text-neutral-400">
                  {backedCorrelations.length === 1
                    ? CATEGORY_LABELS[backedCorrelations[0].category]
                    : `${backedCorrelations.length} statistical signals`}
                </span>
              </>
            )}
            {item.pinned && (
              <>
                <span className="text-neutral-300 dark:text-neutral-700">·</span>
                <span className="font-semibold text-neutral-900 dark:text-white">
                  Pinned
                </span>
              </>
            )}
            {item.dismissed && (
              <>
                <span className="text-neutral-300 dark:text-neutral-700">·</span>
                <span className="text-neutral-400 dark:text-neutral-500">
                  Dismissed
                </span>
              </>
            )}
          </div>

          <h3 className="font-body normal-nums max-w-[68ch] text-[16px] sm:text-[17px] font-semibold leading-snug text-neutral-900 dark:text-white text-balance">
            {insight.verdict}
          </h3>
        </div>

        <div className="shrink-0 sm:text-right tabular-nums">
          <span className="text-[10px] uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500">
            {insight.confidence}
          </span>
        </div>
      </div>

      {bodyParagraphs.length > 0 && (
        <div className="space-y-3">
          {bodyParagraphs.map((paragraph, i) => (
            <p
              key={i}
              className="prose-body text-[15px] text-neutral-700 dark:text-neutral-300 text-pretty"
            >
              {paragraph}
            </p>
          ))}
        </div>
      )}

      {backedCorrelations.length > 0 && (
        <div className="space-y-3">
          {backedCorrelations.map((corr) => (
            <FoldedCorrelationBlock key={corr.key} finding={corr} />
          ))}
        </div>
      )}

      {insight.action && (
        <div className="flex gap-3 rounded-xl border border-neutral-200 dark:border-neutral-800 p-3">
          <span className="text-[10px] uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500 shrink-0 pt-1">
            Do
          </span>
          <p className="prose-body text-[15px] text-neutral-900 dark:text-white">
            {insight.action}
          </p>
        </div>
      )}

      <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-1 pt-0.5">
        <div className="flex flex-wrap items-center gap-x-4 gap-y-1">
          {footerLinks.map((ref) => (
            <Link
              key={ref.key}
              to={ref.path}
              className="min-h-[44px] sm:min-h-0 inline-flex items-center text-[10px] uppercase tracking-[0.12em] text-neutral-500 dark:text-neutral-400 hover:text-neutral-900 dark:hover:text-white underline decoration-dotted underline-offset-4"
            >
              {ref.label}
            </Link>
          ))}
          {insight.evidence.length > 0 && (
            <button
              type="button"
              aria-expanded={showEvidence}
              onClick={() => setShowEvidence((v) => !v)}
              className="min-h-[44px] sm:min-h-0 inline-flex items-center text-[10px] uppercase tracking-[0.12em] text-neutral-500 dark:text-neutral-400 hover:text-neutral-900 dark:hover:text-white"
            >
              {showEvidence ? 'Hide figures' : 'Figures'}
            </button>
          )}
        </div>

        {item.stateKey && (
          <div className="flex items-center gap-4 shrink-0">
            <button
              type="button"
              onClick={() =>
                onAction('synthesized', item.stateKey!, item.pinned ? 'unpin' : 'pin')
              }
              className="min-h-[44px] sm:min-h-0 inline-flex items-center text-[10px] uppercase tracking-[0.12em] text-neutral-500 dark:text-neutral-400 hover:text-neutral-900 dark:hover:text-white"
            >
              {item.pinned ? 'Unpin' : 'Pin'}
            </button>
            <button
              type="button"
              onClick={() =>
                onAction(
                  'synthesized',
                  item.stateKey!,
                  item.dismissed ? 'undismiss' : 'dismiss',
                )
              }
              className="min-h-[44px] sm:min-h-0 inline-flex items-center text-[10px] uppercase tracking-[0.12em] text-neutral-500 dark:text-neutral-400 hover:text-neutral-900 dark:hover:text-white"
            >
              {item.dismissed ? 'Restore' : 'Dismiss'}
            </button>
          </div>
        )}
      </div>

      {/* The numbers it reasoned from. An insight that can't show its working
          shouldn't have survived generation — this is where you check. */}
      {showEvidence && insight.evidence.length > 0 && (
        <ul className="mt-2 space-y-2 border-l border-neutral-200 dark:border-neutral-800 pl-4">
          {insight.evidence.map((e, i) => (
            <li
              key={i}
              className="text-[11px] leading-6 text-neutral-500 dark:text-neutral-400"
            >
              <span className="uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500 mr-2">
                {e.domain.replace(/_/g, ' ')}
              </span>
              {e.detail}
            </li>
          ))}
        </ul>
      )}
    </article>
  )
})
