import { useState, useEffect, useRef, useCallback, useMemo } from 'react'
import { useNavigate } from 'react-router-dom'
import {
  useUniversalSearch,
  groupResultsBySourceRanked,
  type UniversalSearchResult,
} from '../../hooks/useUniversalSearch'
import { LoadingSpinner } from '../common/LoadingSpinner'

interface UniversalSearchResultsProps {
  query: string
  isOpen: boolean
  onClose: () => void
  onNavigate?: () => void
  inline?: boolean // If true, renders without absolute positioning
  listboxId?: string
  onActiveOptionChange?: (optionId: string | undefined) => void
}

const MAX_PALETTE_ROWS = 24

export function UniversalSearchResults({
  query,
  isOpen,
  onClose,
  onNavigate,
  inline = false,
  listboxId,
  onActiveOptionChange,
}: UniversalSearchResultsProps) {
  const navigate = useNavigate()
  const trimmed = query.trim()

  const { data, isLoading, isFetching, isError } = useUniversalSearch(trimmed, {
    enabled: isOpen && trimmed.length >= 2,
    limit: 6,
    debounceMs: 150,
  })

  // Group results by source ranked by highest relevance so index 0 is always
  // the top hit while keeping every source cleanly separated.
  const { visibleGroups, flatResults, totalGroups } = useMemo(() => {
    if (!data?.results?.length) {
      return { visibleGroups: [], flatResults: [] as UniversalSearchResult[], totalGroups: 0 }
    }
    const ranked = groupResultsBySourceRanked(data.results)
    const perGroupCap = ranked.length <= 1 ? 8 : ranked.length <= 3 ? 5 : 3

    const groups: Array<{
      source: string
      label: string
      totalInGroup: number
      items: Array<{ result: UniversalSearchResult; flatIndex: number }>
    }> = []
    const flat: UniversalSearchResult[] = []

    for (const g of ranked) {
      if (flat.length >= MAX_PALETTE_ROWS) break
      const remaining = MAX_PALETTE_ROWS - flat.length
      const slice = g.results.slice(0, Math.min(perGroupCap, remaining))
      if (!slice.length) continue
      const items = slice.map((result) => {
        const flatIndex = flat.length
        flat.push(result)
        return { result, flatIndex }
      })
      groups.push({
        source: g.source,
        label: g.label,
        totalInGroup: g.totalInGroup,
        items,
      })
    }

    return { visibleGroups: groups, flatResults: flat, totalGroups: ranked.length }
  }, [data?.results])

  const [selectedIndex, setSelectedIndex] = useState(0)
  const resultsRef = useRef<HTMLDivElement>(null)

  const handleResultClick = useCallback(
    (result: UniversalSearchResult) => {
      navigate(result.url)
      onClose()
      onNavigate?.()
    },
    [navigate, onClose, onNavigate],
  )

  const handleGroupMore = useCallback(
    (source: string) => {
      const params = new URLSearchParams({ q: trimmed, sources: source })
      navigate(`/search?${params}`)
      onClose()
      onNavigate?.()
    },
    [navigate, trimmed, onClose, onNavigate],
  )

  // Reset selection when result set changes
  useEffect(() => {
    setSelectedIndex(0)
  }, [data?.query, data?.results])

  // Notify parent combobox of current aria-activedescendant id
  useEffect(() => {
    if (!onActiveOptionChange) return
    if (isOpen && trimmed.length >= 2 && flatResults[selectedIndex]) {
      onActiveOptionChange(`${listboxId ?? 'universal-search'}-opt-${selectedIndex}`)
    } else {
      onActiveOptionChange(undefined)
    }
  }, [isOpen, trimmed.length, flatResults, selectedIndex, listboxId, onActiveOptionChange])

  // Keyboard navigation (IME-safe per ime-safe-enter-submit)
  const handleKeyDown = useCallback(
    (e: KeyboardEvent) => {
      if (!isOpen) return

      if (e.key === 'Escape') {
        e.preventDefault()
        onClose()
        return
      }

      if (!flatResults.length) return

      switch (e.key) {
        case 'ArrowDown':
          e.preventDefault()
          setSelectedIndex((prev) => (prev + 1) % flatResults.length)
          break
        case 'ArrowUp':
          e.preventDefault()
          setSelectedIndex((prev) => (prev - 1 + flatResults.length) % flatResults.length)
          break
        case 'Enter':
          // Shift+Enter is handled by GlobalSearch to open the full /search page.
          // Respect already-handled events and native Enter activation on focused buttons/links.
          if (e.shiftKey || e.defaultPrevented) return
          if (e.isComposing || e.keyCode === 229) return
          if (e.target instanceof HTMLElement && e.target.closest('button, a')) return
          if (flatResults[selectedIndex]) {
            e.preventDefault()
            handleResultClick(flatResults[selectedIndex])
          }
          break
      }
    },
    [isOpen, flatResults, selectedIndex, onClose, handleResultClick],
  )

  useEffect(() => {
    document.addEventListener('keydown', handleKeyDown)
    return () => document.removeEventListener('keydown', handleKeyDown)
  }, [handleKeyDown])

  // Scroll selected item into view
  useEffect(() => {
    const container = resultsRef.current
    if (!container) return
    const selectedEl = container.querySelector(`[data-index="${selectedIndex}"]`)
    if (selectedEl) {
      selectedEl.scrollIntoView({ block: 'nearest' })
    }
  }, [selectedIndex])

  if (!isOpen) return null

  if (trimmed.length < 2) {
    const prompt = (
      <div className="px-4 py-4 space-y-2">
        <p className="text-xs text-neutral-500 dark:text-neutral-400">
          Search across DNA, labs, correlations, narrative, meds &amp; supplements, wiki, workouts, food, health history, and biometrics.
        </p>
        <p className="hidden sm:flex items-center gap-3 text-[10px] uppercase tracking-[0.12em] text-neutral-400 dark:text-neutral-500">
          <span>↑↓ Navigate</span>
          <span>↵ Open</span>
          <span>⇧↵ Full search</span>
          <span>Esc Close</span>
        </p>
      </div>
    )
    if (inline) return prompt
    return (
      <div className="absolute top-full left-0 right-0 mt-2 bg-white dark:bg-black rounded-xl border border-neutral-200 dark:border-neutral-800 z-50">
        {prompt}
      </div>
    )
  }

  const containerClass = inline
    ? 'max-h-[45dvh] sm:max-h-[52vh] overflow-y-auto overscroll-contain'
    : 'absolute top-full left-0 right-0 mt-2 bg-white dark:bg-black rounded-xl border border-neutral-200 dark:border-neutral-800 max-h-[70vh] overflow-y-auto overscroll-contain z-50'

  const showInitialSpinner = isLoading && !data
  const isUpdating = isFetching && Boolean(data)

  return (
    <div
      ref={resultsRef}
      id={listboxId}
      role="listbox"
      aria-label="Search results"
      className={containerClass}
    >
      {showInitialSpinner ? (
        <div className="flex justify-center py-8">
          <LoadingSpinner size="md" />
        </div>
      ) : isError && !data ? (
        <div className="p-4 text-center text-xs text-red-600 dark:text-red-400">
          Search failed. Please try again.
        </div>
      ) : !flatResults.length ? (
        <div className="px-4 py-8 text-center space-y-1">
          <p className="text-sm text-neutral-600 dark:text-neutral-300">
            No results for &ldquo;{trimmed}&rdquo;
          </p>
          <p className="text-xs text-neutral-400 dark:text-neutral-500">
            Try a biomarker, gene, rsID, medication, wiki page, or workout.
          </p>
        </div>
      ) : (
        <>
          <div
            aria-live="polite"
            className="sticky top-0 z-10 flex items-center justify-between px-4 py-2 border-b border-neutral-200 dark:border-neutral-800 bg-neutral-50/95 dark:bg-neutral-950/95 backdrop-blur-sm"
          >
            <p className="text-[10px] uppercase tracking-[0.14em] tabular-nums text-neutral-500 dark:text-neutral-400">
              {data!.total_results.toLocaleString('en-US')}{' '}
              {data!.total_results === 1 ? 'result' : 'results'} across{' '}
              {totalGroups} {totalGroups === 1 ? 'source' : 'sources'}
            </p>
            {isUpdating && (
              <span className="text-[10px] uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500">
                Updating…
              </span>
            )}
          </div>

          <div className={isUpdating ? 'opacity-70 transition-opacity duration-150' : 'transition-opacity duration-150'}>
            {visibleGroups.map((group) => {
              const hiddenCount = group.totalInGroup - group.items.length
              return (
                <div key={group.source} role="group" aria-label={group.label}>
                  <div className="flex items-center justify-between px-4 py-1.5 border-y border-neutral-100 dark:border-neutral-800/80 bg-neutral-50/50 dark:bg-neutral-900/40">
                    <span className="text-[10px] font-semibold uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
                      {group.label}
                    </span>
                    <div className="flex items-center gap-2">
                      {hiddenCount > 0 && (
                        <button
                          type="button"
                          onClick={() => handleGroupMore(group.source)}
                          className="text-[10px] uppercase tracking-[0.12em] text-neutral-500 dark:text-neutral-400 hover:text-neutral-900 dark:hover:text-white underline decoration-dotted underline-offset-2"
                        >
                          +{hiddenCount} more
                        </button>
                      )}
                      <span className="text-[10px] tabular-nums text-neutral-400 dark:text-neutral-500">
                        {group.totalInGroup}
                      </span>
                    </div>
                  </div>

                  <div className="divide-y divide-neutral-100 dark:divide-neutral-800/80">
                    {group.items.map(({ result, flatIndex }) => {
                      const isSelected = flatIndex === selectedIndex
                      const optionId = `${listboxId ?? 'universal-search'}-opt-${flatIndex}`
                      return (
                        <button
                          key={`${result.source}-${result.id}-${flatIndex}`}
                          id={optionId}
                          type="button"
                          role="option"
                          aria-selected={isSelected}
                          data-index={flatIndex}
                          onMouseEnter={() => setSelectedIndex(flatIndex)}
                          onClick={() => handleResultClick(result)}
                          className={`w-full text-left px-4 py-2.5 transition-colors border-l-2 ${
                            isSelected
                              ? 'bg-neutral-100/90 dark:bg-neutral-900 border-neutral-900 dark:border-white'
                              : 'border-transparent hover:bg-neutral-50 dark:hover:bg-neutral-900/60'
                          }`}
                        >
                          <div className="flex items-start justify-between gap-3">
                            <div className="flex-1 min-w-0">
                              <div className="flex items-baseline gap-2 min-w-0">
                                <span className="text-[13px] font-medium text-neutral-900 dark:text-white truncate">
                                  {result.title}
                                </span>
                                {result.subtitle && (
                                  <span className="text-[11px] text-neutral-500 dark:text-neutral-400 truncate shrink-0 max-w-[45%]">
                                    {result.subtitle}
                                  </span>
                                )}
                              </div>
                              {result.snippet && (
                                <p className="mt-0.5 text-xs text-neutral-500 dark:text-neutral-400 line-clamp-1">
                                  {result.snippet}
                                </p>
                              )}
                            </div>

                            {isSelected && (
                              <span
                                aria-hidden="true"
                                className="shrink-0 mt-0.5 text-[11px] text-neutral-500 dark:text-neutral-400"
                              >
                                ↵
                              </span>
                            )}
                          </div>
                        </button>
                      )
                    })}
                  </div>
                </div>
              )
            })}
          </div>

          {!inline && (
            <div className="px-4 py-2 border-t border-neutral-200 dark:border-neutral-800 bg-neutral-50 dark:bg-neutral-950">
              <p className="text-xs text-neutral-400 dark:text-neutral-500">
                Press <kbd className="px-1.5 py-0.5 rounded border border-neutral-200 dark:border-neutral-800 bg-white dark:bg-black text-neutral-700 dark:text-neutral-300">Enter</kbd> to select,{' '}
                <kbd className="px-1.5 py-0.5 rounded border border-neutral-200 dark:border-neutral-800 bg-white dark:bg-black text-neutral-700 dark:text-neutral-300">Esc</kbd> to close
              </p>
            </div>
          )}
        </>
      )}
    </div>
  )
}
