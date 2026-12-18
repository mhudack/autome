import { useEffect, useId, useMemo, useRef, useState } from 'react'
import { useSearchParams, Link } from 'react-router-dom'
import {
  ALL_SEARCH_SOURCES,
  useUniversalSearch,
  groupResultsBySourceRanked,
  getSourceShortLabel,
  type SearchSourceMeta,
  type UniversalSearchResult,
} from '../hooks/useUniversalSearch'
import { useHabitsEnabled } from '../hooks/useHabitsEnabled'
import { useGlp1Enabled } from '../hooks/useGlp1Enabled'
import { useGratitudeEnabled } from '../hooks/useGratitude'
import { useFeatures } from '../hooks/useFeatures'
import { LoadingSpinner } from '../components/common/LoadingSpinner'
import {
  ACTION_PILL_CLS,
  FILTER_BAR_CLS,
  SEARCH_CLS,
  togglePillCls,
} from '../components/common/controls'

/**
 * Universal search: one box, every source, results grouped cleanly per source.
 * Same monochrome editorial idiom as every browser in THEME.md — small-caps
 * headings, hairline filter rail inside the module card, ink pills for source
 * filters, mono rows divided by hairlines.
 */

function ResultRow({ result }: { result: UniversalSearchResult }) {
  return (
    <Link
      to={result.url}
      className="block px-4 py-3 border-b border-neutral-100 dark:border-neutral-800 last:border-b-0 hover:bg-neutral-50 dark:hover:bg-neutral-900/60 transition-colors"
    >
      <div className="flex items-baseline justify-between gap-3">
        <span className="text-sm font-medium text-neutral-900 dark:text-white truncate">
          {result.title}
        </span>
        <span className="shrink-0 text-[10px] uppercase tracking-[0.12em] text-neutral-400 dark:text-neutral-500">
          {result.source_label}
        </span>
      </div>
      {result.subtitle && (
        <p className="mt-0.5 text-xs text-neutral-600 dark:text-neutral-400 truncate">
          {result.subtitle}
        </p>
      )}
      {result.snippet && (
        <p className="mt-1 text-xs leading-relaxed text-neutral-500 dark:text-neutral-400 line-clamp-2">
          {result.snippet}
        </p>
      )}
    </Link>
  )
}

function parseSourcesParam(raw: string | null): string[] {
  if (!raw) return []
  return raw
    .split(',')
    .map((s) => s.trim())
    .filter(Boolean)
}

export default function Search() {
  const habitsOn = useHabitsEnabled() !== false
  const glp1On = useGlp1Enabled() === true
  const gratitudeOn = useGratitudeEnabled() === true
  const { data: features } = useFeatures()
  const mikeOnly = !!features?.mike_only

  const inputId = useId()
  const inputRef = useRef<HTMLInputElement>(null)
  const [searchParams, setSearchParams] = useSearchParams()

  const queryParam = searchParams.get('q') || ''
  const sourcesParam = searchParams.get('sources') || ''

  const [query, setQuery] = useState(queryParam)
  const lastSyncedQRef = useRef(queryParam)
  const selected = useMemo(() => parseSourcesParam(sourcesParam), [sourcesParam])

  // Sync local input only when URL `q` changes externally (e.g. Cmd+K Shift+Enter
  // or browser Back/Forward), never overwriting characters typed after our own
  // debounced URL sync.
  useEffect(() => {
    if (queryParam !== lastSyncedQRef.current) {
      lastSyncedQRef.current = queryParam
      setQuery(queryParam)
    }
  }, [queryParam])

  // Keep URL `?q=` synced smoothly as the user types without polluting history.
  useEffect(() => {
    const trimmed = query.trim()
    if (trimmed === lastSyncedQRef.current) return
    const timer = setTimeout(() => {
      lastSyncedQRef.current = trimmed
      setSearchParams(
        (prev) => {
          const next = new URLSearchParams(prev)
          if (trimmed) {
            next.set('q', trimmed)
          } else {
            next.delete('q')
          }
          return next
        },
        { replace: true },
      )
    }, 200)
    return () => clearTimeout(timer)
  }, [query, setSearchParams])

  const trimmedQuery = query.trim()
  const { data, isLoading, isFetching, isError } = useUniversalSearch(trimmedQuery, {
    sources: selected.length > 0 ? selected : undefined,
    limit: 20,
    enabled: trimmedQuery.length >= 2,
    debounceMs: 180,
  })

  // Visible sources respecting all user feature toggles, plus any new sources
  // the backend advertises in `available_sources`.
  const visibleSources = useMemo<SearchSourceMeta[]>(() => {
    const base = ALL_SEARCH_SOURCES.filter((s) => {
      if (!(s.key !== 'habits' || habitsOn)) return false
      if (s.gate === 'glp1' && !glp1On) return false
      if (s.gate === 'gratitude' && !gratitudeOn) return false
      if (s.gate === 'mike_only' && !mikeOnly) return false
      return true
    })
    if (!data?.available_sources?.length) return base
    const seen = new Set(base.map((s) => s.key))
    const extras: SearchSourceMeta[] = data.available_sources
      .filter((s) => !seen.has(s.key))
      .map((s) => ({ key: s.key, label: s.label }))
    return extras.length ? [...base, ...extras] : base
  }, [habitsOn, glp1On, gratitudeOn, mikeOnly, data?.available_sources])

  const updateSources = (nextSources: string[]) => {
    setSearchParams(
      (prev) => {
        const next = new URLSearchParams(prev)
        if (nextSources.length > 0) {
          next.set('sources', nextSources.join(','))
        } else {
          next.delete('sources')
        }
        return next
      },
      { replace: true },
    )
  }

  const toggleSource = (key: string) => {
    const next = selected.includes(key)
      ? selected.filter((s) => s !== key)
      : [...selected, key]
    updateSources(next)
  }

  const submit = (e: React.FormEvent) => {
    e.preventDefault()
    const trimmed = query.trim()
    lastSyncedQRef.current = trimmed
    setSearchParams(
      (prev) => {
        const next = new URLSearchParams(prev)
        if (trimmed) {
          next.set('q', trimmed)
        } else {
          next.delete('q')
        }
        return next
      },
      { replace: true },
    )
  }

  const clearQuery = () => {
    lastSyncedQRef.current = ''
    setQuery('')
    setSearchParams(
      (prev) => {
        const next = new URLSearchParams(prev)
        next.delete('q')
        return next
      },
      { replace: true },
    )
    inputRef.current?.focus()
  }

  const rankedGroups = useMemo(
    () => (data?.results?.length ? groupResultsBySourceRanked(data.results) : []),
    [data?.results],
  )

  const countsBySource = useMemo(() => {
    const map = new Map<string, number>()
    for (const g of rankedGroups) {
      map.set(g.source, g.totalInGroup)
    }
    return map
  }, [rankedGroups])

  const showInitialSpinner = isLoading && !data
  const isUpdating = isFetching && Boolean(data)

  return (
    <div className="space-y-4 sm:space-y-6">
      <div className="flex items-baseline justify-between gap-3 flex-wrap">
        <h1 className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white">
          Search
        </h1>
        {data && trimmedQuery.length >= 2 && (
          <div className="flex items-baseline gap-3">
            {isUpdating && (
              <span className="text-[10px] uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500">
                Updating…
              </span>
            )}
            <span
              aria-live="polite"
              className="text-[10px] uppercase tracking-[0.14em] tabular-nums text-neutral-500 dark:text-neutral-400"
            >
              {data.total_results.toLocaleString('en-US')}{' '}
              {data.total_results === 1 ? 'result' : 'results'}
              {rankedGroups.length > 0
                ? ` · ${rankedGroups.length} ${rankedGroups.length === 1 ? 'source' : 'sources'}`
                : ''}
            </span>
          </div>
        )}
      </div>

      <p className="text-xs sm:text-sm text-neutral-600 dark:text-neutral-400">
        One search across narrative, correlations, DNA, labs, medical documents, imaging, meds &amp; supplements, health history, wiki, diary, mood, workouts, food, and biometrics.
      </p>

      <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 overflow-hidden">
        {/* Search input bar */}
        <form
          onSubmit={submit}
          className="flex items-center gap-2.5 px-3 py-2.5 border-b border-neutral-100 dark:border-neutral-800"
        >
          <label htmlFor={inputId} className="sr-only">
            Search everything
          </label>
          <div className="relative flex-1 min-w-0">
            <svg
              className="pointer-events-none w-4 h-4 text-neutral-400 absolute left-3 top-1/2 -translate-y-1/2"
              fill="none"
              stroke="currentColor"
              viewBox="0 0 24 24"
              aria-hidden="true"
            >
              <path
                strokeLinecap="round"
                strokeLinejoin="round"
                strokeWidth={1.75}
                d="M21 21l-6-6m2-5a7 7 0 11-14 0 7 7 0 0114 0z"
              />
            </svg>
            <input
              id={inputId}
              ref={inputRef}
              type="text"
              inputMode="search"
              enterKeyHint="search"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="Search biomarkers, genes, medications, wiki, workouts, food…"
              autoComplete="off"
              spellCheck={false}
              autoFocus
              className={`${SEARCH_CLS} w-full pl-9 pr-8 sm:pl-9 sm:pr-8 text-base sm:text-xs`}
            />
            {query && (
              <button
                type="button"
                onClick={clearQuery}
                aria-label="Clear search"
                className="absolute right-2 top-1/2 -translate-y-1/2 w-6 h-6 flex items-center justify-center rounded-full text-neutral-400 hover:text-neutral-900 dark:hover:text-white"
              >
                <svg className="w-3.5 h-3.5" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true">
                  <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={1.75} d="M6 18L18 6M6 6l12 12" />
                </svg>
              </button>
            )}
          </div>
          <button type="submit" className={ACTION_PILL_CLS}>
            Search
          </button>
        </form>

        {/* Source filter rail (single scrollable row per THEME.md) */}
        <div
          role="group"
          aria-label="Filter by source"
          className={`${FILTER_BAR_CLS} gap-1.5 no-scrollbar`}
        >
          <button
            type="button"
            onClick={() => updateSources([])}
            aria-pressed={selected.length === 0}
            className={togglePillCls(selected.length === 0)}
          >
            All
          </button>
          {visibleSources.map((source) => {
            const active = selected.includes(source.key)
            const hitCount = countsBySource.get(source.key)
            return (
              <button
                key={source.key}
                type="button"
                onClick={() => toggleSource(source.key)}
                aria-pressed={active}
                className={`${togglePillCls(active)} gap-1.5`}
              >
                <span>{getSourceShortLabel(source.key, source.label)}</span>
                {hitCount !== undefined && hitCount > 0 && (
                  <span
                    className={`tabular-nums ${
                      active ? 'opacity-75' : 'text-neutral-400 dark:text-neutral-500'
                    }`}
                  >
                    {hitCount}
                  </span>
                )}
              </button>
            )
          })}
        </div>

        {/* Results body */}
        {!trimmedQuery ? (
          <div className="px-4 py-12 text-center space-y-1.5">
            <p className="text-sm text-neutral-600 dark:text-neutral-300">
              Type a keyword to search across all your records.
            </p>
            <p className="text-xs text-neutral-400 dark:text-neutral-500">
              Tip: press <kbd className="px-1.5 py-0.5 rounded border border-neutral-200 dark:border-neutral-800 text-neutral-600 dark:text-neutral-300">⌘K</kbd> or{' '}
              <kbd className="px-1.5 py-0.5 rounded border border-neutral-200 dark:border-neutral-800 text-neutral-600 dark:text-neutral-300">/</kbd> from any page for instant search.
            </p>
          </div>
        ) : trimmedQuery.length < 2 ? (
          <p className="px-4 py-10 text-center text-sm text-neutral-500 dark:text-neutral-400">
            At least two characters.
          </p>
        ) : showInitialSpinner ? (
          <div className="flex justify-center py-12">
            <LoadingSpinner size="lg" />
          </div>
        ) : isError && !data ? (
          <p className="px-4 py-10 text-center text-sm text-red-600 dark:text-red-400">
            Search failed.
          </p>
        ) : data && data.total_results === 0 ? (
          <div className="px-4 py-12 text-center space-y-2">
            <p className="text-sm text-neutral-600 dark:text-neutral-300">
              Nothing for &ldquo;{trimmedQuery}&rdquo;
              {selected.length > 0 ? ' in the selected sources' : ''}.
            </p>
            {selected.length > 0 && (
              <button
                type="button"
                onClick={() => updateSources([])}
                className="text-xs uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400 hover:text-neutral-900 dark:hover:text-white underline decoration-dotted underline-offset-2"
              >
                Search all sources
              </button>
            )}
          </div>
        ) : (
          <div className={isUpdating ? 'opacity-70 transition-opacity duration-150' : 'transition-opacity duration-150'}>
            {rankedGroups.map((group) => (
              <section key={group.source}>
                <div className="flex items-baseline justify-between px-4 py-2 border-y first:border-t-0 border-neutral-100 dark:border-neutral-800 bg-neutral-50/60 dark:bg-neutral-900/40">
                  <span className="text-[10px] font-semibold uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
                    {group.label}
                  </span>
                  <span className="text-[10px] tabular-nums text-neutral-400 dark:text-neutral-500">
                    {group.results.length}
                  </span>
                </div>
                {group.results.map((r, idx) => (
                  <ResultRow key={`${r.source}-${r.id}-${idx}`} result={r} />
                ))}
              </section>
            ))}
          </div>
        )}
      </div>
    </div>
  )
}
