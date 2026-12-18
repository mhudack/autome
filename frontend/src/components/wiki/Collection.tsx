import { lazy, Suspense, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { Link, useNavigate } from 'react-router-dom'
import {
  useAddCollectionItem, useCollection, useDeleteWikiPage, usePageProperties, usePatchCollectionItem,
  usePlaceConcept, useRenameWikiPage, useSetCollectionSchema, useSetPageProperties,
  type Collection, type CollectionField, type CollectionFieldType, type CollectionItem, type CollectionSort,
  type FieldValue, type FieldValues, type SchemaEdit,
} from '../../hooks/useWiki'
import { togglePillCls } from '../common/controls'
import { RenderedBlockContent } from './Outliner'

const CellEditor = lazy(() =>
  import('./CellEditor').then((m) => ({ default: m.CellEditor }))
)

/**
 * Collections: a page that lists the pages grouped under it as a table you
 * work in, the way a Notion database does. Cells edit in place; columns are
 * renamed, added, retyped, sorted, moved, hidden and deleted from their
 * header; rows are added at the foot, reordered by dragging, and removed or
 * deleted from their handle. Each row is still a page — open it to write.
 *
 * Membership is the concept map's grouping, so a row is also under its
 * collection on the Graph page.
 */

const LABEL = 'text-[11px] uppercase tracking-[0.14em] font-semibold text-neutral-500 dark:text-neutral-400'
const PAGE_LINK = 'text-neutral-900 dark:text-white underline decoration-dotted underline-offset-2 hover:decoration-solid'
const MENU = 'z-50 min-w-[15rem] max-h-[70vh] overflow-y-auto rounded-xl border border-neutral-200 dark:border-neutral-800 ' +
  'bg-white dark:bg-black p-1.5 text-sm normal-case tracking-normal font-normal text-neutral-800 dark:text-neutral-100'
const MENU_ITEM = 'w-full text-left px-2.5 py-1.5 rounded-lg hover:bg-neutral-100 dark:hover:bg-neutral-900 ' +
  'disabled:opacity-40 disabled:hover:bg-transparent flex items-center justify-between gap-3'
const MENU_INPUT = 'w-full bg-transparent rounded-lg px-2.5 py-1.5 border border-neutral-200 dark:border-neutral-800 ' +
  'focus:border-neutral-900 dark:focus:border-white focus:outline-none text-base sm:text-sm'
// Editors sit exactly where the text was — no box, no padding of their own —
// so a click doesn't move the words. The cell, not the field, shows that it's
// being edited (ACTIVE_CELL).
const CELL_INPUT = 'w-full bg-transparent p-0 m-0 border-0 focus:outline-none no-focus-ring ' +
  'text-base sm:text-sm leading-6 text-neutral-900 dark:text-white placeholder:text-neutral-300 dark:placeholder:text-neutral-700'
const CELL_TEXT = 'text-sm leading-6 text-neutral-700 dark:text-neutral-300 break-words'
const ACTIVE_CELL = 'outline outline-1 -outline-offset-1 outline-neutral-900 dark:outline-white bg-white dark:bg-black'
const MUTED = 'text-neutral-300 dark:text-neutral-700'

const TYPE_LABEL: Record<CollectionFieldType, string> = {
  text: 'Text', longtext: 'Long text', number: 'Number', date: 'Date', checkbox: 'Checkbox',
  url: 'URL', select: 'Select', concepts: 'People & pages', mentions: 'Last mentioned',
}
const TYPES = Object.keys(TYPE_LABEL) as CollectionFieldType[]
const WIDTH: Record<CollectionFieldType | 'title', string> = {
  title: 'min-w-[13rem]', text: 'min-w-[14rem]', longtext: 'min-w-[18rem]', number: 'min-w-[6rem]',
  date: 'min-w-[8rem]', checkbox: 'min-w-[5rem]', url: 'min-w-[12rem]', select: 'min-w-[8rem]',
  concepts: 'min-w-[11rem]', mentions: 'min-w-[9rem]',
}
const TITLE = '__title'

const wikiHref = (t: string) => `/wiki/${encodeURIComponent(t)}`

function formatDay(d: string, withYear = false) {
  // A daily note's title is the local date; read it as one, not as UTC midnight.
  const [y, m, day] = d.split('-').map(Number)
  const sameYear = y === new Date().getFullYear()
  return new Date(y, m - 1, day).toLocaleDateString('en-US',
    { month: 'short', day: 'numeric', ...(sameYear && !withYear ? {} : { year: 'numeric' }) })
}

/** Parked and killed stay listed — why something was dropped is the useful
 *  part — but shouldn't read as live. Weight, not hue. */
function selectCls(v: string | undefined) {
  const s = v?.toLowerCase()
  if (s === 'killed') return 'text-neutral-400 dark:text-neutral-600 line-through'
  if (s === 'parked') return 'text-neutral-400 dark:text-neutral-500'
  return 'text-neutral-900 dark:text-white font-semibold'
}

function useOutside(ref: React.RefObject<HTMLElement>, onOut: () => void, active: boolean,
                    anchor?: React.RefObject<HTMLElement>) {
  useEffect(() => {
    if (!active) return
    const down = (e: MouseEvent) => {
      const t = e.target as Node
      if (ref.current?.contains(t) || anchor?.current?.contains(t)) return
      onOut()
    }
    const key = (e: KeyboardEvent) => { if (e.key === 'Escape') onOut() }
    document.addEventListener('mousedown', down)
    document.addEventListener('keydown', key)
    return () => { document.removeEventListener('mousedown', down); document.removeEventListener('keydown', key) }
  }, [ref, onOut, active])
}

// ─── Sorting ──────────────────────────────────────────────────────

function sortValue(it: CollectionItem, key: string, fields: CollectionField[]): string | number | null {
  if (key === TITLE) return it.title.toLowerCase()
  const f = fields.find(x => x.key === key)
  if (!f) return null
  if (f.type === 'mentions') return it.last_mentioned
  const v = it.properties[key]
  if (v === undefined) return null
  if (f.type === 'select') return f.options?.indexOf(v as string) ?? null
  if (f.type === 'number') return v as number
  if (f.type === 'checkbox') return v ? 1 : 0
  if (Array.isArray(v)) return v.join(', ').toLowerCase()
  return String(v).toLowerCase()
}

function sortRows(data: Collection): CollectionItem[] {
  const items = [...data.items]
  const s = data.sort
  if (!s) return items // the server's default: stage, then recency
  if (s.key === 'manual') {
    const at = new Map(data.order.map((k, i) => [k, i]))
    return items.sort((a, b) => (at.get(a.key) ?? 1e9) - (at.get(b.key) ?? 1e9))
  }
  const dir = s.dir === 'asc' ? 1 : -1
  return items.sort((a, b) => {
    const x = sortValue(a, s.key, data.fields), y = sortValue(b, s.key, data.fields)
    if (x === y) return 0
    if (x === null) return 1 // empty sinks either way
    if (y === null) return -1
    return (x < y ? -1 : 1) * dir
  })
}

// ─── The table ────────────────────────────────────────────────────

type Cell = { row: string; col: string; at?: { x: number; y: number } | null }

export function CollectionTable({ title }: { title: string }) {
  const { data, isLoading } = useCollection(title, true)
  if (isLoading || !data) return null
  return <Grid data={data} />
}

function Grid({ data: raw }: { data: Collection }) {
  // Every row needs a key: edits, drags and the manual order are all by key.
  // A server one version behind sent rows without one, and `undefined ===
  // undefined` then matched every row to "nothing being edited" and crashed.
  const data = useMemo(() => ({
    ...raw, order: raw.order ?? [],
    items: raw.items.map(it => (it.key ? it : { ...it, key: it.title.toLowerCase() })),
  }), [raw])
  const schema = useSetCollectionSchema(data.title)
  const patch = usePatchCollectionItem(data.title)
  const add = useAddCollectionItem(data.title)
  const rename = useRenameWikiPage()
  const [editing, setEditing] = useState<Cell | null>(null)
  const [menu, setMenu] = useState<string | null>(null) // 'col:<key>' | 'row:<key>' | 'add' | 'hidden'
  const [filter, setFilter] = useState<{ key: string; value: string } | null>(null)
  const [dragKey, setDragKey] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const hiddenBtn = useRef<HTMLButtonElement>(null)
  const addBtn = useRef<HTMLButtonElement>(null)

  const visible = data.fields.filter(f => f.column)
  const hidden = data.fields.filter(f => !f.column)
  const status = data.fields.find(f => f.type === 'select')
  const rows = useMemo(() => {
    const r = sortRows(data)
    return filter ? r.filter(it => it.properties[filter.key] === filter.value) : r
  }, [data, filter])
  const editable = [TITLE, ...visible.filter(f => f.type !== 'mentions' && f.type !== 'checkbox').map(f => f.key)]

  // Every schema edit sends the whole schema, built from what's on screen.
  const edit = (change: Partial<SchemaEdit> & { fields?: SchemaEdit['fields'] }) => {
    setError(null)
    schema.mutate({ fields: data.fields, ...change }, { onError: e => setError((e as Error).message) })
  }
  const setField = (key: string, f: (x: CollectionField) => CollectionField | null, extra: Partial<SchemaEdit> = {}) =>
    edit({ fields: data.fields.map(x => (x.key === key ? f(x) : x)).filter(Boolean) as CollectionField[], ...extra })

  const saveCell = (it: CollectionItem, col: string, v: FieldValue | null) => {
    setError(null)
    if (col === TITLE) {
      const t = String(v ?? '').trim()
      if (t && t !== it.title) rename.mutate({ title: it.title, new_title: t }, { onError: e => setError((e as Error).message) })
      return
    }
    const before = it.properties[col]
    if (JSON.stringify(before ?? null) === JSON.stringify(v ?? null)) return
    patch.mutate({ title: it.title, values: { [col]: v } }, { onError: e => setError((e as Error).message) })
  }
  const moveTo = (from: Cell, dir: 1 | -1) => {
    const i = editable.indexOf(from.col)
    const r = rows.findIndex(x => x.key === from.row)
    let ni = i + dir, nr = r
    if (ni >= editable.length) { ni = 0; nr++ }
    if (ni < 0) { ni = editable.length - 1; nr-- }
    setEditing(rows[nr] ? { row: rows[nr].key, col: editable[ni] } : null)
  }

  const drop = (target: string) => {
    if (!dragKey || dragKey === target) return
    const keys = rows.map(r => r.key).filter(k => k !== dragKey)
    keys.splice(keys.indexOf(target), 0, dragKey)
    setFilter(null)
    edit({ sort: { key: 'manual', dir: 'asc' }, order: keys })
    setDragKey(null)
  }

  return (
    <section className="mt-8">
      <div className="flex items-center gap-2 flex-wrap pb-3">
        <span className={`${LABEL} mr-1`}>{data.item}s</span>
        {status && (
          <>
            <button className={togglePillCls(filter === null)} onClick={() => setFilter(null)}>All {data.items.length}</button>
            {status.options!.map(o => {
              const n = data.items.filter(it => it.properties[status.key] === o).length
              return n ? (
                <button key={o} className={togglePillCls(filter?.value === o)}
                  onClick={() => setFilter(filter?.value === o ? null : { key: status.key, value: o })}>{o} {n}</button>
              ) : null
            })}
          </>
        )}
        <span className="ml-auto flex items-center gap-2">
          {data.sort && (
            <button className="text-[10px] uppercase tracking-[0.12em] text-neutral-400 hover:text-neutral-900 dark:hover:text-white"
              onClick={() => edit({ sort: null })}>
              {data.sort.key === 'manual' ? 'Manual order' : `Sorted by ${data.sort.key === TITLE ? data.title_label : data.fields.find(f => f.key === data.sort!.key)?.label ?? '…'}`} · reset
            </button>
          )}
          {hidden.length > 0 && (
            <span>
              <button ref={hiddenBtn} className="text-[10px] uppercase tracking-[0.12em] text-neutral-400 hover:text-neutral-900 dark:hover:text-white"
                onClick={() => setMenu(menu === 'hidden' ? null : 'hidden')}>{hidden.length} hidden</button>
              {menu === 'hidden' && (
                <Popover anchor={hiddenBtn} onClose={() => setMenu(null)} align="right">
                  {hidden.map(f => (
                    <button key={f.key} className={MENU_ITEM} onClick={() => setField(f.key, x => ({ ...x, column: true }))}>
                      {f.label}<span className="text-[10px] uppercase tracking-[0.12em] text-neutral-400">Show</span>
                    </button>
                  ))}
                </Popover>
              )}
            </span>
          )}
        </span>
      </div>

      {/* Scrolls sideways at any width, as Notion's does: columns are worth
          more at their natural width than squeezed into the page's. */}
      <div className="overflow-x-auto -mx-1 px-1">
        <table className="min-w-full text-sm border-collapse">
          <thead>
            <tr className="border-y border-neutral-200 dark:border-neutral-800">
              <th className="w-7" />
              <HeaderCell label={data.title_label} width={WIDTH.title} open={menu === `col:${TITLE}`}
                sorted={data.sort?.key === TITLE ? data.sort.dir : null}
                onOpen={() => setMenu(menu === `col:${TITLE}` ? null : `col:${TITLE}`)} onClose={() => setMenu(null)}>
                <ColumnMenu title label={data.title_label} sort={data.sort} colKey={TITLE}
                  onRename={l => edit({ title_label: l })}
                  onSort={s => edit({ sort: s })} />
              </HeaderCell>
              {visible.map((f, i) => (
                <HeaderCell key={f.key} label={f.label} width={WIDTH[f.type]} open={menu === `col:${f.key}`}
                  sorted={data.sort?.key === f.key ? data.sort.dir : null} type={f.type}
                  onOpen={() => setMenu(menu === `col:${f.key}` ? null : `col:${f.key}`)} onClose={() => setMenu(null)}>
                  <ColumnMenu field={f} label={f.label} sort={data.sort} colKey={f.key}
                    onRename={l => setField(f.key, x => ({ ...x, label: l }))}
                    onType={t => setField(f.key, x => ({ ...x, type: t, ...(t === 'select' ? { options: x.options ?? [] } : {}) }))}
                    onOptions={(options, renames) => setField(f.key, x => ({ ...x, options }),
                      renames ? { option_renames: { [f.key]: renames } } : {})}
                    onSort={s => edit({ sort: s })}
                    onMove={dir => {
                      // Move among all fields, hidden ones included, so their place is kept.
                      const all = [...data.fields]
                      const at = all.findIndex(x => x.key === f.key)
                      const target = visible[i + dir]
                      if (!target) return
                      const to = all.findIndex(x => x.key === target.key)
                      all.splice(at, 1)
                      all.splice(to, 0, f)
                      edit({ fields: all })
                    }}
                    canMove={{ left: i > 0, right: i < visible.length - 1 }}
                    onHide={() => { setField(f.key, x => ({ ...x, column: false })); setMenu(null) }}
                    onDelete={() => { setField(f.key, () => null); setMenu(null) }} />
                </HeaderCell>
              ))}
              <th className="px-1 text-left align-middle">
                <span className="inline-block">
                  <button ref={addBtn} aria-label="Add a column" title="Add a column"
                    className="w-7 h-7 rounded-full text-neutral-400 hover:text-neutral-900 dark:hover:text-white hover:bg-neutral-100 dark:hover:bg-neutral-900"
                    onClick={() => setMenu(menu === 'add' ? null : 'add')}>+</button>
                  {menu === 'add' && (
                    <Popover anchor={addBtn} onClose={() => setMenu(null)} align="right">
                      <AddColumn onAdd={(label, type) => {
                        edit({ fields: [...data.fields, { key: null, label, type, column: true, ...(type === 'select' ? { options: [] } : {}) }] as SchemaEdit['fields'] })
                        setMenu(null)
                      }} />
                    </Popover>
                  )}
                </span>
              </th>
            </tr>
          </thead>
          <tbody>
            {rows.map(it => (
              <tr key={it.key}
                className={`group border-b border-neutral-100 dark:border-neutral-900 align-top ${dragKey === it.key ? 'opacity-40' : ''}`}
                onDragOver={e => { if (dragKey) e.preventDefault() }}
                onDrop={() => drop(it.key)}>
                <td className="w-7 pt-1.5 relative">
                  <RowHandle item={it} collection={data.title} open={menu === `row:${it.key}`}
                    onOpen={() => setMenu(menu === `row:${it.key}` ? null : `row:${it.key}`)} onClose={() => setMenu(null)}
                    onDragStart={() => setDragKey(it.key)} onDragEnd={() => setDragKey(null)} />
                </td>
                <td className={`${WIDTH.title} px-2 py-1.5 font-semibold ${editing !== null && editing.row === it.key && editing.col === TITLE ? ACTIVE_CELL : ''}`}>
                  <TitleCell item={it} editing={editing !== null && editing.row === it.key && editing.col === TITLE}
                    onEdit={() => setEditing({ row: it.key, col: TITLE })}
                    onDone={(v, move) => { saveCell(it, TITLE, v); move ? moveTo({ row: it.key, col: TITLE }, move) : setEditing(null) }}
                    onCancel={() => setEditing(null)} />
                </td>
                {visible.map(f => (
                  <td key={f.key} className={`${WIDTH[f.type]} px-2 py-1.5 relative ${editing !== null && editing.row === it.key && editing.col === f.key && f.type !== 'select' ? ACTIVE_CELL : ''}`}>
                    <ValueCell field={f} item={it}
                      editing={editing !== null && editing.row === it.key && editing.col === f.key}
                      at={editing?.at ?? null}
                      onEdit={e => setEditing({ row: it.key, col: f.key, at: e ? { x: e.clientX, y: e.clientY } : null })}
                      onSave={v => saveCell(it, f.key, v)}
                      onDone={move => (move ? moveTo({ row: it.key, col: f.key }, move) : setEditing(null))}
                      onNewOption={o => setField(f.key, x => ({ ...x, options: [...(x.options ?? []), o] }))} />
                  </td>
                ))}
                <td />
              </tr>
            ))}
            <NewRow item={data.item} colSpan={visible.length + 2}
              onAdd={t => {
                setError(null)
                add.mutate(
                  { title: t, properties: status?.options?.length && !filter ? { [status.key]: status.options[0] } : filter ? { [filter.key]: filter.value } : {} },
                  { onError: e => setError((e as Error).message) },
                )
              }} />
          </tbody>
        </table>
      </div>
      {error && <p className="mt-2 text-xs text-neutral-500">{error}</p>}
    </section>
  )
}

/** A menu floating over the page, placed under the element that opened it.
 *  Portalled out of the table: the table scrolls sideways, and a scrolling
 *  box clips anything that overflows it, which cut tall menus in half. */
function Popover({ children, onClose, anchor, align = 'left' }: {
  children: React.ReactNode; onClose: () => void; anchor: React.RefObject<HTMLElement>; align?: 'left' | 'right'
}) {
  const ref = useRef<HTMLDivElement>(null)
  const [pos, setPos] = useState<{ top: number; left: number } | null>(null)
  // Callers pass a fresh arrow each render; read it through a ref so the
  // placement effect doesn't re-run (and re-set state) on every render.
  const closeRef = useRef(onClose)
  closeRef.current = onClose
  useOutside(ref, onClose, true, anchor)
  useLayoutEffect(() => {
    const place = () => {
      const a = anchor.current?.getBoundingClientRect()
      const m = ref.current?.getBoundingClientRect()
      if (!a) return
      const w = m?.width ?? 240, h = m?.height ?? 0
      let left = align === 'right' ? a.right - w : a.left
      left = Math.max(8, Math.min(left, window.innerWidth - w - 8))
      // Flip above when there's no room below.
      const below = a.bottom + 4
      const top = below + h > window.innerHeight - 8 && a.top - h - 4 > 8 ? a.top - h - 4 : below
      setPos({ top, left })
    }
    place()
    // Follow the anchor when anything scrolls — including the table nudging
    // itself sideways to show a just-focused cell, which closing on scroll
    // turned into "the menu never opens". Close only once the anchor has
    // left the screen.
    const onScroll = (e: Event) => {
      if (ref.current?.contains(e.target as Node)) return
      const a = anchor.current?.getBoundingClientRect()
      if (!a || a.bottom < 0 || a.top > window.innerHeight) closeRef.current()
      else place()
    }
    window.addEventListener('resize', place)
    window.addEventListener('scroll', onScroll, true)
    return () => { window.removeEventListener('resize', place); window.removeEventListener('scroll', onScroll, true) }
  }, [anchor, align])
  return createPortal(
    // Transparent, not `invisible`, while it measures itself: a hidden
    // element can't take focus, and the search box autofocuses on mount.
    <div ref={ref} className={`${MENU} fixed ${pos ? '' : 'opacity-0 pointer-events-none'}`} style={pos ?? { top: 0, left: 0 }}
      onClick={e => e.stopPropagation()}>{children}</div>,
    document.body,
  )
}

function HeaderCell({ label, width, open, sorted, type, onOpen, onClose, children }: {
  label: string; width: string; open: boolean; sorted: 'asc' | 'desc' | null; type?: CollectionFieldType
  onOpen: () => void; onClose: () => void; children: React.ReactNode
}) {
  const btn = useRef<HTMLButtonElement>(null)
  return (
    <th className={`${width} px-2 py-2 text-left align-bottom font-normal`}>
      <span className="inline-block">
        <button ref={btn} onClick={onOpen} aria-label={`${label} column${type ? `, ${TYPE_LABEL[type]}` : ''}`}
          title={type ? TYPE_LABEL[type] : undefined}
          className={`${LABEL} whitespace-nowrap hover:text-neutral-900 dark:hover:text-white`}>
          {label}{sorted && <span className="ml-1">{sorted === 'asc' ? '↑' : '↓'}</span>}
        </button>
        {open && <Popover anchor={btn} onClose={onClose}>{children}</Popover>}
      </span>
    </th>
  )
}

function ColumnMenu({ title, field, label, sort, colKey, onRename, onType, onOptions, onSort, onMove, canMove, onHide, onDelete }: {
  title?: boolean
  field?: CollectionField
  label: string
  sort: CollectionSort | null
  colKey: string
  onRename: (l: string) => void
  onType?: (t: CollectionFieldType) => void
  onOptions?: (options: string[], renames?: Record<string, string>) => void
  onSort: (s: CollectionSort | null) => void
  onMove?: (dir: 1 | -1) => void
  canMove?: { left: boolean; right: boolean }
  onHide?: () => void
  onDelete?: () => void
}) {
  const [name, setName] = useState(label)
  const [confirm, setConfirm] = useState(false)
  const [typing, setTyping] = useState(false)
  const commit = () => { if (name.trim() && name.trim() !== label) onRename(name.trim()) }
  return (
    <div className="space-y-1">
      <input autoFocus value={name} onChange={e => setName(e.target.value)} onBlur={commit}
        onKeyDown={e => { if (e.key === 'Enter' && !e.nativeEvent.isComposing && e.keyCode !== 229) { commit(); (e.target as HTMLInputElement).blur() } }}
        className={MENU_INPUT} aria-label="Column name" />
      {field && onType && (
        <div>
          <button className={MENU_ITEM} onClick={() => setTyping(!typing)}>
            Type <span className="text-neutral-400">{TYPE_LABEL[field.type]} ▾</span>
          </button>
          {typing && (
            <div className="pl-2 pb-1">
              {TYPES.map(t => (
                <button key={t} className={MENU_ITEM} onClick={() => { onType(t); setTyping(false) }} disabled={t === field.type}>
                  {TYPE_LABEL[t]}{t === field.type && <span className="text-neutral-400">✓</span>}
                </button>
              ))}
              <p className="px-2.5 pt-1 text-xs text-neutral-400">Values that don't fit the new type are cleared.</p>
            </div>
          )}
        </div>
      )}
      {field?.type === 'select' && onOptions && <OptionsEditor options={field.options ?? []} onChange={onOptions} />}
      <div className="border-t border-neutral-100 dark:border-neutral-900 pt-1">
        <button className={MENU_ITEM} onClick={() => onSort({ key: colKey, dir: 'asc' })}>
          Sort ascending {sort?.key === colKey && sort.dir === 'asc' && <span className="text-neutral-400">✓</span>}
        </button>
        <button className={MENU_ITEM} onClick={() => onSort({ key: colKey, dir: 'desc' })}>
          Sort descending {sort?.key === colKey && sort.dir === 'desc' && <span className="text-neutral-400">✓</span>}
        </button>
      </div>
      {!title && (
        <div className="border-t border-neutral-100 dark:border-neutral-900 pt-1">
          <div className="flex gap-1">
            <button className={MENU_ITEM} disabled={!canMove?.left} onClick={() => onMove?.(-1)}>← Move left</button>
            <button className={MENU_ITEM} disabled={!canMove?.right} onClick={() => onMove?.(1)}>Move right →</button>
          </div>
          <button className={MENU_ITEM} onClick={onHide}>Hide from table</button>
          {confirm
            ? <button className={`${MENU_ITEM} text-red-600 dark:text-red-400`} onClick={onDelete}>
                Delete "{label}" and its values?<span className="text-[10px] uppercase tracking-[0.12em]">Yes</span>
              </button>
            : <button className={`${MENU_ITEM} hover:text-red-600 dark:hover:text-red-400`} onClick={() => setConfirm(true)}>Delete column</button>}
        </div>
      )}
    </div>
  )
}

/** A select's options: rename in place (every row with the old name follows),
 *  delete (rows with it are cleared), add. */
function OptionsEditor({ options, onChange }: { options: string[]; onChange: (o: string[], renames?: Record<string, string>) => void }) {
  const [adding, setAdding] = useState('')
  return (
    <div className="border-t border-neutral-100 dark:border-neutral-900 pt-1.5 pb-1 space-y-1">
      <div className={`${LABEL} px-2.5`}>Options</div>
      {options.map((o, i) => (
        <OptionRow key={o} value={o}
          onRename={n => {
            if (!n || options.some((x, j) => j !== i && x.toLowerCase() === n.toLowerCase())) return
            onChange(options.map(x => (x === o ? n : x)), { [o]: n })
          }}
          onDelete={() => onChange(options.filter(x => x !== o))} />
      ))}
      <form className="px-1" onSubmit={e => {
        e.preventDefault()
        const n = adding.trim()
        if (n && !options.some(x => x.toLowerCase() === n.toLowerCase())) onChange([...options, n])
        setAdding('')
      }}>
        <input value={adding} onChange={e => setAdding(e.target.value)} placeholder="Add an option" className={MENU_INPUT} />
      </form>
    </div>
  )
}

function OptionRow({ value, onRename, onDelete }: { value: string; onRename: (n: string) => void; onDelete: () => void }) {
  const [v, setV] = useState(value)
  return (
    <div className="flex items-center gap-1 px-1">
      <input value={v} onChange={e => setV(e.target.value)}
        onBlur={() => { if (v.trim() !== value) onRename(v.trim()) }}
        onKeyDown={e => { if (e.key === 'Enter' && !e.nativeEvent.isComposing && e.keyCode !== 229) (e.target as HTMLInputElement).blur() }}
        className={`${MENU_INPUT} py-1`} aria-label={`Option ${value}`} />
      <button aria-label={`Delete option ${value}`} onClick={onDelete}
        className="w-7 h-7 shrink-0 rounded-lg text-neutral-400 hover:text-red-600 dark:hover:text-red-400">×</button>
    </div>
  )
}

function AddColumn({ onAdd }: { onAdd: (label: string, type: CollectionFieldType) => void }) {
  const [label, setLabel] = useState('')
  const [type, setType] = useState<CollectionFieldType>('text')
  return (
    <form className="space-y-1.5" onSubmit={e => { e.preventDefault(); if (label.trim()) onAdd(label.trim(), type) }}>
      <input autoFocus value={label} onChange={e => setLabel(e.target.value)} placeholder="Column name" className={MENU_INPUT} />
      <div className="grid grid-cols-2 gap-1">
        {TYPES.map(t => (
          <button type="button" key={t} onClick={() => setType(t)}
            className={`text-left px-2.5 py-1.5 rounded-lg text-xs ${type === t ? 'bg-neutral-900 dark:bg-white text-white dark:text-black' : 'hover:bg-neutral-100 dark:hover:bg-neutral-900'}`}>
            {TYPE_LABEL[t]}
          </button>
        ))}
      </div>
      <button type="submit" disabled={!label.trim()} className={`${togglePillCls(true)} w-full disabled:opacity-40`}>Add column</button>
    </form>
  )
}

function RowHandle({ item, collection, open, onOpen, onClose, onDragStart, onDragEnd }: {
  item: CollectionItem; collection: string; open: boolean
  onOpen: () => void; onClose: () => void; onDragStart: () => void; onDragEnd: () => void
}) {
  const navigate = useNavigate()
  const place = usePlaceConcept()
  const del = useDeleteWikiPage()
  const [confirm, setConfirm] = useState(false)
  const btn = useRef<HTMLButtonElement>(null)
  return (
    <span className="block">
      <button ref={btn} draggable onDragStart={e => { e.dataTransfer.effectAllowed = 'move'; onDragStart() }} onDragEnd={onDragEnd}
        onClick={onOpen} aria-label={`Row options for ${item.title}`} title="Drag to reorder · click for options"
        className="w-6 h-7 rounded-md text-neutral-300 dark:text-neutral-700 opacity-100 sm:opacity-0 group-hover:opacity-100 focus:opacity-100 hover:text-neutral-900 dark:hover:text-white hover:bg-neutral-100 dark:hover:bg-neutral-900 cursor-grab active:cursor-grabbing">⠿</button>
      {open && (
        <Popover anchor={btn} onClose={onClose}>
          <button className={MENU_ITEM} onClick={() => navigate(wikiHref(item.title))}>Open page</button>
          <button className={MENU_ITEM} onClick={() => { place.mutate({ concept: item.key, parent: null }); onClose() }}>
            Remove from {collection}
          </button>
          {confirm
            ? <button className={`${MENU_ITEM} text-red-600 dark:text-red-400`}
                onClick={() => { del.mutate(item.title); onClose() }}>
                Delete the page "{item.title}"?<span className="text-[10px] uppercase tracking-[0.12em]">Yes</span>
              </button>
            : <button className={`${MENU_ITEM} hover:text-red-600 dark:hover:text-red-400`} onClick={() => setConfirm(true)}>Delete page</button>}
        </Popover>
      )}
    </span>
  )
}

function TitleCell({ item, editing, onEdit, onDone, onCancel }: {
  item: CollectionItem; editing: boolean
  onEdit: () => void; onDone: (v: string, move?: 1 | -1) => void; onCancel: () => void
}) {
  if (editing) return <TextEditor initial={item.title} onDone={onDone} onCancel={onCancel} />
  return (
    <div className="flex items-baseline gap-2 min-h-[1.75rem] cursor-text" onClick={onEdit}>
      <Link to={wikiHref(item.title)} onClick={e => e.stopPropagation()} className={PAGE_LINK}>{item.title}</Link>
      <span className="flex-1" />
    </div>
  )
}

function ValueCell({ field, item, editing, at, onEdit, onSave, onDone, onNewOption }: {
  field: CollectionField; item: CollectionItem; editing: boolean; at: { x: number; y: number } | null
  onEdit: (e?: React.MouseEvent) => void; onSave: (v: FieldValue | null) => void; onDone: (move?: 1 | -1) => void
  onNewOption: (o: string) => void
}) {
  const v = item.properties[field.key]
  if (field.type === 'mentions') {
    if (!item.last_mentioned) return <span className={MUTED}>—</span>
    return (
      <span className="tabular-nums whitespace-nowrap">
        <Link to={wikiHref(item.last_mentioned)} className={PAGE_LINK}>{formatDay(item.last_mentioned)}</Link>
        <span className="text-neutral-400"> · {item.mentions}×</span>
      </span>
    )
  }
  if (field.type === 'checkbox') {
    return (
      <button role="checkbox" aria-checked={!!v} aria-label={field.label} onClick={() => onSave(v ? null : true)}
        className={`mt-1 w-4 h-4 rounded border flex items-center justify-center text-[10px] leading-none ${v
          ? 'bg-neutral-900 dark:bg-white border-neutral-900 dark:border-white text-white dark:text-black'
          : 'border-neutral-300 dark:border-neutral-700 hover:border-neutral-900 dark:hover:border-white'}`}>
        {v ? '✓' : ''}
      </button>
    )
  }
  if (editing) {
    if (field.type === 'select') {
      return <SelectEditor field={field} value={v as string | undefined}
        onPick={o => { onSave(o); onDone() }} onCreate={o => { onNewOption(o); onSave(o); onDone() }} onCancel={() => onDone()} />
    }
    if (field.type === 'text' || field.type === 'longtext') {
      return (
        <Suspense fallback={<span className={`${CELL_TEXT} text-neutral-400`}>{(v as string | undefined) ?? ''}</span>}>
          <CellEditor initial={(v as string | undefined) ?? ''} at={at} className={`${CELL_TEXT} text-neutral-900 dark:text-white`}
            onSave={md => onSave(md || null)} onExit={move => onDone(move)} />
        </Suspense>
      )
    }
    const initial = Array.isArray(v) ? v.join(', ') : v === undefined ? '' : String(v)
    const parse = (s: string): FieldValue | null => {
      const t = s.trim()
      if (!t) return null
      if (field.type === 'concepts') return t.split(',').map(x => x.trim()).filter(Boolean)
      if (field.type === 'number') { const n = Number(t.replace(/,/g, '')); return Number.isFinite(n) ? n : t }
      return t
    }
    return <TextEditor initial={initial}
      type={field.type === 'number' ? 'text' : field.type === 'date' ? 'date' : 'text'}
      inputMode={field.type === 'number' ? 'decimal' : undefined}
      placeholder={field.type === 'concepts' ? 'Names, comma-separated' : field.type === 'url' ? 'https://…' : ''}
      onDone={(s, move) => { onSave(parse(s)); onDone(move) }} onCancel={() => onDone()} />
  }
  return (
    <div className="min-h-[1.5rem] cursor-text" onClick={e => onEdit(e)}>
      <Display field={field} value={v} />
    </div>
  )
}

function Display({ field, value }: { field: CollectionField; value: FieldValue | undefined }) {
  if (value === undefined || value === '' || (Array.isArray(value) && !value.length)) return <span className={MUTED}>—</span>
  switch (field.type) {
    case 'select':
      return <span className={`text-[11px] uppercase tracking-[0.12em] ${selectCls(value as string)}`}>{value as string}</span>
    case 'concepts':
      return (
        <span>{(value as string[]).map((n, i) => (
          <span key={n}>{i > 0 && ', '}<Link to={wikiHref(n)} onClick={e => e.stopPropagation()} className={PAGE_LINK}>{n}</Link></span>
        ))}</span>
      )
    case 'url':
      return <a href={value as string} target="_blank" rel="noopener noreferrer" onClick={e => e.stopPropagation()}
        className={`${PAGE_LINK} break-all`}>{(value as string).replace(/^https?:\/\//, '')}</a>
    case 'number':
      return <span className="tabular-nums">{(value as number).toLocaleString('en-US')}</span>
    case 'date':
      return <span className="tabular-nums whitespace-nowrap">{formatDay(value as string, true)}</span>
    case 'text':
    case 'longtext':
      // Rendered the way the editor will show it (bold, links, [[pages]]),
      // so clicking in changes nothing but the caret.
      return <div className={`${CELL_TEXT} diary-markdown cell-doc`}><RenderedBlockContent content={value as string} /></div>
    default:
      return <span className={CELL_TEXT}>{String(value)}</span>
  }
}

/** The in-cell editor. Enter saves (Shift+Enter is a new line in long text);
 *  Tab saves and moves on; Escape puts it back; clicking away saves. */
function TextEditor({ initial, onDone, onCancel, multiline, type = 'text', inputMode, placeholder }: {
  initial: string; onDone: (v: string, move?: 1 | -1) => void; onCancel: () => void
  multiline?: boolean; type?: string; inputMode?: 'decimal'; placeholder?: string
}) {
  const [v, setV] = useState(initial)
  const done = useRef(false)
  const ta = useRef<HTMLTextAreaElement>(null)
  useLayoutEffect(() => {
    const el = ta.current
    if (!el) return
    el.style.height = 'auto'
    el.style.height = `${el.scrollHeight}px`
  }, [v])
  const finish = (move?: 1 | -1) => { if (done.current) return; done.current = true; onDone(v, move) }
  const keys = (e: React.KeyboardEvent) => {
    if (e.key === 'Escape') { done.current = true; onCancel() }
    else if (e.key === 'Tab') { e.preventDefault(); finish(e.shiftKey ? -1 : 1) }
    else if (e.key === 'Enter' && !(multiline && e.shiftKey)) {
      if (e.nativeEvent.isComposing || e.keyCode === 229) return
      e.preventDefault(); finish()
    }
  }
  return multiline
    ? <textarea ref={ta} autoFocus rows={1} value={v} placeholder={placeholder} onChange={e => setV(e.target.value)}
        onKeyDown={keys} onBlur={() => finish()} className={`${CELL_INPUT} resize-none overflow-hidden`}
        onFocus={e => e.currentTarget.setSelectionRange(e.currentTarget.value.length, e.currentTarget.value.length)} />
    : <input autoFocus type={type} inputMode={inputMode} value={v} placeholder={placeholder} onChange={e => setV(e.target.value)}
        onKeyDown={keys} onBlur={() => finish()} className={CELL_INPUT} />
}

/** Pick an option, or type one that doesn't exist and press Enter to add it. */
function SelectEditor({ field, value, onPick, onCreate, onCancel }: {
  field: CollectionField; value: string | undefined
  onPick: (o: string | null) => void; onCreate: (o: string) => void; onCancel: () => void
}) {
  const [q, setQ] = useState('')
  const cell = useRef<HTMLSpanElement>(null)
  const opts = (field.options ?? []).filter(o => o.toLowerCase().includes(q.trim().toLowerCase()))
  const exact = (field.options ?? []).find(o => o.toLowerCase() === q.trim().toLowerCase())
  return (
    <>
    <span ref={cell} className="block min-h-[1.75rem]">
      {value ? <span className={`text-[11px] uppercase tracking-[0.12em] ${selectCls(value)}`}>{value}</span> : null}
    </span>
    <Popover anchor={cell} onClose={onCancel}>
      <input autoFocus value={q} onChange={e => setQ(e.target.value)} placeholder="Find or add an option"
        onKeyDown={e => {
          if (e.key === 'Enter') {
            if (e.nativeEvent.isComposing || e.keyCode === 229) return
            e.preventDefault()
            // The first match wins ("explor" is exploring); a new option
            // only when nothing matches, so a typo-length prefix never mints one.
            if (exact) onPick(exact)
            else if (opts[0]) onPick(opts[0])
            else if (q.trim()) onCreate(q.trim())
          }
        }}
        className={MENU_INPUT} />
      <div className="mt-1 max-h-60 overflow-y-auto">
        {opts.map((o, i) => (
          <button key={o} className={`${MENU_ITEM} ${i === 0 && q.trim() ? 'bg-neutral-100 dark:bg-neutral-900' : ''}`} onClick={() => onPick(o)}>
            <span className={`text-[11px] uppercase tracking-[0.12em] ${selectCls(o)}`}>{o}</span>
            {o === value && <span className="text-neutral-400">✓</span>}
          </button>
        ))}
        {q.trim() && !exact && (
          <button className={`${MENU_ITEM} ${opts.length ? '' : 'bg-neutral-100 dark:bg-neutral-900'}`} onClick={() => onCreate(q.trim())}>
            Add "{q.trim()}"
          </button>
        )}
        {value && <button className={`${MENU_ITEM} text-neutral-400`} onClick={() => onPick(null)}>Clear</button>}
      </div>
    </Popover>
    </>
  )
}

function NewRow({ item, colSpan, onAdd }: { item: string; colSpan: number; onAdd: (t: string) => void }) {
  const [open, setOpen] = useState(false)
  const [v, setV] = useState('')
  if (!open) {
    return (
      <tr>
        <td />
        <td colSpan={colSpan} className="px-2 py-2">
          <button onClick={() => setOpen(true)}
            className="text-[11px] uppercase tracking-[0.12em] text-neutral-400 hover:text-neutral-900 dark:hover:text-white">
            + New {item}
          </button>
        </td>
      </tr>
    )
  }
  // Stays open after each one, so a list can be typed in one go.
  return (
    <tr>
      <td />
      <td className={`${WIDTH.title} px-2 py-1.5`}>
        {/* Never disabled while a save is in flight: disabling drops focus,
            and the next row typed straight after went nowhere. */}
        <input autoFocus value={v} placeholder={`Name the ${item}`} onChange={e => setV(e.target.value)}
          onKeyDown={e => {
            if (e.key === 'Enter' && !e.nativeEvent.isComposing && e.keyCode !== 229 && v.trim()) { onAdd(v.trim()); setV('') }
            if (e.key === 'Escape') { setOpen(false); setV('') }
          }}
          onBlur={() => { if (v.trim()) onAdd(v.trim()); setV(''); setOpen(false) }}
          className={CELL_INPUT} />
      </td>
      <td colSpan={colSpan - 1} />
    </tr>
  )
}

// ─── The field ledger, on a member page ───────────────────────────

/** Fields above the page's writing: label left, value right. Everything
 *  saves on its own — a pill or box on click, text on blur — no edit mode. */
export function PageFields({ title }: { title: string }) {
  const { data } = usePageProperties(title)
  const coll = data?.collection ?? null
  const set = useSetPageProperties(title, coll?.title ?? null)
  const schema = useSetCollectionSchema(coll?.title ?? '')
  if (!coll) return null
  const values = (data?.properties ?? {}) as FieldValues
  const save = (key: string, v: FieldValue | null) => {
    const next: FieldValues = { ...values }
    if (v === null || v === '' || (Array.isArray(v) && !v.length)) delete next[key]
    else next[key] = v
    set.mutate(next)
  }
  const fields = coll.fields.filter(f => f.type !== 'mentions')
  return (
    <div className="mb-5 rounded-xl border border-neutral-200 dark:border-neutral-800 divide-y divide-neutral-100 dark:divide-neutral-900">
      <div className="px-3 py-2 text-xs text-neutral-500">
        In <Link to={wikiHref(coll.title)} className={PAGE_LINK}>{coll.title}</Link>
      </div>
      {fields.map(f => (
        <div key={f.key} className="px-3 py-2 grid sm:grid-cols-[8.5rem_1fr] gap-x-3 gap-y-1 items-start">
          <div className={`${LABEL} sm:pt-1.5`}>{f.label}</div>
          <LedgerField field={f} value={values[f.key]} onSave={v => save(f.key, v)}
            onNewOption={o => schema.mutate({ fields: coll.fields.map(x => (x.key === f.key ? { ...x, options: [...(x.options ?? []), o] } : x)) })} />
        </div>
      ))}
      {set.error && <p className="px-3 py-2 text-xs text-neutral-500">{(set.error as Error).message}</p>}
    </div>
  )
}

function LedgerField({ field, value, onSave, onNewOption }: {
  field: CollectionField; value: FieldValue | undefined
  onSave: (v: FieldValue | null) => void; onNewOption: (o: string) => void
}) {
  if (field.type === 'select') {
    return (
      <div className="flex flex-wrap gap-1.5 items-center">
        {(field.options ?? []).map(o => (
          <button key={o} className={togglePillCls(value === o)} onClick={() => onSave(value === o ? null : o)}>{o}</button>
        ))}
        <NewOptionPill onAdd={o => { onNewOption(o); onSave(o) }} />
      </div>
    )
  }
  if (field.type === 'checkbox') {
    return (
      <button role="checkbox" aria-checked={!!value} aria-label={field.label} onClick={() => onSave(value ? null : true)}
        className={`mt-1 w-4 h-4 rounded border flex items-center justify-center text-[10px] leading-none ${value
          ? 'bg-neutral-900 dark:bg-white border-neutral-900 dark:border-white text-white dark:text-black'
          : 'border-neutral-300 dark:border-neutral-700 hover:border-neutral-900 dark:hover:border-white'}`}>
        {value ? '✓' : ''}
      </button>
    )
  }
  const text = Array.isArray(value) ? value.join(', ') : value === undefined ? '' : String(value)
  return (
    <LedgerText value={text} multiline={field.type === 'longtext'} type={field.type === 'date' ? 'date' : 'text'}
      placeholder={field.type === 'concepts' ? 'Names, comma-separated' : field.type === 'url' ? 'https://…' : 'Add…'}
      onSave={s => {
        const t = s.trim()
        if (!t) return onSave(null)
        if (field.type === 'concepts') return onSave(t.split(',').map(x => x.trim()).filter(Boolean))
        if (field.type === 'number') { const n = Number(t.replace(/,/g, '')); return onSave(Number.isFinite(n) ? n : t) }
        onSave(t)
      }} />
  )
}

function NewOptionPill({ onAdd }: { onAdd: (o: string) => void }) {
  const [open, setOpen] = useState(false)
  const [v, setV] = useState('')
  if (!open) {
    return <button onClick={() => setOpen(true)} className="text-[10px] uppercase tracking-[0.12em] text-neutral-400 hover:text-neutral-900 dark:hover:text-white px-1">+ option</button>
  }
  return (
    <input autoFocus value={v} onChange={e => setV(e.target.value)} placeholder="New option"
      onKeyDown={e => {
        if (e.key === 'Enter' && !e.nativeEvent.isComposing && e.keyCode !== 229 && v.trim()) { onAdd(v.trim()); setV(''); setOpen(false) }
        if (e.key === 'Escape') { setV(''); setOpen(false) }
      }}
      onBlur={() => { setV(''); setOpen(false) }}
      className="px-2.5 py-1 rounded-full text-base sm:text-[11px] border border-neutral-900 dark:border-white bg-transparent focus:outline-none w-32" />
  )
}

/** Text that saves on blur. Borderless until hovered or focused: these are
 *  lines in a ledger, and a box around every empty one is a form to fill in. */
function LedgerText({ value, onSave, multiline, type, placeholder }: {
  value: string; onSave: (v: string) => void; multiline: boolean; type: string; placeholder: string
}) {
  const [draft, setDraft] = useState(value)
  const ref = useRef<HTMLTextAreaElement>(null)
  useEffect(() => { setDraft(value) }, [value])
  useLayoutEffect(() => {
    const el = ref.current
    if (!el) return
    el.style.height = 'auto'
    el.style.height = `${el.scrollHeight}px`
  }, [draft])
  const cls = 'w-full bg-transparent rounded-lg px-2 py-1 -mx-2 text-base sm:text-sm text-neutral-900 dark:text-white ' +
    'placeholder:text-neutral-300 dark:placeholder:text-neutral-700 border border-transparent ' +
    'hover:border-neutral-200 dark:hover:border-neutral-800 focus:border-neutral-900 dark:focus:border-white focus:outline-none resize-none overflow-hidden'
  const commit = () => { if (draft.trim() !== value.trim()) onSave(draft.trim()) }
  return multiline
    ? <textarea ref={ref} rows={1} value={draft} placeholder={placeholder} className={cls}
        onChange={e => setDraft(e.target.value)} onBlur={commit} />
    : <input type={type} value={draft} placeholder={placeholder} className={cls}
        onChange={e => setDraft(e.target.value)} onBlur={commit}
        onKeyDown={e => { if (e.key === 'Enter' && !e.nativeEvent.isComposing && e.keyCode !== 229) (e.target as HTMLInputElement).blur() }} />
}

/** The table, when this page is a collection. */
export function PageCollection({ title }: { title: string }) {
  const { data } = usePageProperties(title)
  if (data?.properties.view !== 'collection') return null
  return <CollectionTable title={title} />
}
