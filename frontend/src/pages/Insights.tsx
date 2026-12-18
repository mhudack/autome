import { lazy, Suspense, useCallback, useEffect, useRef, type KeyboardEvent } from 'react'
import { useLocation, useSearchParams } from 'react-router-dom'
import { useQueryClient } from '@tanstack/react-query'
import { ModuleSkeleton } from '../components/common/ModuleSkeleton'
import {
  resolveBriefSection,
  resolveInsightsTab,
  type InsightsTab,
} from '../lib/insightsNav'
import { prefetchDnaInsights } from '../lib/dnaPrefetch'
import LifeInsights from './LifeInsights'
import { DailyBriefSections } from '../components/insights/DailyBriefSections'

// The DNA Insights tab stays lazy-loaded so the default `/insights` (Daily
// Brief: narrative, Training and Genome & Labs sections, Findings) view
// preserves HUD-525 bundle wins. The two brief sections lazy-load themselves
// when they scroll near (DailyBriefSections, HUD-548).
const DnaInsightsTab = /*#__PURE__*/ lazy(
  () => import('../components/dna/DnaInsightsTab'),
)

const INSIGHTS_TABS: { id: InsightsTab; label: string }[] = [
  { id: 'narrative', label: 'Daily Brief' },
  { id: 'dna', label: 'DNA Insights' },
]

const TAB_SCOPED_PARAMS = [
  // Unified Findings params
  'view',
  'category',
  'window',
  'q',
  // DNA Insights drawer params
  'finding',
  'highlight',
  'system',
  'domain',
  'from',
  'rec',
  'apoe',
  'gvr',
  'med',
] as const

function prefetchTabChunk(tab: InsightsTab) {
  if (tab === 'dna') void import('../components/dna/DnaInsightsTab')
}

export default function Insights() {
  const [searchParams, setSearchParams] = useSearchParams()
  const { hash, key: locationKey } = useLocation()
  const activeTab = resolveInsightsTab(searchParams)
  const briefSection = resolveBriefSection(searchParams, hash)
  const tabRefs = useRef<(HTMLButtonElement | null)[]>([])
  const queryClient = useQueryClient()

  const prefetchTab = useCallback(
    (tab: InsightsTab) => {
      prefetchTabChunk(tab)
      if (tab === 'dna') {
        prefetchDnaInsights(queryClient)
      }
    },
    [queryClient],
  )

  // Warm the DNA Insights chunk + queries in the background once the Narrative
  // view settles — ONLY for users whose genome-connect check confirms a genome
  // (zero wasted DNA API requests or chunk downloads for no-genome users).
  useEffect(() => {
    if (activeTab !== 'narrative') return
    let cancelled = false
    const warm = () => {
      if (cancelled) return
      prefetchDnaInsights(queryClient, {
        onConfirmedGenome: () => {
          if (!cancelled) prefetchTabChunk('dna')
        },
      })
    }
    const win = window as Window & {
      requestIdleCallback?: (cb: () => void, opts?: { timeout: number }) => number
      cancelIdleCallback?: (id: number) => void
    }
    if (typeof win.requestIdleCallback === 'function') {
      const id = win.requestIdleCallback(warm, { timeout: 1500 })
      return () => {
        cancelled = true
        win.cancelIdleCallback?.(id)
      }
    }
    const timer = window.setTimeout(warm, 700)
    return () => {
      cancelled = true
      window.clearTimeout(timer)
    }
  }, [activeTab, queryClient])

  useEffect(() => {
    const idx = INSIGHTS_TABS.findIndex((t) => t.id === activeTab)
    const el = idx >= 0 ? tabRefs.current[idx] : null
    el?.scrollIntoView?.({ block: 'nearest', inline: 'nearest' })
  }, [activeTab])

  const handleTabChange = (tab: InsightsTab) => {
    if (tab === activeTab) return
    const next = new URLSearchParams(searchParams)
    for (const key of TAB_SCOPED_PARAMS) next.delete(key)
    if (tab === 'narrative') {
      next.delete('tab')
    } else {
      next.set('tab', tab)
    }
    setSearchParams(next)
  }

  const onTabKeyDown = (e: KeyboardEvent<HTMLDivElement>) => {
    if (!['ArrowRight', 'ArrowLeft', 'Home', 'End'].includes(e.key)) return
    const idx = INSIGHTS_TABS.findIndex((t) => t.id === activeTab)
    if (idx === -1) return
    e.preventDefault()
    const nextIdx =
      e.key === 'ArrowRight'
        ? (idx + 1) % INSIGHTS_TABS.length
        : e.key === 'ArrowLeft'
          ? (idx - 1 + INSIGHTS_TABS.length) % INSIGHTS_TABS.length
          : e.key === 'Home'
            ? 0
            : INSIGHTS_TABS.length - 1
    handleTabChange(INSIGHTS_TABS[nextIdx].id)
    tabRefs.current[nextIdx]?.focus()
  }

  const fallback = (
    <ModuleSkeleton minHeightClass="min-h-[420px]" lines={5} />
  )

  return (
    <div className="space-y-4 sm:space-y-5">
      {/* Shared page chrome locked across sibling tabs (0px cross-tab layout shift) */}
      <header className="space-y-3">
        <h1 className="font-body text-2xl sm:text-[28px] font-semibold tracking-tight leading-tight text-neutral-900 dark:text-white">
          Insights
        </h1>

        <div
          role="tablist"
          aria-label="Insights views"
          onKeyDown={onTabKeyDown}
          className="flex items-center gap-5 border-b border-neutral-200 dark:border-neutral-800 overflow-x-auto overflow-y-hidden no-scrollbar [scrollbar-width:none] print:hidden"
        >
          {INSIGHTS_TABS.map((tab, idx) => {
            const selected = activeTab === tab.id
            return (
              <button
                key={tab.id}
                ref={(el) => {
                  tabRefs.current[idx] = el
                }}
                type="button"
                role="tab"
                id={`insights-tab-${tab.id}`}
                aria-controls={`insights-panel-${tab.id}`}
                tabIndex={selected ? 0 : -1}
                aria-selected={selected}
                onClick={() => handleTabChange(tab.id)}
                onPointerEnter={() => prefetchTab(tab.id)}
                onMouseEnter={() => prefetchTab(tab.id)}
                onFocus={() => prefetchTab(tab.id)}
                className={`relative shrink-0 min-h-[44px] sm:min-h-0 inline-flex items-center py-2.5 text-[11px] font-semibold uppercase tracking-[0.14em] whitespace-nowrap transition-colors ${
                  selected
                    ? "text-neutral-900 dark:text-white after:content-[''] after:absolute after:inset-x-0 after:bottom-0 after:border-b-2 after:border-neutral-900 dark:after:border-white"
                    : 'text-neutral-500 dark:text-neutral-400 hover:text-neutral-900 dark:hover:text-white'
                }`}
              >
                {tab.label}
              </button>
            )
          })}
        </div>
      </header>

      {activeTab === 'narrative' && (
        <div
          id="insights-panel-narrative"
          role="tabpanel"
          aria-labelledby="insights-tab-narrative"
        >
          <LifeInsights
            afterNarrative={<DailyBriefSections section={briefSection} scrollKey={locationKey} />}
          />
        </div>
      )}

      {activeTab === 'dna' && (
        <div
          id="insights-panel-dna"
          role="tabpanel"
          aria-labelledby="insights-tab-dna"
        >
          <Suspense fallback={fallback}>
            <DnaInsightsTab />
          </Suspense>
        </div>
      )}
    </div>
  )
}
