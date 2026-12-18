import { useMemo, useState } from 'react'
import { BiomarkerBlurb, LabTrendChart, deriveRange, formatRange } from '../../components/charts/LabTrendChart'
import { togglePillCls } from '../../components/common/controls'
import { flagLabel, formatResultValue, type BiomarkerTrend } from '../../hooks/useBloodTests'
import { useDemoReports, useDemoTrends } from '../api'
import { Card, Failed, Loading, PageHead, day } from '../kit'

// The order the real Labs page reads in, with the registry's names.
const CATEGORY_ORDER = ['Lipids', 'Liver', 'Kidney', 'Metabolic', 'Thyroid', 'Hematology', 'Iron', 'Vitamins', 'Inflammation']

/** Three panels, every marker on its own chart against the lab's range:
 *  the same chart as the real Labs page (LabTrendChart). */
export default function DemoLabs() {
  const [flaggedOnly, setFlaggedOnly] = useState(false)
  const trends = useDemoTrends()
  const reports = useDemoReports()

  const flaggedCount = useMemo(() => {
    return (trends.data ?? []).filter((t) => {
      const last = t.data_points[t.data_points.length - 1]
      return Boolean(last?.flag)
    }).length
  }, [trends.data])

  const byCategory = useMemo(() => {
    const out: Record<string, BiomarkerTrend[]> = {}
    for (const t of trends.data ?? []) {
      const last = t.data_points[t.data_points.length - 1]
      if (flaggedOnly && !last?.flag) continue
      ;(out[t.category || 'Other'] ??= []).push(t)
    }
    return CATEGORY_ORDER.filter(c => out[c]).map(c => [c, out[c]] as const)
  }, [trends.data, flaggedOnly])

  if (trends.isLoading || reports.isLoading) return <Loading />
  if (trends.isError || reports.isError || !trends.data?.length) return <Failed />

  const reps = reports.data?.reports ?? []
  return (
    <div className="space-y-4 sm:space-y-6">
      <PageHead
        title="Labs"
        state={`${reps.length} panels · ${trends.data.length} biomarkers · latest ${day(reps[0]?.test_date)}`}
      >
        {flaggedCount > 0 && (
          <button
            type="button"
            aria-pressed={flaggedOnly}
            onClick={() => setFlaggedOnly((v) => !v)}
            className={togglePillCls(flaggedOnly)}
          >
            Flagged only ({flaggedCount})
          </button>
        )}
      </PageHead>

      <Card title="Reports">
        <ul className="divide-y divide-neutral-100 dark:divide-neutral-800">
          {reps.map(rep => {
            const out = rep.results.filter(r => r.flag === 'H' || r.flag === 'L').length
            return (
              <li key={rep.id} className="px-4 py-3">
                <div className="text-sm font-semibold">{day(rep.test_date)}</div>
                <div className="mt-0.5 text-[10px] uppercase tracking-[0.14em] tabular-nums text-neutral-500 dark:text-neutral-400">
                  {rep.lab_name} · {rep.biomarker_count} markers · {out} outside the lab's range{rep.fasting ? ' · fasting' : ''}
                </div>
              </li>
            )
          })}
        </ul>
      </Card>

      {byCategory.map(([category, list]) => (
        <section key={category}
          className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-3 sm:p-4 space-y-4">
          <div className="flex items-baseline justify-between gap-3 flex-wrap">
            <h2 className="text-xs font-semibold uppercase tracking-[0.18em]">{category}</h2>
            <span className="text-[10px] uppercase tracking-[0.14em] tabular-nums text-neutral-400 dark:text-neutral-500">
              {list.length} biomarkers
            </span>
          </div>
          <div className="space-y-4">
            {list.map(t => {
              const last = t.data_points[t.data_points.length - 1]
              const r = deriveRange(t)
              return (
                <div key={t.biomarker_name} className="rounded-xl border border-neutral-100 dark:border-neutral-800 p-3">
                  <div className="mb-2">
                    <div className="flex items-baseline justify-between gap-3 flex-wrap">
                      <h3 className="text-[11px] font-semibold uppercase tracking-[0.14em]">{t.biomarker_name}</h3>
                      {t.unit && (
                        <span className="text-[10px] uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500">{t.unit}</span>
                      )}
                    </div>
                    <BiomarkerBlurb name={t.biomarker_name} />
                  </div>
                  <LabTrendChart trend={t} />
                  <div className="mt-2 flex justify-between gap-3 text-xs text-neutral-500 dark:text-neutral-400">
                    <span>
                      Latest: {formatResultValue(last?.value)}
                      {last?.flag && (
                        <span className="ml-2 text-[10px] font-medium uppercase tracking-[0.12em] text-red-600 dark:text-red-400">
                          {flagLabel(last.flag)}
                        </span>
                      )}
                    </span>
                    {(r.low != null || r.high != null) && <span>Range {formatRange(r.low, r.high, r.comparator)}</span>}
                  </div>
                </div>
              )
            })}
          </div>
        </section>
      ))}
    </div>
  )
}
