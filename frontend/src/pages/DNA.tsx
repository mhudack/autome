import { lazy, Suspense, useEffect, useRef, useState, type KeyboardEvent } from 'react'
import { Link, Navigate, useLocation, useSearchParams } from 'react-router-dom'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { SOURCE_TABS, type SourceTab } from '../lib/dnaSources'
import { DNA_INSIGHTS_STALE_MS, INSIGHTS_QUERY_KEY, fetchInsights, formatServerDate } from '../lib/dnaInsights'
import { buildDnaInsightsRedirect } from '../lib/insightsNav'
import { ModuleSkeleton } from '../components/common/ModuleSkeleton'

// Tab views are lazy-loaded so the default Polygenic Scores view doesn't download
// Medications, Ancestry, or unselected annotation browsers up front.
const VariantBrowser = /*#__PURE__*/ lazy(() => import('./VariantBrowser').then(m => ({ default: m.VariantBrowser })))
const ImportantFindings = /*#__PURE__*/ lazy(() => import('./ImportantFindings').then(m => ({ default: m.ImportantFindings })))
const ClinicalFindings = /*#__PURE__*/ lazy(() => import('./ClinicalFindings').then(m => ({ default: m.ClinicalFindings })))
const Traits = /*#__PURE__*/ lazy(() => import('./Traits').then(m => ({ default: m.Traits })))
const PolygenicRiskSection = /*#__PURE__*/ lazy(() => import('../components/genome/GenomeMap').then(m => ({ default: m.PolygenicRiskSection })))
const MedicationsInsightsSection = /*#__PURE__*/ lazy(() => import('../components/dna/Insights').then(m => ({ default: m.MedicationsInsightsSection })))
const Pharmacogenomics = /*#__PURE__*/ lazy(() => import('./Pharmacogenomics').then(m => ({ default: m.Pharmacogenomics })))
const GWAS = /*#__PURE__*/ lazy(() => import('./GWAS').then(m => ({ default: m.GWAS })))
const ClinGen = /*#__PURE__*/ lazy(() => import('./ClinGen'))
const AncestryTab = /*#__PURE__*/ lazy(() => import('../components/genome/Ancestry').then(m => ({ default: m.AncestryTab })))
import { GENOME_COMPUTER_URL, GenomeOrderCard, useOrderGenome } from '../components/genome/GenomeOrder'
import { GenomeGate } from '../components/genome/NoGenome'
import { DomainImportStrip } from '../components/import/DomainImportStrip'
import { ApoeChoice } from '../components/genome/ApoeChoice'
import { CoverageLabel } from '../components/genome/CoverageLabel'
import { useGenomeSource, UPGRADE_LINE } from '../hooks/useGenomeSource'
import { useGenomeConnect } from '../hooks/useGenomeConnect'
import { useFeatures } from '../hooks/useFeatures'
import { track } from '../lib/analytics'
import { togglePillCls } from '../components/common/controls'

type MainTab = 'scores' | 'medications' | 'ancestry' | 'browse'

// The seven annotation database browsers under the Browser tab. Their labels
// live in lib/dnaSources, which the variant page's back link reads too.
const sourceTabs = SOURCE_TABS
const SOURCE_IDS = new Set(sourceTabs.map((t) => t.id))

const mainTabs: { id: MainTab; label: string; description: string }[] = [
  { id: 'scores', label: 'Polygenic Scores', description: 'Plain-English polygenic scores with percentiles and direction' },
  { id: 'medications', label: 'Medications', description: 'Drug-first medication profiles, drug lookup, and CPIC pharmacogenes' },
  { id: 'ancestry', label: 'Ancestry', description: 'Deep maternal and paternal lineage from mtDNA and chrY' },
  { id: 'browse', label: 'Browser', description: 'Browse your genome across SNPedia, ClinVar, Traits, PharmGKB, GWAS, and ClinGen' },
]

/** Resolve the active top-level DNA tab from URL search params. Defaults to
 *  Polygenic Scores (`scores`) while keeping `?tab=medications`,
 *  `?domain=medications`, `?tab=ancestry`, `?tab=browse`, and source database
 *  tabs (`?tab=gwas`, `?tab=clinical`, etc.) working cleanly. */
export function resolveDnaTab(searchParams: URLSearchParams): MainTab {
  const param = searchParams.get('tab') || ''
  const domainParam = searchParams.get('domain')
  return param === 'medications' ? 'medications'
    : param === 'ancestry' ? 'ancestry'
    : param === 'scores' ? 'scores'
    : SOURCE_IDS.has(param as SourceTab) ? 'browse'
    : domainParam === 'medications' ? 'medications'
    : 'scores'
}

export function DNA() {
  const [searchParams, setSearchParams] = useSearchParams()
  const { hash } = useLocation()
  const tabRefs = useRef<(HTMLButtonElement | null)[]>([])
  const queryClient = useQueryClient()

  // Derived directly from searchParams so in-page links (e.g. /dna?tab=gwas
  // or /dna?tab=medications) switch tabs without remounting.
  const param = searchParams.get('tab') || ''
  const activeTab: MainTab = resolveDnaTab(searchParams)
  const [lastSource, setLastSource] = useState<SourceTab>(
    SOURCE_IDS.has(param as SourceTab) ? (param as SourceTab) : 'browse',
  )
  const activeSource: SourceTab = SOURCE_IDS.has(param as SourceTab) ? (param as SourceTab) : lastSource

  const insightsRedirect = buildDnaInsightsRedirect(searchParams, hash)

  useEffect(() => {
    if (insightsRedirect) return
    const idx = mainTabs.findIndex((t) => t.id === activeTab)
    const el = idx >= 0 ? tabRefs.current[idx] : null
    el?.scrollIntoView?.({ block: 'nearest', inline: 'nearest' })
  }, [activeTab, insightsRedirect])

  if (insightsRedirect) {
    return <Navigate to={insightsRedirect} replace />
  }

  const handleTabChange = (tab: MainTab) => {
    if (tab === 'scores') {
      setSearchParams({})
    } else if (tab === 'browse') {
      setSearchParams({ tab: activeSource })
    } else {
      setSearchParams({ tab })
    }
  }

  const prefetchDnaTab = (tab: MainTab) => {
    if (tab === 'scores') void import('../components/genome/GenomeMap')
    else if (tab === 'medications') {
      void import('../components/dna/Insights')
      void queryClient.prefetchQuery({
        queryKey: INSIGHTS_QUERY_KEY,
        queryFn: fetchInsights,
        staleTime: DNA_INSIGHTS_STALE_MS,
      })
      void queryClient.prefetchQuery({
        queryKey: ['genome', 'pharmcat'],
        queryFn: async ({ signal }) => {
          const r = await fetch('/api/genome/pharmcat', { credentials: 'include', signal })
          if (!r.ok) throw new Error(`pharmcat ${r.status}`)
          return r.json()
        },
        staleTime: 60 * 60 * 1000,
      })
    } else if (tab === 'ancestry') void import('../components/genome/Ancestry')
    else if (tab === 'browse') void import('./VariantBrowser')
  }

  const handleSourceChange = (source: SourceTab) => {
    setLastSource(source)
    setSearchParams({ tab: source })
  }

  const onTabKeyDown = (e: KeyboardEvent<HTMLDivElement>) => {
    if (!['ArrowRight', 'ArrowLeft', 'Home', 'End'].includes(e.key)) return
    const idx = mainTabs.findIndex((t) => t.id === activeTab)
    if (idx === -1) return
    e.preventDefault()
    const nextIdx =
      e.key === 'ArrowRight'
        ? (idx + 1) % mainTabs.length
        : e.key === 'ArrowLeft'
          ? (idx - 1 + mainTabs.length) % mainTabs.length
          : e.key === 'Home'
            ? 0
            : mainTabs.length - 1
    handleTabChange(mainTabs[nextIdx].id)
    tabRefs.current[nextIdx]?.focus()
  }

  return (
    <GenomeGate>
      <div className="space-y-5">
      <header className="flex flex-wrap items-end justify-between gap-4 pb-4 border-b border-neutral-200 dark:border-neutral-800 min-h-[68px] sm:min-h-[68px]">
        <div className="min-w-0">
          <h1 className="font-body text-2xl sm:text-[28px] font-semibold tracking-tight leading-tight text-neutral-900 dark:text-white">
            Your DNA
          </h1>
          <div className="mt-1 min-h-[18px]">
            <GenomeSourceHeader insightsDate={activeTab === 'medications'} />
          </div>
        </div>
      </header>
      <DomainImportStrip domains={['genome', 'array', 'depth']} />
      {/* The APOE choice, until it is made — whichever way the genome
          arrived (HUD-66). Renders nothing once chosen. */}
      <div className="print:hidden"><ApoeChoice /></div>
      {/* With a genome, this renders only for a reprocessed bundle. */}
      <GenomeOrderCard />

      {/* Main underline tabs */}
      <div
        role="tablist"
        aria-label="DNA views"
        onKeyDown={onTabKeyDown}
        className="flex items-center gap-1 border-b border-neutral-200 dark:border-neutral-800 overflow-x-auto overflow-y-hidden no-scrollbar [scrollbar-width:none] print:hidden"
      >
        {mainTabs.map((tab, idx) => {
          const active = activeTab === tab.id
          return (
            <button
              key={tab.id}
              ref={(el) => {
                tabRefs.current[idx] = el
              }}
              type="button"
              role="tab"
              id={`dna-tab-${tab.id}`}
              aria-controls={`dna-panel-${tab.id}`}
              tabIndex={active ? 0 : -1}
              aria-selected={active}
              onPointerEnter={() => prefetchDnaTab(tab.id)}
              onFocus={() => prefetchDnaTab(tab.id)}
              onClick={() => handleTabChange(tab.id)}
              title={tab.description}
              className={`relative shrink-0 min-h-[44px] sm:min-h-0 inline-flex items-center px-3.5 py-2.5 text-[11px] font-semibold uppercase tracking-[0.13em] whitespace-nowrap transition-colors ${
                active
                  ? "text-neutral-900 dark:text-white after:content-[''] after:absolute after:inset-x-0 after:bottom-0 after:border-b-2 after:border-neutral-900 dark:after:border-white"
                  : 'text-neutral-500 dark:text-neutral-400 hover:text-neutral-900 dark:hover:text-white'
              }`}
            >
              {tab.label}
            </button>
          )
        })}
      </div>

      {activeTab === 'browse' && (
        <div
          id="dna-panel-browse"
          role="tabpanel"
          aria-labelledby="dna-tab-browse"
          className="space-y-6"
        >
          <div className="flex flex-wrap items-center gap-1.5" data-row="source-pills">
            {sourceTabs.map((tab) => (
              <button
                key={tab.id}
                type="button"
                onClick={() => handleSourceChange(tab.id)}
                className={togglePillCls(activeSource === tab.id)}
                title={tab.description}
              >
                {tab.label}
              </button>
            ))}
          </div>
          <Suspense fallback={<ModuleSkeleton minHeightClass="min-h-[480px]" lines={6} />}>
            {activeSource === 'browse' && <VariantBrowserTab />}
            {activeSource === 'important' && <ImportantFindingsTab />}
            {activeSource === 'clinical' && <ClinicalFindingsTab />}
            {activeSource === 'traits' && <TraitsTab />}
            {activeSource === 'drugs' && <PharmacogenomicsTab />}
            {activeSource === 'gwas' && <GWASTab />}
            {activeSource === 'clingen' && <ClinGenTab />}
          </Suspense>
        </div>
      )}
      {activeTab === 'scores' && (
        <div
          id="dna-panel-scores"
          role="tabpanel"
          aria-labelledby="dna-tab-scores"
        >
          <Suspense fallback={<ModuleSkeleton title="Polygenic Scores" minHeightClass="min-h-[480px]" lines={6} />}>
            <ScoresTab />
          </Suspense>
        </div>
      )}
      {activeTab === 'medications' && (
        <div
          id="dna-panel-medications"
          role="tabpanel"
          aria-labelledby="dna-tab-medications"
        >
          <Suspense fallback={<ModuleSkeleton title="Medications" minHeightClass="min-h-[480px]" lines={6} />}>
            <MedicationsTab />
          </Suspense>
        </div>
      )}
      {activeTab === 'ancestry' && (
        <div
          id="dna-panel-ancestry"
          role="tabpanel"
          aria-labelledby="dna-tab-ancestry"
        >
          <Suspense fallback={<ModuleSkeleton title="Ancestry" minHeightClass="min-h-[480px]" lines={5} />}>
            <AncestryTab />
          </Suspense>
        </div>
      )}
      </div>
    </GenomeGate>
  )
}

/** What the genome on record is (spec §5): one coverage line. For a chip,
 *  the page's only upgrade placement follows it. On the Medications tab the
 *  line ends with the date the insights were generated (HUD-367), read from
 *  the same query the section uses, so it costs no second request. */
function GenomeSourceHeader({ insightsDate = false }: { insightsDate?: boolean }) {
  const { data, genome, isArray, chipLabel } = useGenomeSource()
  const insights = useQuery({
    queryKey: INSIGHTS_QUERY_KEY,
    queryFn: fetchInsights,
    enabled: insightsDate,
    staleTime: DNA_INSIGHTS_STALE_MS,
  })
  const generatedOn = insightsDate ? formatServerDate(insights.data?.generated_at) : null
  const dateTail = generatedOn ? ` · Insights ${generatedOn}` : ''
  // GenomeGate only rules out "no genome"; the source can still be missing
  // (a failed or slow /api/genome/source). The date then stands alone.
  const connect = useGenomeConnect()
  const { data: features, isLoading: featuresLoading } = useFeatures()
  const ordering = useOrderGenome()
  // Every hook above runs on every render: an early return before them
  // throws once the source arrives after the date (rules of hooks).
  if ((!genome?.source || !data) && generatedOn) return <CoverageLabel>Insights {generatedOn}</CoverageLabel>
  if (!genome?.source || !data) return null
  const n = (x: number | null | undefined) => (x ?? 0).toLocaleString('en-US')
  if (!isArray) {
    const kind = genome.source === 'genome_bundle' ? '.genome bundle' : 'VCF'
    return (
      <CoverageLabel>
        Whole genome · {kind} · {n(data.coverage?.variant_calls)} variants · {genome.build_original || 'GRCh38'}{dateTail}
      </CoverageLabel>
    )
  }
  const conn = connect.data?.connection
  const orderUnderWay = !!(connect.data?.available && conn?.connected && !conn.imported_at && conn.status !== 'expired')
  const canOrder = !!features?.order_genome && !!connect.data?.available && !!connect.data?.can_order
  const showWgsRec = !canOrder && !orderUnderWay && !featuresLoading && !connect.isLoading
  const upgrade = () => track('genome_upgrade_clicked', {
    vendor: genome.vendor ?? 'unknown', chip: genome.chip ?? 'unknown',
  })
  const LINK = 'underline decoration-dotted underline-offset-2 hover:decoration-solid hover:text-neutral-900 dark:hover:text-white'
  return (
    <div className="space-y-1">
      <CoverageLabel>
        {chipLabel} array · {n(genome.sites_assayed)} sites assayed · {genome.build_original || 'GRCh37'} → GRCh38{dateTail}
      </CoverageLabel>
      <p className="text-xs text-neutral-500 dark:text-neutral-400">
        {UPGRADE_LINE}{' '}
        {canOrder ? (
          <button type="button" className={LINK} disabled={ordering.isPending}
            onClick={() => { upgrade(); ordering.order() }}>
            {ordering.isPending ? 'Opening…' : 'Order sequencing'}
          </button>
        ) : (
          <>
            <Link to="/upload?type=genome&from=dna_upgrade" className={LINK} onClick={upgrade}>Upload a whole genome</Link>
            {showWgsRec && (
              <>
                {' · '}Don&apos;t have full sequencing yet? We recommend{' '}
                <a href={GENOME_COMPUTER_URL} target="_blank" rel="noreferrer" className={LINK}>genome.computer</a>.
              </>
            )}
          </>
        )}
      </p>
    </div>
  )
}

function MedicationsTab() {
  return (
    <div>
      <MedicationsInsightsSection />
    </div>
  )
}


// Wrapper components that strip the page headers since we have our own
function VariantBrowserTab() {
  return (
    <div className="[&_[data-page-title]]:hidden">
      <VariantBrowser />
    </div>
  )
}

function ImportantFindingsTab() {
  return (
    <div className="[&_[data-page-title]]:hidden">
      <ImportantFindings />
    </div>
  )
}

function ClinicalFindingsTab() {
  return (
    <div className="[&_[data-page-title]]:hidden">
      <ClinicalFindings />
    </div>
  )
}

function TraitsTab() {
  return (
    <div className="[&_[data-page-title]]:hidden">
      <Traits />
    </div>
  )
}

function PharmacogenomicsTab() {
  return (
    <div className="[&_[data-page-title]]:hidden">
      <Pharmacogenomics />
    </div>
  )
}

function GWASTab() {
  return (
    <div className="[&_[data-page-title]]:hidden">
      <GWAS />
    </div>
  )
}

function ClinGenTab() {
  return (
    <div className="[&_[data-page-title]]:hidden">
      <ClinGen />
    </div>
  )
}


// Polygenic scores, one level under Body DNA (HUD-331): what used to be the
// separate Polygenic Risk page. The reference population is the state label.
function ScoresTab() {
  return <PolygenicRiskSection />
}
