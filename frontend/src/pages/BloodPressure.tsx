import { useMemo } from 'react'
import {
  LineChart,
  Line,
  XAxis,
  YAxis,
  Tooltip,
  ResponsiveContainer,
  ReferenceLine,
} from 'recharts'
import {
  useWithingsBloodPressure,
  useWithingsAuthStatus,
  useWithingsConnect,
  type BloodPressure,
} from '../hooks/useWithings'
import { ModuleSkeleton, SkeletonBlock } from '../components/common/ModuleSkeleton'
import { Metric, MetricSlab } from '../components/common/Metric'
import { Swatch, usePanelChrome, GOOD, OK, BAD } from '../components/charts/panelKit'
import { EmptyState } from '../components/common/EmptyState'
import { formatDay } from '../lib/datetime'
import { measuredLabel } from '../lib/freshness'


function formatDateForChart(dateStr: string, days: number): string {
  const date = new Date(dateStr)
  if (days > 90) {
    return date.toLocaleDateString('en-US', { year: '2-digit', month: 'short', day: 'numeric' })
  }
  return date.toLocaleDateString('en-US', { month: 'short', day: 'numeric' })
}

function formatFullDate(dateStr: string): string {
  return formatDay(dateStr, {
    weekday: 'short',
    year: 'numeric',
    month: 'short',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit'
  })
}

// eslint-disable-next-line @typescript-eslint/no-explicit-any
function tooltipLabelFormatter(_label: string, payload: any[]): string {
  const item = payload?.[0]?.payload
  if (item?.rawDate) {
    const dateStr = formatDay(item.rawDate, {
      weekday: 'short', year: 'numeric', month: 'short', day: 'numeric'
    })
    return item.readings > 1 ? `${dateStr} (avg of ${item.readings} readings)` : dateStr
  }
  return _label
}


// The top of the healthy corridor, per series: systolic under 120, diastolic
// under 80. Solid green, like the blood-test reference ranges — these are the
// edges of "fine", not thresholds you are being graded against.
const BP_HEALTHY_MAX = [
  { y: 120, label: 'sys max 120' },
  { y: 80, label: 'dia max 80' },
]

// Stage 2 hypertension. Not an edge of the healthy range, so it keeps the
// dashed stroke that distinguishes a threshold from a corridor — but it is a
// warning rather than chrome, so it takes the theme's amber. Green says "be
// here"; this says the opposite, and a neutral grey said neither.
const BP_THRESHOLDS = [{ y: 140, label: 'high 140' }]

const BP_BANDS = [
  { label: 'Normal', range: '<120 / <80', swatch: GOOD, color: 'text-green-600 dark:text-green-400' },
  { label: 'Elevated', range: '120–129 / <80', swatch: OK, color: 'text-amber-600 dark:text-amber-400' },
  { label: 'Stage 1', range: '130–139 / 80–89', swatch: OK, color: 'text-amber-600 dark:text-amber-400' },
  { label: 'Stage 2', range: '≥140 / ≥90', swatch: BAD, color: 'text-red-600 dark:text-red-400' },
]

/** Three bands of colour, not four. Stage 1 and Stage 2 are both "too high";
 *  the label already says which, so a fourth hue only dilutes the scale. */
function getBPCategory(systolic: number, diastolic: number): { label: string; color: string } {
  if (systolic < 120 && diastolic < 80) return BP_BANDS[0]
  if (systolic < 130 && diastolic < 80) return BP_BANDS[1]
  if (systolic < 140 || diastolic < 90) return BP_BANDS[2]
  return BP_BANDS[3]
}

/** Thin wrapper over the shared Metric so BP reads like Daily Health. */
function StatCard({
  label,
  value,
  unit,
  sublabel,
  colorClass,
}: {
  label: string
  value: string | number | null | undefined
  unit?: string
  sublabel?: string
  colorClass?: string
}) {
  return (
    <Metric label={label} value={value ?? null} unit={unit} sub={sublabel} valueClass={colorClass} />
  )
}

/**
 * Blood pressure lives inside Biometrics now (2026-08): a cuff reading is a
 * biometric, and a page per measurement stream was provenance thinking — the
 * Withings/Oura split is invisible to the person reading their own numbers.
 * The section shares the Biometrics page's time window.
 */
export function BloodPressureSection({ days }: { days: number }) {
  const { axisStroke, ink, ink2, rangeRule } = usePanelChrome()
  const { data: authStatus, isLoading: authLoading } = useWithingsAuthStatus()
  const withingsConnect = useWithingsConnect()
  const { data: bpData, isLoading: bpLoading } = useWithingsBloodPressure(days)

  const chartData = useMemo(() => {
    // Sessions, not raw readings: the backend applies the ESH/NICE home
    // monitoring protocol (readings minutes apart are one sitting; the
    // first reading of a sitting is the alerting artifact and is
    // discarded). Raw rows remain in bpData.data for the table.
    const source = (bpData as any)?.sessions ?? bpData?.data
    if (!source) return []
    // Group by day and average sitting values per day
    const byDay = new Map<string, { systolics: number[]; diastolics: number[]; heartRates: number[]; date: string }>()
    for (const d of source) {
      if (!d.systolic || !d.diastolic) continue
      const dayKey = d.date || d.timestamp.slice(0, 10)
      if (!byDay.has(dayKey)) {
        byDay.set(dayKey, { systolics: [], diastolics: [], heartRates: [], date: dayKey })
      }
      const entry = byDay.get(dayKey)!
      entry.systolics.push(d.systolic)
      entry.diastolics.push(d.diastolic)
      if (d.heart_rate) entry.heartRates.push(d.heart_rate)
    }
    return Array.from(byDay.values())
      .sort((a, b) => a.date.localeCompare(b.date))
      .map((entry) => ({
        date: formatDateForChart(entry.date, days),
        rawDate: entry.date,
        systolic: Math.round(entry.systolics.reduce((s, v) => s + v, 0) / entry.systolics.length),
        diastolic: Math.round(entry.diastolics.reduce((s, v) => s + v, 0) / entry.diastolics.length),
        heartRate: entry.heartRates.length
          ? Math.round(entry.heartRates.reduce((s, v) => s + v, 0) / entry.heartRates.length)
          : undefined,
        readings: entry.systolics.length,
      }))
  }, [bpData, days])

  const protocol = (bpData as any)?.protocol_summary
  const latestReading = protocol?.latest ?? bpData?.data?.[0]
  const averages = useMemo(() => {
    if (protocol) {
      return {
        systolic: protocol.avg_systolic,
        diastolic: protocol.avg_diastolic,
        heartRate: protocol.avg_heart_rate,
      }
    }
    if (!bpData?.data?.length) return null
    const readings = bpData.data.filter(r => r.systolic && r.diastolic)
    if (!readings.length) return null

    const avgSystolic = readings.reduce((sum, r) => sum + (r.systolic || 0), 0) / readings.length
    const avgDiastolic = readings.reduce((sum, r) => sum + (r.diastolic || 0), 0) / readings.length
    const avgHeartRate = readings.filter(r => r.heart_rate).reduce((sum, r) => sum + (r.heart_rate || 0), 0) /
      readings.filter(r => r.heart_rate).length

    return {
      systolic: Math.round(avgSystolic),
      diastolic: Math.round(avgDiastolic),
      heartRate: Math.round(avgHeartRate) || null,
    }
  }, [bpData, protocol])

  // Fit to the data, keeping the thresholds that matter in frame. Pinned to
  // [50, 180] the readings sat in a band across the middle with a third of the
  // height empty above 140 — systolic has never exceeded 133.
  const yDomain = useMemo<[number, number]>(() => {
    const vals = chartData.flatMap((d) => [d.systolic, d.diastolic]).filter((v): v is number => v != null)
    if (!vals.length) return [50, 180]
    const lo = Math.min(...vals)
    const hi = Math.max(...vals, 120)   // the normal line always stays visible
    return [Math.max(0, Math.floor((lo - 8) / 10) * 10), Math.ceil((hi + 8) / 10) * 10]
  }, [chartData])

  const sectionHeader = (
    <h2 className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white">
      Blood Pressure
    </h2>
  )

  if (authLoading || bpLoading) {
    return (
      <div className="space-y-3">
        {sectionHeader}
        <ModuleSkeleton minHeightClass="min-h-[340px]">
          <div className="space-y-5" aria-hidden="true">
            <div className="grid grid-cols-2 md:grid-cols-4 gap-3 sm:gap-4">
              {Array.from({ length: 4 }, (_, i) => (
                <div key={i} className="space-y-2 py-1">
                  <SkeletonBlock className="h-2.5 w-20" />
                  <SkeletonBlock className="h-7 w-16" />
                  <SkeletonBlock className="h-2.5 w-14" />
                </div>
              ))}
            </div>
            <SkeletonBlock className="h-44 w-full rounded-lg" />
          </div>
        </ModuleSkeleton>
      </div>
    )
  }

  if (!authStatus?.connected) {
    return (
      <EmptyState
        title="Blood pressure"
        body="Readings from a Withings blood pressure cuff, grouped into sittings."
        actions={[{ label: 'Connect Withings', onClick: () => withingsConnect.mutate('empty_state') }]}
      />
    )
  }

  const hasData = bpData?.data && bpData.data.length > 0
  // Connected without a cuff is the common case; a module that only ever
  // says "no readings" steps aside.
  if (!hasData) return null

  return (
    <div className="space-y-4 sm:space-y-6">
      {sectionHeader}

      {!hasData ? (
        <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-8 text-center">
          <h3 className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white">No blood pressure data</h3>
          <p className="text-neutral-500 dark:text-neutral-400 mt-2">
            Take a blood pressure reading with your Withings blood pressure cuff and sync your data.
          </p>
        </div>
      ) : (
        <>
          {/* Stats Cards */}
          <MetricSlab className="grid-cols-2 md:grid-cols-4">
            <StatCard
              label="Latest Reading"
              value={latestReading ? `${latestReading.systolic}/${latestReading.diastolic}` : null}
              unit="mmHg"
              sublabel={latestReading ? [getBPCategory(latestReading.systolic!, latestReading.diastolic!).label, measuredLabel('blood_pressure', latestReading.date)].filter(Boolean).join(' · ') : undefined}
              colorClass={latestReading ? getBPCategory(latestReading.systolic!, latestReading.diastolic!).color : undefined}
            />
            <StatCard
              label="Average"
              value={averages ? `${averages.systolic}/${averages.diastolic}` : null}
              unit="mmHg"
              sublabel={`Last ${days > 365 ? 'all' : days} days`}
            />
            <StatCard
              label="Latest Heart Rate"
              value={latestReading?.heart_rate}
              unit="bpm"
            />
            <StatCard
              label="Total Readings"
              value={bpData?.total}
              sublabel={`Last ${days > 365 ? 'all' : days} days`}
            />
          </MetricSlab>

          {/* Chart */}
          <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-4">
            <div className="mb-3 flex items-baseline justify-between gap-3 flex-wrap">
              <h2 className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white">
                Trend
              </h2>
              <span className="text-[10px] uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500">
                sitting-averaged · first reading of each sitting discarded
              </span>
              <span className="inline-flex items-center gap-2 text-[10px] text-neutral-400 dark:text-neutral-500">
                <Swatch color={ink} label="Systolic" />
                <Swatch color={ink2} label="Diastolic" />
              </span>
            </div>
            <div className="h-40">
              <ResponsiveContainer width="100%" height="100%">
                <LineChart data={chartData} margin={{ top: 5, right: 10, left: 0, bottom: 5 }}>
                  <XAxis
                    dataKey="date"
                    tick={{ fontSize: 10 }}
                    stroke={axisStroke} tickLine={false} axisLine={false}
                    interval={chartData.length > 30 ? Math.floor(chartData.length / 8) : 'preserveStartEnd'}
                  />
                  <YAxis
                    domain={yDomain}
                    tick={{ fontSize: 10 }}
                    stroke={axisStroke} tickLine={false} axisLine={false}
                    width={32}
                  />
                  <Tooltip
                    contentStyle={{ fontSize: 12 }}
                    formatter={(value: number, name: string) => {
                      const labels: Record<string, string> = {
                        systolic: 'Systolic',
                        diastolic: 'Diastolic',
                        heartRate: 'Heart Rate',
                      }
                      const units: Record<string, string> = {
                        systolic: 'mmHg',
                        diastolic: 'mmHg',
                        heartRate: 'bpm',
                      }
                      return [`${value} ${units[name] || ''}`, labels[name] || name]
                    }}
                    labelFormatter={tooltipLabelFormatter}
                  />
                  {/* Reference lines for BP categories */}
                  {BP_HEALTHY_MAX.filter((r) => r.y > yDomain[0] && r.y < yDomain[1]).map((r) => (
                    <ReferenceLine
                      key={r.y}
                      y={r.y}
                      stroke={rangeRule}
                      strokeWidth={1.5}
                      label={{ value: r.label, position: 'insideTopLeft', fill: rangeRule, fontSize: 9 }}
                    />
                  ))}
                  {BP_THRESHOLDS.filter((r) => r.y > yDomain[0] && r.y < yDomain[1]).map((r) => (
                    <ReferenceLine
                      key={r.y}
                      y={r.y}
                      stroke={OK}
                      strokeDasharray="4 3"
                      strokeWidth={1.5}
                      label={{ value: r.label, position: 'insideTopRight', fill: OK, fontSize: 9 }}
                    />
                  ))}
                  <Line
                    type="monotone"
                    dataKey="systolic"
                    name="systolic"
                    stroke={ink}
                    strokeWidth={2}
                    dot={false}
                  />
                  <Line
                    type="monotone"
                    dataKey="diastolic"
                    name="diastolic"
                    stroke={ink2}
                    strokeWidth={2}
                    dot={false}
                  />
                </LineChart>
              </ResponsiveContainer>
            </div>
          </div>

          {/* Readings — hairline rows rather than a filled-header table, and
              no `mmHg` on every cell: the column says it once. */}
          <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-3 sm:p-4">
            <div className="mb-3 flex items-baseline justify-between gap-3 flex-wrap">
              <h2 className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white">
                Recent Readings
              </h2>
              <span className="text-[10px] uppercase tracking-[0.14em] tabular-nums text-neutral-500 dark:text-neutral-400">
                mmHg · latest {Math.min(bpData?.data.length ?? 0, 20)}
              </span>
            </div>
            <div className="overflow-x-auto">
              <table className="w-full">
                <thead>
                  <tr className="border-b border-neutral-100 dark:border-neutral-800">
                    <th className="px-2 py-2 text-left text-[10px] font-semibold uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500">Date</th>
                    <th className="px-2 py-2 text-right text-[10px] font-semibold uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500">Sys</th>
                    <th className="px-2 py-2 text-right text-[10px] font-semibold uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500">Dia</th>
                    <th className="px-2 py-2 text-right text-[10px] font-semibold uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500">HR</th>
                    <th className="px-2 py-2 text-right text-[10px] font-semibold uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500">Category</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-neutral-100 dark:divide-neutral-800">
                  {bpData?.data.slice(0, 20).map((reading: BloodPressure) => {
                    const category = reading.systolic && reading.diastolic
                      ? getBPCategory(reading.systolic, reading.diastolic)
                      : null
                    return (
                      <tr key={reading.id} className="hover:bg-neutral-50 dark:hover:bg-neutral-950">
                        <td className="px-2 py-2 text-sm tabular-nums text-neutral-900 dark:text-white whitespace-nowrap">
                          {formatFullDate(reading.timestamp)}
                        </td>
                        <td className="px-2 py-2 text-right text-sm tabular-nums text-neutral-900 dark:text-white">
                          {reading.systolic ?? '—'}
                        </td>
                        <td className="px-2 py-2 text-right text-sm tabular-nums text-neutral-500 dark:text-neutral-400">
                          {reading.diastolic ?? '—'}
                        </td>
                        <td className="px-2 py-2 text-right text-sm tabular-nums text-neutral-500 dark:text-neutral-400">
                          {reading.heart_rate ?? '—'}
                        </td>
                        <td className={`px-2 py-2 text-right text-[10px] uppercase tracking-[0.12em] whitespace-nowrap ${category?.color || 'text-neutral-400'}`}>
                          {category?.label || '—'}
                        </td>
                      </tr>
                    )
                  })}
                </tbody>
              </table>
            </div>
          </div>

          {/* BP Categories Reference */}
          <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-4">
            <h2 className="mb-3 text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white">
              Categories
            </h2>
            <div className="divide-y divide-neutral-100 dark:divide-neutral-800 border-t border-neutral-100 dark:border-neutral-800">
              {BP_BANDS.map((b) => (
                <div key={b.label} className="flex items-baseline justify-between gap-3 py-2">
                  <span className="inline-flex items-center gap-2 text-sm text-neutral-900 dark:text-white">
                    <span className="inline-block h-2 w-2 rounded-full shrink-0" style={{ backgroundColor: b.swatch }} />
                    {b.label}
                  </span>
                  <span className="text-[10px] uppercase tracking-[0.14em] tabular-nums text-neutral-400 dark:text-neutral-500">
                    {b.range}
                  </span>
                </div>
              ))}
            </div>
          </div>
        </>
      )}
    </div>
  )
}
