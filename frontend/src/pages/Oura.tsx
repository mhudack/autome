import { useState, useMemo, useRef, useEffect } from 'react'
import { Link, useLocation } from 'react-router-dom'
import { useToday, localDay } from '../hooks/useToday'
import {
  LineChart,
  Line,
  BarChart,
  Bar,
  Cell,
  ComposedChart,
  XAxis,
  YAxis,
  Tooltip,
  ResponsiveContainer,
  ReferenceLine,
} from 'recharts'
import { TrendLineChart } from '../components/charts/TrendLineChart'
import {
  useOuraSummary,
  useOuraScores,
  useOuraSleep,
  useOuraActivity,
  useOuraReadiness,
  useOuraStress,
  useOuraSpo2,
  useOuraCardiovascularAge,
  useOuraVo2Max,
  useOuraHeartRate,
  useOuraDaily,
  useOuraTrend,
  useZone2,
  useOuraAuthStatus,
  useOuraConnect,
  useOuraDisconnect,
  useOuraSync,
  useOuraSyncStatus,
  useOuraAutoSync,
  type DailySleep,
  type DailyActivity,
  type DailyReadiness,
  type DailyStress,
} from '../hooks/useOura'
import { DeferredViewport } from '../components/common/DeferredViewport'
import { EmptyState } from '../components/common/EmptyState'
import { SkeletonBlock } from '../components/common/ModuleSkeleton'
import { ConnectNotice, isJustConnected } from '../components/devices/ConnectNotice'
import { reportSyncRetry } from '../lib/deviceConnect'
import { Metric, MetricSlab } from '../components/common/Metric'
import { ACTION_PILL_CLS, SECONDARY_PILL_CLS } from '../components/common/controls'
import { usePanelChrome, REFERENCE, SCORE_COLORS, PALETTE, GOOD, BAD, MUTED, Band, Swatch, fitScoreDomain, longAxis } from '../components/charts/panelKit'
import { Zone2Panel } from '../components/charts/Zone2Panel'
import { Vo2MaxTrendChart } from '../components/workouts/WorkoutsVisuals'
import { BloodPressureSection } from './BloodPressure'
import { formatDay, relativeTime } from '../lib/datetime'
import { daysSince, FRESHNESS_DAYS } from '../lib/freshness'
import { useUnits } from '../hooks/useUnits'
import { formatTempDelta, tempLabel } from '../lib/units'
import { formatVo2MeasuredLabel, isVo2OutOfDate, normalizeBioSex, referenceVo2Median, shortVo2Tier, vo2SourceName } from '../lib/vo2Max'


const DATE_RANGE_OPTIONS = [
  { value: 14, label: '14d' },
  { value: 30, label: '30d' },
  { value: 90, label: '90d' },
  { value: 182, label: '6 mths' },
  { value: 365, label: '1 yr' },
]

/** The window every section on the page reads from. It used to be duplicated
 * into each module, so changing it in one place left the rest showing a
 * different period. */
function RangePicker({ value, onChange }: { value: number; onChange: (days: number) => void }) {
  return (
    <div className="flex flex-wrap gap-1">
      {DATE_RANGE_OPTIONS.map((opt) => (
        <button
          key={opt.value}
          onClick={() => onChange(opt.value)}
          className={`px-2 py-0.5 rounded-full text-[10px] uppercase tracking-[0.08em] whitespace-nowrap transition-colors ${
            value === opt.value
              ? 'bg-neutral-900 dark:bg-white text-white dark:text-black'
              : 'border border-neutral-200 dark:border-neutral-800 text-neutral-500 dark:text-neutral-400 hover:border-neutral-900 dark:hover:border-white'
          }`}
        >
          {opt.label}
        </button>
      ))}
    </div>
  )
}

/** Step a YYYY-MM-DD string by whole days without tripping over timezones. */
function shiftDay(day: string, delta: number): string {
  const d = new Date(day + 'T12:00:00')
  d.setDate(d.getDate() + delta)
  return localDay(d)
}

/** One date format across this page and the dashboard. */
function fmtDay(day: string | null | undefined): string {
  if (!day) return ''
  const d = new Date(day.length <= 10 ? day + 'T00:00:00' : day)
  if (Number.isNaN(d.getTime())) return ''
  return d.toLocaleDateString('en-US', { day: 'numeric', month: 'short', year: 'numeric' })
}

function formatDateForChart(dateStr: string, days: number): string {
  const date = new Date(dateStr.length <= 10 ? dateStr + 'T00:00:00' : dateStr)
  // Include the year once the window is long enough for it to matter.
  if (days > 90) {
    return date.toLocaleDateString('en-US', { year: '2-digit', month: 'short', day: 'numeric' })
  }
  return date.toLocaleDateString('en-US', { day: 'numeric', month: 'short' })
}

/** Date axis for the daily charts: past a month, `longAxis` (at most five
 *  month ticks, THEME's chart rules); within a month, labels thinned by gap so
 *  they can't collide at phone width. */
function dayAxis(axisStroke: string, rows: { rawDay: string }[]) {
  if (rows.length > 31) return longAxis(axisStroke, rows.map((r) => r.rawDay), 'rawDay')
  return (
    <XAxis dataKey="day" tick={{ fontSize: 10 }} stroke={axisStroke} tickLine={false} axisLine={false} interval="preserveStartEnd" minTickGap={24} />
  )
}

/** "2026-09-14" → "Sep 14, 2026", for a range in a header. */
function shortDate(dateStr: string | null): string {
  if (!dateStr) return ''
  return formatDay(dateStr.length <= 10 ? dateStr + 'T00:00:00' : dateStr, {
    day: 'numeric', month: 'short', year: 'numeric',
  })
}

/** Full date for tooltips — matches the dashboard's tooltip format. */
function formatFullDate(dateStr: string): string {
  return formatDay(dateStr.length <= 10 ? dateStr + 'T00:00:00' : dateStr, {
    weekday: 'short',
    day: 'numeric',
    month: 'short',
    year: 'numeric',
  })
}

// eslint-disable-next-line @typescript-eslint/no-explicit-any
function tooltipLabelFormatter(_label: string, payload: any[]): string {
  if (payload?.[0]?.payload?.rawDay) {
    return formatFullDate(payload[0].payload.rawDay)
  }
  return _label
}

/** Fit a 0-100 score axis to the data instead of pinning it to the full scale.
 * Scores sit in a narrow band near the top, so a fixed 0-100 axis spends half
 * its height on empty space and flattens the movement that matters. Snapped to
 * 5s so gridline values stay round, and clamped to 0/100 so it can never imply
 * a score outside the scale. */
/** Minutes as "1h 20m" — bare three-digit minute counts are hard to read. */
function fmtMinutes(min: number | null | undefined): string | null {
  if (min == null) return null
  const h = Math.floor(min / 60)
  const m = Math.round(min % 60)
  return h > 0 ? `${h}h ${String(m).padStart(2, '0')}m` : `${m}m`
}

// Oura's own labels for these bands are Optimal / Good / Pay attention. The
// middle one is GOOD — it is the ordinary state of a healthy week — and
// painting it amber made a 79 read as a warning the data never gave. So the
// middle band carries no colour at all, which is THEME.md's rule applied
// rather than bent: green when a score is genuinely optimal, red when it
// genuinely wants attention, ink for the ordinary case in between.
function scoreClass(score: number | null): string {
  if (score === null) return 'text-neutral-400 dark:text-neutral-500'
  if (score >= 85) return 'text-green-600 dark:text-green-400'
  if (score >= 70) return 'text-neutral-900 dark:text-neutral-100'
  return 'text-red-600 dark:text-red-400'
}

/** A reading inside a section's slab. Kept as a thin wrapper over the shared
 * Metric so every Oura stat lands in the same widget idiom as Daily Health. */
function StatCard({
  label,
  value,
  unit,
  sub,
  score,
  valueClassOverride,
}: {
  label: string
  value: string | number | null
  unit?: string
  sub?: string
  /** Pass the raw score to colour the figure on Oura's bands. */
  score?: number | null
  /** For values that aren't 0-100 scores but still carry a verdict. */
  valueClassOverride?: string
}) {
  return (
    <Metric
      label={label}
      value={value}
      unit={unit}
      sub={sub}
      valueClass={valueClassOverride ?? (score !== undefined ? scoreClass(score) : undefined)}
    />
  )
}

/** One labelled band of the page. Sections replace what used to be tabs, so
 * the whole ring reads top to bottom instead of behind seven doors. */
function Section({
  id,
  title,
  meta,
  children,
}: {
  id?: string
  title: string
  meta?: React.ReactNode
  children: React.ReactNode
}) {
  return (
    <section
      id={id}
      className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 px-2.5 py-3 sm:p-4 scroll-mt-[calc(4.5rem+env(safe-area-inset-top,0px))]"
    >
      <div className="mb-3 flex items-baseline justify-between gap-3 flex-wrap">
        <h2 className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white">
          {title}
        </h2>
        {meta && (
          <span className="text-[10px] sm:text-xs text-neutral-400 dark:text-neutral-500 text-right">{meta}</span>
        )}
      </div>
      {children}
    </section>
  )
}

/** Height-matched monochrome placeholder using the same Section/grid/chart
 *  geometry as loaded Oura modules so staggered API responses don't shift
 *  lower sections (HUD-544). */
function OuraSectionSkeleton({
  title,
  slabs = 1,
  charts = 1,
  chartHeight = 'h-32',
}: {
  title: string
  slabs?: number
  charts?: number
  chartHeight?: string
}) {
  return (
    <Section title={title}>
      <div className="divide-y divide-neutral-100 dark:divide-neutral-800" aria-busy="true" aria-label={`Loading ${title}`}>
        <div className="py-3 first:pt-0 space-y-4">
          {Array.from({ length: slabs }, (_, s) => (
            <div key={s} className="grid grid-cols-2 md:grid-cols-4 gap-3 sm:gap-4">
              {Array.from({ length: 4 }, (_, i) => (
                <div key={i} className="space-y-2 py-1">
                  <SkeletonBlock className="h-2.5 w-16" />
                  <SkeletonBlock className="h-7 w-14" />
                  <SkeletonBlock className="h-2.5 w-12" />
                </div>
              ))}
            </div>
          ))}
        </div>
        {Array.from({ length: charts }, (_, c) => (
          <div key={c} className="py-3 last:pb-0 space-y-2">
            <SkeletonBlock className="h-2.5 w-24" />
            <SkeletonBlock className={`${chartHeight} w-full rounded-lg`} />
          </div>
        ))}
      </div>
    </Section>
  )
}

function OverviewSection({ days }: { days: number }) {
  const { axisStroke } = usePanelChrome()
  const { data: summary, isLoading: summaryLoading } = useOuraSummary(days)
  const { data: scores, isLoading: scoresLoading } = useOuraScores(days)

  const chartData = useMemo(() => {
    if (!scores?.data) return []
    return scores.data.toReversed().map((d) => ({
      day: formatDateForChart(d.day, days),
      rawDay: d.day,
      sleep: d.sleep_score,
      activity: d.activity_score,
      readiness: d.readiness_score,
    }))
  }, [scores, days])
  const scoreDomain = useMemo(() => fitScoreDomain(chartData, ['sleep', 'activity', 'readiness']), [chartData])



  if (summaryLoading || scoresLoading) {
    return <OuraSectionSkeleton title="Today" slabs={1} charts={1} />
  }

  // No data at all is the page's empty state (OuraEmpty), not this module's.
  if (!summary || summary.total_days === 0) return null

  const latest = scores?.data?.[0]
  // Activity score is only available for completed days, so use yesterday's data
  const yesterdayActivity = scores?.data?.[1]

  return (
    <Section
      id="scores"
      title="Today"
      meta={
        <span className="inline-flex items-center gap-3 flex-wrap justify-end">
          <span>
            {summary.total_days}d · {shortDate(summary.first_date)} – {shortDate(summary.last_date)}
          </span>
        </span>
      }
    >
      <div className="divide-y divide-neutral-100 dark:divide-neutral-800">
        {/* One row instead of two. Today's figure and the period average were
            separate grids saying the same four things twice; the average now
            sits under the score it belongs to, which is where you'd compare
            them anyway. */}
          <MetricSlab className="grid-cols-2 md:grid-cols-4">
            <StatCard
              label="Sleep"
              value={latest?.sleep_score ?? null}
              score={latest?.sleep_score ?? null}
              sub={summary.avg_sleep_score != null ? `avg ${summary.avg_sleep_score}` : undefined}
            />
            <StatCard
              label="Readiness"
              value={latest?.readiness_score ?? null}
              score={latest?.readiness_score ?? null}
              sub={summary.avg_readiness_score != null ? `avg ${summary.avg_readiness_score}` : undefined}
            />
            <StatCard
              label="Activity"
              value={yesterdayActivity?.activity_score ?? null}
              score={yesterdayActivity?.activity_score ?? null}
              sub={summary.avg_activity_score != null ? `avg ${summary.avg_activity_score}` : undefined}
            />
            <StatCard
              label="Active Cal"
              value={yesterdayActivity?.active_calories?.toLocaleString() ?? null}
              sub={summary.avg_active_calories != null ? `avg ${summary.avg_active_calories.toLocaleString()}` : undefined}
            />
          </MetricSlab>

        {/* Score Trends */}
        <Band title="Score Trends" height="h-32">
          <ResponsiveContainer width="100%" height="100%">
            <LineChart data={chartData} margin={{ top: 5, right: 4, left: 0, bottom: 5 }}>
              {dayAxis(axisStroke, chartData)}
              <YAxis domain={scoreDomain} tick={{ fontSize: 10 }} stroke={axisStroke} tickLine={false} axisLine={false} width={28} />
              <Tooltip contentStyle={{ fontSize: 12 }} labelFormatter={tooltipLabelFormatter} />
              <ReferenceLine y={70} stroke={REFERENCE} strokeDasharray="3 3" />
              <Line isAnimationActive={false} type="monotone" dataKey="sleep" name="Sleep" stroke={SCORE_COLORS.sleep} strokeWidth={2} dot={false} />
              <Line isAnimationActive={false} type="monotone" dataKey="activity" name="Activity" stroke={SCORE_COLORS.activity} strokeWidth={2} dot={false} />
              <Line isAnimationActive={false} type="monotone" dataKey="readiness" name="Readiness" stroke={SCORE_COLORS.readiness} strokeWidth={2} dot={false} />
            </LineChart>
          </ResponsiveContainer>
        </Band>

        {/* Resting Heart Rate Trend */}

        {/* HRV Trend */}
      </div>
    </Section>
  )
}

function SleepSection({ days }: { days: number }) {
  const { axisStroke } = usePanelChrome()
  const { data, isLoading } = useOuraSleep(days)

  const chartData = useMemo(() => {
    if (!data?.data) return []
    const base = data.data.toReversed().map((d: DailySleep) => ({
      day: formatDateForChart(d.day, days),
      rawDay: d.day,
      score: d.score,
      deepSleep: d.contributors_deep_sleep,
      remSleep: d.contributors_rem_sleep,
      efficiency: d.contributors_efficiency,
    }))
    // 7-day trailing moving average over sleep score. Null/missing scores
    // are dropped from the window rather than treated as zero.
    const window = 7
    return base.map((row, i) => {
      const slice = base.slice(Math.max(0, i - window + 1), i + 1)
      const valid = slice
        .map(s => s.score)
        .filter((v): v is number => typeof v === 'number')
      const scoreMa7 = valid.length > 0
        ? Math.round((valid.reduce((a, b) => a + b, 0) / valid.length) * 10) / 10
        : null
      return { ...row, scoreMa7 }
    })
  }, [data, days])
  const scoreDomain = useMemo(() => fitScoreDomain(chartData, ['score']), [chartData])

  if (isLoading) {
    return <OuraSectionSkeleton title="Sleep" slabs={2} charts={2} />
  }

  if (!data?.data?.length) {
    // An empty module steps aside; a page with no data at all shows OuraEmpty.
    return null
  }

  const latest = data.data[0]

  return (
    <Section title="Sleep">
      <div className="divide-y divide-neutral-100 dark:divide-neutral-800">
        {/* Latest Sleep */}
        <Band title="" height="">
          <MetricSlab className="grid-cols-2 md:grid-cols-4">
            <StatCard label="Sleep Score" value={latest.score} score={latest.score} />
            <StatCard label="Deep Sleep" value={latest.contributors_deep_sleep} />
            <StatCard label="REM Sleep" value={latest.contributors_rem_sleep} />
            <StatCard label="Efficiency" value={latest.contributors_efficiency} />
          </MetricSlab>
          <MetricSlab className="grid-cols-2 md:grid-cols-4 mt-4">
            <StatCard label="Restfulness" value={latest.contributors_restfulness} />
            <StatCard label="Latency" value={latest.contributors_latency} />
            <StatCard label="Timing" value={latest.contributors_timing} />
            <StatCard label="Total Sleep" value={latest.contributors_total_sleep} />
          </MetricSlab>
        </Band>

        {/* Sleep Score Trend */}
        <Band title="Sleep Score trend" height="h-32">
          <ResponsiveContainer width="100%" height="100%">
            <ComposedChart data={chartData} margin={{ top: 5, right: 4, left: 0, bottom: 5 }}>
              {dayAxis(axisStroke, chartData)}
              <YAxis domain={scoreDomain} tick={{ fontSize: 10 }} stroke={axisStroke} tickLine={false} axisLine={false} width={28} />
              <Tooltip contentStyle={{ fontSize: 12 }} labelFormatter={tooltipLabelFormatter} />
              <ReferenceLine y={70} stroke={REFERENCE} strokeDasharray="3 3" />
              <Line isAnimationActive={false} type="monotone" dataKey="score" name="Sleep Score" stroke={SCORE_COLORS.sleep} strokeWidth={2}  dot={false} />
              <Line isAnimationActive={false} type="monotone" dataKey="scoreMa7" name="7-day avg" stroke="#8a8a8e" strokeWidth={2} dot={false} />
            </ComposedChart>
          </ResponsiveContainer>
        </Band>

        {/* Contributors Chart */}
        <Band title="Sleep Contributors" height="h-32">
          <ResponsiveContainer width="100%" height="100%">
            <LineChart data={chartData} margin={{ top: 5, right: 4, left: 0, bottom: 5 }}>
              {dayAxis(axisStroke, chartData)}
              <YAxis domain={scoreDomain} tick={{ fontSize: 10 }} stroke={axisStroke} tickLine={false} axisLine={false} width={28} />
              <Tooltip contentStyle={{ fontSize: 12 }} labelFormatter={tooltipLabelFormatter} />
              <Line isAnimationActive={false} type="monotone" dataKey="deepSleep" name="Deep Sleep" stroke={PALETTE[1]} strokeWidth={1.5} dot={false} />
              <Line isAnimationActive={false} type="monotone" dataKey="remSleep" name="REM Sleep" stroke={PALETTE[0]} strokeWidth={1.5} dot={false} />
              <Line isAnimationActive={false} type="monotone" dataKey="efficiency" name="Efficiency" stroke={SCORE_COLORS.readiness} strokeWidth={1.5} dot={false} />
            </LineChart>
          </ResponsiveContainer>
        </Band>
      </div>
    </Section>
  )
}

function spo2ToneClass(value: number | null | undefined): string | undefined {
  if (value == null) return undefined
  if (value < 90) return 'text-red-600 dark:text-red-400'
  if (value < 93) return 'text-amber-600 dark:text-amber-400'
  return undefined
}

function fmtBdi(value: number): string {
  return Number.isInteger(value) ? String(value) : value.toFixed(1)
}

/**
 * Overnight peripheral blood oxygen (SpO2 %) and Oura's proprietary breathing
 * disturbance index (unitless 0–100 index) from `daily_spo2`. Renders nothing
 * when there is no data (Gen 2 rings or accounts without Blood Oxygen Sensing).
 */
function BloodOxygenSection({ days }: { days: number }) {
  const { axisStroke } = usePanelChrome()
  const { data, isLoading } = useOuraSpo2(days)

  const chartData = useMemo(() => {
    if (!data?.data?.length) return []
    const base = data.data.map((d) => ({
      day: formatDateForChart(d.day, days),
      rawDay: d.day,
      ts: new Date(d.day + 'T12:00:00').getTime(),
      spo2: d.spo2_average,
      bdi: d.breathing_disturbance_index,
    }))
    // 7-calendar-day trailing mean (matching the Dashboard's daily spine).
    const SEVEN_DAYS_MS = 6 * 86_400_000
    return base.map((row, i) => {
      const valid: number[] = []
      for (let j = i; j >= 0; j--) {
        if (row.ts - base[j].ts > SEVEN_DAYS_MS) break
        const v = base[j].spo2
        if (typeof v === 'number') valid.push(v)
      }
      const spo2Ma7 = valid.length > 0
        ? Math.round((valid.reduce((a, b) => a + b, 0) / valid.length) * 10) / 10
        : null
      const isolated =
        row.spo2 != null &&
        (i === 0 || base[i - 1].spo2 == null) &&
        (i === base.length - 1 || base[i + 1].spo2 == null)
      return { ...row, spo2Ma7, isolated }
    })
  }, [data, days])

  if (isLoading) {
    return <OuraSectionSkeleton title="Blood Oxygen" slabs={1} charts={1} />
  }

  if (!data?.data?.length) return null

  const latestSpo2Row = data.data.findLast((d) => d.spo2_average != null) ?? null
  const latestBdiRow = data.data.findLast((d) => d.breathing_disturbance_index != null) ?? null
  const hasSpo2 = chartData.some((d) => d.spo2 != null)
  const hasBdi = chartData.some((d) => d.bdi != null)
  const minSpo2Row = data.data.reduce<(typeof data.data)[number] | null>((best, cur) => {
    if (cur.spo2_average == null) return best
    if (!best || best.spo2_average == null || cur.spo2_average < best.spo2_average) return cur
    return best
  }, null)
  const maxBdiRow = data.data.reduce<(typeof data.data)[number] | null>((best, cur) => {
    if (cur.breathing_disturbance_index == null) return best
    if (
      !best ||
      best.breathing_disturbance_index == null ||
      cur.breathing_disturbance_index > best.breathing_disturbance_index
    ) {
      return cur
    }
    return best
  }, null)
  const spo2Floor = Math.max(70, Math.min(94, Math.floor((data.min_spo2 ?? 95) - 1)))
  const bdiCeiling = Math.max(10, Math.ceil((data.max_bdi ?? 0) + 1))

  return (
    <Section
      id="blood-oxygen"
      title="Blood Oxygen & Breathing"
      meta={<span>{data.total} {data.total === 1 ? 'night' : 'nights'}</span>}
    >
      <div className="divide-y divide-neutral-100 dark:divide-neutral-800">
        <Band title="" height="">
          <MetricSlab className="grid-cols-2 md:grid-cols-4">
            <StatCard
              label="Blood Oxygen"
              value={latestSpo2Row?.spo2_average != null ? latestSpo2Row.spo2_average.toFixed(1) : null}
              unit="%"
              sub={data.avg_spo2 != null ? `avg ${data.avg_spo2.toFixed(1)}%` : undefined}
              valueClassOverride={spo2ToneClass(latestSpo2Row?.spo2_average)}
            />
            <StatCard
              label="Breathing Index"
              value={
                latestBdiRow?.breathing_disturbance_index != null
                  ? fmtBdi(latestBdiRow.breathing_disturbance_index)
                  : null
              }
              sub={data.avg_bdi != null ? `avg ${data.avg_bdi.toFixed(1)}` : undefined}
            />
            <StatCard
              label="Lowest SpO2"
              value={data.min_spo2 != null ? data.min_spo2.toFixed(1) : null}
              unit="%"
              sub={minSpo2Row ? fmtDay(minSpo2Row.day) : undefined}
              valueClassOverride={spo2ToneClass(data.min_spo2)}
            />
            <StatCard
              label="Peak Index"
              value={data.max_bdi != null ? fmtBdi(data.max_bdi) : null}
              sub={maxBdiRow ? fmtDay(maxBdiRow.day) : undefined}
            />
          </MetricSlab>
        </Band>

        {hasSpo2 && (
          <Band
            title="Blood oxygen (SpO2)"
            height="h-32"
            meta={
              <span className="inline-flex items-center gap-2 flex-wrap justify-end">
                <Swatch color={PALETTE[1]} label="Nightly" />
                <Swatch color={MUTED} label="7d avg" />
                <span>· 95% ref</span>
              </span>
            }
          >
            <ResponsiveContainer width="100%" height="100%">
              <ComposedChart data={chartData} margin={{ top: 5, right: 8, left: 0, bottom: 5 }}>
                {dayAxis(axisStroke, chartData)}
                <YAxis
                  domain={[spo2Floor, 100]}
                  tick={{ fontSize: 10 }}
                  stroke={axisStroke}
                  tickLine={false}
                  axisLine={false}
                  width={36}
                  tickFormatter={(v: number) => `${v}%`}
                />
                <Tooltip
                  contentStyle={{ fontSize: 12 }}
                  formatter={(value: number, name: string) => [`${Number(value).toFixed(1)}%`, name]}
                  labelFormatter={tooltipLabelFormatter}
                />
                <ReferenceLine y={95} stroke={REFERENCE} strokeDasharray="3 3" />
                <Line isAnimationActive={false}
                  type="monotone"
                  dataKey="spo2"
                  name="SpO2"
                  stroke={PALETTE[1]}
                  strokeWidth={2}
                  connectNulls={false}
                  dot={(props: any) => {
                    if (!props?.payload?.isolated || props.cx == null || props.cy == null) {
                      return <g key={`dot-${props?.index ?? 0}`} />
                    }
                    return (
                      <circle
                        key={`dot-${props.index}`}
                        cx={props.cx}
                        cy={props.cy}
                        r={3}
                        fill={PALETTE[1]}
                      />
                    )
                  }}
                />
                <Line isAnimationActive={false} type="monotone" dataKey="spo2Ma7" name="7-day avg" stroke={MUTED} strokeWidth={1.75} dot={false} />
              </ComposedChart>
            </ResponsiveContainer>
          </Band>
        )}

        {hasBdi && (
          <Band
            title="Breathing disturbance index"
            height="h-32"
            meta="Oura 0–100 index"
          >
            <ResponsiveContainer width="100%" height="100%">
              <BarChart data={chartData} margin={{ top: 5, right: 8, left: 0, bottom: 5 }}>
                {dayAxis(axisStroke, chartData)}
                <YAxis
                  domain={[0, bdiCeiling]}
                  allowDecimals={false}
                  tick={{ fontSize: 10 }}
                  stroke={axisStroke}
                  tickLine={false}
                  axisLine={false}
                  width={32}
                />
                <Tooltip
                  contentStyle={{ fontSize: 12 }}
                  formatter={(value: number) => [fmtBdi(Number(value)), 'Breathing index']}
                  labelFormatter={tooltipLabelFormatter}
                />
                <Bar isAnimationActive={false} dataKey="bdi" name="Breathing index" fill={MUTED} radius={[2, 2, 0, 0]} maxBarSize={12} />
              </BarChart>
            </ResponsiveContainer>
          </Band>
        )}
      </div>
    </Section>
  )
}

function ActivitySection({ days }: { days: number }) {
  const { axisStroke } = usePanelChrome()
  const { data, isLoading } = useOuraActivity(days)

  const chartData = useMemo(() => {
    if (!data?.data) return []
    return data.data.toReversed().map((d: DailyActivity) => ({
      day: formatDateForChart(d.day, days),
      rawDay: d.day,
      score: d.score,
      steps: d.steps,
      activeCal: d.active_calories,
      totalCal: d.total_calories,
    }))
  }, [data, days])
  const scoreDomain = useMemo(() => fitScoreDomain(chartData, ['score']), [chartData])

  if (isLoading) {
    return <OuraSectionSkeleton title="Activity" slabs={2} charts={3} />
  }

  if (!data?.data?.length) {
    // An empty module steps aside; a page with no data at all shows OuraEmpty.
    return null
  }

  const latest = data.data[0]

  return (
    <Section title="Activity">
      <div className="divide-y divide-neutral-100 dark:divide-neutral-800">
        {/* Latest Activity (yesterday - activity scores are only available for completed days) */}
        <Band title="" height="">
          <div className="flex items-center justify-between mb-4">
            <span className="text-xs text-neutral-500 dark:text-neutral-400">{formatDay(latest.day, { weekday: 'short', month: 'short', day: 'numeric' })}</span>
          </div>
          <MetricSlab className="grid-cols-2 md:grid-cols-4">
            <StatCard label="Activity Score" value={latest.score} score={latest.score} />
            <StatCard label="Steps" value={latest.steps?.toLocaleString() ?? null} />
            <StatCard label="Active Calories" value={latest.active_calories?.toLocaleString() ?? null} unit="cal" />
            <StatCard label="Total Calories" value={latest.total_calories?.toLocaleString() ?? null} unit="cal" />
          </MetricSlab>
          <MetricSlab className="grid-cols-2 md:grid-cols-4 mt-4">
            <StatCard label="High Activity" value={latest.high_activity_time ? Math.round(latest.high_activity_time / 60) : null} unit="min" />
            <StatCard label="Medium Activity" value={latest.medium_activity_time ? Math.round(latest.medium_activity_time / 60) : null} unit="min" />
            <StatCard label="Low Activity" value={latest.low_activity_time ? Math.round(latest.low_activity_time / 60) : null} unit="min" />
            <StatCard label="Sedentary" value={latest.sedentary_time ? Math.round(latest.sedentary_time / 60) : null} unit="min" />
          </MetricSlab>
        </Band>

        {/* Steps Chart */}
        <Band title="Daily Steps" height="h-32">
          <ResponsiveContainer width="100%" height="100%">
            <BarChart data={chartData} margin={{ top: 5, right: 24, left: 0, bottom: 5 }}>
              {dayAxis(axisStroke, chartData)}
              <YAxis tick={{ fontSize: 10 }} stroke={axisStroke} tickLine={false} axisLine={false} width={50} />
              <Tooltip contentStyle={{ fontSize: 12 }} formatter={(value: number) => value?.toLocaleString()} labelFormatter={tooltipLabelFormatter} />
              <ReferenceLine y={10000} stroke={REFERENCE} strokeDasharray="3 3" label={{ value: '10k', position: 'right', fontSize: 10 }} />
              <Bar isAnimationActive={false} dataKey="steps" name="Steps" fill={SCORE_COLORS.activity} radius={[2, 2, 0, 0]} maxBarSize={14} />
            </BarChart>
          </ResponsiveContainer>
        </Band>

        {/* Activity Score Trend */}
        <Band title="Activity Score trend" height="h-32">
          <ResponsiveContainer width="100%" height="100%">
            <LineChart data={chartData} margin={{ top: 5, right: 4, left: 0, bottom: 5 }}>
              {dayAxis(axisStroke, chartData)}
              <YAxis domain={scoreDomain} tick={{ fontSize: 10 }} stroke={axisStroke} tickLine={false} axisLine={false} width={28} />
              <Tooltip contentStyle={{ fontSize: 12 }} labelFormatter={tooltipLabelFormatter} />
              <ReferenceLine y={70} stroke={REFERENCE} strokeDasharray="3 3" />
              <Line isAnimationActive={false} type="monotone" dataKey="score" name="Activity Score" stroke={SCORE_COLORS.activity} strokeWidth={2}  dot={false} />
            </LineChart>
          </ResponsiveContainer>
        </Band>

        {/* Calorie Burn Trend */}
        <Band title="Calorie Burn" height="h-32" meta={<span className="inline-flex items-center gap-2"><Swatch color={PALETTE[2]} label="Total" /><Swatch color={PALETTE[3]} label="Active only" /></span>}>
          <ResponsiveContainer width="100%" height="100%">
            <LineChart data={chartData} margin={{ top: 5, right: 10, left: 0, bottom: 5 }}>
              {dayAxis(axisStroke, chartData)}
              <YAxis tick={{ fontSize: 10 }} stroke={axisStroke} tickLine={false} axisLine={false} width={50} />
              <Tooltip contentStyle={{ fontSize: 12 }} formatter={(value: number) => value?.toLocaleString()} labelFormatter={tooltipLabelFormatter} />
              <Line isAnimationActive={false} type="monotone" dataKey="totalCal" name="Total Calories" stroke={PALETTE[2]} strokeWidth={2}  dot={false} />
              <Line isAnimationActive={false} type="monotone" dataKey="activeCal" name="Active Calories" stroke={PALETTE[3]} strokeWidth={2}  dot={false} />
            </LineChart>
          </ResponsiveContainer>
        </Band>
      </div>
    </Section>
  )
}

function ReadinessSection({ days }: { days: number }) {
  const { axisStroke } = usePanelChrome()
  const { data, isLoading } = useOuraReadiness(days)
  const tu = useUnits().temperature

  const chartData = useMemo(() => {
    if (!data?.data) return []
    return data.data.toReversed().map((d: DailyReadiness) => ({
      day: formatDateForChart(d.day, days),
      rawDay: d.day,
      score: d.score,
      tempDev: d.temperature_deviation,
      activityBalance: d.contributors_activity_balance,
      hrvBalance: d.contributors_hrv_balance,
      restingHR: d.contributors_resting_heart_rate,
      sleepBalance: d.contributors_sleep_balance,
    }))
  }, [data, days])
  const scoreDomain = useMemo(() => fitScoreDomain(chartData, ['score']), [chartData])

  if (isLoading) {
    return <OuraSectionSkeleton title="Readiness" slabs={2} charts={2} />
  }

  if (!data?.data?.length) {
    // An empty module steps aside; a page with no data at all shows OuraEmpty.
    return null
  }

  const latest = data.data[0]

  return (
    <Section title="Readiness">
      <div className="divide-y divide-neutral-100 dark:divide-neutral-800">
        {/* Today's Readiness */}
        <Band title="" height="">
          <MetricSlab className="grid-cols-2 md:grid-cols-4">
            <StatCard label="Readiness Score" value={latest.score} score={latest.score} />
            <StatCard label="Temp Deviation" value={latest.temperature_deviation != null ? formatTempDelta(latest.temperature_deviation, tu, 2).replace(/°[CF]$/, '') : null} unit={tempLabel(tu)} />
            <StatCard label="HRV Balance" value={latest.contributors_hrv_balance} />
            <StatCard label="Resting HR" value={latest.contributors_resting_heart_rate} />
          </MetricSlab>
          <MetricSlab className="grid-cols-2 md:grid-cols-4 mt-4">
            <StatCard label="Activity Balance" value={latest.contributors_activity_balance} />
            <StatCard label="Sleep Balance" value={latest.contributors_sleep_balance} />
          </MetricSlab>
        </Band>

        {/* Readiness Score Trend */}
        <Band title="Readiness Score trend" height="h-32">
          <ResponsiveContainer width="100%" height="100%">
            <LineChart data={chartData} margin={{ top: 5, right: 4, left: 0, bottom: 5 }}>
              {dayAxis(axisStroke, chartData)}
              <YAxis domain={scoreDomain} tick={{ fontSize: 10 }} stroke={axisStroke} tickLine={false} axisLine={false} width={28} />
              <Tooltip contentStyle={{ fontSize: 12 }} labelFormatter={tooltipLabelFormatter} />
              <ReferenceLine y={70} stroke={REFERENCE} strokeDasharray="3 3" />
              <Line isAnimationActive={false} type="monotone" dataKey="score" name="Readiness Score" stroke={SCORE_COLORS.readiness} strokeWidth={2}  dot={false} />
            </LineChart>
          </ResponsiveContainer>
        </Band>

        {/* Contributors Chart */}
        <Band title="Readiness Contributors" height="h-32">
          <ResponsiveContainer width="100%" height="100%">
            <LineChart data={chartData} margin={{ top: 5, right: 4, left: 0, bottom: 5 }}>
              {dayAxis(axisStroke, chartData)}
              <YAxis domain={scoreDomain} tick={{ fontSize: 10 }} stroke={axisStroke} tickLine={false} axisLine={false} width={28} />
              <Tooltip contentStyle={{ fontSize: 12 }} labelFormatter={tooltipLabelFormatter} />
              <Line isAnimationActive={false} type="monotone" dataKey="activityBalance" name="Activity Balance" stroke={PALETTE[1]} strokeWidth={1.5} dot={false} />
              <Line isAnimationActive={false} type="monotone" dataKey="hrvBalance" name="HRV Balance" stroke={PALETTE[0]} strokeWidth={1.5} dot={false} />
              <Line isAnimationActive={false} type="monotone" dataKey="restingHR" name="Resting HR" stroke={PALETTE[3]} strokeWidth={1.5} dot={false} />
              <Line isAnimationActive={false} type="monotone" dataKey="sleepBalance" name="Sleep Balance" stroke={PALETTE[4]} strokeWidth={1.5} dot={false} />
            </LineChart>
          </ResponsiveContainer>
        </Band>
      </div>
    </Section>
  )
}

/**
 * Unified VO2 max section (Oura > Apple Health + Lab/CPET overrides; HUD-489).
 * Renders prominently on Biometrics so cardiorespiratory fitness sits alongside
 * heart rate, HRV, Zone 2+, and cardiovascular age.
 */
function Vo2MaxSection({ days }: { days: number }) {
  const { data, isLoading } = useOuraVo2Max(days)
  if (isLoading) {
    return <OuraSectionSkeleton title="VO2 Max" slabs={1} charts={1} chartHeight="h-[140px]" />
  }
  const latest = data?.latest ?? null
  if (!latest) return null

  const stale = isVo2OutOfDate(data)
  const windowReadings = data?.data ?? []
  const sameWindow = windowReadings.filter((p) => p.method === latest.method)
  const sameRecent = (data?.all_time_data ?? []).filter(
    (p) => p.method === latest.method && (daysSince(p.day) ?? Infinity) <= 365,
  )
  // Only chart when the latest reading is current and falls inside the selected
  // window (HUD-503: never plot stale or out-of-window VO2 max as current).
  const readings = !stale && windowReadings.length > 0
    ? (sameWindow.length >= 2 ? sameWindow : (sameRecent.length ? sameRecent : sameWindow))
    : []
  const tier = shortVo2Tier(latest.value, data?.age_years, data?.sex)
  const knownSex = normalizeBioSex(data?.sex)
  const peerMedian =
    data?.age_years != null && knownSex
      ? Math.round(referenceVo2Median(data.age_years, knownSex) * 10) / 10
      : null
  const delta = !stale && windowReadings.length > 0 ? (data?.delta ?? null) : null
  const sourceLabel = vo2SourceName(latest.source, latest.method)
  const valueToneCls = stale
    ? undefined
    : tier?.tone === 'good'
      ? 'text-green-600 dark:text-green-400'
      : tier?.tone === 'bad'
        ? 'text-red-600 dark:text-red-400'
        : undefined

  return (
    <Section
      id="vo2-max"
      title="VO2 Max"
      meta={
        <Link
          to="/workouts"
          className="underline decoration-dotted underline-offset-2 hover:text-neutral-900 dark:hover:text-white"
        >
          Workouts &amp; aging reserve →
        </Link>
      }
    >
      <div className="divide-y divide-neutral-100 dark:divide-neutral-800">
        <Band title="" height="">
          <MetricSlab className="grid-cols-2 md:grid-cols-4">
            <Metric
              label="VO2 Max"
              value={latest.value.toFixed(1)}
              unit="mL/kg"
              valueClass={valueToneCls}
              sub={formatVo2MeasuredLabel(latest.day, stale)}
            />
            <Metric
              label="Fitness Tier"
              value={tier ? tier.label.split(' · ')[0] : '—'}
              valueClass={valueToneCls}
              sub={
                tier?.label.includes(' · ')
                  ? tier.label.split(' · ')[1]
                  : peerMedian != null
                    ? `peer avg ${peerMedian.toFixed(0)}`
                    : undefined
              }
            />
            <Metric
              label="Trend"
              value={delta != null ? `${delta > 0 ? '+' : delta < 0 ? '−' : ''}${Math.abs(delta).toFixed(1)}` : '—'}
              unit={delta != null ? 'mL/kg' : undefined}
              valueClass={
                delta != null && delta >= 0.5
                  ? 'text-green-600 dark:text-green-400'
                  : delta != null && delta <= -1.0
                    ? 'text-red-600 dark:text-red-400'
                    : undefined
              }
              sub={stale ? 'out of date' : delta != null ? 'same-source change' : windowReadings.length ? 'single reading' : `none in ${days}d`}
            />
            <Metric
              label="Source"
              value={sourceLabel}
              sub={peerMedian != null ? `peer avg ~${peerMedian.toFixed(0)}` : latest.method}
            />
          </MetricSlab>
        </Band>

        <Band title="VO2 Max trend" height="h-auto">
          {readings.length > 0 ? (
            <div className="pt-1">
              <Vo2MaxTrendChart
                readings={readings}
                ageYears={data?.age_years}
                sex={data?.sex}
                height={140}
              />
            </div>
          ) : (
            <p className="py-3 text-xs tabular-nums text-neutral-500 dark:text-neutral-400">
              {stale
                ? `No VO2 max readings in the last ${FRESHNESS_DAYS.vo2_max} days. Last recorded ${fmtDay(latest.day)} (${sourceLabel}).`
                : `No VO2 max readings in the last ${days} days. Last recorded ${fmtDay(latest.day)} (${sourceLabel}).`}
            </p>
          )}
        </Band>
      </div>
    </Section>
  )
}

/**
 * Oura's vascular-age estimate against chronological age.
 *
 * Renders nothing when there's no data — which is the state until the Oura
 * token carries the `heart_health` scope, since that's what gates the
 * collection. Reconnecting Oura grants it.
 */
function CardiovascularAgeSection({ days }: { days: number }) {
  const { axisStroke, ink, rangeRule } = usePanelChrome()
  const { data, isLoading } = useOuraCardiovascularAge(days)

  if (isLoading) {
    return <OuraSectionSkeleton title="Cardiovascular Age" slabs={1} charts={1} />
  }

  if (!data?.data?.length) return null

  const latest = data.latest
  const chrono = data.chronological_age
  const delta = latest && chrono != null ? latest.value - chrono : null

  return (
    <Section title="Cardiovascular Age">
      <div className="divide-y divide-neutral-100 dark:divide-neutral-800">
        <Band title="" height="">
          <MetricSlab className="grid-cols-2 lg:grid-cols-3">
            <Metric label="Vascular" value={latest ? latest.value.toFixed(1) : null} unit="yrs" />
            <Metric label="Chronological" value={chrono != null ? chrono.toFixed(1) : null} unit="yrs" />
            {delta != null && (
              <Metric
                label="Delta"
                value={`${delta > 0 ? '+' : ''}${delta.toFixed(1)}`}
                unit="yrs"
                valueClass={
                  delta <= 0
                    ? 'text-green-600 dark:text-green-400'
                    : 'text-red-600 dark:text-red-400'
                }
                sub={delta <= 0 ? 'younger than your age' : 'older than your age'}
              />
            )}
          </MetricSlab>
        </Band>

        <Band
          title="Vascular age trend"
          height="h-32"
          meta={chrono != null ? `chronological ${chrono.toFixed(1)}` : undefined}
        >
          <ResponsiveContainer width="100%" height="100%">
            <LineChart data={data.data} margin={{ top: 5, right: 10, left: 0, bottom: 5 }}>
              <XAxis dataKey="day" tick={{ fontSize: 10 }} stroke={axisStroke} tickLine={false} axisLine={false} minTickGap={24} />
              <YAxis
                domain={[(d: number) => Math.floor(d - 2), (d: number) => Math.ceil(d + 2)]}
                allowDecimals={false}
                tick={{ fontSize: 10 }}
                stroke={axisStroke}
                tickLine={false}
                axisLine={false}
                width={38}
              />
              <Tooltip contentStyle={{ fontSize: 12 }} />
              {/* Your actual age is the line you want to be under, so it takes
                  the healthy-edge treatment rather than a neutral rule. */}
              {chrono != null && (
                <ReferenceLine
                  y={chrono}
                  stroke={rangeRule}
                  strokeWidth={1.5}
                  label={{ value: `age ${chrono.toFixed(1)}`, position: 'insideTopLeft', fill: rangeRule, fontSize: 9 }}
                />
              )}
              <Line isAnimationActive={false} type="monotone" dataKey="value" name="Vascular age" stroke={ink} strokeWidth={2} dot={false} />
            </LineChart>
          </ResponsiveContainer>
        </Band>
      </div>
    </Section>
  )
}

function StressSection({ days }: { days: number }) {
  const { axisStroke } = usePanelChrome()
  const { data, isLoading } = useOuraStress(days)

  const chartData = useMemo(() => {
    if (!data?.data) return []
    return data.data.toReversed().map((d: DailyStress) => ({
      day: formatDateForChart(d.day, days),
      rawDay: d.day,
      stress: d.stress_high,
      recovery: d.recovery_high,
    }))
  }, [data, days])

  // Net minutes per day: positive means the day recovered more than it stressed.
  const balanceData = useMemo(
    () =>
      (data?.data ?? [])
        .toReversed()
        .map((d) => ({
          day: formatDateForChart(d.day, days),
          rawDay: d.day,
          net: Math.round((d.recovery_high ?? 0) - (d.stress_high ?? 0)),
          summary: d.day_summary,
        })),
    [data, days],
  )


  if (isLoading) {
    return <OuraSectionSkeleton title="Stress" slabs={1} charts={2} />
  }

  if (!data?.data?.length) {
    // An empty module steps aside; a page with no data at all shows OuraEmpty.
    return null
  }

  const latest = data.data[0]

  const summaryColor = (summary: string | null) => {
    switch (summary) {
      case 'restored': return 'text-green-600 dark:text-green-400'
      case 'normal': return 'text-amber-600 dark:text-amber-400'
      case 'stressed': return 'text-red-600 dark:text-red-400'
      default: return 'text-neutral-500 dark:text-neutral-400'
    }
  }


  return (
    <Section title="Stress">
      <div className="divide-y divide-neutral-100 dark:divide-neutral-800">
        {/* Today's Stress */}
        <Band title="" height="">
          <MetricSlab className="grid-cols-2 md:grid-cols-3">
            <StatCard label="High Stress" value={fmtMinutes(latest.stress_high)} />
            <StatCard label="High Recovery" value={fmtMinutes(latest.recovery_high)} />
            <StatCard
              label="Day"
              value={latest.day_summary ?? null}
              valueClassOverride={summaryColor(latest.day_summary)}
            />
          </MetricSlab>
        </Band>

        {/* Was a row of coloured pills, which is a legend pretending to be a
            chart. Net minutes per day reads as a shape: above the line the day
            recovered more than it stressed, below it the reverse. */}
        <Band
          title="Day balance"
          height="h-24"
          meta={<>recovery minus stress, minutes</>}
        >
          <ResponsiveContainer width="100%" height="100%">
            <ComposedChart data={balanceData} margin={{ top: 4, right: 6, left: 6, bottom: 0 }}>
              <XAxis
                dataKey="day"
                tick={{ fontSize: 10 }}
                stroke={axisStroke}
                tickLine={false}
                axisLine={false}
                minTickGap={24}
              />
              <YAxis hide />
              <Tooltip
                cursor={{ fill: 'rgba(148,163,184,0.12)' }}
                contentStyle={{ fontSize: 12 }}
                formatter={(v: number, _n: string, item: any) => [
                  `${v > 0 ? '+' : ''}${v} min · ${item?.payload?.summary ?? '—'}`,
                  'Net',
                ]}
                labelFormatter={tooltipLabelFormatter}
              />
              <ReferenceLine y={0} stroke={axisStroke} />
              <Bar isAnimationActive={false} dataKey="net" radius={[2, 2, 2, 2]} maxBarSize={10}>
                {balanceData.map((d) => (
                  <Cell key={d.rawDay} fill={d.net >= 0 ? GOOD : BAD} />
                ))}
              </Bar>
            </ComposedChart>
          </ResponsiveContainer>
        </Band>

        {/* Stress vs Recovery Chart */}
        <Band title="Stress vs recovery" height="h-32" meta={<><span className="flex justify-center gap-6 mt-2 text-xs text-neutral-500 dark:text-neutral-400"> <span className="flex items-center gap-1"> <span className="w-3 h-3 rounded" style={{ backgroundColor: BAD }}></span> <span>High Stress</span> </span> <span className="flex items-center gap-1"> <span className="w-3 h-3 rounded" style={{ backgroundColor: GOOD }}></span> <span>High Recovery</span> </span> </span></>}>
          <ResponsiveContainer width="100%" height="100%">
            <LineChart data={chartData} margin={{ top: 5, right: 10, left: 0, bottom: 5 }}>
              {dayAxis(axisStroke, chartData)}
              <YAxis tick={{ fontSize: 10 }} stroke={axisStroke} tickLine={false} axisLine={false} width={40} />
              <Tooltip contentStyle={{ fontSize: 12 }} formatter={(value: number) => `${value} min`} labelFormatter={tooltipLabelFormatter} />
              <Line isAnimationActive={false} type="monotone" dataKey="stress" name="Stress" stroke={BAD} strokeWidth={2} dot={false} />
              <Line isAnimationActive={false} type="monotone" dataKey="recovery" name="Recovery" stroke={GOOD} strokeWidth={2} dot={false} />
            </LineChart>
          </ResponsiveContainer>
        </Band>
      </div>
    </Section>
  )
}

function HeartSection({ days }: { days: number }) {
  const { axisStroke } = usePanelChrome()
  // Oura labels its days in the local zone of the night they cover, so the
  // picker should open on his day, not UTC's.
  const { data: todayInfo } = useToday()
  const [selectedDate, setSelectedDate] = useState(() => localDay())
  const seeded = useRef(false)
  useEffect(() => {
    if (!seeded.current && todayInfo?.date && selectedDate === localDay()) {
      seeded.current = true
      setSelectedDate(todayInfo.date)
    }
  }, [todayInfo?.date, selectedDate])
  const { data: hrData, isLoading: hrLoading } = useOuraHeartRate(selectedDate)
  const { data: dailyData, isLoading: dailyLoading } = useOuraDaily(selectedDate)
  const { data: restingHRTrend } = useOuraTrend('resting_hr', days)
  const { data: hrvTrend } = useOuraTrend('avg_hrv', days)
  const { data: zone2 } = useZone2(days)

  const chartData = useMemo(() => {
    if (!hrData?.data) return []
    return hrData.data
      .filter((d) => d.timestamp && d.bpm != null)
      .map((d) => {
        const date = new Date(d.timestamp)
        const isValidDate = !isNaN(date.getTime())
        return {
          time: isValidDate
            ? date.toLocaleTimeString('en-US', { hour: '2-digit', minute: '2-digit' })
            : d.timestamp,
          bpm: d.bpm,
          source: d.source,
        }
      })
      .filter((d) => d.time !== 'Invalid Date')
  }, [hrData])

  const restingTrendData = useMemo(() => {
    if (!restingHRTrend?.data) return []
    return restingHRTrend.data.map((d) => ({
      day: formatDateForChart(d.day, days),
      rawDay: d.day,
      value: d.value,
    }))
  }, [restingHRTrend, days])

  const hrvTrendData = useMemo(() => {
    if (!hrvTrend?.data) return []
    return hrvTrend.data.map((d) => ({
      day: formatDateForChart(d.day, days),
      rawDay: d.day,
      value: d.value,
    }))
  }, [hrvTrend, days])

  const isLoading = hrLoading || dailyLoading

  return (
    <Section
      title="Heart"
      meta={
        /* Day stepper rather than a date input — this section is the only one
           that looks at a single day, and paging back a day at a time is what
           you actually do with it. */
        <span className="inline-flex items-center gap-1">
          <button
            onClick={() => setSelectedDate(shiftDay(selectedDate, -1))}
            className="px-2 py-0.5 rounded-full border border-neutral-200 dark:border-neutral-800 hover:border-neutral-900 dark:hover:border-white"
            aria-label="Previous day"
          >
            ‹
          </button>
          <span className="tabular-nums px-1">{fmtDay(selectedDate)}</span>
          <button
            onClick={() => setSelectedDate(shiftDay(selectedDate, 1))}
            disabled={selectedDate >= localDay()}
            className="px-2 py-0.5 rounded-full border border-neutral-200 dark:border-neutral-800 disabled:opacity-40 hover:border-neutral-900 dark:hover:border-white"
            aria-label="Next day"
          >
            ›
          </button>
        </span>
      }
    >
      <div className="divide-y divide-neutral-100 dark:divide-neutral-800">
        {isLoading ? (
          <div className="divide-y divide-neutral-100 dark:divide-neutral-800" aria-busy="true" aria-label="Loading Heart">
            <div className="py-3 first:pt-0 grid grid-cols-2 md:grid-cols-4 gap-3 sm:gap-4">
              {Array.from({ length: 4 }, (_, i) => (
                <div key={i} className="space-y-2 py-1">
                  <SkeletonBlock className="h-2.5 w-16" />
                  <SkeletonBlock className="h-7 w-14" />
                </div>
              ))}
            </div>
            <div className="py-3 space-y-2">
              <SkeletonBlock className="h-2.5 w-28" />
              <SkeletonBlock className="h-40 w-full rounded-lg" />
            </div>
            <div className="py-3 space-y-2">
              <SkeletonBlock className="h-2.5 w-24" />
              <SkeletonBlock className="h-32 w-full rounded-lg" />
            </div>
            <div className="py-3 last:pb-0 space-y-2">
              <SkeletonBlock className="h-2.5 w-20" />
              <SkeletonBlock className="h-32 w-full rounded-lg" />
            </div>
          </div>
        ) : (
          <>
            {/* Daily HR Summary */}
            {dailyData?.heart_rate_summary && (
              <Band title="Heart rate">
                <MetricSlab className="grid-cols-2 md:grid-cols-4">
                  <StatCard label="Min HR" value={dailyData.heart_rate_summary.min_hr} unit="bpm" />
                  <StatCard label="Max HR" value={dailyData.heart_rate_summary.max_hr} unit="bpm" />
                  <StatCard label="Avg HR" value={Math.round(dailyData.heart_rate_summary.avg_hr)} unit="bpm" />
                  <StatCard label="Data Points" value={dailyData.heart_rate_summary.data_points?.toLocaleString()} />
                </MetricSlab>
              </Band>
            )}

            {/* Intraday HR Chart */}
            {chartData.length > 0 ? (
              <Band title="Through the day" height="h-40">
                <ResponsiveContainer width="100%" height="100%">
                  <LineChart data={chartData} margin={{ top: 5, right: 10, left: 0, bottom: 5 }}>
                    <XAxis dataKey="time" tick={{ fontSize: 10 }} stroke={axisStroke} tickLine={false} axisLine={false} interval="preserveStartEnd" />
                    <YAxis domain={['dataMin - 10', 'dataMax + 10']} tick={{ fontSize: 10 }} stroke={axisStroke} tickLine={false} axisLine={false} width={40} />
                    <Tooltip
                      contentStyle={{ fontSize: 12 }}
                      formatter={(value: number) => [`${value} bpm`, 'Heart Rate']}
                      labelFormatter={(label) => `Time: ${label}`}
                    />
                    <Line isAnimationActive={false} type="monotone" dataKey="bpm" name="BPM" stroke={PALETTE[3]} strokeWidth={1}  dot={false} />
                  </LineChart>
                </ResponsiveContainer>
              </Band>
            ) : (
              <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-8 text-center text-neutral-500 dark:text-neutral-400">
                No heart rate data for {fmtDay(selectedDate)}
              </div>
            )}

            {/* Trend Charts */}
            {(restingTrendData.length > 0 || hrvTrendData.length > 0) && (
              <>
                {/* Resting HR Trend */}
                {restingTrendData.length > 0 && (
                  <div id="resting-hr" className="scroll-mt-[calc(4.5rem+env(safe-area-inset-top,0px))]">
                    <Band title="Resting HR" height="h-32">
                      <TrendLineChart
                        data={restingTrendData}
                        label="Resting HR"
                        unit="bpm"
                        color={PALETTE[3]}
                        maColor="#8a8a8e"
                      />
                    </Band>
                  </div>
                )}

                {/* HRV Trend */}
                {hrvTrendData.length > 0 && (
                  <div id="hrv" className="scroll-mt-[calc(4.5rem+env(safe-area-inset-top,0px))]">
                    <Band title="HRV" height="h-32">
                      <TrendLineChart
                        data={hrvTrendData}
                        label="HRV"
                        unit="ms"
                        color={PALETTE[0]}
                        maColor="#8a8a8e"
                      />
                    </Band>
                  </div>
                )}

                {zone2 && (
                  <div id="zone2" className="scroll-mt-[calc(4.5rem+env(safe-area-inset-top,0px))]">
                    <Zone2Panel data={zone2} height="h-32" />
                  </div>
                )}
              </>
            )}
          </>
        )}
      </div>
    </Section>
  )
}

/**
 * The whole page header on one row: state, window and controls.
 *
 * This was four stacked blocks — title, subhead, a range row, and a full-width
 * "Connected to Oura" card — before any data appeared. The dot already says
 * connected, so the sentence saying it was doing no work; the subhead listed
 * the sections, which are named a scroll below; and the sync timestamp is only
 * useful as an age, not an absolute.
 */
function PageHeader({
  days,
  onDays,
  range,
}: {
  days: number
  onDays: (d: number) => void
  range: string
}) {
  const { data: authStatus, isLoading: authLoading } = useOuraAuthStatus()
  const { data: syncStatus } = useOuraSyncStatus()
  const connectMutation = useOuraConnect()
  const disconnectMutation = useOuraDisconnect()
  const syncMutation = useOuraSync()

  // `connected` now means the grant still works, not that a row exists — so a
  // refused refresh puts the Connect button back rather than leaving a green
  // dot and Disconnect as the only way into an auth flow.
  const isConnected = authStatus?.connected
  const needsReauth = authStatus?.needs_reauth
  const isSyncing = syncStatus?.running || syncMutation.isPending
  const synced = relativeTime(authStatus?.last_sync)

  return (
    <div className="flex items-start justify-between gap-x-4 gap-y-2 flex-wrap">
      <div className="min-w-0">
        <div className="flex items-center gap-2">
          <span
            className={`inline-block h-2 w-2 rounded-full shrink-0 ${
              authLoading
                ? 'bg-neutral-300 dark:bg-neutral-700 animate-pulse'
                : isConnected
                  ? 'bg-green-500'
                  : needsReauth
                    ? 'bg-red-500'
                    : 'bg-neutral-300 dark:bg-neutral-700'
            }`}
            title={
              isConnected
                ? 'Connected to Oura'
                : needsReauth
                  ? 'Oura refused to renew the connection — re-authorize'
                  : 'Not connected'
            }
          />
          <h1 className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white">
            Biometrics
          </h1>
        </div>
        <p className="mt-1 text-[10px] uppercase tracking-[0.14em] tabular-nums text-neutral-500 dark:text-neutral-400">
          {range}
          {isConnected && synced && <span> · synced {synced}</span>}
          {isSyncing && <span> · {syncStatus?.progress || 'syncing'}</span>}
          {syncStatus?.error && (
            <span className="text-red-600 dark:text-red-400"> · {syncStatus.error}</span>
          )}
        </p>
      </div>

      <div className="flex items-center gap-2 flex-wrap justify-end">
        <RangePicker value={days} onChange={onDays} />
        <div className="flex items-center justify-end sm:min-w-[162px]">
          {authLoading ? (
            <SkeletonBlock className="h-[27px] w-[156px] rounded-full" />
          ) : isConnected ? (
            <div className="flex items-center gap-1.5">
              <button
                onClick={() => { reportSyncRetry('oura', 'manual'); syncMutation.mutate(undefined) }}
                disabled={isSyncing}
                className={`${SECONDARY_PILL_CLS} disabled:opacity-50`}
              >
                {isSyncing ? 'Syncing' : 'Sync'}
              </button>
              <button
                onClick={() => disconnectMutation.mutate()}
                disabled={disconnectMutation.isPending}
                className="px-3 py-1.5 rounded-full text-[10px] uppercase tracking-[0.12em] font-medium shrink-0 border border-neutral-200 dark:border-neutral-800 text-neutral-400 dark:text-neutral-500 hover:border-red-500 hover:text-red-600 dark:hover:text-red-400 transition-colors disabled:opacity-50"
                title="Disconnect Oura"
              >
                Disconnect
              </button>
            </div>
          ) : (
            <button
              onClick={() => connectMutation.mutate('device_page')}
              disabled={connectMutation.isPending}
              className={`${ACTION_PILL_CLS} disabled:opacity-50`}
            >
              {connectMutation.isPending
                ? 'Connecting'
                : needsReauth
                  ? 'Re-authorize'
                  : 'Connect Oura'}
            </button>
          )}
        </div>
      </div>
    </div>
  )
}

/**
 * The whole page when there's no Oura data in the window: connect, or —
 * connected — sync. One prompt instead of every module saying "no data".
 */
function OuraEmpty() {
  const { data: authStatus } = useOuraAuthStatus()
  const { data: syncStatus } = useOuraSyncStatus()
  const connect = useOuraConnect()
  const sync = useOuraSync()
  if (!authStatus?.connected) {
    return (
      <EmptyState
        title={authStatus?.needs_reauth ? 'Reconnect your Oura Ring' : 'Connect your Oura Ring'}
        body="Sleep, readiness, activity, heart rate, HRV, blood oxygen and stress from your Oura account."
        actions={[{ label: authStatus?.needs_reauth ? 'Re-authorize' : 'Connect Oura', onClick: () => connect.mutate('empty_state') }]}
      >
        {connect.error && <p className="mt-3 text-sm text-neutral-600 dark:text-neutral-300">{(connect.error as Error).message}</p>}
      </EmptyState>
    )
  }
  const syncing = syncStatus?.running || sync.isPending
  // A just-connected ring's first import is shown by the notice above.
  if (syncing && isJustConnected('oura', syncStatus)) return null
  return (
    <EmptyState
      title={syncing ? 'Syncing your Oura data' : 'No Oura data for this period.'}
      body={syncing ? (syncStatus?.progress || 'Connecting to Oura…') : undefined}
      actions={syncing ? [] : [{ label: 'Sync now', onClick: () => { reportSyncRetry('oura', 'no_data'); sync.mutate(undefined) } }]}
    />
  )
}

/** Back from Oura's sign-in: what happened, and the first import's progress. */
function OuraNotice() {
  const { data: syncStatus } = useOuraSyncStatus()
  const sync = useOuraSync()
  return <ConnectNotice device="oura" sync={syncStatus} onSyncNow={() => sync.mutate(undefined)} />
}

export function Oura() {
  // Auto-sync on page load if data is stale
  useOuraAutoSync()
  const { hash } = useLocation()

  // One window for the whole page. Each module used to keep its own, so
  // changing the range in one place left the rest on a different period.
  const [days, setDays] = useState(30)
  const range = useMemo(() => {
    const end = new Date()
    const start = new Date()
    start.setDate(end.getDate() - days)
    return `${fmtDay(localDay(start))} — ${fmtDay(localDay(end))}`
  }, [days])

  const { data: summary, isLoading: summaryLoading } = useOuraSummary(days)
  const empty = !summaryLoading && (!summary || summary.total_days === 0)

  // Scroll to anchored section (#scores, #vo2-max, #blood-oxygen, #resting-hr, #hrv, #zone2) once rendered.
  useEffect(() => {
    if (!hash || summaryLoading || empty) return
    const id = hash.slice(1)
    let attempts = 0
    let timer: number | undefined
    const tryScroll = () => {
      const el = document.getElementById(id)
      if (el) {
        el.scrollIntoView({ behavior: 'smooth', block: 'start' })
      } else if (attempts < 15) {
        attempts += 1
        timer = window.setTimeout(tryScroll, 150)
      }
    }
    tryScroll()
    return () => {
      if (timer !== undefined) window.clearTimeout(timer)
    }
  }, [hash, summaryLoading, empty])

  return (
    <div className="space-y-4 sm:space-y-6">
      <PageHeader days={days} onDays={setDays} range={range} />
      <OuraNotice />
      {empty && <OuraEmpty />}
      {!empty && <>

      {/* One page, in the order you'd actually read it: how you scored, then
          why — sleep and readiness first, then what you did, then the signals
          underneath. Seven tabs meant seven clicks to see one morning. */}
      <OverviewSection days={days} />
      <Vo2MaxSection days={days} />
      <SleepSection days={days} />
      <DeferredViewport eager={Boolean(hash)} fallback={<OuraSectionSkeleton title="Blood Oxygen" slabs={1} charts={1} />}>
        <BloodOxygenSection days={days} />
      </DeferredViewport>
      <DeferredViewport eager={Boolean(hash)} fallback={<OuraSectionSkeleton title="Readiness" slabs={2} charts={2} />}>
        <ReadinessSection days={days} />
      </DeferredViewport>
      <DeferredViewport eager={Boolean(hash)} fallback={<OuraSectionSkeleton title="Activity" slabs={2} charts={3} />}>
        <ActivitySection days={days} />
      </DeferredViewport>
      <DeferredViewport eager={Boolean(hash)} fallback={<OuraSectionSkeleton title="Heart" slabs={1} charts={3} chartHeight="h-36" />}>
        <HeartSection days={days} />
      </DeferredViewport>
      <DeferredViewport eager={Boolean(hash)} fallback={<div className="min-h-[380px]" aria-hidden="true" />}>
        <BloodPressureSection days={days} />
      </DeferredViewport>
      <DeferredViewport eager={Boolean(hash)} fallback={<OuraSectionSkeleton title="Stress" slabs={1} charts={2} />}>
        <StressSection days={days} />
      </DeferredViewport>
      <DeferredViewport eager={Boolean(hash)} fallback={<OuraSectionSkeleton title="Cardiovascular Age" slabs={1} charts={1} />}>
        <CardiovascularAgeSection days={days} />
      </DeferredViewport>
      </>}
    </div>
  )
}
