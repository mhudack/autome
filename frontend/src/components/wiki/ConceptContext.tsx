import { memo, type ReactNode } from 'react'
import { Link } from 'react-router-dom'
import { useQueryClient } from '@tanstack/react-query'
import {
  useConceptContext,
  prefetchConceptMap,
  prefetchWikiPage,
  schedulePrefetchWikiPage,
  cancelScheduledPrefetch,
  type ConceptBrief,
} from '../../hooks/useWiki'

/** Where a page sits in the concept map, at the head of its linked
 *  references: the groups it's in, the rest of its group (or what's grouped
 *  under it), and what it's linked alongside in the notes. The same two
 *  claims the map keeps apart — grouped is a judgment, linked is a count —
 *  in the same order the map's side panel uses. */
export const ConceptContext = memo(function ConceptContext({ title }: { title: string }) {
  const qc = useQueryClient()
  const { data } = useConceptContext(title)
  if (!data?.concept) return null
  const { concept, path, members, member_count, children, child_count, related } = data
  const group = children.length ? children : members
  const groupCount = children.length ? child_count : member_count
  if (!path.length && !group.length && !related.length) return null

  const mapHref = (id: string) => `/wiki/graph?c=${encodeURIComponent(id)}`
  const groupIds = new Set(path.map(p => p.id))
  // A group with no page of its own is only a heading; the map is where it
  // means something. Everything else opens as a page, written or not.
  const isMapLink = (c: ConceptBrief) => !c.has_page && groupIds.has(c.id)
  const href = (c: ConceptBrief) =>
    isMapLink(c) ? mapHref(c.id) : `/wiki/${encodeURIComponent(c.label)}`
  const hoverProps = (c: ConceptBrief) =>
    isMapLink(c)
      ? { onMouseEnter: () => prefetchConceptMap(qc), onFocus: () => prefetchConceptMap(qc) }
      : {
          onMouseEnter: () => schedulePrefetchWikiPage(qc, c.label),
          onMouseLeave: cancelScheduledPrefetch,
          onFocus: () => prefetchWikiPage(qc, c.label),
        }

  return (
    <div className="mb-5 pb-4 border-b border-neutral-100 dark:border-neutral-800 space-y-3">
      {path.length > 0 && (
        <Row label="Grouped in" aside={<Link to={mapHref(concept)} onMouseEnter={() => prefetchConceptMap(qc)} className={ASIDE}>Map</Link>}>
          <span className="text-sm text-neutral-700 dark:text-neutral-300">
            {path.map((c, i) => (
              <span key={c.id}>
                {i > 0 && <span className="text-neutral-400"> › </span>}
                <Link to={href(c)} {...hoverProps(c)} className={LINK}>{c.label}</Link>
              </span>
            ))}
          </span>
        </Row>
      )}

      {group.length > 0 && (
        <Row label={children.length ? 'Grouped under it' : 'Grouped with it'}
          aside={!path.length ? <Link to={mapHref(concept)} onMouseEnter={() => prefetchConceptMap(qc)} className={ASIDE}>Map</Link> : undefined}>
          <div className="flex flex-wrap gap-1.5">
            {group.map(c => (
              <Link key={c.id} to={href(c)} {...hoverProps(c)}
                className="px-2 py-0.5 rounded-full border border-neutral-200 dark:border-neutral-800 text-xs text-neutral-600 dark:text-neutral-300 hover:border-neutral-900 dark:hover:border-white">
                {c.label}
              </Link>
            ))}
            {groupCount > group.length && (
              <Link to={mapHref(concept)} onMouseEnter={() => prefetchConceptMap(qc)} className="px-2 py-0.5 text-xs text-neutral-400 hover:text-neutral-900 dark:hover:text-white">
                +{(groupCount - group.length).toLocaleString('en-US')}
              </Link>
            )}
          </div>
        </Row>
      )}

      {related.length > 0 && (
        <Row label="Linked with">
          <div className="flex flex-wrap gap-x-4 gap-y-1 text-sm">
            {related.map(r => (
              <span key={r.id} className="whitespace-nowrap" title={`${r.count} ${r.count === 1 ? 'bullet' : 'bullets'}`}>
                <Link to={href(r)} {...hoverProps(r)} className={LINK}>{r.label}</Link>
                <span className="ml-1 text-[11px] text-neutral-400 tabular-nums">{r.count}</span>
              </span>
            ))}
          </div>
        </Row>
      )}
    </div>
  )
})

const LINK = 'text-neutral-900 dark:text-white underline decoration-dotted underline-offset-2 hover:decoration-solid'
const ASIDE = 'text-[11px] uppercase tracking-[0.14em] text-neutral-400 hover:text-neutral-900 dark:hover:text-white'

function Row({ label, aside, children }: { label: string; aside?: ReactNode; children: ReactNode }) {
  return (
    <div className="sm:grid sm:grid-cols-[8.5rem_1fr_auto] sm:gap-3 sm:items-baseline">
      <div className="flex justify-between items-baseline mb-1 sm:mb-0">
        <span className="text-[11px] uppercase tracking-[0.14em] font-semibold text-neutral-500 dark:text-neutral-400">{label}</span>
        {aside && <span className="sm:hidden">{aside}</span>}
      </div>
      <div className="min-w-0">{children}</div>
      {aside && <div className="hidden sm:block">{aside}</div>}
    </div>
  )
}
