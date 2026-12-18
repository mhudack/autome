import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import {
  LineChart, Line, XAxis, YAxis, Tooltip, ResponsiveContainer, ReferenceLine,
} from 'recharts'
import { Link } from 'react-router-dom'
import { Metric, MetricSlab } from '../components/common/Metric'
import { ModuleSkeleton } from '../components/common/ModuleSkeleton'
import { ACTION_PILL_CLS, SECONDARY_PILL_CLS } from '../components/common/controls'
import { GOOD, PALETTE, Swatch, usePanelChrome } from '../components/charts/panelKit'
import { FRESHNESS_DAYS, isOutOfDate } from '../lib/freshness'
import { formatDay } from '../lib/datetime'
import { ShareBioAge } from '../components/ShareBioAge'
import { useOuraVo2Max } from '../hooks/useOura'
import { Vo2MaxTrendChart } from '../components/workouts/WorkoutsVisuals'
import { formatVo2MeasuredLabel, isVo2OutOfDate, shortVo2Tier, vo2SourceName } from '../lib/vo2Max'

// Levine PhenoAge "Biological Age" (#68).
interface MarkerVal { value: number; date: string | null }
interface OrderItem { test: string; markers: string[]; loincs: string[]; state: string }
interface PhenoAge {
  available: boolean
  missing?: string[]
  stale?: string[]
  have_count?: number
  total_count?: number
  order_list?: OrderItem[]
  standing_panel?: string[]
  panel_label?: string
  dob_missing?: boolean
  phenoage?: number
  chronological_age?: number
  delta?: number
  mortality_risk_10yr?: number | null
  as_of_date?: string
  markers?: Record<string, MarkerVal>
  marker_span_days?: number
  span_warning?: boolean
  stale_warning?: boolean
  crp_flagged?: boolean
  phenoage_median_crp?: number | null
  creatinine_artifact?: boolean
  caveat: string
  history?: { as_of_date: string; phenoage: number; chronological_age: number; delta: number }[]
  /** A lab's own heart-age estimate, when a panel reported one. */
  cardiovascular_age?: {
    value: number
    as_of_date: string
    source: string | null
    history?: { day: string; value: number }[]
  } | null
}

const MARKER_LABELS: Record<string, string> = {
  albumin: 'Albumin', creatinine: 'Creatinine', glucose: 'Glucose', crp: 'CRP',
  lymphocyte_pct: 'Lymphocyte %', mcv: 'MCV', rdw: 'RDW', alp: 'ALP', wbc: 'White cell count',
  // The gap engine's canonical ids, for the "still needed" list.
  alkaline_phosphatase: 'ALP', c_reactive_protein: 'CRP', lymphocyte_percent: 'Lymphocyte %',
  white_blood_cell_count: 'White cell count',
}

/** Units used by the Levine PhenoAge formula for each contributing marker. */
const MARKER_UNITS: Record<string, string> = {
  albumin: 'g/L',
  creatinine: 'µmol/L',
  glucose: 'mmol/L',
  crp: 'mg/L',
  lymphocyte_pct: '%',
  mcv: 'fL',
  rdw: '%',
  alp: 'U/L',
  wbc: '×10⁹/L',
}

/** Query name sent to `/blood?biomarker=` when tapping a contributing marker. */
const MARKER_BIOMARKER_QUERY: Record<string, string> = {
  albumin: 'Albumin',
  creatinine: 'Creatinine',
  glucose: 'Glucose',
  crp: 'hs-CRP',
  lymphocyte_pct: 'Lymphocyte %',
  mcv: 'MCV',
  rdw: 'RDW',
  alp: 'ALP',
  wbc: 'White cell count',
}

/** Round numeric readings to at most `maxDecimals` decimal places without trailing zeroes. */
function formatMetricNumber(value: number | null | undefined, maxDecimals = 2): string | null {
  if (value == null || !Number.isFinite(value)) return null
  return Number(value.toFixed(maxDecimals)).toString()
}

function formatDateShort(iso: string | null | undefined): string | undefined {
  if (!iso) return undefined
  return formatDay(iso, { month: 'short', day: 'numeric', year: 'numeric' })
}

function usePhenoAge() {
  return useQuery({
    queryKey: ['phenoage'],
    queryFn: async (): Promise<PhenoAge> => {
      const r = await fetch('/api/health/phenoage')
      if (!r.ok) throw new Error(`phenoage ${r.status}`)
      return r.json()
    },
  })
}

export function BiologicalAge() {
  const { data, isLoading } = usePhenoAge()
  const { data: vo2Data } = useOuraVo2Max(365)
  const { axisStroke } = usePanelChrome()
  const phenoColor = GOOD
  const chronoColor = PALETTE[0]
  const vascularColor = PALETTE[1]
  const cvAge = data?.cardiovascular_age ?? null
  const qc = useQueryClient()
  const recalc = useMutation({
    mutationFn: async () => {
      const r = await fetch('/api/health/phenoage/recalculate', { method: 'POST' })
      if (!r.ok) throw new Error('recalc failed')
      return r.json()
    },
    onSuccess: (d) => qc.setQueryData(['phenoage'], d),
  })

  const deltaVal = data?.delta != null ? Number(data.delta.toFixed(1)) : null
  const cvDeltaVal =
    cvAge && data?.chronological_age != null
      ? Number((cvAge.value - data.chronological_age).toFixed(1))
      : null

  return (
    <div className="space-y-5 sm:space-y-6">
      <header className="flex flex-wrap items-end justify-between gap-4 pb-4 border-b border-neutral-200 dark:border-neutral-800">
        <div className="min-w-0">
          <h1 className="font-body text-2xl sm:text-[28px] font-semibold tracking-tight leading-tight text-neutral-900 dark:text-white">
            Biological Age
          </h1>
          <p className="mt-1 text-[10px] uppercase tracking-[0.14em] tabular-nums text-neutral-500 dark:text-neutral-400">
            Levine PhenoAge · nine blood markers
            {data?.as_of_date && ` · as of ${formatDateShort(data.as_of_date)}`}
            {data?.as_of_date && isOutOfDate('labs', data.as_of_date) ? ' · out of date' : ''}
          </p>
        </div>
        <div className="flex items-center gap-2">
          {data?.available && <ShareBioAge />}
          <button
            type="button"
            onClick={() => recalc.mutate()}
            disabled={recalc.isPending}
            className={`${SECONDARY_PILL_CLS} disabled:opacity-50`}
          >
            {recalc.isPending ? 'Recalculating…' : 'Recalculate'}
          </button>
        </div>
      </header>

      {isLoading || !data ? (
        <div className="space-y-5 sm:space-y-6" aria-busy="true" aria-label="Loading biological age">
          <ModuleSkeleton title="PhenoAge" minHeightClass="min-h-[168px]" lines={3} />
          <ModuleSkeleton title="History" minHeightClass="min-h-[240px]" lines={4} />
          <ModuleSkeleton title="Nine markers" minHeightClass="min-h-[300px]" lines={5} />
        </div>
      ) : !data.available ? (
        <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-6 space-y-4">
          <div>
            <div className="font-body text-lg font-semibold text-neutral-900 dark:text-white mb-1">Needs more data</div>
            <p className="text-[15px] prose-body text-neutral-600 dark:text-neutral-400">
              {data.total_count != null && data.have_count != null
                ? `You have ${data.have_count} of ${data.total_count} markers.`
                : 'Biological Age needs all nine markers.'}
              {' '}They come from a standard blood panel you can request.
            </p>
            {((data.missing?.length ?? 0) > 0 || (data.stale?.length ?? 0) > 0) && (
              <p className="mt-2 text-sm text-neutral-900 dark:text-white">
                {(data.missing?.length ?? 0) > 0 && (
                  <>Still needed: {data.missing!.map((m) => MARKER_LABELS[m] ?? m).join(', ')}. </>
                )}
                {(data.stale?.length ?? 0) > 0 && (
                  <>Over 12 months old: {data.stale!.map((m) => MARKER_LABELS[m] ?? m).join(', ')}.</>
                )}
              </p>
            )}
            {data.dob_missing && (
              <p className="mt-1 text-sm text-neutral-900 dark:text-white">Also needed: your date of birth.</p>
            )}
            <p className="mt-2 text-sm text-neutral-600 dark:text-neutral-400">Order:</p>
          </div>
          <ul className="space-y-2">
            {data.order_list?.map((o) => (
              <li key={o.test} className="border-t border-neutral-100 dark:border-neutral-800 pt-2">
                <div className="text-sm text-neutral-900 dark:text-white">
                  {o.test}
                  {o.state === 'stale' && (
                    <span className="ml-2 text-[10px] uppercase tracking-[0.12em] text-amber-600 dark:text-amber-400">stale</span>
                  )}
                </div>
                <div className="mt-0.5 text-[10px] uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500">
                  supplies {o.markers.join(', ')}
                </div>
              </li>
            ))}
          </ul>
          {data.standing_panel && (
            <div className="pt-2 border-t border-neutral-100 dark:border-neutral-700">
              <div className="text-xs font-semibold uppercase tracking-wide text-neutral-500 dark:text-neutral-400 mb-1">
                Standing {data.panel_label ?? 'panel'} — book these together each draw
              </div>
              <div className="flex items-center gap-2 flex-wrap">
                <code className="text-xs text-neutral-700 dark:text-neutral-300">{data.standing_panel.join(' · ')}</code>
                <button
                  type="button"
                  onClick={() => navigator.clipboard?.writeText((data.standing_panel ?? []).join('\n'))}
                  className="text-[10px] uppercase tracking-[0.12em] text-neutral-500 dark:text-neutral-400 underline decoration-dotted underline-offset-2 hover:decoration-solid"
                >Copy</button>
              </div>
            </div>
          )}
          {/* What fills it: a blood panel uploaded, and a date of birth. */}
          <div className="pt-2 flex flex-wrap items-center gap-2">
            <Link to="/upload?type=lab&from=empty_state" className={ACTION_PILL_CLS}>Upload blood test</Link>
            {data.dob_missing && (
              <Link to="/health-history" className={SECONDARY_PILL_CLS}>Add date of birth</Link>
            )}
          </div>
        </div>
      ) : (
        <>
          {/* ── PhenoAge ────────────────────────────────────────────────── */}
          <section className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-4 sm:p-5 space-y-5">
            <div className="flex items-baseline justify-between gap-3 flex-wrap">
              <h2 className="font-body text-lg font-semibold tracking-tight text-neutral-900 dark:text-white">
                PhenoAge
              </h2>
              {data.as_of_date && (
                <span className="text-[10px] uppercase tracking-[0.14em] tabular-nums text-neutral-500 dark:text-neutral-400">
                  {formatDateShort(data.as_of_date)}
                </span>
              )}
            </div>

            <MetricSlab className="grid-cols-2 lg:grid-cols-4">
              <Metric label="Biological" value={formatMetricNumber(data.phenoage, 1)} unit="yrs" />
              <Metric label="Chronological" value={formatMetricNumber(data.chronological_age, 1)} unit="yrs" />
              <Metric
                label="Delta"
                value={deltaVal != null ? `${deltaVal > 0 ? '+' : ''}${deltaVal}` : null}
                unit="yrs"
                valueClass={ageClass(deltaVal ?? 0)}
                sub={
                  deltaVal == null
                    ? undefined
                    : deltaVal <= 0
                      ? `${Math.abs(deltaVal)} yrs younger`
                      : `${deltaVal} yrs older`
                }
              />
              <Metric
                label="Ten year mortality estimate"
                value={
                  data.mortality_risk_10yr != null
                    ? formatMetricNumber(data.mortality_risk_10yr * 100, 2)
                    : null
                }
                unit="%"
              />
            </MetricSlab>

            {/* Caveats about how PhenoAge was computed */}
            {(data.span_warning || data.stale_warning || data.crp_flagged || data.creatinine_artifact) && (
              <div className="rounded-xl border border-amber-200/80 dark:border-amber-900/50 bg-amber-50/40 dark:bg-amber-950/20 px-3.5 py-2.5 space-y-1.5">
                {data.span_warning && <Warn>Markers span {data.marker_span_days} days (&gt;6 months) — they may not reflect a single point in time.</Warn>}
                {data.stale_warning && <Warn>Some markers are over 12 months old; consider a fresh panel.</Warn>}
                {data.crp_flagged && (
                  <Warn>
                    CRP looks like a transient spike. PhenoAge with your median CRP is{' '}
                    <strong>{formatMetricNumber(data.phenoage_median_crp, 1)}</strong> (vs {formatMetricNumber(data.phenoage, 1)} with the latest CRP).
                  </Warn>
                )}
                {data.creatinine_artifact && <Warn>Creatinine is elevated with normal kidney function — high muscle mass can inflate PhenoAge for trained individuals.</Warn>}
              </div>
            )}

            <div className="border-t border-neutral-100 dark:border-neutral-800 pt-5">
              <div className="mb-3 flex items-baseline justify-between gap-2 flex-wrap">
                <h3 className="text-[11px] font-semibold uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
                  Contributing markers
                </h3>
                <span className="text-[10px] uppercase tracking-[0.12em] text-neutral-400 dark:text-neutral-500">
                  Tap any marker to view latest lab
                </span>
              </div>
              <MetricSlab className="grid-cols-2 sm:grid-cols-3">
                {Object.entries(data.markers ?? {}).map(([k, v]) => {
                  const queryName = MARKER_BIOMARKER_QUERY[k] ?? MARKER_LABELS[k] ?? k
                  return (
                    <Metric
                      key={k}
                      to={`/blood?biomarker=${encodeURIComponent(queryName)}`}
                      label={MARKER_LABELS[k] ?? k}
                      value={formatMetricNumber(v.value, 2)}
                      unit={MARKER_UNITS[k]}
                      sub={formatDateShort(v.date)}
                      flag={
                        <span className="ml-auto text-[10px] text-neutral-300 dark:text-neutral-600" aria-hidden="true">
                          ↗
                        </span>
                      }
                    />
                  )
                })}
              </MetricSlab>
            </div>

            {(data.history?.length ?? 0) > 1 && (
              <div className="border-t border-neutral-100 dark:border-neutral-800 pt-5">
                <div className="mb-3 flex items-baseline justify-between gap-3 flex-wrap">
                  <h3 className="text-[11px] font-semibold uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
                    History
                  </h3>
                  <span className="inline-flex items-center gap-3 text-[11px] text-neutral-500 dark:text-neutral-400">
                    <Swatch color={phenoColor} label="PhenoAge" />
                    <Swatch color={chronoColor} label="Chronological" />
                  </span>
                </div>
                <div className="h-48">
                  <ResponsiveContainer width="100%" height="100%">
                    <LineChart data={data.history} margin={{ top: 8, right: 12, left: 0, bottom: 4 }}>
                      <XAxis
                        dataKey="as_of_date"
                        tickFormatter={(d: string) => formatDay(d, { month: 'short', year: '2-digit' })}
                        tick={{ fontSize: 10 }}
                        stroke={axisStroke}
                        tickLine={false}
                        axisLine={false}
                        minTickGap={24}
                      />
                      <YAxis
                        domain={['dataMin - 2', 'dataMax + 2']}
                        tickFormatter={(v: number) => `${Math.round(v)}`}
                        tick={{ fontSize: 10 }}
                        stroke={axisStroke}
                        tickLine={false}
                        axisLine={false}
                        width={32}
                      />
                      <Tooltip
                        contentStyle={{ fontSize: 12, borderRadius: '0.75rem' }}
                        labelFormatter={(d: string) => formatDateShort(d) ?? d}
                        formatter={(value: number, name: string) => [`${formatMetricNumber(value, 1)} yrs`, name]}
                      />
                      <Line
                        type="monotone"
                        dataKey="phenoage"
                        name="PhenoAge"
                        stroke={phenoColor}
                        strokeWidth={2.25}
                        dot={{ r: 3, fill: phenoColor, strokeWidth: 0 }}
                        activeDot={{ r: 5 }}
                      />
                      <Line
                        type="monotone"
                        dataKey="chronological_age"
                        name="Chronological"
                        stroke={chronoColor}
                        strokeWidth={1.75}
                        strokeDasharray="5 3"
                        dot={false}
                        activeDot={{ r: 4 }}
                      />
                    </LineChart>
                  </ResponsiveContainer>
                </div>
              </div>
            )}
          </section>

          {/* ── Cardiovascular age ──────────────────────────────────────── */}
          {cvAge && (
            <section className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-4 sm:p-5 space-y-5">
              <div className="flex items-baseline justify-between gap-3 flex-wrap">
                <h2 className="font-body text-lg font-semibold tracking-tight text-neutral-900 dark:text-white">
                  Cardiovascular Age
                </h2>
                <span className="text-[10px] uppercase tracking-[0.14em] tabular-nums text-neutral-500 dark:text-neutral-400">
                  {[cvAge.source, formatDateShort(cvAge.as_of_date)].filter(Boolean).join(' · ')}
                </span>
              </div>

              <MetricSlab className="grid-cols-2 lg:grid-cols-3">
                <Metric label="Vascular" value={formatMetricNumber(cvAge.value, 1)} unit="yrs" />
                <Metric label="Chronological" value={formatMetricNumber(data.chronological_age, 1)} unit="yrs" />
                {cvDeltaVal != null && (
                  <Metric
                    label="Delta"
                    value={`${cvDeltaVal > 0 ? '+' : ''}${cvDeltaVal}`}
                    unit="yrs"
                    valueClass={ageClass(cvDeltaVal)}
                    sub={
                      cvDeltaVal <= 0
                        ? `${Math.abs(cvDeltaVal)} yrs younger`
                        : `${cvDeltaVal} yrs older`
                    }
                  />
                )}
              </MetricSlab>

              {(cvAge.history?.length ?? 0) > 1 && (
                <div className="border-t border-neutral-100 dark:border-neutral-800 pt-5">
                  <div className="mb-3 flex items-baseline justify-between gap-3 flex-wrap">
                    <h3 className="text-[11px] font-semibold uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
                      History
                    </h3>
                    <span className="inline-flex items-center gap-3 text-[11px] text-neutral-500 dark:text-neutral-400">
                      <Swatch color={vascularColor} label="Vascular" />
                      {data.chronological_age != null && <Swatch color={chronoColor} label="Chronological" />}
                    </span>
                  </div>
                  <div className="h-44">
                    <ResponsiveContainer width="100%" height="100%">
                      <LineChart data={cvAge.history} margin={{ top: 8, right: 12, left: 0, bottom: 4 }}>
                        <XAxis
                          dataKey="day"
                          tickFormatter={(d: string) => formatDay(d, { month: 'short', year: '2-digit' })}
                          tick={{ fontSize: 10 }}
                          stroke={axisStroke}
                          tickLine={false}
                          axisLine={false}
                          minTickGap={24}
                        />
                        <YAxis
                          domain={cvYDomain(cvAge.history, data.chronological_age)}
                          tickFormatter={(v: number) => `${Math.round(v)}`}
                          tick={{ fontSize: 10 }}
                          stroke={axisStroke}
                          tickLine={false}
                          axisLine={false}
                          width={32}
                        />
                        <Tooltip
                          contentStyle={{ fontSize: 12, borderRadius: '0.75rem' }}
                          labelFormatter={(d: string) => formatDateShort(d) ?? d}
                          formatter={(value: number, name: string) => [`${formatMetricNumber(value, 1)} yrs`, name]}
                        />
                        {data.chronological_age != null && (
                          <ReferenceLine
                            y={data.chronological_age}
                            stroke={chronoColor}
                            strokeDasharray="5 3"
                          />
                        )}
                        <Line type="monotone" dataKey="value" name="Vascular age" stroke={vascularColor} strokeWidth={2.25} dot={false} />
                      </LineChart>
                    </ResponsiveContainer>
                  </div>
                </div>
              )}
            </section>
          )}

          {/* ── Cardiorespiratory fitness (VO2 max) ────────────────────── */}
          {vo2Data?.latest && (() => {
            const latest = vo2Data.latest
            const vo2Stale = isVo2OutOfDate(vo2Data)
            const tier = shortVo2Tier(
              latest.value,
              vo2Data.age_years ?? data.chronological_age,
              vo2Data.sex,
            )
            const readings = vo2Stale ? [] : vo2Data.data
            const delta = vo2Stale ? null : vo2Data.delta
            const toneCls = vo2Stale
              ? undefined
              : tier?.tone === 'good'
                ? 'text-green-600 dark:text-green-400'
                : tier?.tone === 'bad'
                  ? 'text-red-600 dark:text-red-400'
                  : undefined
            return (
              <section className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 px-3 py-3.5 sm:p-5 space-y-4">
                <div className="flex items-baseline justify-between gap-3 flex-wrap">
                  <h2 className="font-body text-lg font-semibold tracking-tight text-neutral-900 dark:text-white">
                    VO2 Max
                  </h2>
                  <div className="flex items-center gap-3 text-[10px] uppercase tracking-[0.14em] tabular-nums text-neutral-500 dark:text-neutral-400">
                    <span>
                      {[vo2SourceName(latest.source, latest.method), formatVo2MeasuredLabel(latest.day, vo2Stale)].filter(Boolean).join(' · ')}
                    </span>
                    <Link
                      to="/oura#vo2-max"
                      className="underline decoration-dotted underline-offset-2 hover:text-neutral-900 dark:hover:text-white"
                    >
                      Biometrics →
                    </Link>
                  </div>
                </div>

                <MetricSlab className="grid-cols-2 lg:grid-cols-3">
                  <Metric
                    label="VO2 Max"
                    value={latest.value.toFixed(1)}
                    unit="mL/kg"
                    valueClass={toneCls}
                  />
                  <Metric
                    label="Fitness Tier"
                    value={tier ? tier.label.split(' · ')[0] : '—'}
                    valueClass={toneCls}
                    sub={tier?.label.includes(' · ') ? tier.label.split(' · ')[1] : undefined}
                  />
                  <Metric
                    label="Trend"
                    value={
                      delta != null
                        ? `${delta > 0 ? '+' : delta < 0 ? '−' : ''}${Math.abs(delta).toFixed(1)}`
                        : '—'
                    }
                    unit={delta != null ? 'mL/kg' : undefined}
                    sub={vo2Stale ? 'out of date' : delta != null ? 'same-source change' : 'single reading'}
                  />
                </MetricSlab>

                {readings.length >= 2 ? (
                  <div className="border-t border-neutral-100 dark:border-neutral-800 pt-4">
                    <Vo2MaxTrendChart
                      readings={readings}
                      ageYears={vo2Data.age_years ?? data.chronological_age}
                      sex={vo2Data.sex}
                      height={132}
                    />
                  </div>
                ) : vo2Stale ? (
                  <p className="border-t border-neutral-100 dark:border-neutral-800 pt-3 text-xs tabular-nums text-neutral-500 dark:text-neutral-400">
                    No VO2 max readings in the last {FRESHNESS_DAYS.vo2_max} days. Last recorded {formatDateShort(latest.day)} ({vo2SourceName(latest.source, latest.method)}).
                  </p>
                ) : null}
              </section>
            )
          })()}

          {data.caveat && (
            <p className="text-xs text-neutral-400 dark:text-neutral-500 leading-relaxed">
              {data.caveat}
            </p>
          )}
        </>
      )}
    </div>
  )
}

/** Green at or below your chronological age, red above. */
function ageClass(delta: number): string {
  return delta <= 0 ? 'text-green-600 dark:text-green-400' : 'text-red-600 dark:text-red-400'
}

/** Include chronological age in the Cardiovascular Age chart domain so its reference line stays visible. */
function cvYDomain(
  history: { value: number }[] | undefined,
  chronologicalAge: number | undefined,
): [number, number] {
  const vals = (history ?? []).map((h) => h.value).filter((v) => Number.isFinite(v))
  if (chronologicalAge != null && Number.isFinite(chronologicalAge)) vals.push(chronologicalAge)
  if (!vals.length) return [0, 100]
  return [Math.floor(Math.min(...vals) - 2), Math.ceil(Math.max(...vals) + 2)]
}

function Warn({ children }: { children: React.ReactNode }) {
  return (
    <div className="flex gap-2 text-xs leading-relaxed text-neutral-600 dark:text-neutral-300">
      <span className="text-amber-600 dark:text-amber-400 shrink-0 font-semibold" aria-hidden>!</span>
      <span>{children}</span>
    </div>
  )
}

export default BiologicalAge
