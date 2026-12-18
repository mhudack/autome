import { memo, useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { forceCollide, forceLink, forceManyBody, forceSimulation, forceX, forceY,
  type SimulationLinkDatum, type SimulationNodeDatum } from 'd3-force'
import { select } from 'd3-selection'
// Adds .transition() to selections; the zoom-to-fit animates through it.
import 'd3-transition'
import { zoom as d3zoom, zoomIdentity, type ZoomBehavior } from 'd3-zoom'
import { useConceptMap, usePlaceConcept, type ConceptEdge, type ConceptMap, type ConceptNode } from '../hooks/useWiki'
import { LoadingSpinner } from '../components/common/LoadingSpinner'
import { EmptyState } from '../components/common/EmptyState'
import { FIELD_CLS, togglePillCls } from '../components/common/controls'
import { ALERT } from '../components/charts/colors'

/**
 * The wiki as a map of concepts. Two kinds of relationship, drawn apart
 * because they are different claims:
 *
 * - Grouped by meaning (dotted): church → religion → Faith & practice, from
 *   wiki_concept_map. Edited in the side panel.
 * - Linked in the notes (solid): concepts linked in the same bullet, nested
 *   under one another, or from one's own page. Counted, never inferred.
 *
 * Each top-level group is a theme with its own patch of the plane; concepts
 * nobody has placed yet collect under "Ungrouped".
 */

const UNGROUPED = '\u0000ungrouped'

interface Pos extends SimulationNodeDatum {
  id: string
  theme: number
  r: number
  isGroup: boolean
}

interface Layout {
  pos: Map<string, Pos>
  themes: { id: string; label: string; size: number }[]
  themeOf: Map<string, number>
  children: Map<string, string[]>
  tree: { s: string; t: string }[]
}

const weight = (e: ConceptEdge) => e.same + e.page + 0.5 * e.nested

// Stable starting points, so the same wiki lays out the same way on every
// load — d3-force is deterministic once its inputs are.
function hash(s: string) {
  let h = 2166136261
  for (let i = 0; i < s.length; i++) h = Math.imul(h ^ s.charCodeAt(i), 16777619)
  return ((h >>> 0) % 10000) / 10000
}

function computeLayout(data: ConceptMap): Layout {
  const byId = new Map(data.nodes.map(n => [n.id, n]))
  const children = new Map<string, string[]>()
  for (const n of data.nodes) {
    if (!n.parent || !byId.has(n.parent)) continue
    if (!children.has(n.parent)) children.set(n.parent, [])
    children.get(n.parent)!.push(n.id)
  }
  const rootOf = (id: string) => {
    let c = byId.get(id)!
    for (let i = 0; i < 16 && c.parent && byId.has(c.parent); i++) c = byId.get(c.parent)!
    return c.id
  }
  const count = new Map<string, number>()
  const themeKey = new Map<string, string>()
  for (const n of data.nodes) {
    const root = rootOf(n.id)
    const t = children.has(root) ? root : UNGROUPED
    themeKey.set(n.id, t)
    count.set(t, (count.get(t) ?? 0) + 1)
  }
  const themeIds = [...count.keys()].sort((a, b) =>
    (a === UNGROUPED ? 1 : 0) - (b === UNGROUPED ? 1 : 0) || count.get(b)! - count.get(a)!)
  const themes = themeIds.map(id => ({
    id, label: id === UNGROUPED ? 'Ungrouped' : byId.get(id)!.label, size: count.get(id)!,
  }))
  const themeIndex = new Map(themeIds.map((id, i) => [id, i]))
  const themeOf = new Map(data.nodes.map(n => [n.id, themeIndex.get(themeKey.get(n.id)!)!]))

  const T = themes.length
  const spread = Math.max(1, Math.sqrt(data.nodes.length / 700))
  const centers = themes.map((_, i) => {
    if (T === 1) return [0, 0]
    const a = -Math.PI / 2 + (i / T) * 2 * Math.PI
    return [Math.cos(a) * 620 * spread, Math.sin(a) * 430 * spread]
  })
  const radius = (n: ConceptNode) => children.has(n.id)
    ? 4 + 1.6 * Math.sqrt(Math.max(n.mentions, 4))
    : 2.2 + 1.1 * Math.sqrt(n.mentions)

  const nodes: Pos[] = data.nodes.map(n => {
    const t = themeOf.get(n.id)!
    const [cx, cy] = centers[t]
    const p: Pos = { id: n.id, theme: t, r: radius(n), isGroup: children.has(n.id),
      x: cx + (hash(n.id) - 0.5) * 140, y: cy + (hash(n.id + '|') - 0.5) * 140 }
    if (themeIds[t] === n.id) { p.fx = cx; p.fy = cy }
    return p
  })
  const pos = new Map(nodes.map(p => [p.id, p]))
  const tree = data.nodes.filter(n => n.parent && byId.has(n.parent)).map(n => ({ s: n.id, t: n.parent! }))

  type L = SimulationLinkDatum<Pos> & { group?: boolean; w?: number }
  const treeLinks: L[] = tree.map(l => ({ source: l.s, target: l.t, group: pos.get(l.s)!.isGroup }))
  const obsLinks: L[] = data.edges.filter(e => e.same + e.page >= 1)
    .map(e => ({ source: e.source, target: e.target, w: weight(e) }))
  const sim = forceSimulation<Pos>(nodes)
    .force('tree', forceLink<Pos, L>(treeLinks).id(d => d.id)
      .distance(l => l.group ? 95 : 26 + 2 * (l.source as Pos).r).strength(l => l.group ? 0.5 : 0.7))
    .force('obs', forceLink<Pos, L>(obsLinks).id(d => d.id).distance(60)
      .strength(l => Math.min(0.04, 0.012 * (l.w ?? 1))))
    .force('charge', forceManyBody<Pos>().strength(n => n.isGroup ? -260 : -26).distanceMax(320))
    .force('collide', forceCollide<Pos>(n => n.r + (n.isGroup ? 6 : 1.5)))
    .force('x', forceX<Pos>(n => centers[n.theme][0]).strength(0.06))
    .force('y', forceY<Pos>(n => centers[n.theme][1]).strength(0.06))
    .stop()
  for (let i = 0; i < 360; i++) sim.tick()
  return { pos, themes, themeOf, children, tree }
}

export default function WikiGraph() {
  const { data, isLoading } = useConceptMap()
  const [params, setParams] = useSearchParams()
  const selected = params.get('c')

  const layout = useMemo(() => (data ? computeLayout(data) : null), [data])
  const byId = useMemo(() => new Map((data?.nodes ?? []).map(n => [n.id, n])), [data])
  const adj = useMemo(() => {
    const m = new Map<string, { id: string; e: ConceptEdge }[]>()
    for (const e of data?.edges ?? []) {
      if (!m.has(e.source)) m.set(e.source, [])
      if (!m.has(e.target)) m.set(e.target, [])
      m.get(e.source)!.push({ id: e.target, e })
      m.get(e.target)!.push({ id: e.source, e })
    }
    return m
  }, [data])

  const sameEdgeCount = useMemo(
    () => (data ? data.edges.reduce((n, e) => n + (e.same ? 1 : 0), 0) : 0),
    [data],
  )

  const choose = useCallback((id: string | null) => {
    setParams((prev) => {
      const next = new URLSearchParams(prev)
      if (id) next.set('c', id); else next.delete('c')
      return next
    }, { replace: true })
  }, [setParams])
  const sel = selected && byId.has(selected) ? selected : null

  return (
    <div className="max-w-7xl mx-auto space-y-3">
      <header className="flex items-center justify-between gap-3 flex-wrap">
        <div>
          <h1 className="text-2xl font-bold text-neutral-900 dark:text-white">Graph</h1>
          <p className="text-sm text-neutral-500 dark:text-neutral-400 tabular-nums">
            {data
              ? `${data.stats.concepts.toLocaleString('en-US')} concepts, ` +
                `${sameEdgeCount.toLocaleString('en-US')} linked in the same bullet`
              : '…'}
          </p>
        </div>
        <Link
          to="/wiki"
          className="px-3 py-1.5 text-sm rounded-full border border-neutral-200 dark:border-neutral-800 text-neutral-700 dark:text-neutral-200 hover:border-neutral-900 dark:hover:border-white"
        >
          ← Back to wiki
        </Link>
      </header>

      {isLoading || !data || !layout ? (
        <div className="h-[60vh] flex items-center justify-center"><LoadingSpinner /></div>
      ) : data.nodes.length === 0 ? (
        <EmptyState
          title="No concepts yet"
          body={<>Link pages by writing a name in double brackets, like <code>[[Sleep]]</code>, and each one becomes a concept here, grouped with the ones it's linked to.</>}
          actions={[{ label: "Today's note", to: '/wiki' }]}
        />
      ) : (
        <div className="rounded-2xl border border-neutral-200 dark:border-neutral-800 bg-white dark:bg-black overflow-hidden">
          <div className="flex items-center justify-end gap-4 px-3 py-2 border-b border-neutral-100 dark:border-neutral-800 text-[10px] uppercase tracking-[0.12em] text-neutral-500 dark:text-neutral-400 whitespace-nowrap">
            <span className="inline-flex items-center gap-1.5">
              <svg width="22" height="4"><line x1="1" y1="2" x2="21" y2="2" className="stroke-neutral-500" strokeWidth="2" strokeLinecap="round" /></svg>
              Linked in notes
            </span>
            <span className="inline-flex items-center gap-1.5">
              <svg width="22" height="4"><line x1="1" y1="2" x2="21" y2="2" className="stroke-neutral-400" strokeWidth="1" strokeDasharray="2 3" /></svg>
              Grouped
            </span>
          </div>
          <div className="flex flex-col lg:flex-row">
            <MapCanvas data={data} byId={byId} layout={layout} adj={adj} selected={sel} theme={null} onSelect={choose} />
            <aside className="lg:w-[340px] shrink-0 border-t lg:border-t-0 lg:border-l border-neutral-200 dark:border-neutral-800 p-4 lg:max-h-[calc(100vh-220px)] overflow-y-auto">
              {sel
                ? <ConceptPanel key={sel} id={sel} data={data} layout={layout} adj={adj} onSelect={choose} />
                : <Overview data={data} layout={layout} theme={null} onSelect={choose} />}
            </aside>
          </div>
        </div>
      )}
    </div>
  )
}

const MapCanvas = memo(function MapCanvas({ data, byId, layout, adj, selected, theme, onSelect }: {
  data: ConceptMap
  byId: Map<string, ConceptNode>
  layout: Layout
  adj: Map<string, { id: string; e: ConceptEdge }[]>
  selected: string | null
  theme: number | null
  onSelect: (id: string | null) => void
}) {
  const svgRef = useRef<SVGSVGElement>(null)
  const gRef = useRef<SVGGElement>(null)
  const zoomRef = useRef<ZoomBehavior<SVGSVGElement, unknown> | null>(null)
  // Labels appear as you zoom in; bucketed so a pinch doesn't re-render the
  // whole map on every frame — the transform itself goes straight to the DOM.
  const [zoomLevel, setZoomLevel] = useState(0)
  const { pos, themes, children, tree } = layout

  useEffect(() => {
    const svg = svgRef.current
    if (!svg) return
    const z = d3zoom<SVGSVGElement, unknown>().scaleExtent([0.2, 8]).on('zoom', ev => {
      gRef.current?.setAttribute('transform', ev.transform.toString())
      const k = ev.transform.k
      setZoomLevel(k > 2.6 ? 2 : k > 1.6 ? 1 : 0)
    })
    zoomRef.current = z
    select(svg).call(z).on('dblclick.zoom', null)
    return () => { select(svg).on('.zoom', null) }
  }, [])

  const focus = useMemo(() => {
    if (!selected) return null
    const nb = new Set((adj.get(selected) ?? []).map(a => a.id))
    const chain = new Set<string>()
    let c: string | null = selected
    for (let i = 0; i < 16 && c; i++) { chain.add(c); c = byId.get(c)?.parent ?? null }
    for (const k of children.get(selected) ?? []) chain.add(k)
    return { nb, chain }
  }, [selected, adj, children, byId])

  // Fit the view to whatever is in play: the selection and everything around
  // it, one theme, or the whole map.
  useEffect(() => {
    const svg = svgRef.current, z = zoomRef.current
    if (!svg || !z) return
    const ids = focus && selected ? [selected, ...focus.nb, ...focus.chain]
      : theme !== null ? [...pos.values()].filter(p => p.theme === theme).map(p => p.id)
      : [...pos.keys()]
    const pts = ids.map(id => pos.get(id)).filter((p): p is Pos => !!p)
    if (!pts.length) return
    const W = svg.clientWidth, H = svg.clientHeight, pad = 50
    const xs = pts.map(p => p.x!), ys = pts.map(p => p.y!)
    const x0 = Math.min(...xs) - pad, x1 = Math.max(...xs) + pad
    const y0 = Math.min(...ys) - pad, y1 = Math.max(...ys) + pad
    const s = Math.min(4, 0.95 * Math.min(W / (x1 - x0), H / (y1 - y0)))
    select(svg).transition().duration(450)
      .call(z.transform, zoomIdentity.translate(W / 2 - s * (x0 + x1) / 2, H / 2 - s * (y0 + y1) / 2).scale(s))
  }, [focus, selected, theme, pos])

  const inPlay = (id: string) => focus
    ? id === selected || focus.nb.has(id) || focus.chain.has(id)
    : theme === null || pos.get(id)?.theme === theme
  const showLabel = (n: ConceptNode, p: Pos) =>
    p.isGroup || n.mentions >= 8 || (zoomLevel >= 1 && n.mentions >= 3) || zoomLevel >= 2 ||
    (focus !== null && inPlay(n.id))

  return (
    <div className="relative flex-1 min-w-0 h-[60vh] lg:h-[calc(100vh-220px)]">
      <svg ref={svgRef} className="w-full h-full block cursor-grab active:cursor-grabbing touch-none"
        onClick={() => onSelect(null)}>
        <g ref={gRef}>
          <g>
            {tree.map(l => {
              const a = pos.get(l.s)!, b = pos.get(l.t)!
              const on = focus ? focus.chain.has(l.s) && focus.chain.has(l.t) : inPlay(l.s)
              return <line key={l.s} x1={a.x} y1={a.y} x2={b.x} y2={b.y}
                className={on ? 'stroke-neutral-300 dark:stroke-neutral-700' : 'stroke-neutral-200 dark:stroke-neutral-900'}
                strokeWidth={1} strokeDasharray="2 3" opacity={on ? 1 : 0.5} />
            })}
          </g>
          <g>
            {data.edges.map(e => {
              const touches = selected !== null && (e.source === selected || e.target === selected)
              const strong = !focus && e.same >= 3 && (theme === null ||
                pos.get(e.source)!.theme === theme || pos.get(e.target)!.theme === theme)
              if (!touches && !strong) return null
              const a = pos.get(e.source)!, b = pos.get(e.target)!
              return <line key={`${e.source}|${e.target}`} x1={a.x} y1={a.y} x2={b.x} y2={b.y}
                className={touches ? 'stroke-neutral-900 dark:stroke-white' : 'stroke-neutral-400 dark:stroke-neutral-600'}
                strokeWidth={Math.min(4, 0.6 + Math.sqrt(weight(e)))} strokeLinecap="round"
                opacity={touches ? 0.55 : 0.45} />
            })}
          </g>
          <g>
            {themes.map((t, i) => {
              const p = pos.get(t.id)
              if (!p) return null
              return <text key={t.id} x={p.x} y={p.y! - p.r - 10} textAnchor="middle"
                className="fill-neutral-900 dark:fill-white stroke-white dark:stroke-black text-[13px] font-bold uppercase tracking-[0.14em] pointer-events-none"
                opacity={theme === null || theme === i ? 0.55 : 0.15}
                style={{ paintOrder: 'stroke' }} strokeWidth={4}>{t.label}</text>
            })}
          </g>
          <g>
            {data.nodes.map(n => {
              const p = pos.get(n.id)!
              const isSel = n.id === selected
              const near = focus?.nb.has(n.id)
              const fill = isSel || near ? 'fill-neutral-900 dark:fill-white'
                : !n.has_page && p.isGroup && n.mentions === 0 ? 'fill-white dark:fill-black'
                : p.isGroup ? 'fill-neutral-500 dark:fill-neutral-400'
                : 'fill-neutral-300 dark:fill-neutral-600'
              return (
                <g key={n.id} transform={`translate(${p.x},${p.y})`} opacity={inPlay(n.id) ? 1 : 0.12}
                  className="cursor-pointer"
                  onClick={ev => { ev.stopPropagation(); onSelect(n.id) }}>
                  <title>{`${n.label} · ${n.mentions ? `${n.mentions} ${n.mentions === 1 ? 'bullet' : 'bullets'}` : 'group'}`}</title>
                  {/* Hit target bigger than the mark. */}
                  <circle r={Math.max(p.r + 4, 9)} fill="transparent" />
                  <circle r={isSel ? p.r + 2 : p.r} className={`${fill} stroke-neutral-500 dark:stroke-neutral-400`}
                    strokeWidth={!n.has_page && p.isGroup && n.mentions === 0 ? 1.5 : 0} />
                </g>
              )
            })}
          </g>
          {/* Labels above every circle, or a big node hides its neighbors' names. */}
          <g className="pointer-events-none stroke-white dark:stroke-black">
            {data.nodes.map(n => {
              const p = pos.get(n.id)!
              if (themes.some(t => t.id === n.id) || !showLabel(n, p)) return null
              const isSel = n.id === selected
              return <text key={n.id} x={p.x} y={p.y! - p.r - 3} textAnchor="middle"
                opacity={inPlay(n.id) ? 1 : 0.12}
                className={isSel ? 'fill-neutral-900 dark:fill-white text-[13px] font-bold'
                  : p.isGroup || focus?.nb.has(n.id) ? 'fill-neutral-900 dark:fill-white text-[11px] font-semibold'
                  : 'fill-neutral-500 dark:fill-neutral-400 text-[10px]'}
                style={{ paintOrder: 'stroke' }} strokeWidth={3} strokeLinejoin="round">{n.label}</text>
            })}
          </g>
        </g>
      </svg>
      <div className="absolute right-3 bottom-3 flex flex-col gap-1">
        {[['+', 1.5], ['−', 1 / 1.5]].map(([g, f]) => (
          <button key={g as string} aria-label={g === '+' ? 'Zoom in' : 'Zoom out'}
            className="w-8 h-8 rounded-full border border-neutral-200 dark:border-neutral-800 bg-white dark:bg-black text-neutral-600 dark:text-neutral-300 hover:border-neutral-900 dark:hover:border-white"
            onClick={() => svgRef.current && zoomRef.current &&
              select(svgRef.current).transition().call(zoomRef.current.scaleBy, f as number)}>
            {g}
          </button>
        ))}
      </div>
    </div>
  )
})

const SEC = 'text-[11px] uppercase tracking-[0.14em] font-semibold text-neutral-500 dark:text-neutral-400 mt-5 mb-2'
const CONCEPT_LINK = 'text-neutral-900 dark:text-white underline decoration-dotted underline-offset-2 hover:decoration-solid cursor-pointer text-left'

function Overview({ data, layout, theme, onSelect }: {
  data: ConceptMap; layout: Layout; theme: number | null; onSelect: (id: string) => void
}) {
  const byId = new Map(data.nodes.map(n => [n.id, n]))
  const shown = layout.themes.map((t, i) => ({ t, i })).filter(({ i }) => theme === null || theme === i)
  return (
    <div>
      {shown.map(({ t, i }) => {
        const groups = t.id === UNGROUPED
          ? data.nodes.filter(n => layout.themeOf.get(n.id) === i).sort((a, b) => b.mentions - a.mentions).slice(0, 40)
          : (layout.children.get(t.id) ?? []).map(id => byId.get(id)!)
              .sort((a, b) => (layout.children.get(b.id)?.length ?? 0) - (layout.children.get(a.id)?.length ?? 0) || b.mentions - a.mentions)
        return (
          <section key={t.id}>
            <div className={`${SEC} ${i === shown[0].i ? 'mt-0' : ''}`}>
              {t.id === UNGROUPED ? t.label
                : <button className="uppercase tracking-[0.14em] hover:text-neutral-900 dark:hover:text-white" onClick={() => onSelect(t.id)}>{t.label}</button>}
            </div>
            <ul className="space-y-1">
              {groups.map(g => (
                <li key={g.id} className="flex items-baseline gap-2 text-sm">
                  <button className={`${CONCEPT_LINK} flex-1 min-w-0 truncate`} onClick={() => onSelect(g.id)}>{g.label}</button>
                  <span className="text-[11px] text-neutral-400 tabular-nums whitespace-nowrap">
                    {layout.children.has(g.id) ? `${layout.children.get(g.id)!.length} under it` : g.mentions || ''}
                  </span>
                </li>
              ))}
            </ul>
          </section>
        )
      })}
    </div>
  )
}

function ConceptPanel({ id, data, layout, adj, onSelect }: {
  id: string
  data: ConceptMap
  layout: Layout
  adj: Map<string, { id: string; e: ConceptEdge }[]>
  onSelect: (id: string) => void
}) {
  const byId = new Map(data.nodes.map(n => [n.id, n]))
  const n = byId.get(id)!
  const chain: ConceptNode[] = []
  for (let c = n.parent ? byId.get(n.parent) : undefined, i = 0; c && i < 16; c = c.parent ? byId.get(c.parent) : undefined, i++) {
    chain.unshift(c)
  }
  const rel = (adj.get(id) ?? []).toSorted((a, b) =>
    weight(b.e) - weight(a.e) || byId.get(b.id)!.mentions - byId.get(a.id)!.mentions)
  const maxW = rel.length ? weight(rel[0].e) : 1
  const kids = layout.children.get(id) ?? []
  const group = (kids.length ? kids : n.parent ? (layout.children.get(n.parent) ?? []).filter(k => k !== id) : [])
    .map(k => byId.get(k)!).sort((a, b) => b.mentions - a.mentions)
  const describe = (e: ConceptEdge) =>
    [e.same && `${e.same}× same`, e.page && `${e.page}× page`, e.nested && `${e.nested}× nested`].filter(Boolean).join(', ')

  return (
    <div>
      <h2 className="text-xl font-bold text-neutral-900 dark:text-white break-words">
        <Link to={`/wiki/${encodeURIComponent(n.label)}`} className="hover:underline underline-offset-4">{n.label}</Link>
      </h2>
      {chain.length > 0 && (
        <div className="text-xs text-neutral-500 dark:text-neutral-400 mt-1">
          {chain.map((c, i) => (
            <span key={c.id}>{i > 0 && ' › '}
              <button className="underline decoration-dotted underline-offset-2 hover:decoration-solid hover:text-neutral-900 dark:hover:text-white" onClick={() => onSelect(c.id)}>{c.label}</button>
            </span>
          ))}
        </div>
      )}
      <div className="flex gap-6 mt-3">
        <div><div className="text-xl font-bold tabular-nums">{n.mentions.toLocaleString('en-US')}</div>
          <div className="text-[10px] uppercase tracking-[0.14em] text-neutral-500">Bullets</div></div>
        <div><div className="text-xl font-bold tabular-nums">{rel.length.toLocaleString('en-US')}</div>
          <div className="text-[10px] uppercase tracking-[0.14em] text-neutral-500">Linked with</div></div>
      </div>

      <div className={SEC}>Linked in your notes</div>
      {rel.length ? (
        <ul className="space-y-1">
          {rel.slice(0, 40).map(a => (
            <li key={a.id} className="flex items-center gap-2 text-sm">
              <button className={`${CONCEPT_LINK} flex-1 min-w-0 truncate`} onClick={() => onSelect(a.id)}>{byId.get(a.id)!.label}</button>
              <span className="h-1 rounded-full bg-neutral-400 dark:bg-neutral-600 shrink-0" style={{ width: Math.max(3, 40 * weight(a.e) / maxW) }} />
              <span className="text-[11px] text-neutral-400 tabular-nums whitespace-nowrap">{describe(a.e)}</span>
            </li>
          ))}
          {rel.length > 40 && <li className="text-xs text-neutral-400">and {rel.length - 40} more</li>}
        </ul>
      ) : <p className="text-sm text-neutral-400">Never linked alongside another concept.</p>}

      <div className={SEC}>{kids.length ? 'Grouped under it' : 'Grouped with it'}</div>
      {group.length ? (
        <div className="flex flex-wrap gap-1.5">
          {group.slice(0, 60).map(g => (
            <button key={g.id} onClick={() => onSelect(g.id)}
              className="px-2 py-0.5 rounded-full border border-neutral-200 dark:border-neutral-800 text-xs text-neutral-600 dark:text-neutral-300 hover:border-neutral-900 dark:hover:border-white">
              {g.label}
            </button>
          ))}
        </div>
      ) : <p className="text-sm text-neutral-400">None.</p>}

      <Placement node={n} data={data} />
    </div>
  )
}

/** Regroup, merge or hide one concept. Every save sends the whole placement,
 *  so a group's typed label rides along rather than being wiped. */
function Placement({ node, data }: { node: ConceptNode; data: ConceptMap }) {
  const place = usePlaceConcept()
  const byId = new Map(data.nodes.map(n => [n.id, n]))
  const [parent, setParent] = useState(node.parent ? byId.get(node.parent)?.label ?? node.parent : '')
  const [merge, setMerge] = useState('')
  const label = node.has_page ? null : node.label
  // Typed text is matched to an existing concept's label; anything else is a
  // new group, created on save.
  const toKey = (v: string) => {
    const t = v.trim()
    const hit = data.nodes.find(n => n.label.toLowerCase() === t.toLowerCase())
    return hit ? hit.id : t
  }
  const save = (body: { parent?: string | null; same_as?: string | null; hidden?: boolean }) =>
    place.mutate({ concept: node.id, label, parent: node.parent, ...body })

  const current = node.parent ? byId.get(node.parent)?.label ?? '' : ''
  return (
    <div className="mt-6 pt-4 border-t border-neutral-100 dark:border-neutral-800 space-y-3">
      <div className={`${SEC} mt-0`}>Group under</div>
      <form className="flex gap-2" onSubmit={e => { e.preventDefault(); save({ parent: parent.trim() ? toKey(parent) : null }) }}>
        <input value={parent} onChange={e => setParent(e.target.value)} list="concept-names"
          placeholder="A concept or a new group"
          className={`${FIELD_CLS} flex-1 min-w-0 text-base sm:text-sm py-1.5`} />
        <button type="submit" disabled={place.isPending || parent.trim() === current}
          className={togglePillCls(true) + ' disabled:opacity-40'}>Save</button>
      </form>
      {place.error && <p className="text-xs" style={{ color: ALERT }}>{(place.error as Error).message}</p>}
      <details className="text-sm">
        <summary className="cursor-pointer text-[11px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400 hover:text-neutral-900 dark:hover:text-white">
          Merge or hide
        </summary>
        <form className="flex gap-2 mt-3" onSubmit={e => { e.preventDefault(); if (merge.trim()) save({ same_as: toKey(merge) }) }}>
          <input value={merge} onChange={e => setMerge(e.target.value)} list="concept-names"
            placeholder={`Same concept as…`}
            className={`${FIELD_CLS} flex-1 min-w-0 text-base sm:text-sm py-1.5`} />
          <button type="submit" disabled={place.isPending || !merge.trim()}
            className={togglePillCls(false) + ' disabled:opacity-40'}>Merge</button>
        </form>
        <button onClick={() => save({ hidden: true })} disabled={place.isPending}
          className="mt-3 px-2.5 py-1 rounded-full text-[10px] uppercase tracking-[0.12em] border border-neutral-200 dark:border-neutral-800 text-neutral-500 hover:border-red-600 hover:text-red-600 dark:hover:border-red-400 dark:hover:text-red-400 transition-colors">
          Hide from the map
        </button>
      </details>
    </div>
  )
}
