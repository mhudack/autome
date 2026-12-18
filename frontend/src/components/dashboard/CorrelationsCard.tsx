import { useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { togglePillCls } from '../common/controls'
import { useMeasuredWidth } from '../charts/calmPanelKit'
import { labAxis } from '../charts/labAxis'
import {
  CATEGORY_SHORT_LABELS,
  useCorrelations,
  useRefreshCorrelations,
  useUpdateCorrelationState,
  type CorrelationCategory,
  type CorrelationFinding,
  type CorrelationTone,
  type GroupComparison,
  type ScatterComparison,
} from '../../hooks/useCorrelations'
import {
  clipTrendLine,
  formatSampleMeta,
  getFindingParagraphs,
  getTechnicalLabel,
  isSafeInternalLink,
  rangeStatusTextClass,
  shouldShowStatusBadge,
  splitParagraphs,
  statusBadgeLabel,
  toneTextClass,
} from '../../lib/correlations'

export {
  formatSampleMeta,
  getFindingParagraphs,
  getTechnicalLabel,
  isSafeInternalLink,
  rangeStatusTextClass,
  shouldShowStatusBadge,
  splitParagraphs,
  statusBadgeLabel,
  toneTextClass,
}

function fmtAxisNum(v: number): string {
  if (!Number.isFinite(v)) return ''
  if (Math.abs(v) >= 100 || Number.isInteger(v)) return String(Math.round(v))
  return v.toFixed(1).replace(/\.0$/, '')
}

/** Subtle secondary metadata strip for technical genotype/diplotype, range context, and merged products. */
export function FindingMetadataStrip({ finding }: { finding: CorrelationFinding }) {
  const techLabel = getTechnicalLabel(finding)
  const rangeLabel = finding.range_label?.trim() || null
  const merged = (finding.merged_products ?? []).map((p) => p.trim()).filter(Boolean)

  if (!techLabel && !rangeLabel && merged.length === 0) return null

  return (
    <div className="flex flex-wrap items-center gap-x-2.5 gap-y-1.5 pt-0.5 text-[11px] font-mono tabular-nums">
      {techLabel && (
        <span className="inline-flex items-center px-2 py-0.5 rounded-md border border-neutral-200 dark:border-neutral-800 text-neutral-600 dark:text-neutral-300">
          {techLabel}
        </span>
      )}
      {rangeLabel && (
        <span
          className={`inline-flex items-center px-2 py-0.5 rounded-md border border-neutral-200 dark:border-neutral-800 ${rangeStatusTextClass(
            finding.range_status,
            finding.tone,
          )}`}
        >
          {rangeLabel}
        </span>
      )}
      {merged.length > 0 && (
        <span className="text-neutral-500 dark:text-neutral-400">
          Includes {merged.join(', ')}
        </span>
      )}
    </div>
  )
}

/**
 * Shared text + embedded chart column class matching `.prose-body text-[15px]`.
 * CSS `ch` evaluates against the element's own font-family, font-size, and
 * font-variant-numeric — carrying `font-body text-[15px] normal-nums` ensures
 * `max-w-[68ch]` computes to the exact same pixel width as `.prose-body`
 * paragraphs rather than widening to 16px Geist Mono `68ch`.
 */
export const CORRELATION_PROSE_COLUMN_CLS =
  'w-full max-w-[68ch] font-body text-[15px] normal-nums'

/** Comparison bar chart comparing two group medians with an honest scale and baseline reference. */
export function GroupBarVisual({
  comp,
  tone,
  compact = false,
}: {
  comp: GroupComparison
  tone: CorrelationTone
  compact?: boolean
}) {
  const signed = comp.group_a_value < 0 || comp.group_b_value < 0
  const barBCls =
    tone === 'good'
      ? 'bg-green-600 dark:bg-green-400'
      : tone === 'bad'
        ? 'bg-red-600 dark:bg-red-400'
        : 'bg-neutral-900 dark:bg-white'

  const unitSuffix = comp.unit ? ` ${comp.unit}` : ''

  // Unsigned metrics use an honest zero-based round ceiling; signed metrics use symmetric [-max, +max].
  const unsignedAxis = !signed
    ? labAxis([0, comp.group_a_value, comp.group_b_value], [], 4)
    : null
  const axisMax = signed
    ? Math.max(Math.abs(comp.group_a_value), Math.abs(comp.group_b_value), 0.001)
    : Math.max(unsignedAxis?.domain[1] ?? 1, comp.group_a_value, comp.group_b_value, 0.001)

  const scaleTicks = signed
    ? [-axisMax, 0, axisMax]
    : (unsignedAxis?.ticks ?? [0, axisMax / 2, axisMax])

  const pctForUnsigned = (val: number) =>
    Math.max(2, Math.min(100, (Math.max(0, val) / axisMax) * 100))

  const baselinePct = !signed ? pctForUnsigned(comp.group_a_value) : null

  const renderBar = (val: number, colorCls: string, showBaselineRule: boolean) => {
    const barH = compact ? 'h-2' : 'h-2.5 sm:h-3'
    if (!signed) {
      const pct = pctForUnsigned(val)
      return (
        <div
          className={`relative w-full ${barH} rounded-full bg-neutral-100 dark:bg-neutral-900 overflow-hidden`}
        >
          <div
            className={`h-full rounded-full ${colorCls}`}
            style={{ width: `${pct.toFixed(2)}%` }}
          />
          {showBaselineRule && baselinePct !== null && (
            <div
              aria-hidden="true"
              className="absolute top-0 bottom-0 w-px bg-neutral-500/70 dark:bg-neutral-400/70"
              style={{ left: `${baselinePct.toFixed(2)}%` }}
            />
          )}
        </div>
      )
    }
    const halfPct = Math.max(2, Math.min(50, (Math.abs(val) / axisMax) * 50))
    const leftPct = val >= 0 ? 50 : 50 - halfPct
    return (
      <div
        className={`relative w-full ${barH} rounded-full bg-neutral-100 dark:bg-neutral-900 overflow-hidden`}
      >
        <div className="absolute left-1/2 top-0 bottom-0 w-px bg-neutral-300 dark:bg-neutral-700" />
        <div
          className={`absolute top-0 bottom-0 rounded-full ${colorCls}`}
          style={{ left: `${leftPct.toFixed(2)}%`, width: `${halfPct.toFixed(2)}%` }}
        />
      </div>
    )
  }

  return (
    <div
      data-chart="groups"
      role="figure"
      aria-label={`${comp.group_a_label} versus ${comp.group_b_label} comparison`}
      className={`w-full rounded-xl border border-neutral-200/80 dark:border-neutral-800 ${
        compact ? 'p-3 space-y-2.5' : 'p-3.5 sm:p-4 space-y-3'
      } font-mono tabular-nums`}
    >
      <div className="space-y-1.5">
        <div className="flex items-baseline justify-between gap-3 text-xs">
          <span className="text-neutral-600 dark:text-neutral-400">
            {comp.group_a_label}
            {comp.group_a_n > 1 ? (
              <span className="ml-1.5 text-[10px] text-neutral-400 dark:text-neutral-500">
                (n={comp.group_a_n})
              </span>
            ) : null}
          </span>
          <span className="shrink-0 font-medium text-neutral-700 dark:text-neutral-300">
            {comp.group_a_value}
            {unitSuffix}
          </span>
        </div>
        {renderBar(comp.group_a_value, 'bg-neutral-400 dark:bg-neutral-500', false)}
      </div>

      <div className="space-y-1.5">
        <div className="flex items-baseline justify-between gap-3 text-xs">
          <span className="font-medium text-neutral-900 dark:text-white">
            {comp.group_b_label}
            {comp.group_b_n > 1 ? (
              <span className="ml-1.5 text-[10px] font-normal text-neutral-400 dark:text-neutral-500">
                (n={comp.group_b_n})
              </span>
            ) : null}
          </span>
          <span className={`shrink-0 font-semibold ${toneTextClass(tone)}`}>
            {comp.group_b_value}
            {unitSuffix}
          </span>
        </div>
        {renderBar(comp.group_b_value, barBCls, true)}
      </div>

      <div className="flex items-center justify-between pt-0.5 border-t border-neutral-100 dark:border-neutral-900 text-[10px] text-neutral-400 dark:text-neutral-500">
        {scaleTicks.map((tick, idx) => (
          <span key={`${tick}-${idx}`}>
            {fmtAxisNum(tick)}
            {idx === scaleTicks.length - 1 ? unitSuffix : ''}
          </span>
        ))}
      </div>
    </div>
  )
}

/** 1:1 pixel responsive scatter plot for Spearman correlations (Recharts-free). */
export function ScatterVisual({
  comp,
  tone,
  compact = false,
}: {
  comp: ScatterComparison
  tone: CorrelationTone
  compact?: boolean
}) {
  const containerRef = useRef<HTMLDivElement | null>(null)
  const measuredW = useMeasuredWidth(containerRef, compact ? 520 : 640)
  const [hoverIdx, setHoverIdx] = useState<number | null>(null)

  const pts = comp.points
  if (!pts || pts.length < 4) return null

  const xs = pts.map((p) => p.x)
  const ys = pts.map((p) => p.y)

  const xAxis = labAxis(xs, [], measuredW < 420 ? 3 : measuredW < 720 ? 4 : 5)
  const yAxis = labAxis(ys, [], compact ? 3 : 4)
  const [xMin, xMax] = xAxis.domain
  const [yMin, yMax] = yAxis.domain
  const spanX = xMax - xMin || 1
  const spanY = yMax - yMin || 1

  const W = Math.max(240, measuredW)
  const H = compact ? 136 : W < 480 ? 156 : 196
  const maxYChars = Math.max(...yAxis.ticks.map((t) => fmtAxisNum(t).length), 2)
  const padL = Math.max(36, Math.round(maxYChars * 6.5) + 12)
  const padR = 14
  const padT = 10
  const padB = 22
  const plotW = Math.max(1, W - padL - padR)
  const plotH = Math.max(1, H - padT - padB)

  const mapX = (x: number) => padL + ((x - xMin) / spanX) * plotW
  const mapY = (y: number) => padT + plotH - ((y - yMin) / spanY) * plotH

  const meanX = xs.reduce((a, b) => a + b, 0) / xs.length
  const meanY = ys.reduce((a, b) => a + b, 0) / ys.length
  const num = pts.reduce((s, p) => s + (p.x - meanX) * (p.y - meanY), 0)
  const den = pts.reduce((s, p) => s + (p.x - meanX) ** 2, 0) || 1
  const slope = num / den
  const intercept = meanY - slope * meanX
  const trend = clipTrendLine(slope, intercept, xMin, xMax, yMin, yMax)

  const lineColor =
    tone === 'good'
      ? 'stroke-green-600 dark:stroke-green-400'
      : tone === 'bad'
        ? 'stroke-red-600 dark:stroke-red-400'
        : 'stroke-neutral-700 dark:stroke-neutral-300'

  const hovered = hoverIdx !== null ? pts[hoverIdx] : null
  const rText = `r = ${comp.r > 0 ? `+${comp.r.toFixed(2)}` : comp.r.toFixed(2)}`
  const dotR = W < 480 ? 2.8 : 3.4

  const handlePointer = (clientX: number, clientY: number, rect: DOMRect) => {
    if (rect.width <= 0 || rect.height <= 0) return
    const px = ((clientX - rect.left) / rect.width) * W
    const py = ((clientY - rect.top) / rect.height) * H
    let bestIdx: number | null = null
    let bestDist = 24 * 24
    for (let i = 0; i < pts.length; i++) {
      const dx = mapX(pts[i].x) - px
      const dy = mapY(pts[i].y) - py
      const d2 = dx * dx + dy * dy
      if (d2 < bestDist) {
        bestDist = d2
        bestIdx = i
      }
    }
    setHoverIdx(bestIdx)
  }

  return (
    <div
      data-chart="scatter"
      className={`w-full rounded-xl border border-neutral-200/80 dark:border-neutral-800 ${
        compact ? 'p-3 space-y-2' : 'p-3.5 sm:p-4 space-y-2'
      } font-mono tabular-nums`}
    >
      {/* Band header: axis title left, hover readout or quartile medians + r right */}
      <div className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1 text-[10px] uppercase tracking-[0.12em] tabular-nums">
        <span className="font-semibold text-neutral-500 dark:text-neutral-400">
          {comp.y_label}
          {comp.y_unit ? ` (${comp.y_unit})` : ''} vs. {comp.x_label}
          {comp.x_unit ? ` (${comp.x_unit})` : ''}
        </span>
        <span className="text-neutral-500 dark:text-neutral-400">
          {hovered ? (
            <span className="text-neutral-900 dark:text-white font-medium normal-case tracking-normal">
              {hovered.date}: {fmtAxisNum(hovered.x)}
              {comp.x_unit ? ` ${comp.x_unit}` : ''} → {fmtAxisNum(hovered.y)}
              {comp.y_unit ? ` ${comp.y_unit}` : ''}
            </span>
          ) : (
            <>
              {comp.low_q_value != null && comp.high_q_value != null && (
                <span>
                  {comp.low_q_label ?? 'Low'}: {fmtAxisNum(comp.low_q_value)}
                  {comp.y_unit ? ` ${comp.y_unit}` : ''} · {comp.high_q_label ?? 'High'}:{' '}
                  {fmtAxisNum(comp.high_q_value)}
                  {comp.y_unit ? ` ${comp.y_unit}` : ''}
                  {' · '}
                </span>
              )}
              <span className="font-semibold text-neutral-700 dark:text-neutral-300">{rText}</span>
            </>
          )}
        </span>
      </div>

      <div ref={containerRef} className="w-full min-w-0">
        <svg
          width={W}
          height={H}
          viewBox={`0 0 ${W} ${H}`}
          className="block w-full select-none"
          role="img"
          aria-label={`${comp.x_label} vs ${comp.y_label} scatter plot`}
          onMouseMove={(e) => handlePointer(e.clientX, e.clientY, e.currentTarget.getBoundingClientRect())}
          onMouseLeave={() => setHoverIdx(null)}
          onTouchMove={(e) => {
            const t = e.touches[0]
            if (t) handlePointer(t.clientX, t.clientY, e.currentTarget.getBoundingClientRect())
          }}
          onTouchEnd={() => setHoverIdx(null)}
        >
          {/* Subtle horizontal guide lines + Y-axis ticks */}
          {yAxis.ticks.map((tick) => {
            const y = mapY(tick)
            return (
              <g key={`y-${tick}`}>
                <line
                  x1={padL}
                  y1={y}
                  x2={W - padR}
                  y2={y}
                  className="stroke-neutral-100 dark:stroke-neutral-900"
                  strokeWidth={1}
                />
                <text
                  x={padL - 8}
                  y={y}
                  dy="0.32em"
                  textAnchor="end"
                  fontSize={10}
                  className="fill-neutral-400 dark:fill-neutral-500"
                >
                  {fmtAxisNum(tick)}
                </text>
              </g>
            )
          })}

          {/* Baseline axes */}
          <line
            x1={padL}
            y1={padT + plotH}
            x2={W - padR}
            y2={padT + plotH}
            className="stroke-neutral-200 dark:stroke-neutral-800"
            strokeWidth={1}
          />
          <line
            x1={padL}
            y1={padT}
            x2={padL}
            y2={padT + plotH}
            className="stroke-neutral-200 dark:stroke-neutral-800"
            strokeWidth={1}
          />

          {/* X-axis ticks */}
          {xAxis.ticks.map((tick, idx) => {
            const x = mapX(tick)
            const isLast = idx === xAxis.ticks.length - 1
            const anchor =
              x - padL < 18 ? 'start' : W - padR - x < 24 ? 'end' : 'middle'
            return (
              <text
                key={`x-${tick}`}
                x={x}
                y={H - 4}
                textAnchor={anchor}
                fontSize={10}
                className="fill-neutral-400 dark:fill-neutral-500"
              >
                {fmtAxisNum(tick)}
                {isLast && comp.x_unit ? ` ${comp.x_unit}` : ''}
              </text>
            )
          })}

          {/* OLS trend line */}
          {trend && (
            <line
              x1={mapX(trend.x1)}
              y1={mapY(trend.y1)}
              x2={mapX(trend.x2)}
              y2={mapY(trend.y2)}
              className={lineColor}
              strokeWidth={1.75}
              strokeDasharray="4 3"
            />
          )}

          {/* Data points */}
          {pts.map((p, idx) => {
            const isHovered = hoverIdx === idx
            return (
              <circle
                key={`${p.date}-${idx}`}
                cx={mapX(p.x)}
                cy={mapY(p.y)}
                r={isHovered ? dotR + 1.4 : dotR}
                className={
                  isHovered
                    ? 'fill-neutral-900 dark:fill-white stroke-white dark:stroke-black'
                    : 'fill-neutral-700/65 dark:fill-neutral-300/70'
                }
                strokeWidth={isHovered ? 1.5 : 0}
              >
                <title>{`${p.date}: ${p.x} ${comp.x_unit} → ${p.y} ${comp.y_unit}`}</title>
              </circle>
            )
          })}
        </svg>
      </div>
    </div>
  )
}

export function CorrelationsCard() {
  const { data, isLoading } = useCorrelations(180, false)
  const refresh = useRefreshCorrelations(180, false)
  const updateState = useUpdateCorrelationState()
  const [filter, setFilter] = useState<'all' | CorrelationCategory>('all')
  const [expandedKey, setExpandedKey] = useState<string | null>(null)

  if (isLoading) return null
  if (!data || !Array.isArray(data.findings) || data.findings.length === 0) return null

  const activeCategories = (['fast_moving', 'labs_longitudinal', 'genetics_clinical'] as const).filter(
    (c) => (data.summary.by_category[c] ?? 0) > 0,
  )
  // Fall back to 'all' if the last finding in a filtered category was just dismissed
  const effectiveFilter =
    filter !== 'all' && activeCategories.includes(filter) ? filter : 'all'
  const visible =
    effectiveFilter === 'all'
      ? data.findings
      : data.findings.filter((f) => f.category === effectiveFilter)
  // Backend returns findings pre-ranked highest-to-lowest importance with diversity-aware top 4.
  const shown = visible.slice(0, 4)

  return (
    <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 px-3 py-3.5 sm:p-5">
      <div className="flex items-center justify-between gap-2 mb-3">
        <div className="flex items-center gap-2.5 min-w-0">
          <Link
            to="/insights?view=statistical#findings"
            className="min-h-[44px] sm:min-h-0 inline-flex items-center text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white hover:opacity-60 transition-opacity"
          >
            Correlations
          </Link>
          {data.summary.new_count > 0 && (
            <span className="text-[10px] uppercase tracking-[0.14em] px-1.5 py-0.5 rounded border border-neutral-300 dark:border-neutral-700 text-neutral-700 dark:text-neutral-300 tabular-nums">
              {data.summary.new_count} new
            </span>
          )}
        </div>
        <div className="flex items-center gap-3 shrink-0">
          <button
            type="button"
            onClick={() => refresh.mutate()}
            disabled={refresh.isPending}
            className="min-h-[44px] sm:min-h-0 inline-flex items-center text-[10px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400 hover:text-neutral-900 dark:hover:text-white disabled:opacity-40 transition-colors"
            title="Recompute correlations from latest data"
          >
            {refresh.isPending ? 'Updating…' : 'Refresh'}
          </button>
          <Link
            to="/insights?view=statistical#findings"
            className="min-h-[44px] sm:min-h-0 inline-flex items-center text-[10px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400 hover:text-neutral-900 dark:hover:text-white transition-colors"
          >
            All ({data.summary.total}) →
          </Link>
        </div>
      </div>

      {activeCategories.length > 1 && (
        <div className="flex flex-nowrap overflow-x-auto no-scrollbar items-center gap-1.5 mb-3.5">
          <button
            type="button"
            onClick={() => setFilter('all')}
            className={`${togglePillCls(effectiveFilter === 'all')} min-h-[44px] sm:min-h-0`}
          >
            All
          </button>
          {activeCategories.map((cat) => (
            <button
              key={cat}
              type="button"
              onClick={() => setFilter(cat)}
              className={`${togglePillCls(effectiveFilter === cat)} min-h-[44px] sm:min-h-0`}
            >
              {CATEGORY_SHORT_LABELS[cat]}
            </button>
          ))}
        </div>
      )}

      <div className="divide-y divide-neutral-200/80 dark:divide-neutral-800/80">
        {shown.map((f) => {
          const expanded = expandedKey === f.key
          const badge = statusBadgeLabel(f.status)
          const showBadge = shouldShowStatusBadge(badge, f.freshness_label)
          const qualifiers = f.qualifiers ?? []
          const paragraphs = getFindingParagraphs(f)
          const rangeLabel = f.range_label?.trim() || null
          return (
            <div key={f.key} className="py-3.5 first:pt-0.5 last:pb-0.5">
              <button
                type="button"
                onClick={() => setExpandedKey(expanded ? null : f.key)}
                className="w-full text-left group min-h-[44px]"
                aria-expanded={expanded}
              >
                <div className="flex flex-col sm:flex-row sm:items-start sm:justify-between gap-1.5 sm:gap-4">
                  <div className="min-w-0 flex-1 space-y-1.5">
                    <div className="flex items-center gap-x-2 gap-y-0.5 flex-wrap text-[10px] uppercase tracking-[0.14em]">
                      <span className="text-neutral-400 dark:text-neutral-500">
                        {CATEGORY_SHORT_LABELS[f.category]}
                      </span>
                      {f.freshness_label && (
                        <>
                          <span className="text-neutral-300 dark:text-neutral-700">·</span>
                          <span
                            className={
                              f.status === 'reversed'
                                ? 'font-semibold text-red-600 dark:text-red-400'
                                : f.status === 'new' || f.status === 'strengthened'
                                  ? 'font-semibold text-neutral-900 dark:text-white'
                                  : 'text-neutral-500 dark:text-neutral-400'
                            }
                          >
                            {f.freshness_label}
                          </span>
                        </>
                      )}
                      {f.pinned && (
                        <>
                          <span className="text-neutral-300 dark:text-neutral-700">·</span>
                          <span className="text-neutral-700 dark:text-neutral-300 font-semibold">
                            Pinned
                          </span>
                        </>
                      )}
                      {showBadge && badge && (
                        <>
                          <span className="text-neutral-300 dark:text-neutral-700">·</span>
                          <span
                            className={`font-semibold ${
                              f.status === 'reversed'
                                ? 'text-red-600 dark:text-red-400'
                                : 'text-neutral-900 dark:text-white'
                            }`}
                          >
                            {badge}
                          </span>
                        </>
                      )}
                      {qualifiers.map((q) => (
                        <span
                          key={q}
                          className="text-neutral-500 dark:text-neutral-400"
                        >
                          · {q}
                        </span>
                      ))}
                    </div>

                    <p className="font-body normal-nums text-[15px] sm:text-[16px] font-semibold leading-snug text-neutral-900 dark:text-white group-hover:opacity-75 transition-opacity">
                      {f.headline}
                    </p>

                    {!expanded && rangeLabel && (
                      <div className="flex flex-wrap items-center gap-1.5 pt-0.5">
                        <span
                          className={`inline-flex items-center px-2 py-0.5 rounded-md border border-neutral-200 dark:border-neutral-800 text-[10px] font-mono tabular-nums ${rangeStatusTextClass(
                            f.range_status,
                            f.tone,
                          )}`}
                        >
                          {rangeLabel}
                        </span>
                      </div>
                    )}

                    {!expanded && f.summary && (
                      <p className="prose-body text-[15px] text-neutral-600 dark:text-neutral-300 line-clamp-2 text-pretty">
                        {f.summary}
                      </p>
                    )}
                  </div>

                  <div className="shrink-0 sm:text-right tabular-nums flex sm:block items-baseline gap-2 pt-0.5">
                    <div className={`text-xs sm:text-[13px] font-semibold ${toneTextClass(f.tone)}`}>
                      {f.effect_label}
                    </div>
                    <div className="text-[10px] uppercase tracking-[0.12em] text-neutral-400 dark:text-neutral-500 sm:mt-0.5">
                      {formatSampleMeta(f)} · {f.confidence}
                    </div>
                  </div>
                </div>
              </button>

              {expanded && (
                <div className="mt-3 pt-3 border-t border-neutral-100 dark:border-neutral-900 space-y-3">
                  <FindingMetadataStrip finding={f} />

                  {(paragraphs.length > 0 || f.comparison || f.caveat) && (
                    <div className={`${CORRELATION_PROSE_COLUMN_CLS} space-y-3`}>
                      {paragraphs.length > 0 && (
                        <div className="space-y-2.5">
                          {paragraphs.map((cardPara, idx) => (
                            <p
                              key={idx}
                              className="prose-body text-[15px] text-neutral-700 dark:text-neutral-300 text-pretty"
                            >
                              {cardPara}
                            </p>
                          ))}
                        </div>
                      )}

                      {f.comparison?.kind === 'groups' && (
                        <GroupBarVisual comp={f.comparison} tone={f.tone} compact />
                      )}
                      {f.comparison?.kind === 'scatter' && (
                        <ScatterVisual comp={f.comparison} tone={f.tone} compact />
                      )}

                      {f.caveat && (
                        <p className="prose-body text-[13px] text-neutral-500 dark:text-neutral-400">
                          {f.caveat}
                        </p>
                      )}
                    </div>
                  )}

                  <div className="flex flex-wrap items-center justify-between gap-2 pt-1">
                    <div className="flex flex-wrap items-center gap-3">
                      <Link
                        to={`/insights?category=${f.category}#findings`}
                        className="min-h-[44px] sm:min-h-0 inline-flex items-center text-[10px] uppercase tracking-[0.12em] text-neutral-700 dark:text-neutral-300 hover:text-neutral-900 dark:hover:text-white underline decoration-dotted underline-offset-4"
                      >
                        View in Findings →
                      </Link>
                      {f.links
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
                    </div>
                    <div className="flex items-center gap-3">
                      <button
                        type="button"
                        onClick={() =>
                          updateState.mutate({
                            key: f.key,
                            action: f.pinned ? 'unpin' : 'pin',
                          })
                        }
                        className="min-h-[44px] sm:min-h-0 inline-flex items-center text-[10px] uppercase tracking-[0.12em] text-neutral-500 dark:text-neutral-400 hover:text-neutral-900 dark:hover:text-white"
                      >
                        {f.pinned ? 'Unpin' : 'Pin'}
                      </button>
                      <button
                        type="button"
                        onClick={() =>
                          updateState.mutate({
                            key: f.key,
                            action: 'dismiss',
                          })
                        }
                        className="min-h-[44px] sm:min-h-0 inline-flex items-center text-[10px] uppercase tracking-[0.12em] text-neutral-500 dark:text-neutral-400 hover:text-neutral-900 dark:hover:text-white"
                      >
                        Dismiss
                      </button>
                    </div>
                  </div>
                </div>
              )}
            </div>
          )
        })}
      </div>

      {shown.some((f) => f.category === 'genetics_clinical') && (
        <p className="mt-3 pt-2.5 border-t border-neutral-100 dark:border-neutral-900 text-[10px] text-neutral-400 dark:text-neutral-500">
          Genetic correlations are informational, not clinical diagnoses.
        </p>
      )}
    </div>
  )
}
