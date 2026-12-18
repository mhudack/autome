import { useMemo, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { DeepAncestrySection, useHaplogroups, longForm } from './GenomeMap'
import { NotTested } from './CoverageLabel'
import { NOT_TESTED } from '../../hooks/useGenomeSource'
import type {
  AncestryResponse,
  ArchaicMarkerResult,
  ArchaicMarkersSection,
  EvolutionaryAdaptationsSection,
  Haplogroup,
  RegionalAffinity,
} from '../../types'

/**
 * The Ancestry tab: the two deep lineages (haplogroups), the whole-genome
 * placement among world reference populations, 26-population regional affinity,
 * curated Neanderthal & Denisovan archaic-introgressed loci, classic human
 * evolutionary adaptations, and each lineage's journey timeline where a
 * curated chain exists for the called haplogroup.
 *
 * The placement reuses the PCA the PRS engine already computes to pick
 * ancestry-matched reference distributions — surfaced instead of hidden.
 * Framing rule for everything here: similarity to reference populations,
 * archaic-tagged loci, and deep-time evolutionary stories — never
 * percent-identity claims.
 */

function useAncestry() {
  return useQuery({
    queryKey: ['genome', 'ancestry'],
    queryFn: async (): Promise<AncestryResponse> => {
      const r = await fetch('/api/genome/ancestry', { credentials: 'include' })
      if (!r.ok) throw new Error(`ancestry ${r.status}`)
      return r.json()
    },
    staleTime: Infinity,
  })
}

// ── Whole-genome placement ───────────────────────────────────────────────────

const SUPERPOP_LABELS: Record<string, string> = {
  EUR: 'European',
  AFR: 'African',
  EAS: 'East Asian',
  SAS: 'South Asian',
  AMR: 'Admixed American',
}

const CHART_W = 560
const CHART_H = 340
const PAD = { left: 48, right: 24, top: 26, bottom: 38 }

export interface PlacementPoint {
  key: string
  label: string
  kind: 'ref' | 'you'
  x: number
  y: number
  px: number
  py: number
  labelX: number
  labelY: number
  labelAnchor: 'start' | 'middle' | 'end'
  box: { x1: number; y1: number; x2: number; y2: number }
  leader: boolean
}

export interface PlacementLayout {
  width: number
  height: number
  plot: { left: number; right: number; top: number; bottom: number }
  points: PlacementPoint[]
  xTicks: { value: number; px: number }[]
  yTicks: { value: number; py: number }[]
  origin: { px: number; py: number }
}

function niceTickStep(span: number): number {
  const raw = span / 4
  const mag = 10 ** Math.floor(Math.log10(Math.max(raw, 1e-6)))
  const norm = raw / mag
  if (norm <= 1.5) return 1 * mag
  if (norm <= 3.5) return 2 * mag
  if (norm <= 7.5) return 5 * mag
  return 10 * mag
}

function rectOverlapArea(
  a: { x1: number; y1: number; x2: number; y2: number },
  b: { x1: number; y1: number; x2: number; y2: number },
  pad = 0,
): number {
  const ox = Math.max(0, Math.min(a.x2 + pad, b.x2 + pad) - Math.max(a.x1 - pad, b.x1 - pad))
  const oy = Math.max(0, Math.min(a.y2 + pad, b.y2 + pad) - Math.max(a.y1 - pad, b.y1 - pad))
  return ox * oy
}

function circleRectOverlap(
  cx: number,
  cy: number,
  r: number,
  b: { x1: number; y1: number; x2: number; y2: number },
): boolean {
  const nearestX = Math.max(b.x1, Math.min(cx, b.x2))
  const nearestY = Math.max(b.y1, Math.min(cy, b.y2))
  const dx = cx - nearestX
  const dy = cy - nearestY
  return dx * dx + dy * dy < r * r
}

/**
 * Project PCA centroids + "You" into an equal-scale (isotropic) SVG frame and
 * place every label without overlapping another label, marker, or plot edge.
 */
export function computePlacementLayout(
  centroids: Record<string, number[]>,
  you: number[],
  width = CHART_W,
  height = CHART_H,
  labels: Record<string, string> = SUPERPOP_LABELS,
): PlacementLayout {
  const plot = {
    left: PAD.left,
    right: width - PAD.right,
    top: PAD.top,
    bottom: height - PAD.bottom,
  }
  const plotW = plot.right - plot.left
  const plotH = plot.bottom - plot.top

  const raw: { key: string; label: string; kind: 'ref' | 'you'; x: number; y: number }[] = [
    ...Object.entries(centroids).map(([sp, c]) => ({
      key: sp,
      label: labels[sp] ?? sp,
      kind: 'ref' as const,
      x: c[0],
      y: c[1],
    })),
    { key: 'YOU', label: 'You', kind: 'you', x: you[0], y: you[1] },
  ]

  const xs = raw.map((p) => p.x)
  const ys = raw.map((p) => p.y)
  const minX = Math.min(...xs)
  const maxX = Math.max(...xs)
  const minY = Math.min(...ys)
  const maxY = Math.max(...ys)

  const spanX = Math.max(maxX - minX, 1)
  const spanY = Math.max(maxY - minY, 1)
  // Equal scale on both axes so visual distance matches PC1×PC2 distance,
  // with generous margins so labels never clip an edge.
  const scale = Math.min(plotW / (spanX * 1.38), plotH / (spanY * 1.38))
  const midX = (minX + maxX) / 2
  const midY = (minY + maxY) / 2
  const cx = (plot.left + plot.right) / 2
  const cy = (plot.top + plot.bottom) / 2

  const toPx = (x: number, y: number) => ({
    px: cx + (x - midX) * scale,
    py: cy - (y - midY) * scale,
  })

  const projected = raw.map((p) => ({ ...p, ...toPx(p.x, p.y) }))

  // Visible domain for subtle reference ticks.
  const domMinX = midX - (plotW / 2) / scale
  const domMaxX = midX + (plotW / 2) / scale
  const domMinY = midY - (plotH / 2) / scale
  const domMaxY = midY + (plotH / 2) / scale
  const step = niceTickStep(Math.max(domMaxX - domMinX, domMaxY - domMinY))

  const xTicks: { value: number; px: number }[] = []
  for (let v = Math.ceil(domMinX / step) * step; v <= domMaxX; v += step) {
    const val = Math.abs(v) < 1e-9 ? 0 : Math.round(v * 100) / 100
    const px = toPx(val, 0).px
    if (px >= plot.left + 8 && px <= plot.right - 8) xTicks.push({ value: val, px })
  }
  const yTicks: { value: number; py: number }[] = []
  for (let v = Math.ceil(domMinY / step) * step; v <= domMaxY; v += step) {
    const val = Math.abs(v) < 1e-9 ? 0 : Math.round(v * 100) / 100
    const py = toPx(0, val).py
    if (py >= plot.top + 8 && py <= plot.bottom - 8) yTicks.push({ value: val, py })
  }

  // Place "You" first, then tightest reference clusters before isolated ones.
  const order = projected.toSorted((a, b) => {
    if (a.kind !== b.kind) return a.kind === 'you' ? -1 : 1
    const minDist = (p: typeof a) =>
      Math.min(...projected.filter((q) => q.key !== p.key).map((q) => Math.hypot(p.px - q.px, p.py - q.py)))
    return minDist(a) - minDist(b)
  })

  const placedBoxes: { x1: number; y1: number; x2: number; y2: number }[] = []
  const placedMap = new Map<string, PlacementPoint>()

  type Candidate = { dx: number; dy: number; anchor: 'start' | 'middle' | 'end'; diag: boolean }
  const makeCandidates = (isYou: boolean): Candidate[] => {
    const base: Candidate[] = isYou
      ? [
          { dx: -14, dy: 0, anchor: 'end', diag: false },
          { dx: 14, dy: 0, anchor: 'start', diag: false },
          { dx: 0, dy: -18, anchor: 'middle', diag: false },
          { dx: 0, dy: 20, anchor: 'middle', diag: false },
          { dx: -12, dy: -14, anchor: 'end', diag: true },
          { dx: 12, dy: -14, anchor: 'start', diag: true },
          { dx: -12, dy: 16, anchor: 'end', diag: true },
          { dx: 12, dy: 16, anchor: 'start', diag: true },
        ]
      : [
          { dx: 12, dy: 0, anchor: 'start', diag: false },
          { dx: -12, dy: 0, anchor: 'end', diag: false },
          { dx: 0, dy: -14, anchor: 'middle', diag: false },
          { dx: 0, dy: 16, anchor: 'middle', diag: false },
          { dx: 10, dy: -12, anchor: 'start', diag: true },
          { dx: 10, dy: 14, anchor: 'start', diag: true },
          { dx: -10, dy: -12, anchor: 'end', diag: true },
          { dx: -10, dy: 14, anchor: 'end', diag: true },
        ]
    const rings = [24, 38, 54]
    const angles = [0, 30, -30, 180, 150, -150, 60, -60, 120, -120, 90, -90]
    for (const r of rings) {
      for (const deg of angles) {
        const rad = (deg * Math.PI) / 180
        const dx = Math.round(Math.cos(rad) * r)
        const dy = Math.round(Math.sin(rad) * r)
        const anchor: 'start' | 'middle' | 'end' = dx > 5 ? 'start' : dx < -5 ? 'end' : 'middle'
        base.push({ dx, dy, anchor, diag: Math.abs(dy) > 4 && Math.abs(dx) > 4 })
      }
    }
    return base
  }

  for (const p of order) {
    const isYou = p.kind === 'you'
    const labelW = isYou ? 38 : Math.ceil(p.label.length * 6.8) + 8
    const labelH = isYou ? 20 : 16
    const candidates = makeCandidates(isYou)

    let best: {
      x: number
      y: number
      anchor: 'start' | 'middle' | 'end'
      box: { x1: number; y1: number; x2: number; y2: number }
      score: number
      dist: number
    } | null = null

    for (const c of candidates) {
      const lx = p.px + c.dx
      const ly = p.py + c.dy
      const x1 = c.anchor === 'start' ? lx : c.anchor === 'end' ? lx - labelW : lx - labelW / 2
      const x2 = x1 + labelW
      const y1 = ly - labelH / 2
      const y2 = ly + labelH / 2
      const box = { x1, y1, x2, y2 }

      let score = Math.hypot(c.dx, c.dy) * 1.8 + (c.diag ? 3 : 0)

      // Keep strictly inside the plot frame.
      if (x1 < plot.left + 4 || x2 > plot.right - 4 || y1 < plot.top + 4 || y2 > plot.bottom - 4) {
        score += 1e6
      }
      // Avoid overlapping previously placed labels.
      for (const b of placedBoxes) {
        const area = rectOverlapArea(box, b, 3)
        if (area > 0) score += 1e4 + area * 50
      }
      // Avoid covering any data point marker.
      for (const q of projected) {
        if (circleRectOverlap(q.px, q.py, q.kind === 'you' ? 11 : 8, box)) {
          score += 5e3
        }
      }

      if (!best || score < best.score) {
        best = { x: lx, y: ly, anchor: c.anchor, box, score, dist: Math.hypot(c.dx, c.dy) }
      }
    }

    const chosen = best!
    placedBoxes.push(chosen.box)
    placedMap.set(p.key, {
      ...p,
      labelX: chosen.x,
      labelY: chosen.y,
      labelAnchor: chosen.anchor,
      box: chosen.box,
      leader: chosen.dist > 18,
    })
  }

  return {
    width,
    height,
    plot,
    points: projected.map((p) => placedMap.get(p.key)!),
    xTicks,
    yTicks,
    origin: toPx(0, 0),
  }
}

function GeneticPlacementSection({ data }: { data?: AncestryResponse }) {
  const [hoveredPop, setHoveredPop] = useState<string | null>(null)

  const layout = useMemo(() => {
    if (!data?.available || !data.centroids || !data.pcs) return null
    return computePlacementLayout(data.centroids, data.pcs)
  }, [data])

  if (!data?.available || !data.centroids || !data.pcs || !layout) return null

  const provenance = [
    data.n_markers != null ? `${data.n_markers} markers` : null,
    data.markers_resolved != null ? `${data.markers_resolved} resolved` : null,
    data.pcs_used != null ? `${data.pcs_used} PCs` : null,
    data.reference ? `vs ${data.reference}` : null,
  ]
    .filter(Boolean)
    .join(' · ')

  const distances = Object.entries(data.distances ?? {})
  const nearest = distances[0]
  const nearestKey = nearest?.[0] ?? null
  const nearestLabel = nearest ? (SUPERPOP_LABELS[nearest[0]] ?? nearest[0]) : null
  const maxDist = Math.max(...distances.map(([, d]) => d), 1)

  const youPt = layout.points.find((p) => p.kind === 'you')!
  const refPoints = layout.points.filter((p) => p.kind === 'ref')
  const activeKey = hoveredPop ?? nearestKey
  const activeRef = refPoints.find((p) => p.key === activeKey) ?? null

  return (
    <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-5 sm:p-6">
      <div className="flex items-baseline justify-between gap-3 flex-wrap">
        <div>
          <div className="text-[10px] font-semibold uppercase tracking-[0.15em] text-neutral-500 dark:text-neutral-400">
            Whole-Genome Placement{data.n_markers != null ? ` · ${data.n_markers} markers` : ''}{data.pcs_used != null ? ` · ${data.pcs_used} PCs` : ''}
          </div>
          {nearestLabel && (
            <h3 className="mt-1 font-body text-[18px] font-bold tracking-tight text-neutral-900 dark:text-white">
              Closest reference group: {nearestLabel}{nearestKey ? ` (${nearestKey})` : ''}
            </h3>
          )}
        </div>
        <span className="text-[10px] uppercase tracking-[0.14em] tabular-nums text-neutral-400 dark:text-neutral-500">
          {data.reference ? `vs. ${data.reference}` : provenance}
        </span>
      </div>

      <p className="mt-2.5 text-[14.5px] prose-body !max-w-none text-neutral-600 dark:text-neutral-400 mb-5">
        Unlike your maternal and paternal haplogroups — which each trace one single line of ancestors — this chart looks across all 22 non-sex chromosomes together. Autome projects your genome onto 1000 Genomes reference populations so your polygenic risk percentiles are calibrated fairly against a matched background. (1000 Genomes groups broad continental clusters like EUR together, which is why finer founding lineages such as Ashkenazi Jewish maternal lines show up in your haplogroups rather than as a separate superpopulation.)
      </p>

      <div className="grid grid-cols-1 lg:grid-cols-[minmax(0,1.35fr)_minmax(240px,1fr)] gap-6 items-start">
        {/* Equal-scale PC1 × PC2 projection map */}
        <div className="min-w-0">
          <div className="rounded-xl border border-neutral-200 dark:border-neutral-800 bg-neutral-50/70 dark:bg-neutral-950/70 p-2.5">
              <svg
                viewBox={`0 0 ${layout.width} ${layout.height}`}
                className="block w-full h-auto select-none"
                role="img"
                aria-label={`PCA placement map showing your genome near ${nearestLabel ?? 'reference populations'}`}
                onMouseLeave={() => setHoveredPop(null)}
              >
                {/* Plot frame */}
                <rect
                  x={layout.plot.left}
                  y={layout.plot.top}
                  width={layout.plot.right - layout.plot.left}
                  height={layout.plot.bottom - layout.plot.top}
                  rx={8}
                  className="fill-white dark:fill-black stroke-neutral-200 dark:stroke-neutral-800"
                  strokeWidth={1}
                />

                {/* Axis labels */}
                <text
                  x={(layout.plot.left + layout.plot.right) / 2}
                  y={layout.height - 8}
                  textAnchor="middle"
                  className="fill-neutral-400 dark:fill-neutral-500 text-[9.5px] uppercase tracking-[0.16em]"
                >
                  PC1
                </text>
                <text
                  x={14}
                  y={(layout.plot.top + layout.plot.bottom) / 2}
                  textAnchor="middle"
                  transform={`rotate(-90 14 ${(layout.plot.top + layout.plot.bottom) / 2})`}
                  className="fill-neutral-400 dark:fill-neutral-500 text-[9.5px] uppercase tracking-[0.16em]"
                >
                  PC2
                </text>

                {/* Tether line from You to the active/nearest reference centroid */}
                {activeRef && (
                  <line
                    x1={youPt.px}
                    y1={youPt.py}
                    x2={activeRef.px}
                    y2={activeRef.py}
                    className="stroke-emerald-800 dark:stroke-emerald-400"
                    strokeWidth={hoveredPop ? 1.5 : 1.25}
                    strokeDasharray="3 3"
                  />
                )}

                {/* Leader lines for offset labels */}
                {layout.points.map((p) => {
                  if (!p.leader) return null
                  const tx =
                    p.labelAnchor === 'start'
                      ? p.box.x1 - 3
                      : p.labelAnchor === 'end'
                        ? p.box.x2 + 3
                        : (p.box.x1 + p.box.x2) / 2
                  const ty = p.labelY
                  return (
                    <line
                      key={`ldr-${p.key}`}
                      x1={p.px}
                      y1={p.py}
                      x2={tx}
                      y2={ty}
                      className="stroke-neutral-300 dark:stroke-neutral-700"
                      strokeWidth={0.75}
                    />
                  )
                })}

                {/* Reference centroids */}
                {refPoints.map((p) => {
                  const isNearest = p.key === nearestKey
                  const isActive = p.key === hoveredPop
                  const dimmed = hoveredPop !== null && !isActive
                  return (
                    <g
                      key={p.key}
                      className="cursor-pointer"
                      onMouseEnter={() => setHoveredPop(p.key)}
                      onFocus={() => setHoveredPop(p.key)}
                      onBlur={() => setHoveredPop(null)}
                      tabIndex={0}
                      role="button"
                      aria-label={`${p.label} reference centroid, distance ${data.distances?.[p.key] ?? ''}`}
                    >
                      <circle cx={p.px} cy={p.py} r={14} fill="transparent" />
                      {isActive && (
                        <circle
                          cx={p.px}
                          cy={p.py}
                          r={10}
                          className="fill-neutral-900/10 dark:fill-white/10"
                        />
                      )}
                      <circle
                        cx={p.px}
                        cy={p.py}
                        r={isActive ? 6 : 5}
                        className={`fill-white dark:fill-black transition-all ${
                          isActive || isNearest
                            ? 'stroke-neutral-900 dark:stroke-white'
                            : dimmed
                              ? 'stroke-neutral-300 dark:stroke-neutral-700'
                              : 'stroke-neutral-500 dark:stroke-neutral-400'
                        }`}
                        strokeWidth={isActive ? 2 : isNearest ? 1.75 : 1.5}
                      />
                      <text
                        x={p.labelX}
                        y={p.labelY + 3.5}
                        textAnchor={p.labelAnchor}
                        className={`text-[10.5px] transition-colors ${
                          isActive || isNearest
                            ? 'fill-neutral-900 dark:fill-white font-semibold'
                            : dimmed
                              ? 'fill-neutral-400 dark:fill-neutral-600'
                              : 'fill-neutral-600 dark:fill-neutral-400'
                        }`}
                      >
                        {p.label}
                      </text>
                    </g>
                  )
                })}

                {/* "You" marker + Deep Pine high-contrast badge */}
                <g pointerEvents="none">
                  <circle
                    cx={youPt.px}
                    cy={youPt.py}
                    r={11}
                    className="fill-emerald-800/15 dark:fill-emerald-400/20"
                  />
                  <circle
                    cx={youPt.px}
                    cy={youPt.py}
                    r={5}
                    className="fill-emerald-800 dark:fill-emerald-400 stroke-white dark:stroke-black"
                    strokeWidth={1.75}
                  />
                  <rect
                    x={youPt.box.x1}
                    y={youPt.box.y1}
                    width={youPt.box.x2 - youPt.box.x1}
                    height={youPt.box.y2 - youPt.box.y1}
                    rx={5}
                    className="fill-emerald-800 dark:fill-emerald-400"
                  />
                  <text
                    x={(youPt.box.x1 + youPt.box.x2) / 2}
                    y={youPt.labelY + 3.5}
                    textAnchor="middle"
                    className="fill-white dark:fill-black text-[10px] font-bold"
                  >
                    You
                  </text>
                </g>
              </svg>
            </div>
          </div>

          {/* Ranked reference distances — interactive ruler from You (0) */}
          <div className="min-w-0">
            <div className="flex items-baseline justify-between gap-2 mb-2.5">
              <span className="text-[10px] font-semibold uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
                {data.pcs_used ? `Distance across ${data.pcs_used} PCs` : 'Reference distance'}
              </span>
              <span className="text-[10px] uppercase tracking-[0.12em] text-neutral-400 dark:text-neutral-500">
                Closer ← · → Farther
              </span>
            </div>

            <div className="space-y-1.5">
              {distances.map(([sp, d], i) => {
                const isNearest = i === 0
                const isActive = hoveredPop === sp
                const pctPos = Math.min(100, Math.max(2, (d / maxDist) * 100))
                return (
                  <button
                    key={sp}
                    type="button"
                    onMouseEnter={() => setHoveredPop(sp)}
                    onMouseLeave={() => setHoveredPop(null)}
                    onFocus={() => setHoveredPop(sp)}
                    onBlur={() => setHoveredPop(null)}
                    onClick={() => setHoveredPop((cur) => (cur === sp ? null : sp))}
                    className={`w-full text-left rounded-xl px-3 py-2.5 border transition-colors ${
                      isActive
                        ? 'border-neutral-900 dark:border-white bg-neutral-50 dark:bg-neutral-950'
                        : isNearest
                          ? 'border-emerald-800/30 dark:border-emerald-400/30 bg-emerald-50/70 dark:bg-emerald-950/30'
                          : 'border-transparent hover:border-neutral-200 dark:hover:border-neutral-800'
                    }`}
                  >
                    <div className="flex items-baseline justify-between gap-2">
                      <span
                        className={`text-xs ${
                          isNearest || isActive
                            ? 'font-semibold text-neutral-900 dark:text-white'
                            : 'text-neutral-600 dark:text-neutral-400'
                        }`}
                      >
                        {SUPERPOP_LABELS[sp] ?? sp}
                        <span className="ml-1.5 text-[10px] uppercase tracking-[0.1em] text-neutral-400 dark:text-neutral-500 font-normal">
                          {sp}
                        </span>
                      </span>
                      <span
                        className={`text-xs tabular-nums ${
                          isNearest || isActive
                            ? 'font-semibold text-neutral-900 dark:text-white'
                            : 'text-neutral-500 dark:text-neutral-400'
                        }`}
                      >
                        {d.toFixed(2)}
                      </span>
                    </div>

                    {/* Ruler from 0 (You) to max distance */}
                    <div className="relative h-3 mt-1.5 flex items-center" aria-hidden="true">
                      <div className="absolute inset-x-0 h-px bg-neutral-200 dark:bg-neutral-800" />
                      <div
                        className={`absolute left-0 h-[2px] ${
                          isNearest
                            ? 'bg-emerald-800 dark:bg-emerald-400'
                            : isActive
                              ? 'bg-neutral-900 dark:bg-white'
                              : 'bg-neutral-400 dark:bg-neutral-600'
                        }`}
                        style={{ width: `${pctPos}%` }}
                      />
                      <div
                        className={`absolute -ml-1.5 h-2.5 w-2.5 rounded-full border ${
                          isNearest
                            ? 'bg-emerald-800 dark:bg-emerald-400 border-emerald-800 dark:border-emerald-400'
                            : isActive
                              ? 'bg-neutral-900 dark:bg-white border-neutral-900 dark:border-white'
                              : 'bg-white dark:bg-black border-neutral-400 dark:border-neutral-500'
                        }`}
                        style={{ left: `${pctPos}%` }}
                      />
                    </div>
                  </button>
                )
              })}
            </div>
          </div>
        </div>
      </div>
  )
}

// ── Lineage journeys ─────────────────────────────────────────────────────────

interface JourneyStep {
  node: string
  when: string
  where: string
  note?: string
}

interface Journey {
  lineage: 'maternal' | 'paternal'
  /** The haplogroup (or YCC longhand) prefix the chain is curated for. */
  prefix: string
  steps: JourneyStep[]
}

/**
 * Curated ancestor chains, keyed by haplogroup, from the published phylotree /
 * YFull structures and the sources cited on the haplogroup blurbs. A chain
 * renders only when the called haplogroup matches its prefix; a haplogroup
 * with no chain here gets its name in the Deep Ancestry card and no timeline.
 * Dates are molecular-clock estimates — good to the nearest handful of
 * millennia at best, and the note below the timelines says so.
 */
const JOURNEYS: Journey[] = [
  {
    lineage: 'maternal',
    prefix: 'HV1b2',
    steps: [
      { node: 'Mitochondrial Eve', when: '~180,000 yrs ago', where: 'Africa',
        note: 'The most recent woman all living humans descend from in the strict maternal line.' },
      { node: 'L3', when: '~70,000 yrs ago', where: 'East Africa',
        note: 'The branch that left Africa — every non-African maternal lineage descends from L3.' },
      { node: 'N → R → R0', when: '~60–40,000 yrs ago', where: 'Arabia / West Asia',
        note: 'The early West Eurasian trunk, diversifying after the out-of-Africa crossing.' },
      { node: 'HV', when: '~20,000 yrs ago', where: 'Near East / Anatolia',
        note: 'Arose around the Last Glacial Maximum; parent of H and V, Europe’s most common maternal lineages.' },
      { node: 'HV1 → HV1b', when: '~19–18,000 yrs ago', where: 'Near East / Caucasus / Mesopotamia',
        note: 'The branch that stayed near the origin while its sisters spread west.' },
      { node: 'HV1b2', when: '~2,000 yrs ago', where: 'Northern Mesopotamia → Ashkenazi diaspora',
        note: 'A rare lineage — well under 1% globally — best known as a minor founding maternal line of Ashkenazi Jews, carried from the Near East around the Roman era.' },
    ],
  },
  {
    lineage: 'paternal',
    prefix: 'R-Y2905',
    steps: [
      { node: 'Y-chromosomal Adam', when: '~250,000 yrs ago', where: 'Africa',
        note: 'The most recent man all living men descend from in the strict paternal line.' },
      { node: 'CT → K2 → P', when: '~70–40,000 yrs ago', where: 'Out of Africa → Central Asia',
        note: 'The trunk shared by most non-African paternal lineages.' },
      { node: 'R → R1 → R1a', when: '~28–18,000 yrs ago', where: 'Siberia / Central Asia',
        note: 'Kin to the ancient North Eurasians known from Ice Age Siberian remains.' },
      { node: 'R1a-M417', when: '~8,500 yrs ago', where: 'Eastern European steppe',
        note: 'The branch that exploded with the Bronze Age steppe expansions — Corded Ware and related cultures.' },
      { node: 'M458 → L260', when: '~5–3,000 yrs ago', where: 'Central Europe',
        note: 'The "West Slavic" lineage, concentrating in the lands that became Poland.' },
      { node: 'R-Y2905', when: '~2,300 yrs ago', where: 'Poland',
        note: 'The Lechitic branch: all living carriers share a paternal ancestor ~1,900 years ago, and the branch remains most common in Poland today.' },
    ],
  },
]

/** The curated chain for a called haplogroup, longest matching prefix first;
 *  undefined when none is curated for it. */
function journeyFor(lineage: 'maternal' | 'paternal', hg: Haplogroup | null | undefined): Journey | undefined {
  if (!hg?.haplogroup) return undefined
  const lf = longForm(hg) || ''
  return [...JOURNEYS]
    .filter((j) => j.lineage === lineage)
    .sort((a, b) => b.prefix.length - a.prefix.length)
    .find((j) => hg.haplogroup.startsWith(j.prefix) || lf.startsWith(j.prefix))
}

function JourneyTimeline({
  title,
  subtitle,
  hg,
  steps,
}: {
  title: string
  subtitle: string
  hg: string
  steps: JourneyStep[]
}) {
  return (
    <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-5 sm:p-6">
      <div className="flex items-baseline justify-between gap-2">
        <h2 className="font-body text-[17px] font-bold text-neutral-900 dark:text-white">
          {title}
        </h2>
        <span className="text-[10px] uppercase tracking-[0.14em] tabular-nums text-neutral-500 dark:text-neutral-400">
          → {hg}
        </span>
      </div>
      <p className="mt-1 prose-body text-[13px] text-neutral-500 dark:text-neutral-400">
        {subtitle}
      </p>
      <div className="mt-4">
        {steps.map((s, i) => (
          <div key={s.node} className="flex gap-3">
            {/* The line and the dot */}
            <div className="flex flex-col items-center">
              <div
                className={`w-2.5 h-2.5 rounded-full mt-1 shrink-0 ${
                  i === steps.length - 1
                    ? 'bg-emerald-800 dark:bg-emerald-400 ring-4 ring-emerald-100 dark:ring-emerald-950/60'
                    : 'border border-neutral-400 dark:border-neutral-600 bg-white dark:bg-black'
                }`}
              />
              {i < steps.length - 1 && (
                <div className="w-px flex-1 bg-neutral-200 dark:bg-neutral-800 my-1" />
              )}
            </div>
            <div className={`min-w-0 ${i < steps.length - 1 ? 'pb-4' : ''}`}>
              <div className="flex items-baseline gap-2 flex-wrap">
                <span
                  className={`text-xs ${
                    i === steps.length - 1
                      ? 'font-bold text-neutral-900 dark:text-white'
                      : 'font-semibold text-neutral-800 dark:text-neutral-200'
                  }`}
                >
                  {s.node}
                </span>
                <span className="text-[11px] tabular-nums text-neutral-500 dark:text-neutral-400">
                  {s.when}
                </span>
              </div>
              <div className="mt-0.5 font-body text-[13px] font-semibold text-emerald-800 dark:text-emerald-400">
                {s.where}
              </div>
              {s.note && (
                <p className="text-[13.5px] prose-body text-neutral-600 dark:text-neutral-400 mt-0.5">
                  {s.note}
                </p>
              )}
            </div>
          </div>
        ))}
      </div>
    </div>
  )
}

// ── Regional 26-population affinity ─────────────────────────────────────────

function RegionalAffinitySection({ regional }: { regional?: RegionalAffinity | null }) {
  const [hoveredCode, setHoveredCode] = useState<string | null>(null)

  const zoomLayout = useMemo(() => {
    const z = regional?.regional_zoom
    if (!z || z.populations.length < 2) return null
    const centroids: Record<string, number[]> = {}
    const labels: Record<string, string> = {}
    for (const p of z.populations) {
      centroids[p.code] = p.coords
      labels[p.code] = p.code
    }
    return computePlacementLayout(centroids, z.you, CHART_W, CHART_H, labels)
  }, [regional])

  if (!regional?.available || !regional.nearest_populations?.length) return null

  const nearest = regional.nearest_populations
  const top = nearest[0]
  const maxDist = Math.max(...nearest.map((p) => p.distance), 1)
  const zoom = regional.regional_zoom
  const zoomLabel = zoom ? (SUPERPOP_LABELS[zoom.superpopulation] ?? zoom.superpopulation) : null

  const youPt = zoomLayout?.points.find((p) => p.kind === 'you') ?? null
  const refPoints = zoomLayout?.points.filter((p) => p.kind === 'ref') ?? []
  const zoomNearestCode = zoom?.populations[0]?.code ?? null
  const activeCode = hoveredCode ?? zoomNearestCode
  const activeRef = refPoints.find((p) => p.key === activeCode) ?? null
  const popByCode = new Map(zoom?.populations.map((p) => [p.code, p]) ?? [])

  return (
    <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-5 sm:p-6">
      <div className="flex items-baseline justify-between gap-3 flex-wrap">
        <div>
          <div className="text-[10px] font-semibold uppercase tracking-[0.15em] text-neutral-500 dark:text-neutral-400">
            Regional Population Affinity · {regional.n_populations} 1000G Populations · {regional.pcs_used} PCs
          </div>
          <h3 className="mt-1 font-body text-[18px] font-bold tracking-tight text-neutral-900 dark:text-white">
            Closest regional group: {top.name} ({top.code})
          </h3>
        </div>
        <span className="text-[10px] uppercase tracking-[0.14em] tabular-nums text-neutral-400 dark:text-neutral-500">
          {top.region}
        </span>
      </div>

      <p className="mt-2.5 text-[14.5px] prose-body !max-w-none text-neutral-600 dark:text-neutral-400 mb-5">
        {regional.framing_note ??
          'Distances measure whole-genome similarity to 26 empirical 1000 Genomes regional reference clusters across 10 principal components — not percentages of regional ancestry.'}
      </p>

      <div className="grid grid-cols-1 lg:grid-cols-[minmax(0,1.35fr)_minmax(260px,1fr)] gap-6 items-start">
        {/* Within-superpopulation regional zoom PCA scatter plot */}
        {zoom && zoomLayout && youPt && (
          <div className="min-w-0">
            <div className="flex items-baseline justify-between gap-2 mb-2">
              <span className="text-[10px] font-semibold uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
                Regional zoom · {zoomLabel} ({zoom.superpopulation})
              </span>
              <span className="text-[10px] uppercase tracking-[0.12em] text-neutral-400 dark:text-neutral-500">
                {zoom.axis_labels[0]} × {zoom.axis_labels[1]} (top separating axes)
              </span>
            </div>
            <div className="rounded-xl border border-neutral-200 dark:border-neutral-800 bg-neutral-50/70 dark:bg-neutral-950/70 p-2.5">
              <svg
                viewBox={`0 0 ${zoomLayout.width} ${zoomLayout.height}`}
                className="block w-full h-auto select-none"
                role="img"
                aria-label={`Regional zoom PCA plot within ${zoomLabel ?? zoom.superpopulation} showing your genome near ${top.name}`}
                onMouseLeave={() => setHoveredCode(null)}
              >
                <rect
                  x={zoomLayout.plot.left}
                  y={zoomLayout.plot.top}
                  width={zoomLayout.plot.right - zoomLayout.plot.left}
                  height={zoomLayout.plot.bottom - zoomLayout.plot.top}
                  rx={8}
                  className="fill-white dark:fill-black stroke-neutral-200 dark:stroke-neutral-800"
                  strokeWidth={1}
                />

                <text
                  x={(zoomLayout.plot.left + zoomLayout.plot.right) / 2}
                  y={zoomLayout.height - 8}
                  textAnchor="middle"
                  className="fill-neutral-400 dark:fill-neutral-500 text-[9.5px] uppercase tracking-[0.16em]"
                >
                  {zoom.axis_labels[0]}
                </text>
                <text
                  x={14}
                  y={(zoomLayout.plot.top + zoomLayout.plot.bottom) / 2}
                  textAnchor="middle"
                  transform={`rotate(-90 14 ${(zoomLayout.plot.top + zoomLayout.plot.bottom) / 2})`}
                  className="fill-neutral-400 dark:fill-neutral-500 text-[9.5px] uppercase tracking-[0.16em]"
                >
                  {zoom.axis_labels[1]}
                </text>

                {activeRef && (
                  <line
                    x1={youPt.px}
                    y1={youPt.py}
                    x2={activeRef.px}
                    y2={activeRef.py}
                    className="stroke-emerald-800 dark:stroke-emerald-400"
                    strokeWidth={hoveredCode ? 1.5 : 1.25}
                    strokeDasharray="3 3"
                  />
                )}

                {zoomLayout.points.map((p) => {
                  if (!p.leader) return null
                  const tx =
                    p.labelAnchor === 'start'
                      ? p.box.x1 - 3
                      : p.labelAnchor === 'end'
                        ? p.box.x2 + 3
                        : (p.box.x1 + p.box.x2) / 2
                  return (
                    <line
                      key={`zldr-${p.key}`}
                      x1={p.px}
                      y1={p.py}
                      x2={tx}
                      y2={p.labelY}
                      className="stroke-neutral-300 dark:stroke-neutral-700"
                      strokeWidth={0.75}
                    />
                  )
                })}

                {refPoints.map((p) => {
                  const meta = popByCode.get(p.key)
                  const isNearest = p.key === zoomNearestCode
                  const isActive = p.key === hoveredCode
                  const dimmed = hoveredCode !== null && !isActive
                  return (
                    <g
                      key={p.key}
                      className="cursor-pointer"
                      onMouseEnter={() => setHoveredCode(p.key)}
                      onFocus={() => setHoveredCode(p.key)}
                      onBlur={() => setHoveredCode(null)}
                      tabIndex={0}
                      role="button"
                      aria-label={`${meta?.name ?? p.label} (${p.key}), distance ${meta?.distance ?? ''}`}
                    >
                      <circle cx={p.px} cy={p.py} r={14} fill="transparent" />
                      {isActive && (
                        <circle
                          cx={p.px}
                          cy={p.py}
                          r={10}
                          className="fill-neutral-900/10 dark:fill-white/10"
                        />
                      )}
                      <circle
                        cx={p.px}
                        cy={p.py}
                        r={isActive ? 6 : 5}
                        className={`fill-white dark:fill-black transition-all ${
                          isActive || isNearest
                            ? 'stroke-neutral-900 dark:stroke-white'
                            : dimmed
                              ? 'stroke-neutral-300 dark:stroke-neutral-700'
                              : 'stroke-neutral-500 dark:stroke-neutral-400'
                        }`}
                        strokeWidth={isActive ? 2 : isNearest ? 1.75 : 1.5}
                      />
                      <text
                        x={p.labelX}
                        y={p.labelY + 3.5}
                        textAnchor={p.labelAnchor}
                        className={`text-[10.5px] transition-colors ${
                          isActive || isNearest
                            ? 'fill-neutral-900 dark:fill-white font-semibold'
                            : dimmed
                              ? 'fill-neutral-400 dark:fill-neutral-600'
                              : 'fill-neutral-600 dark:fill-neutral-400'
                        }`}
                      >
                        {p.label}
                      </text>
                    </g>
                  )
                })}

                <g pointerEvents="none">
                  <circle
                    cx={youPt.px}
                    cy={youPt.py}
                    r={11}
                    className="fill-emerald-800/15 dark:fill-emerald-400/20"
                  />
                  <circle
                    cx={youPt.px}
                    cy={youPt.py}
                    r={5}
                    className="fill-emerald-800 dark:fill-emerald-400 stroke-white dark:stroke-black"
                    strokeWidth={1.75}
                  />
                  <rect
                    x={youPt.box.x1}
                    y={youPt.box.y1}
                    width={youPt.box.x2 - youPt.box.x1}
                    height={youPt.box.y2 - youPt.box.y1}
                    rx={5}
                    className="fill-emerald-800 dark:fill-emerald-400"
                  />
                  <text
                    x={(youPt.box.x1 + youPt.box.x2) / 2}
                    y={youPt.labelY + 3.5}
                    textAnchor="middle"
                    className="fill-white dark:fill-black text-[10px] font-bold"
                  >
                    You
                  </text>
                </g>
              </svg>
            </div>
            <div className="mt-2 flex flex-wrap gap-x-3 gap-y-1 text-[11px] text-neutral-500 dark:text-neutral-400">
              {zoom.populations.map((p) => (
                <span key={p.code}>
                  <strong className="font-semibold text-neutral-700 dark:text-neutral-300">{p.code}</strong>{' '}
                  {p.name}
                </span>
              ))}
            </div>
          </div>
        )}

        {/* Nearest 6 regional populations across all 26 */}
        <div className="min-w-0">
          <div className="flex items-baseline justify-between gap-2 mb-2.5">
            <span className="text-[10px] font-semibold uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
              Nearest {nearest.length} of {regional.n_populations} populations
            </span>
            <span className="text-[10px] uppercase tracking-[0.12em] text-neutral-400 dark:text-neutral-500">
              Closer ← · → Farther
            </span>
          </div>

          <div className="space-y-1.5">
            {nearest.map((pop, i) => {
              const isNearest = i === 0
              const isActive = hoveredCode === pop.code
              const pctPos = Math.min(100, Math.max(4, (pop.distance / maxDist) * 100))
              return (
                <button
                  key={pop.code}
                  type="button"
                  onMouseEnter={() => setHoveredCode(pop.code)}
                  onMouseLeave={() => setHoveredCode(null)}
                  onFocus={() => setHoveredCode(pop.code)}
                  onBlur={() => setHoveredCode(null)}
                  onClick={() => setHoveredCode((cur) => (cur === pop.code ? null : pop.code))}
                  className={`w-full text-left rounded-xl px-3 py-2.5 border transition-colors ${
                    isActive
                      ? 'border-neutral-900 dark:border-white bg-neutral-50 dark:bg-neutral-950'
                      : isNearest
                        ? 'border-emerald-800/30 dark:border-emerald-400/30 bg-emerald-50/70 dark:bg-emerald-950/30'
                        : 'border-transparent hover:border-neutral-200 dark:hover:border-neutral-800'
                  }`}
                >
                  <div className="flex items-baseline justify-between gap-2">
                    <span
                      className={`text-xs truncate ${
                        isNearest || isActive
                          ? 'font-semibold text-neutral-900 dark:text-white'
                          : 'text-neutral-700 dark:text-neutral-300'
                      }`}
                    >
                      {pop.name}
                      <span className="ml-1.5 text-[10px] uppercase tracking-[0.1em] text-neutral-400 dark:text-neutral-500 font-normal">
                        {pop.code} · {pop.superpopulation}
                      </span>
                    </span>
                    <span
                      className={`text-xs tabular-nums shrink-0 ${
                        isNearest || isActive
                          ? 'font-semibold text-neutral-900 dark:text-white'
                          : 'text-neutral-500 dark:text-neutral-400'
                      }`}
                    >
                      {pop.distance.toFixed(2)}
                    </span>
                  </div>
                  <div className="mt-0.5 flex items-center justify-between text-[10.5px] text-neutral-400 dark:text-neutral-500">
                    <span>{pop.region}</span>
                    <span className="tabular-nums">n={pop.n}</span>
                  </div>

                  <div className="relative h-2.5 mt-1.5 flex items-center" aria-hidden="true">
                    <div className="absolute inset-x-0 h-px bg-neutral-200 dark:bg-neutral-800" />
                    <div
                      className={`absolute left-0 h-[2px] ${
                        isNearest
                          ? 'bg-emerald-800 dark:bg-emerald-400'
                          : isActive
                            ? 'bg-neutral-900 dark:bg-white'
                            : 'bg-neutral-400 dark:bg-neutral-600'
                      }`}
                      style={{ width: `${pctPos}%` }}
                    />
                    <div
                      className={`absolute -ml-1.5 h-2.5 w-2.5 rounded-full border ${
                        isNearest
                          ? 'bg-emerald-800 dark:bg-emerald-400 border-emerald-800 dark:border-emerald-400'
                          : isActive
                            ? 'bg-neutral-900 dark:bg-white border-neutral-900 dark:border-white'
                            : 'bg-white dark:bg-black border-neutral-400 dark:border-neutral-500'
                      }`}
                      style={{ left: `${pctPos}%` }}
                    />
                  </div>
                </button>
              )
            })}
          </div>
        </div>
      </div>
    </div>
  )
}

// ── Archaic Heritage (Neanderthal & Denisovan Loci) ─────────────────────────

function ArchaicCard({ marker }: { marker: ArchaicMarkerResult }) {
  const isDenisovan = marker.lineage.toLowerCase().includes('denisovan')
  const lineageClass = isDenisovan
    ? 'bg-indigo-50 dark:bg-indigo-950/60 text-indigo-800 dark:text-indigo-300 border-indigo-200/80 dark:border-indigo-800/60'
    : 'bg-amber-50 dark:bg-amber-950/50 text-amber-900 dark:text-amber-300 border-amber-200/80 dark:border-amber-800/60'

  return (
    <div
      className={`rounded-xl border p-4 flex flex-col justify-between gap-3 ${
        marker.carried
          ? 'border-neutral-200 dark:border-neutral-800 bg-neutral-50/50 dark:bg-neutral-950/60'
          : 'border-neutral-200/70 dark:border-neutral-800/70 bg-white dark:bg-black opacity-85'
      }`}
    >
      <div>
        <div className="flex items-center justify-between gap-2 flex-wrap">
          <div className="flex items-center gap-1.5 flex-wrap">
            <span className={`inline-flex items-center px-2 py-0.5 rounded-full text-[10px] font-semibold uppercase tracking-[0.08em] border ${lineageClass}`}>
              {marker.lineage}
            </span>
            <span className="text-xs font-bold tracking-tight text-neutral-900 dark:text-white">
              {marker.gene}
            </span>
            <span className="text-[11px] text-neutral-400 dark:text-neutral-500">
              · {marker.category}
            </span>
          </div>
          <span
            className={`text-[11px] font-semibold tabular-nums px-2 py-0.5 rounded-full ${
              marker.carried
                ? 'bg-emerald-50 dark:bg-emerald-950/60 text-emerald-800 dark:text-emerald-300'
                : 'bg-neutral-100 dark:bg-neutral-900 text-neutral-500 dark:text-neutral-400'
            }`}
          >
            {marker.status === 'not_assayed' ? <NotTested /> : marker.copy_label}
          </span>
        </div>

        <h4 className="mt-2 font-body text-[14.5px] font-semibold text-neutral-900 dark:text-white">
          {marker.title}
        </h4>
        <p className="mt-1 text-[13px] prose-body text-neutral-600 dark:text-neutral-400 leading-relaxed">
          {marker.trait_story}
        </p>
      </div>

      <div className="flex items-center justify-between gap-2 pt-2 border-t border-neutral-200/70 dark:border-neutral-800/70 text-[11px] text-neutral-400 dark:text-neutral-500 flex-wrap">
        <span className="font-mono text-[10.5px]">{marker.rsid}</span>
        {marker.pmid ? (
          <a
            href={`https://pubmed.ncbi.nlm.nih.gov/${marker.pmid}/`}
            target="_blank"
            rel="noopener noreferrer"
            className="hover:text-neutral-800 dark:hover:text-neutral-200 underline decoration-neutral-300 dark:decoration-neutral-700 underline-offset-2 transition-colors"
          >
            {marker.citation ?? `PMID ${marker.pmid}`} ↗
          </a>
        ) : (
          marker.citation && <span>{marker.citation}</span>
        )}
      </div>
    </div>
  )
}

function ArchaicHeritageSection({ archaic }: { archaic?: ArchaicMarkersSection | null }) {
  const [showNotCarried, setShowNotCarried] = useState(false)

  if (!archaic?.available || !archaic.markers?.length) return null

  const carried = archaic.markers.filter((m) => m.carried)
  const modernRef = archaic.markers.filter((m) => m.status === 'not_carried')
  const notTestedChip = archaic.markers.filter((m) => m.status === 'not_assayed')
  const undetermined = archaic.markers.filter(
    (m) => m.status === 'not_determined' || m.status === 'no_call',
  )
  const uncalledCount = notTestedChip.length + undetermined.length
  const uncalledDesc = notTestedChip.length > 0 && undetermined.length === 0 ? NOT_TESTED.toLowerCase() : 'undetermined'
  const otherMarkers = archaic.markers.filter((m) => !m.carried)
  const neanderthal = archaic.by_lineage?.Neanderthal
  const denisovan = archaic.by_lineage?.Denisovan

  const toggleLabel = (() => {
    if (showNotCarried) {
      if (modernRef.length > 0 && uncalledCount > 0) {
        return `Hide ${modernRef.length} modern-reference & ${uncalledCount} ${uncalledDesc} loci`
      }
      if (uncalledCount > 0) return `Hide ${uncalledCount} ${uncalledDesc} loci`
      return `Hide ${modernRef.length} modern-reference loci`
    }
    if (modernRef.length > 0 && uncalledCount > 0) {
      return `Show ${modernRef.length} modern-reference & ${uncalledCount} ${uncalledDesc} loci`
    }
    if (uncalledCount > 0) {
      return `Show ${uncalledCount} ${uncalledDesc} loci`
    }
    return `Show ${modernRef.length} curated modern-reference loci`
  })()

  return (
    <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-5 sm:p-6">
      <div className="flex items-baseline justify-between gap-3 flex-wrap">
        <div>
          <div className="text-[10px] font-semibold uppercase tracking-[0.15em] text-neutral-500 dark:text-neutral-400">
            Archaic Heritage · Neanderthal &amp; Denisovan Loci
          </div>
          <h3 className="mt-1 font-body text-[18px] font-bold tracking-tight text-neutral-900 dark:text-white">
            {archaic.total_tested_loci > 0
              ? `${archaic.carried_loci} of ${archaic.total_tested_loci} tested archaic loci carried`
              : `No archaic loci determined yet (${archaic.total_panel_loci} curated)`}
          </h3>
        </div>
        <div className="flex items-center gap-2 flex-wrap">
          {archaic.total_tested_loci > 0 && (
            <span className="inline-flex items-center px-2.5 py-1 rounded-full text-[11px] font-medium tabular-nums bg-emerald-50 dark:bg-emerald-950/50 text-emerald-800 dark:text-emerald-300 border border-emerald-200/70 dark:border-emerald-800/50">
              {archaic.archaic_allele_copies} archaic allele {archaic.archaic_allele_copies === 1 ? 'copy' : 'copies'}
            </span>
          )}
          {neanderthal && neanderthal.tested_loci > 0 && (
            <span className="inline-flex items-center px-2.5 py-1 rounded-full text-[11px] tabular-nums bg-amber-50 dark:bg-amber-950/40 text-amber-900 dark:text-amber-300 border border-amber-200/70 dark:border-amber-800/50">
              Neanderthal: {neanderthal.carried_loci}/{neanderthal.tested_loci}
            </span>
          )}
          {denisovan && denisovan.tested_loci > 0 && (
            <span className="inline-flex items-center px-2.5 py-1 rounded-full text-[11px] tabular-nums bg-indigo-50 dark:bg-indigo-950/40 text-indigo-800 dark:text-indigo-300 border border-indigo-200/70 dark:border-indigo-800/50">
              Denisovan: {denisovan.carried_loci}/{denisovan.tested_loci}
            </span>
          )}
        </div>
      </div>

      <p className="mt-2.5 text-[14.5px] prose-body !max-w-none text-neutral-600 dark:text-neutral-400 mb-5">
        {archaic.framing_note ??
          'Curated archaic-introgressed loci — a window into known Neanderthal and Denisovan segments, not a genome-wide archaic ancestry percentage.'}
      </p>

      {carried.length > 0 ? (
        <div className="grid grid-cols-1 md:grid-cols-2 gap-3.5">
          {carried.map((m) => (
            <ArchaicCard key={m.rsid} marker={m} />
          ))}
        </div>
      ) : archaic.total_tested_loci === 0 ? (
        <div className="rounded-xl border border-neutral-200 dark:border-neutral-800 bg-neutral-50/70 dark:bg-neutral-950/70 px-4 py-3 text-[13.5px] text-neutral-600 dark:text-neutral-400">
          None of these {archaic.total_panel_loci} curated archaic loci have a confirmed call or depth-backed
          reference block on record yet. Reference calls are only asserted when read depth or callable-block
          coverage is available.
        </div>
      ) : (
        <div className="rounded-xl border border-neutral-200 dark:border-neutral-800 bg-neutral-50/70 dark:bg-neutral-950/70 px-4 py-3 text-[13.5px] text-neutral-600 dark:text-neutral-400">
          None of these {archaic.total_tested_loci} tested archaic tag alleles were detected in your genome.
          Most non-African genomes carry several of these well-studied segments, while Sub-Saharan African genomes typically carry few or none.
        </div>
      )}

      {otherMarkers.length > 0 && (
        <div className="mt-4">
          <button
            type="button"
            onClick={() => setShowNotCarried((v) => !v)}
            className="text-xs font-medium text-neutral-600 dark:text-neutral-400 hover:text-neutral-900 dark:hover:text-white inline-flex items-center gap-1.5 transition-colors"
            aria-expanded={showNotCarried}
          >
            <span>{toggleLabel}</span>
            <span aria-hidden="true">{showNotCarried ? '▴' : '▾'}</span>
          </button>

          {showNotCarried && (
            <div className="mt-3 grid grid-cols-1 md:grid-cols-2 gap-3.5">
              {otherMarkers.map((m) => (
                <ArchaicCard key={m.rsid} marker={m} />
              ))}
            </div>
          )}
        </div>
      )}
    </div>
  )
}

// ── Deep History in Your Genome (Evolutionary Adaptations) ──────────────────

function EvolutionaryAdaptationsSection({ evo }: { evo?: EvolutionaryAdaptationsSection | null }) {
  if (!evo?.available || !evo.markers?.length) return null

  return (
    <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-5 sm:p-6">
      <div className="flex items-baseline justify-between gap-3 flex-wrap">
        <div>
          <div className="text-[10px] font-semibold uppercase tracking-[0.15em] text-neutral-500 dark:text-neutral-400">
            Deep History in Your Genome · Evolutionary Adaptations
          </div>
          <h3 className="mt-1 font-body text-[18px] font-bold tracking-tight text-neutral-900 dark:text-white">
            {evo.total_tested_loci > 0
              ? `Classic human selection stories (${evo.derived_loci_carried} of ${evo.total_tested_loci} derived alleles carried)`
              : `Classic human selection stories (${evo.total_panel_loci} curated loci)`}
          </h3>
        </div>
        <span className="text-[10px] uppercase tracking-[0.14em] tabular-nums text-neutral-400 dark:text-neutral-500">
          {evo.total_tested_loci} of {evo.total_panel_loci} determined
        </span>
      </div>

      <p className="mt-2.5 text-[14.5px] prose-body !max-w-none text-neutral-600 dark:text-neutral-400 mb-5">
        {evo.framing_note ??
          'Classic evolutionary adaptations that rose to high frequency across different regions over the last 3,000 to 100,000+ years.'}
      </p>

      <div>
        {evo.markers.map((m, i) => {
          const isDerived = m.status === 'derived'
          const isChipUntested = m.status === 'not_assayed'
          const isUntested = isChipUntested || m.status === 'no_call' || m.status === 'not_determined'
          const badgeContent = isChipUntested ? <NotTested /> : m.copy_label
          return (
            <div key={m.rsid} className="flex gap-3.5">
              {/* Vertical timeline stem & dot */}
              <div className="flex flex-col items-center">
                <div
                  className={`w-2.5 h-2.5 rounded-full mt-1.5 shrink-0 ${
                    isDerived
                      ? 'bg-emerald-800 dark:bg-emerald-400 ring-4 ring-emerald-100 dark:ring-emerald-950/60'
                      : 'border border-neutral-400 dark:border-neutral-600 bg-white dark:bg-black'
                  }`}
                />
                {i < evo.markers.length - 1 && (
                  <div className="w-px flex-1 bg-neutral-200 dark:bg-neutral-800 my-1" />
                )}
              </div>

              {/* Card body */}
              <div className={`min-w-0 flex-1 ${i < evo.markers.length - 1 ? 'pb-5' : ''}`}>
                <div className="flex items-baseline justify-between gap-2 flex-wrap">
                  <div className="flex items-baseline gap-2 flex-wrap">
                    <span className="text-[11px] font-semibold uppercase tracking-[0.1em] text-emerald-800 dark:text-emerald-400">
                      {m.era}
                    </span>
                    <span className="text-xs font-bold text-neutral-900 dark:text-white">
                      {m.gene}
                    </span>
                  </div>
                  <span
                    className={`text-[11px] font-semibold tabular-nums px-2 py-0.5 rounded-full ${
                      isDerived
                        ? 'bg-emerald-50 dark:bg-emerald-950/60 text-emerald-800 dark:text-emerald-300'
                        : isUntested
                          ? 'bg-neutral-100 dark:bg-neutral-900 text-neutral-400 dark:text-neutral-500'
                          : 'bg-neutral-100 dark:bg-neutral-900 text-neutral-600 dark:text-neutral-400'
                    }`}
                  >
                    {badgeContent}
                  </span>
                </div>

                <h4 className="mt-1 font-body text-[15px] font-semibold text-neutral-900 dark:text-white">
                  {m.title}
                </h4>

                {m.interpretation && (
                  <div
                    className={`mt-1.5 rounded-lg px-3 py-2 text-[13px] leading-snug ${
                      isDerived
                        ? 'bg-emerald-50/70 dark:bg-emerald-950/30 border border-emerald-800/20 dark:border-emerald-400/20 text-neutral-800 dark:text-neutral-200'
                        : 'bg-neutral-50 dark:bg-neutral-950 border border-neutral-200/80 dark:border-neutral-800/80 text-neutral-600 dark:text-neutral-400'
                    }`}
                  >
                    <span className="font-semibold text-neutral-900 dark:text-white">Your result: </span>
                    {m.interpretation}
                  </div>
                )}

                <p className="mt-1.5 text-[13.5px] prose-body text-neutral-600 dark:text-neutral-400 leading-relaxed">
                  {m.story}
                </p>

                <div className="mt-1.5 flex items-center gap-3 text-[11px] text-neutral-400 dark:text-neutral-500 flex-wrap">
                  <span className="font-mono text-[10.5px]">{m.rsid}</span>
                  {m.pmid ? (
                    <a
                      href={`https://pubmed.ncbi.nlm.nih.gov/${m.pmid}/`}
                      target="_blank"
                      rel="noopener noreferrer"
                      className="hover:text-neutral-800 dark:hover:text-neutral-200 underline decoration-neutral-300 dark:decoration-neutral-700 underline-offset-2 transition-colors"
                    >
                      {m.citation ?? `PMID ${m.pmid}`} ↗
                    </a>
                  ) : (
                    m.citation && <span>{m.citation}</span>
                  )}
                </div>
              </div>
            </div>
          )
        })}
      </div>
    </div>
  )
}

// ── The tab ──────────────────────────────────────────────────────────────────

export function AncestryTab() {
  const { data: haplogroups } = useHaplogroups()
  const { data: ancestry } = useAncestry()
  const maternal = journeyFor('maternal', haplogroups?.maternal)
  const paternal = journeyFor('paternal', haplogroups?.paternal)

  return (
    <div className="space-y-4 sm:space-y-6">
      <DeepAncestrySection />
      {haplogroups && !haplogroups.maternal && !haplogroups.paternal && (
        <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 px-4 py-3">
          <h2 className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white">
            Deep Ancestry
          </h2>
          <p className="mt-1.5 text-[13px] prose-body text-neutral-500 dark:text-neutral-400">
            No maternal or paternal lineage has been called from this genome. The maternal line needs
            mitochondrial (chrM) calls and the paternal line needs Y-chromosome (chrY) calls from a male
            genome; a file without them cannot produce either.
          </p>
        </div>
      )}
      {(maternal || paternal) && (
        <div className="grid grid-cols-1 lg:grid-cols-2 gap-4 sm:gap-5">
          {maternal && haplogroups?.maternal && (
            <JourneyTimeline
              title="Maternal journey"
              subtitle="Mitochondrial DNA passes strictly from mother to child unchanged, tracing your mother’s mother’s mothers across thousands of years."
              hg={haplogroups.maternal.haplogroup}
              steps={maternal.steps}
            />
          )}
          {paternal && haplogroups?.paternal && (
            <JourneyTimeline
              title="Paternal journey"
              subtitle="The Y chromosome passes strictly from father to son, tracing your father’s father’s fathers across thousands of years."
              hg={haplogroups.paternal.haplogroup}
              steps={paternal.steps}
            />
          )}
        </div>
      )}
      <GeneticPlacementSection data={ancestry} />
      <RegionalAffinitySection regional={ancestry?.regional_affinity} />
      <ArchaicHeritageSection archaic={ancestry?.archaic_markers} />
      <EvolutionaryAdaptationsSection evo={ancestry?.evolutionary_adaptations} />
    </div>
  )
}
