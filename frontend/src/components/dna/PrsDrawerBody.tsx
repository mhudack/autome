import type { PrsScore } from '../../types'
import { ordinalPct, titleCase } from '../../lib/dnaUi'
import {
  explainPrsTrait,
  formatPrsSource,
  WIDE_PRS_SPREAD_THRESHOLD,
  type PrsTraitCluster,
  type RelatedScoreEntry,
} from '../../lib/dnaPrsBrief'
import { DrawerHeaderBar } from './DnaDrawer'
import { tonePillCls } from './tonePill'

// ── 6. Polygenic Score Explainer Drawer Body ─────────────────────────────────

function formatPrsModelMeta(s: PrsScore): string {
  const nVars = s.n_used || s.n_resolved || s.n_score_variants || 0
  const study = s.publication?.first_author
    ? `${s.publication.first_author}${s.publication.year ? ` (${s.publication.year})` : ''}`
    : s.publication?.year
      ? `${s.publication.year}`
      : null
  return [
    s.pgs_id,
    formatPrsSource(s.source),
    nVars > 0 ? `${nVars.toLocaleString('en-US')} variants` : null,
    study,
  ]
    .filter(Boolean)
    .join(' · ')
}

export function PrsDrawerBody({
  score,
  siblings,
  relatedScores = [],
  cluster = null,
  onSelectScore,
  onClose,
}: {
  score: PrsScore
  siblings: PrsScore[]
  relatedScores?: RelatedScoreEntry[]
  cluster?: PrsTraitCluster | null
  onSelectScore?: (pgsId: string) => void
  onClose: () => void
}) {
  const exp = explainPrsTrait(score, siblings)
  const p = score.percentile != null ? Math.round(score.percentile) : null
  const barCls =
    exp.dirTone === 'pine'
      ? 'bg-emerald-700 dark:bg-emerald-400'
      : p != null && p >= 95
        ? 'bg-red-600 dark:bg-red-400'
        : p != null && p >= 85
          ? 'bg-amber-600 dark:bg-amber-400'
          : 'bg-neutral-900 dark:bg-white'

  const borderTone =
    exp.dirTone === 'amber'
      ? 'border-l-amber-500 dark:border-l-amber-400'
      : exp.dirTone === 'pine'
        ? 'border-l-emerald-700 dark:border-l-emerald-400'
        : 'border-l-neutral-400 dark:border-l-neutral-600'

  const showCatalogSub = exp.displayName.toLowerCase() !== (score.trait || '').toLowerCase()

  const allComparedPcts = [
    ...siblings
      .filter((s) => s.calibrated && s.percentile != null)
      .map((s) => Math.round(s.percentile!)),
    ...(cluster?.comparablePolarity
      ? relatedScores
          .filter((r) => r.score.calibrated && r.score.percentile != null)
          .map((r) => Math.round(r.score.percentile!))
      : []),
  ]
  const minPct = allComparedPcts.length >= 2 ? Math.min(...allComparedPcts) : null
  const maxPct = allComparedPcts.length >= 2 ? Math.max(...allComparedPcts) : null
  const spread = minPct != null && maxPct != null ? maxPct - minPct : 0
  const isWideSpread = spread >= WIDE_PRS_SPREAD_THRESHOLD

  return (
    <div className="space-y-5">
      <DrawerHeaderBar
        onClose={onClose}
        left={
          <>
            <span className="text-[10px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
              Polygenic score explained
            </span>
            <span className={tonePillCls(exp.dirTone)}>{exp.dirLabel}</span>
            {p != null && <span className={tonePillCls('neutral')}>{ordinalPct(p)} percentile</span>}
          </>
        }
      />

      <div>
        <h2 id="dna-drawer-heading" className="font-body text-2xl font-bold tracking-tight text-neutral-900 dark:text-white">
          {exp.displayName}
        </h2>
        {showCatalogSub && (
          <div className="mt-1 text-[10px] uppercase tracking-[0.12em] text-neutral-500 dark:text-neutral-400">
            PGS Catalog label: “{score.trait}”
          </div>
        )}
      </div>

      {p != null && (
        <div>
          <div className="relative h-2 rounded-full bg-neutral-100 dark:bg-neutral-900 border border-neutral-200 dark:border-neutral-800 overflow-hidden">
            <div className={`h-full rounded-full ${barCls}`} style={{ width: `${Math.min(100, Math.max(0, p))}%` }} />
            <div
              aria-hidden="true"
              className="absolute top-0 bottom-0 w-px bg-neutral-400 dark:bg-neutral-600"
              style={{ left: '50%' }}
            />
          </div>
          <div className="mt-1.5 flex justify-between text-[10px] uppercase tracking-[0.1em] text-neutral-400 dark:text-neutral-500">
            <span>0th (lowest)</span>
            <span>50th (average)</span>
            <span>100th (highest)</span>
          </div>
        </div>
      )}

      <div
        className={`rounded-xl border border-neutral-200 dark:border-neutral-800 border-l-[3px] ${borderTone} bg-neutral-50/70 dark:bg-neutral-950/70 px-4 py-3 text-[15px] prose-body text-neutral-900 dark:text-white`}
      >
        {exp.oneLiner}
      </div>

      {isWideSpread && minPct != null && maxPct != null && (
        <div
          data-prs-divergence-callout=""
          className="rounded-xl border border-amber-200 dark:border-amber-900/60 bg-amber-50/50 dark:bg-amber-950/20 p-4 space-y-1.5"
        >
          <div className="text-[10px] font-semibold uppercase tracking-[0.14em] text-amber-800 dark:text-amber-300">
            Wide spread across related models ({ordinalPct(minPct)}–{ordinalPct(maxPct)} percentile)
          </div>
          <p className="prose-body !max-w-none text-[14px] text-neutral-900 dark:text-white">
            {cluster?.comparablePolarity
              ? `Related polygenic scores in ${cluster.label}`
              : `Multiple polygenic models for “${score.trait}”`}{' '}
            span {spread} percentile points for your genome. Different phenotype definitions (for example, clinical diagnosis vs. self-reported symptoms), training cohorts, and polygenic methods produce real individual-level spread. Overlapping polygenic models cannot be averaged together — wide spread means high individual uncertainty, so rely on clinical context and real measurements over any single percentile.
          </p>
        </div>
      )}

      <div>
        <div className="text-[10px] font-semibold uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400 mb-1.5">
          What this actually measures
        </div>
        <p className="prose-body text-[15px] text-neutral-700 dark:text-neutral-300">{exp.whatItMeans}</p>
      </div>

      <div>
        <div className="text-[10px] font-semibold uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400 mb-1.5">
          What your {p != null ? `${ordinalPct(p)} percentile` : 'score'} means for you
        </div>
        <p className="prose-body text-[15px] text-neutral-700 dark:text-neutral-300">{exp.yourContext}</p>
      </div>

      <div className="rounded-xl border border-emerald-200 dark:border-emerald-900/60 bg-emerald-50/50 dark:bg-emerald-950/20 p-4">
        <div className="text-[10px] font-semibold uppercase tracking-[0.14em] text-emerald-800 dark:text-emerald-300 mb-1.5">
          What to do / keep in mind
        </div>
        <p className="prose-body text-[15px] text-neutral-900 dark:text-white">{exp.whatToDo}</p>
      </div>

      {siblings.length > 1 && (
        <div
          data-prs-siblings=""
          className="rounded-xl border border-neutral-200 dark:border-neutral-800 bg-neutral-50/60 dark:bg-neutral-950/60 overflow-hidden"
        >
          <div className="px-3.5 py-2.5 border-b border-neutral-200/80 dark:border-neutral-800 text-[10px] font-semibold uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
            All {siblings.length} PGS models for “{score.trait}”
          </div>
          <div className="divide-y divide-neutral-200/60 dark:divide-neutral-800">
            {siblings.map((sib) => {
              const isSelected = sib.pgs_id === score.pgs_id
              const inner = (
                <>
                  <div className="min-w-0 text-left">
                    <div className="flex items-center gap-1.5 flex-wrap">
                      <span className="font-body text-[13.5px] font-medium text-neutral-900 dark:text-white">
                        {titleCase(sib.trait)}
                      </span>
                      {isSelected && <span className={tonePillCls('neutral')}>Viewing</span>}
                    </div>
                    <div className="mt-0.5 text-[10px] uppercase tracking-[0.1em] tabular-nums text-neutral-500 dark:text-neutral-400">
                      {formatPrsModelMeta(sib)}
                    </div>
                  </div>
                  <span className="shrink-0 text-[13px] font-bold tabular-nums text-neutral-900 dark:text-white">
                    {sib.calibrated && sib.percentile != null ? ordinalPct(sib.percentile) : 'Uncalibrated'}
                  </span>
                </>
              )
              return onSelectScore && !isSelected ? (
                <button
                  key={sib.pgs_id}
                  type="button"
                  onClick={() => onSelectScore(sib.pgs_id)}
                  className="w-full px-3.5 py-2.5 flex items-baseline justify-between gap-3 hover:bg-neutral-100/80 dark:hover:bg-neutral-900/70 transition-colors"
                >
                  {inner}
                </button>
              ) : (
                <div
                  key={sib.pgs_id}
                  className="px-3.5 py-2.5 flex items-baseline justify-between gap-3"
                >
                  {inner}
                </div>
              )
            })}
          </div>
        </div>
      )}

      {relatedScores.length > 0 && (
        <div
          data-prs-related-cluster=""
          className="rounded-xl border border-neutral-200 dark:border-neutral-800 bg-neutral-50/60 dark:bg-neutral-950/60 overflow-hidden"
        >
          <div className="px-3.5 py-2.5 border-b border-neutral-200/80 dark:border-neutral-800 text-[10px] font-semibold uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
            Related scores in {cluster?.label ?? 'this domain'} ({relatedScores.length})
          </div>
          <div className="divide-y divide-neutral-200/60 dark:divide-neutral-800">
            {relatedScores.map((rel) => {
              const relSub =
                rel.displayName.toLowerCase() !== (rel.score.trait || '').toLowerCase()
                  ? ` · “${rel.score.trait}”`
                  : ''
              const inner = (
                <>
                  <div className="min-w-0 text-left">
                    <div className="font-body text-[13.5px] font-semibold text-neutral-900 dark:text-white">
                      {rel.displayName}
                    </div>
                    <div className="mt-0.5 text-[10px] uppercase tracking-[0.1em] tabular-nums text-neutral-500 dark:text-neutral-400">
                      {formatPrsModelMeta(rel.score)}
                      {relSub}
                    </div>
                  </div>
                  <div className="shrink-0 flex items-center gap-2">
                    <span className="text-[13px] font-bold tabular-nums text-neutral-900 dark:text-white">
                      {rel.score.calibrated && rel.score.percentile != null
                        ? ordinalPct(rel.score.percentile)
                        : 'Uncalibrated'}
                    </span>
                    {onSelectScore && (
                      <span aria-hidden="true" className="text-xs text-neutral-400 dark:text-neutral-500">
                        →
                      </span>
                    )}
                  </div>
                </>
              )
              return onSelectScore ? (
                <button
                  key={rel.groupKey}
                  type="button"
                  onClick={() => onSelectScore(rel.score.pgs_id)}
                  className="w-full px-3.5 py-2.5 flex items-baseline justify-between gap-3 hover:bg-neutral-100/80 dark:hover:bg-neutral-900/70 transition-colors"
                >
                  {inner}
                </button>
              ) : (
                <div
                  key={rel.groupKey}
                  className="px-3.5 py-2.5 flex items-baseline justify-between gap-3"
                >
                  {inner}
                </div>
              )
            })}
          </div>
        </div>
      )}

      <details className="pt-4 border-t border-neutral-100 dark:border-neutral-800">
        <summary className="cursor-pointer text-[10px] font-semibold uppercase tracking-[0.14em] text-neutral-600 dark:text-neutral-400">
          Score methodology &amp; study details
        </summary>
        <div className="mt-3 space-y-1.5 text-xs text-neutral-600 dark:text-neutral-400">
          <div>
            <strong className="text-neutral-900 dark:text-white">PGS Catalog ID:</strong> {score.pgs_id}
            {score.source ? ` · ${formatPrsSource(score.source)}` : ''}
            {score.method_name ? ` · ${score.method_name}` : ''}
          </div>
          {score.n_gwas && (
            <div>
              <strong className="text-neutral-900 dark:text-white">Training study size:</strong>{' '}
              {score.n_gwas.toLocaleString('en-US')} participants ({score.training_ancestry || 'matched'})
            </div>
          )}
          {score.n_used && (
            <div>
              <strong className="text-neutral-900 dark:text-white">Variants scored:</strong>{' '}
              {score.n_used.toLocaleString('en-US')} ({Math.round((score.coverage || 1) * 100)}% coverage)
            </div>
          )}
          {score.publication?.title && (
            <div>
              <strong className="text-neutral-900 dark:text-white">Publication:</strong>{' '}
              {score.publication.first_author ? `${score.publication.first_author}` : ''}
              {score.publication.year ? ` (${score.publication.year})` : ''}
              {score.publication.first_author || score.publication.year ? ' — ' : ''}
              {score.publication.title}
              {score.publication.journal ? ` (${score.publication.journal})` : ''}
            </div>
          )}
          {score.tail_flag && (
            <div>
              <strong className="text-neutral-900 dark:text-white">Note:</strong> {score.tail_flag}
            </div>
          )}
        </div>
      </details>
    </div>
  )
}
