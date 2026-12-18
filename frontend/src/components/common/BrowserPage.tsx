import { useEffect, useRef, type ReactNode } from 'react'
import { useVirtualizer } from '@tanstack/react-virtual'
import { LoadingSpinner } from './LoadingSpinner'

/**
 * The one shape a DNA browser has.
 *
 * Every one of these pages is the same thing: a long list you scroll, a few
 * filters above it, and a count. They had drifted into three different answers
 * — SNPedia scrolled infinitely inside a fixed-height column, Important and
 * Clinical had Previous/Next buttons under a page that grew, ClinGen had its
 * own third set of buttons, and the "Showing X of Y" line appeared above the
 * table on some pages, below it on others, and not at all on Traits.
 *
 * SNPedia's behavior is the reference and this component *is* that behavior,
 * so the pages can't drift apart again:
 *
 *   * The page is a fixed-height flex column. The list scrolls, the filters and
 *     the count stay put. Nothing below the fold moves when you page.
 *   * Rows are virtualized and the next page is fetched as you approach the
 *     end. No Previous/Next: you scroll, which is what the scroll bar already
 *     promised.
 *   * The count sits in two places, and they answer different questions. Beside
 *     the title: how much is there in total. Under the list: how much you're
 *     looking at right now, which is the one that changes when you filter.
 */

export interface BrowserPageProps<T> {
  title: string
  /** Everything there is, before client-side filtering. */
  total: number
  /** Plural noun for the count lines: "variants", "associations", "genes". */
  unit: string
  /**
   * A line or two about what this list is, if it needs one. Sits directly
   * under the title — above the filters, not between the filters and the data
   * they filter, where it read as a caption for the wrong thing.
   */
  description?: ReactNode
  /** The filter bar, if the page has one. Rendered inside the list module. */
  filters?: ReactNode
  /** The column header row. Must use the same widths as `renderRow`. */
  header: ReactNode
  rows: T[]
  renderRow: (row: T, index: number) => ReactNode
  rowKey: (row: T, index: number) => string | number
  isLoading: boolean
  hasNextPage: boolean
  isFetchingNextPage: boolean
  fetchNextPage: () => void
  /** True when client-side filters are narrowing the list. */
  isFiltered?: boolean
  /**
   * How many rows the pages fetched so far hold. Client-side filters and
   * sorts only see these, not the server total, so while a filter is active
   * the count line says "of N loaded" rather than implying the whole set was
   * searched.
   */
  loaded?: number
  emptyMessage?: ReactNode
  /** Row height in px. Rows are absolutely positioned, so this is exact. */
  rowHeight?: number
  /**
   * Height of the whole column. The default leaves room for the app chrome;
   * a page that puts its own furniture above the list (ClinGen's summary
   * cards and tabs) has to say so, or the list runs off the bottom.
   */
  heightClass?: string
}

export function BrowserPage<T>({
  title,
  total,
  unit,
  description,
  filters,
  header,
  rows,
  renderRow,
  rowKey,
  isLoading,
  hasNextPage,
  isFetchingNextPage,
  fetchNextPage,
  isFiltered = false,
  loaded,
  emptyMessage,
  rowHeight = 52,
  heightClass = 'h-[calc(100vh-200px)]',
}: BrowserPageProps<T>) {
  const parentRef = useRef<HTMLDivElement>(null)

  // One extra row when there's more to come — it's the sentinel that trips the
  // fetch below, and it renders as a spinner at the bottom of the list.
  const virtualizer = useVirtualizer({
    count: hasNextPage ? rows.length + 1 : rows.length,
    getScrollElement: () => parentRef.current,
    estimateSize: () => rowHeight,
    overscan: 10,
  })

  // A page that changes its row height (a phone row is taller) re-measures,
  // or rows keep the old positions and overlap.
  useEffect(() => {
    virtualizer.measure()
  }, [rowHeight, virtualizer])

  const virtualItems = virtualizer.getVirtualItems()

  useEffect(() => {
    const lastItem = virtualItems.at(-1)
    if (!lastItem) return
    if (lastItem.index >= rows.length - 1 && hasNextPage && !isFetchingNextPage) {
      fetchNextPage()
    }
  }, [virtualItems, hasNextPage, isFetchingNextPage, rows.length, fetchNextPage])

  const n = (x: number) => x.toLocaleString('en-US')

  return (
    <div className={`flex flex-col ${heightClass}`}>
      {/* `data-page-title` is what the DNA page's tab wrappers hide, since
          the tab already names the list. It used to hide "the first div of
          the first div", which also took the header off any panel a page put
          above its list. */}
      <div data-page-title className="mb-3 flex items-baseline justify-between gap-3 flex-wrap">
        <h1 className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white">
          {title}
        </h1>
        <span className="text-[10px] uppercase tracking-[0.14em] tabular-nums text-neutral-500 dark:text-neutral-400">
          {n(total)} {unit}
        </span>
      </div>

      {description && (
        <div className="prose-body mb-3 text-[13px] text-neutral-500 dark:text-neutral-400">
          {description}
        </div>
      )}

      {/* Filters and the list they filter are one module. */}
      <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 overflow-hidden flex-1 flex flex-col min-h-0">
        {filters && <div className="flex-shrink-0">{filters}</div>}
        <div className="flex-shrink-0">{header}</div>

        {isLoading ? (
          <div className="flex-1 flex items-center justify-center">
            <LoadingSpinner size="lg" />
          </div>
        ) : rows.length === 0 ? (
          <div className="flex-1 flex items-center justify-center px-4 py-8 text-center text-sm text-neutral-500 dark:text-neutral-400">
            {emptyMessage ?? `No ${unit} found.`}
          </div>
        ) : (
          <div ref={parentRef} className="flex-1 overflow-auto">
            <div
              style={{
                height: `${virtualizer.getTotalSize()}px`,
                width: '100%',
                position: 'relative',
              }}
            >
              {virtualItems.map((virtualRow) => {
                const row = rows[virtualRow.index]
                const style: React.CSSProperties = {
                  position: 'absolute',
                  top: 0,
                  left: 0,
                  width: '100%',
                  height: `${virtualRow.size}px`,
                  transform: `translateY(${virtualRow.start}px)`,
                }

                // Past the end of what's loaded: this is the sentinel.
                if (!row) {
                  return (
                    <div
                      key={virtualRow.key}
                      style={style}
                      className="flex items-center justify-center"
                    >
                      <LoadingSpinner size="sm" />
                    </div>
                  )
                }

                return (
                  <div key={rowKey(row, virtualRow.index)} style={style}>
                    {renderRow(row, virtualRow.index)}
                  </div>
                )
              })}
            </div>
          </div>
        )}
      </div>

      {/* What you're looking at, as opposed to what exists. A client-side
          filter only searched the pages fetched so far, and the line says so. */}
      <div className="mt-2 text-center text-[10px] uppercase tracking-[0.14em] tabular-nums text-neutral-500 dark:text-neutral-400">
        {isFiltered && loaded != null
          ? `Showing ${n(rows.length)} of ${n(loaded)} loaded (filtered) · ${n(total)} ${unit} in total`
          : `Showing ${n(rows.length)} of ${n(total)} ${unit}${isFiltered ? ' (filtered)' : ''}`}
        {isFetchingNextPage && ' · loading more'}
      </div>
    </div>
  )
}
