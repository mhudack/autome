import { memo, useEffect, useMemo, useRef } from 'react'
import { Link } from 'react-router-dom'
import { useQueryClient } from '@tanstack/react-query'
import {
  useWikiPages,
  prefetchWikiPage,
  prefetchConceptMap,
  schedulePrefetchWikiPage,
  cancelScheduledPrefetch,
  type WikiPageSummary,
} from '../../hooks/useWiki'

const MONTH_YEAR_FMT = new Intl.DateTimeFormat(undefined, { month: 'long', year: 'numeric' })
const WEEKDAY_FMT = new Intl.DateTimeFormat(undefined, { weekday: 'short' })

/** Compact mobile-only strip: Today button and graph link.
 *  The full Sidebar is hidden below lg so the page content can come up —
 *  this restores the most-used jumps. */
export const MobileWikiHeader = memo(function MobileWikiHeader() {
  const qc = useQueryClient()
  const today = localISODate(new Date())

  return (
    <div className="lg:hidden mb-4" data-mobile-wiki-header>
      <div className="flex flex-wrap items-center gap-2">
        <Link
          to={`/wiki/${today}`}
          onMouseEnter={() => schedulePrefetchWikiPage(qc, today)}
          onMouseLeave={cancelScheduledPrefetch}
          onFocus={() => prefetchWikiPage(qc, today)}
          className="px-3 py-1.5 rounded-full bg-neutral-900 dark:bg-white text-white dark:text-black text-[11px] font-medium uppercase tracking-[0.14em] hover:opacity-80 whitespace-nowrap"
        >
          Today
        </Link>
        <Link
          to="/wiki/graph"
          onMouseEnter={() => prefetchConceptMap(qc)}
          onFocus={() => prefetchConceptMap(qc)}
          className="px-3 py-1.5 rounded-full border border-neutral-300 dark:border-neutral-700 text-neutral-700 dark:text-neutral-200 text-[11px] font-medium uppercase tracking-[0.14em] hover:border-neutral-900 dark:hover:border-white whitespace-nowrap"
        >
          Graph
        </Link>
      </div>
    </div>
  )
})

// ─── Sidebar (page list) ──────────────────────────────────────────

export const Sidebar = memo(function Sidebar({ activeTitle }: { activeTitle: string }) {
  const qc = useQueryClient()
  const { data: pages } = useWikiPages()
  const today = localISODate(new Date())

  const { dailyPages, otherPages } = useMemo(() => {
    const daily: WikiPageSummary[] = []
    const other: WikiPageSummary[] = []
    for (const p of pages ?? []) {
      if (p.is_daily) daily.push(p)
      else other.push(p)
    }
    return { dailyPages: daily, otherPages: other }
  }, [pages])

  return (
    <aside className="lg:sticky lg:top-4 lg:self-start space-y-3">
      <div className="grid grid-cols-2 gap-2">
        <Link
          to={`/wiki/${today}`}
          onMouseEnter={() => schedulePrefetchWikiPage(qc, today)}
          onMouseLeave={cancelScheduledPrefetch}
          onFocus={() => prefetchWikiPage(qc, today)}
          className="block px-3 py-2 rounded-full bg-neutral-900 dark:bg-white text-white dark:text-black text-[11px] font-medium uppercase tracking-[0.14em] text-center hover:opacity-80 transition-opacity"
        >
          Today
        </Link>
        <Link
          to="/wiki/graph"
          onMouseEnter={() => prefetchConceptMap(qc)}
          onFocus={() => prefetchConceptMap(qc)}
          className="block px-3 py-2 rounded-full border border-neutral-300 dark:border-neutral-700 text-neutral-700 dark:text-neutral-200 text-[11px] font-medium uppercase tracking-[0.14em] text-center hover:border-neutral-900 dark:hover:border-white transition-colors"
        >
          Graph
        </Link>
      </div>
      {pages && (
        <div className="space-y-3">
          {dailyPages.length > 0 ? (
            <CalendarSpine dailyPages={dailyPages} activeTitle={activeTitle} todayKey={today} />
          ) : (
            <p className="text-xs text-neutral-400">No daily notes yet.</p>
          )}
          {otherPages.length > 0 && (
            <PageGroup title="Pages" pages={otherPages} active={activeTitle} />
          )}
        </div>
      )}
    </aside>
  )
})

// ─── Calendar spine ───────────────────────────────────────────────

// Format a Date as YYYY-MM-DD in *local* time. Using toISOString() here
// converts to UTC and silently shifts the date by a day in any non-UTC
// timezone — e.g. London BST renders local-midnight as the previous UTC
// day, so the calendar spine navigates to the wrong page.
function localISODate(d: Date): string {
  const y = d.getFullYear()
  const m = String(d.getMonth() + 1).padStart(2, '0')
  const day = String(d.getDate()).padStart(2, '0')
  return `${y}-${m}-${day}`
}

interface SpineDay {
  iso: string
  dayNum: string
  weekday: string
  hasNote: boolean
}

interface SpineMonth {
  key: string
  label: string
  days: SpineDay[]
}

const CalendarSpine = memo(function CalendarSpine({
  dailyPages,
  activeTitle,
  todayKey,
}: {
  dailyPages: WikiPageSummary[]
  activeTitle: string
  todayKey: string
}) {
  const qc = useQueryClient()

  // Build the pre-formatted month/day spine once per `(dailyPages, todayKey)`
  // instead of rebuilding `new Date()` and calling `toLocaleDateString` hundreds
  // of times on every page switch.
  const months = useMemo<SpineMonth[]>(() => {
    const present = new Set<string>()
    let minIso: string | null = null
    for (const p of dailyPages) {
      if (/^\d{4}-\d{2}-\d{2}$/.test(p.title)) {
        present.add(p.title)
        if (!minIso || p.title < minIso) minIso = p.title
      }
    }

    const todayDate = new Date(`${todayKey}T00:00:00`)
    const fallback = new Date(todayDate)
    fallback.setDate(fallback.getDate() - 30)
    const minDate = minIso ? new Date(`${minIso}T00:00:00`) : null
    const earliest = minDate && minDate < fallback ? minDate : fallback

    const outDays: Date[] = []
    const cursor = new Date(earliest)
    cursor.setHours(0, 0, 0, 0)
    while (cursor <= todayDate) {
      outDays.push(new Date(cursor))
      cursor.setDate(cursor.getDate() + 1)
    }
    outDays.reverse() // newest first

    const grouped: SpineMonth[] = []
    for (const d of outDays) {
      const iso = localISODate(d)
      const monthKey = iso.slice(0, 7)
      let last = grouped[grouped.length - 1]
      if (!last || last.key !== monthKey) {
        last = { key: monthKey, label: MONTH_YEAR_FMT.format(d), days: [] }
        grouped.push(last)
      }
      last.days.push({
        iso,
        dayNum: String(d.getDate()).padStart(2, '0'),
        weekday: WEEKDAY_FMT.format(d),
        hasNote: present.has(iso),
      })
    }
    return grouped
  }, [dailyPages, todayKey])

  // Auto-scroll today into view on first paint.
  const todayRef = useRef<HTMLLIElement>(null)
  useEffect(() => {
    todayRef.current?.scrollIntoView({ block: 'nearest' })
  }, [])

  return (
    <div>
      <h3 className="text-[11px] uppercase tracking-[0.14em] font-semibold text-neutral-400 dark:text-neutral-500 mb-1 px-1">
        Daily notes
      </h3>
      <div className="max-h-44 overflow-y-auto pr-1">
        {months.map(month => (
          <section key={month.key} className="mb-3">
            <div className="text-[11px] font-semibold text-neutral-500 dark:text-neutral-400 px-1 mb-0.5 sticky top-0 bg-white dark:bg-black uppercase tracking-[0.14em]">
              {month.label}
            </div>
            <ol className="space-y-px">
              {month.days.map(d => {
                const isActive = d.iso === activeTitle
                const isToday = d.iso === todayKey
                const ref = isToday ? todayRef : undefined
                return (
                  <li key={d.iso} ref={ref}>
                    <Link
                      to={`/wiki/${d.iso}`}
                      onMouseEnter={d.hasNote ? () => schedulePrefetchWikiPage(qc, d.iso) : undefined}
                      onMouseLeave={d.hasNote ? cancelScheduledPrefetch : undefined}
                      onFocus={d.hasNote ? () => prefetchWikiPage(qc, d.iso) : undefined}
                      className={`flex items-baseline gap-2 px-2 py-0.5 rounded text-xs leading-tight ${
                        isActive
                          ? 'bg-neutral-900 dark:bg-white text-white dark:text-black font-semibold'
                          : isToday
                            ? 'text-neutral-900 dark:text-white font-semibold hover:bg-neutral-100 dark:hover:bg-neutral-900'
                            : d.hasNote
                              ? 'text-neutral-700 dark:text-neutral-200 hover:bg-neutral-100 dark:hover:bg-neutral-800'
                              : 'text-neutral-400 dark:text-neutral-600 hover:bg-neutral-50 dark:hover:bg-neutral-800/50'
                      }`}
                    >
                      <span className="w-6 tabular-nums text-right">
                        {d.dayNum}
                      </span>
                      <span className="w-7 uppercase text-[10px] text-neutral-400 dark:text-neutral-500">
                        {d.weekday}
                      </span>
                      {/* Continuous dot column draws the "spine"; bigger dot
                          on days with content, smaller for empty. */}
                      <span
                        className={`shrink-0 rounded-full ${
                          d.hasNote
                            ? isActive || isToday
                              ? 'w-1.5 h-1.5 bg-neutral-900 dark:bg-white'
                              : 'w-1.5 h-1.5 bg-neutral-500 dark:bg-neutral-400'
                            : 'w-1 h-1 bg-neutral-200 dark:bg-neutral-700'
                        }`}
                        aria-hidden
                      />
                      {isToday && <span className="text-[10px] uppercase tracking-wider">Today</span>}
                    </Link>
                  </li>
                )
              })}
            </ol>
          </section>
        ))}
      </div>
    </div>
  )
})

const PageGroup = memo(function PageGroup({ title, pages, active }: { title: string; pages: WikiPageSummary[]; active: string }) {
  const qc = useQueryClient()
  return (
    <div>
      <h3 className="text-[11px] uppercase tracking-[0.14em] font-semibold text-neutral-400 dark:text-neutral-500 mb-1 px-1">
        {title}
      </h3>
      <ul className="space-y-0.5">
        {pages.map(p => (
          <li key={p.id}>
            <Link
              to={`/wiki/${encodeURIComponent(p.title)}`}
              onMouseEnter={() => schedulePrefetchWikiPage(qc, p.title)}
              onMouseLeave={cancelScheduledPrefetch}
              onFocus={() => prefetchWikiPage(qc, p.title)}
              className={`block px-2 py-1 rounded text-sm truncate ${
                p.title === active
                  ? 'bg-neutral-900 dark:bg-white text-white dark:text-black'
                  : 'text-neutral-700 dark:text-neutral-300 hover:bg-neutral-100 dark:hover:bg-neutral-800'
              }`}
            >
              {p.title}
            </Link>
          </li>
        ))}
      </ul>
    </div>
  )
})
