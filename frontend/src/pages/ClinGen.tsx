import { useState } from 'react'
import {
  useClinGenSummary,
  useInfiniteGeneValidity,
  useInfiniteVariantPathogenicity,
  useInfiniteDosageSensitivity,
} from '../hooks/useClinGen'
import { BrowserPage } from '../components/common/BrowserPage'
import { GenomeGate } from '../components/genome/NoGenome'

type TabType = 'gene-validity' | 'variants' | 'dosage'

// This page carries summary cards and a tab bar above the list, so the list
// gets less of the viewport than a bare browser does.
const TAB_HEIGHT = 'h-[calc(100vh-480px)] min-h-[22rem]'

const classificationColors: Record<string, string> = {
  // Gene-disease validity: how well established the link is. That's a
  // confidence ramp, not good/bad, so it reads as weight rather than hue —
  // except "Disputed"/"Refuted", which are genuinely a negative verdict.
  'Definitive': 'text-neutral-900 dark:text-white font-semibold',
  'Strong': 'text-neutral-900 dark:text-white font-medium',
  'Moderate': 'text-neutral-600 dark:text-neutral-300',
  'Limited': 'text-neutral-500 dark:text-neutral-400',
  'Disputed': 'text-amber-600 dark:text-amber-400',
  'Refuted': 'text-red-600 dark:text-red-400',
  // Variant pathogenicity: this one *is* a verdict, so it keeps its color.
  'Pathogenic': 'text-red-600 dark:text-red-400',
  'Likely Pathogenic': 'text-amber-600 dark:text-amber-400',
  'Benign': 'text-green-600 dark:text-green-400',
  'Likely Benign': 'text-green-600 dark:text-green-400',
  'Uncertain Significance': 'text-neutral-500 dark:text-neutral-400',
}

function getClassificationColor(classification: string | null): string {
  if (!classification) return 'text-neutral-400 dark:text-neutral-500'
  for (const [key, value] of Object.entries(classificationColors)) {
    if (classification.includes(key)) return value
  }
  return 'text-neutral-400 dark:text-neutral-500'
}

function SummaryCard({ label, value, subtext }: { label: string; value: number; subtext?: string }) {
  return (
    <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-4">
      <div className="text-xl sm:text-2xl font-bold tabular-nums text-neutral-900 dark:text-white">
        {value.toLocaleString('en-US')}
      </div>
      <div className="text-sm text-neutral-600 dark:text-neutral-400">{label}</div>
      {subtext && <div className="text-xs text-neutral-500 dark:text-neutral-500 mt-1">{subtext}</div>}
    </div>
  )
}

const HEADER_CLS =
  'flex items-center px-3 py-2 border-b border-neutral-100 dark:border-neutral-800 ' +
  'text-[10px] font-semibold text-neutral-400 dark:text-neutral-500 uppercase tracking-[0.12em]'

const ROW_CLS =
  'flex h-full items-center px-3 border-b border-neutral-100 dark:border-neutral-800 ' +
  'hover:bg-neutral-50 dark:hover:bg-neutral-900/60 transition-colors'

const REPORT_LINK_CLS =
  'text-[10px] uppercase tracking-[0.12em] text-neutral-500 dark:text-neutral-400 ' +
  'hover:text-neutral-900 dark:hover:text-white'

function GeneValidityTab() {
  const { data, fetchNextPage, hasNextPage, isFetchingNextPage, isLoading } =
    useInfiniteGeneValidity({})

  const rows = data?.pages.flatMap((p) => p.items) ?? []
  const total = data?.pages[0]?.total ?? 0

  const header = (
    <div className={HEADER_CLS}>
      <div className="flex-1 min-w-0 pr-3">Disease</div>
      <div className="w-28 shrink-0">Classification</div>
      <div className="w-24 shrink-0">Gene</div>
      <div className="w-48 shrink-0 pl-4">Inheritance · Panel · Report</div>
    </div>
  )

  return (
    <BrowserPage
      title="Gene-Disease Validity"
      total={total}
      unit="curations"
      heightClass={TAB_HEIGHT}
      header={header}
      rows={rows}
      rowKey={(item) => item.id}
      isLoading={isLoading}
      hasNextPage={!!hasNextPage}
      isFetchingNextPage={isFetchingNextPage}
      fetchNextPage={fetchNextPage}
      emptyMessage="No curations found."
      renderRow={(item) => (
        <div className={ROW_CLS}>
          <div
            className="flex-1 min-w-0 pr-3 text-xs leading-snug text-neutral-700 dark:text-neutral-300 truncate"
            title={item.disease || undefined}
          >
            {item.disease || '—'}
          </div>
          <div
            className={`w-28 shrink-0 text-xs uppercase tracking-[0.1em] truncate ${getClassificationColor(
              item.classification
            )}`}
          >
            {item.classification || '—'}
          </div>
          <div className="w-24 shrink-0 text-xs font-medium text-neutral-900 dark:text-white truncate">
            {item.gene_symbol}
          </div>
          {/* Filing information. */}
          <div className="w-48 shrink-0 pl-4 text-[10px] text-neutral-400 dark:text-neutral-500 truncate">
            {item.moi || '—'}
            <span className="mx-1 text-neutral-300 dark:text-neutral-700">·</span>
            <span title={item.gcep || undefined}>{item.gcep || '—'}</span>
            {item.online_report && (
              <>
                <span className="mx-1 text-neutral-300 dark:text-neutral-700">·</span>
                <a
                  href={item.online_report}
                  target="_blank"
                  rel="noopener noreferrer"
                  className={REPORT_LINK_CLS}
                >
                  Report
                </a>
              </>
            )}
          </div>
        </div>
      )}
    />
  )
}

function VariantsTab() {
  const { data, fetchNextPage, hasNextPage, isFetchingNextPage, isLoading } =
    useInfiniteVariantPathogenicity({})

  const rows = data?.pages.flatMap((p) => p.items) ?? []
  const total = data?.pages[0]?.total ?? 0

  const header = (
    <div className={HEADER_CLS}>
      <div className="flex-1 min-w-0 pr-3">Disease</div>
      <div className="w-32 shrink-0">Classification</div>
      <div className="w-24 shrink-0">Gene</div>
      <div className="w-56 shrink-0 pl-4">Variant · Panel · Report</div>
    </div>
  )

  return (
    <BrowserPage
      title="Variant Pathogenicity"
      total={total}
      unit="expert reviews"
      heightClass={TAB_HEIGHT}
      header={header}
      rows={rows}
      rowKey={(item) => item.id}
      isLoading={isLoading}
      hasNextPage={!!hasNextPage}
      isFetchingNextPage={isFetchingNextPage}
      fetchNextPage={fetchNextPage}
      emptyMessage="No expert reviews found."
      renderRow={(item) => (
        <div className={ROW_CLS}>
          <div
            className="flex-1 min-w-0 pr-3 text-xs leading-snug text-neutral-700 dark:text-neutral-300 truncate"
            title={item.disease || undefined}
          >
            {item.disease || '—'}
          </div>
          <div
            className={`w-32 shrink-0 text-xs uppercase tracking-[0.1em] truncate ${getClassificationColor(
              item.classification
            )}`}
          >
            {item.classification || '—'}
          </div>
          <div className="w-24 shrink-0 text-xs font-medium text-neutral-900 dark:text-white truncate">
            {item.gene_symbol || '—'}
          </div>
          {/* Filing information. */}
          <div className="w-56 shrink-0 pl-4 text-[10px] text-neutral-400 dark:text-neutral-500 truncate">
            <span title={item.variant_id || undefined}>{item.variant_id || '—'}</span>
            <span className="mx-1 text-neutral-300 dark:text-neutral-700">·</span>
            <span title={item.vcep || undefined}>{item.vcep || '—'}</span>
            {item.report_link && (
              <>
                <span className="mx-1 text-neutral-300 dark:text-neutral-700">·</span>
                <a
                  href={item.report_link}
                  target="_blank"
                  rel="noopener noreferrer"
                  className={REPORT_LINK_CLS}
                >
                  Report
                </a>
              </>
            )}
          </div>
        </div>
      )}
    />
  )
}

function DosageTab() {
  const { data, fetchNextPage, hasNextPage, isFetchingNextPage, isLoading } =
    useInfiniteDosageSensitivity({})

  const rows = data?.pages.flatMap((p) => p.items) ?? []
  const total = data?.pages[0]?.total ?? 0

  const getDosageColor = (desc: string | null) => {
    if (!desc) return 'text-neutral-400 dark:text-neutral-500'
    if (desc.includes('Sufficient Evidence') || desc.includes('Emerging Evidence'))
      return 'text-red-600 dark:text-red-400'
    if (desc.includes('Little Evidence')) return 'text-amber-600 dark:text-amber-400'
    if (desc.includes('No Evidence')) return 'text-green-600 dark:text-green-400'
    if (desc.includes('Autosomal Recessive')) return 'text-neutral-900 dark:text-white'
    return 'text-neutral-500 dark:text-neutral-400'
  }

  const header = (
    <div className={HEADER_CLS}>
      <div className="w-24 shrink-0 pr-3">Gene</div>
      <div className="flex-1 min-w-0 pr-3">Haploinsufficiency</div>
      <div className="flex-1 min-w-0 pr-3">Triplosensitivity</div>
      <div className="w-20 shrink-0 pl-4">Report</div>
    </div>
  )

  return (
    <BrowserPage
      title="Dosage Sensitivity"
      total={total}
      unit="genes"
      heightClass={TAB_HEIGHT}
      header={header}
      rows={rows}
      rowKey={(item) => item.id}
      isLoading={isLoading}
      hasNextPage={!!hasNextPage}
      isFetchingNextPage={isFetchingNextPage}
      fetchNextPage={fetchNextPage}
      emptyMessage="No dosage sensitivity records found."
      renderRow={(item) => (
        <div className={ROW_CLS}>
          <div className="w-24 shrink-0 pr-3 text-xs font-medium text-neutral-900 dark:text-white truncate">
            {item.gene_symbol}
          </div>
          <div
            className={`flex-1 min-w-0 pr-3 text-xs truncate ${getDosageColor(
              item.haploinsufficiency_desc
            )}`}
            title={item.haploinsufficiency_desc || undefined}
          >
            {item.haploinsufficiency_desc || '—'}
          </div>
          <div
            className={`flex-1 min-w-0 pr-3 text-xs truncate ${getDosageColor(
              item.triplosensitivity_desc
            )}`}
            title={item.triplosensitivity_desc || undefined}
          >
            {item.triplosensitivity_desc || '—'}
          </div>
          <div className="w-20 shrink-0 pl-4 truncate">
            {item.online_report && (
              <a
                href={item.online_report}
                target="_blank"
                rel="noopener noreferrer"
                className={REPORT_LINK_CLS}
              >
                Report
              </a>
            )}
          </div>
        </div>
      )}
    />
  )
}

// For someone with no genome, the genome empty state instead.
export default function ClinGen() {
  return <GenomeGate><ClinGenPage /></GenomeGate>
}

function ClinGenPage() {
  const [activeTab, setActiveTab] = useState<TabType>('gene-validity')
  const { data: summary, isLoading: summaryLoading } = useClinGenSummary()

  const tabs = [
    { id: 'gene-validity' as TabType, label: 'Gene-Disease Validity', count: summary?.gene_validity_count },
    { id: 'variants' as TabType, label: 'Variant Pathogenicity', count: summary?.variant_pathogenicity_count },
    { id: 'dosage' as TabType, label: 'Dosage Sensitivity', count: summary?.dosage_sensitivity_count },
  ]

  return (
    <div className="space-y-4">
      <h1 className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white">
        ClinGen
      </h1>

      {!summaryLoading && summary && (
        <div className="grid grid-cols-2 md:grid-cols-4 gap-4">
          <SummaryCard label="Gene-Disease Curations" value={summary.gene_validity_count} />
          <SummaryCard label="Definitive Genes" value={summary.definitive_genes} subtext="Highest evidence level" />
          <SummaryCard label="Expert Variant Reviews" value={summary.variant_pathogenicity_count} />
          <SummaryCard label="Dosage Sensitivity Genes" value={summary.dosage_sensitivity_count} />
        </div>
      )}

      <div className="border-b border-neutral-200 dark:border-neutral-800">
        <nav className="-mb-px flex space-x-8 overflow-x-auto">
          {tabs.map((tab) => (
            <button
              key={tab.id}
              onClick={() => setActiveTab(tab.id)}
              className={`py-3 px-1 border-b-2 text-[10px] uppercase tracking-[0.12em] whitespace-nowrap transition-colors ${
                activeTab === tab.id
                  ? 'border-neutral-900 dark:border-white text-neutral-900 dark:text-white'
                  : 'border-transparent text-neutral-500 dark:text-neutral-400 hover:text-neutral-900 dark:hover:text-white'
              }`}
            >
              {tab.label}
              {tab.count !== undefined && (
                <span className="ml-2 tabular-nums text-neutral-400 dark:text-neutral-500">
                  {tab.count.toLocaleString('en-US')}
                </span>
              )}
            </button>
          ))}
        </nav>
      </div>

      {activeTab === 'gene-validity' && <GeneValidityTab />}
      {activeTab === 'variants' && <VariantsTab />}
      {activeTab === 'dosage' && <DosageTab />}
    </div>
  )
}
