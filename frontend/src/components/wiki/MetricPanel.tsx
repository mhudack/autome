import { Link } from 'react-router-dom'
import { useMemo } from 'react'
import {
  ResponsiveContainer,
  ComposedChart,
  Line,
  XAxis,
  YAxis,
  Tooltip,
  ReferenceLine,
} from 'recharts'
import { useOuraTrend } from '../../hooks/useOura'
import { useWithingsBloodPressure } from '../../hooks/useWithings'
import { TrendLineChart, type TrendDatum } from '../charts/TrendLineChart'
import { BAD, PALETTE, REFERENCE, SCORE_COLORS, usePanelChrome } from '../charts/panelKit'
import { formatDay } from '../../lib/datetime'
import type { MetricKind, ResolvedMetric } from './MetricEmbed'

/** Block-level chart panel rendered at the top of a wiki page whose
 *  title matches a known metric (HRV / Resting HR / Blood Pressure).
 *  Kept in its own lazy-loaded module so regular wiki pages don't pull
 *  Recharts (vendor-charts) into the Wiki route bundle. */
export function MetricPanel({ metric }: { metric: ResolvedMetric }) {
  return (
    <div className="mb-4 rounded-lg border border-neutral-200 dark:border-neutral-800 bg-white dark:bg-black overflow-hidden">
      <Link
        to={metric.sourceHref}
        className="flex items-center gap-2 px-3 py-2 border-b border-neutral-200 dark:border-neutral-800 hover:bg-neutral-50 dark:hover:bg-neutral-700/50"
      >
        <span>{metric.icon}</span>
        <span className="font-medium text-sm text-neutral-900 dark:text-neutral-100">{metric.title}</span>
        <span className="ml-auto text-[11px] text-neutral-400 dark:text-neutral-500">last 90 days →</span>
      </Link>
      <div className="h-64 px-2 pb-2 pt-2">
        <MetricChart kind={metric.kind} />
      </div>
    </div>
  )
}

function MetricChart({ kind }: { kind: MetricKind }) {
  const { ink, ink2 } = usePanelChrome()
  if (kind === 'hrv')       return <OuraTrendChart metric="avg_hrv"          label="HRV"        unit="ms"  color={ink} maColor={ink2} />
  if (kind === 'rhr')       return <OuraTrendChart metric="resting_hr"       label="Resting HR" unit="bpm" color={ink} maColor={ink2} />
  if (kind === 'readiness') return <OuraTrendChart metric="readiness_score"  label="Readiness"  unit=""    color={SCORE_COLORS.readiness} maColor={ink2} yDomain={[40, 100]} />
  if (kind === 'sleep')     return <OuraTrendChart metric="sleep_score"      label="Sleep"      unit=""    color={SCORE_COLORS.sleep} maColor={ink2} yDomain={[40, 100]} />
  if (kind === 'activity')  return <OuraTrendChart metric="activity_score"   label="Activity"   unit=""    color={SCORE_COLORS.activity} maColor={ink2} yDomain={[40, 100]} />
  return <BloodPressureChart />
}

function OuraTrendChart({
  metric, label, unit, color, maColor, yDomain,
}: {
  metric: 'avg_hrv' | 'resting_hr' | 'readiness_score' | 'sleep_score' | 'activity_score'
  label: string
  unit: string
  color: string
  maColor: string
  yDomain?: readonly [number | string, number | string]
}) {
  const { data, isLoading, error } = useOuraTrend(metric, 90)

  const trend: TrendDatum[] = useMemo(() => {
    if (!data?.data) return []
    return data.data.map(p => ({
      day: formatDay(p.day, { day: 'numeric', month: 'short' }),
      rawDay: p.day,
      value: p.value,
    }))
  }, [data])

  if (isLoading) return <CenterMsg>Loading…</CenterMsg>
  if (error)     return <CenterMsg className="text-red-500">Failed to load {label}</CenterMsg>
  if (trend.length === 0) return <CenterMsg className="text-neutral-400">No data</CenterMsg>

  return <TrendLineChart data={trend} label={label} unit={unit} color={color} maColor={maColor} yDomain={yDomain} />
}

function BloodPressureTooltip({ active, payload, label }: any) {
  if (!active || !payload?.length) return null
  const sys = payload.find((p: any) => p.dataKey === 'systolic')?.value
  const dia = payload.find((p: any) => p.dataKey === 'diastolic')?.value
  return (
    <div className="rounded-xl border border-neutral-200 dark:border-neutral-800 bg-white dark:bg-black px-3 py-2 text-xs">
      <div className="mb-1 font-semibold text-neutral-900 dark:text-white">{label}</div>
      <div className="tabular-nums text-neutral-600 dark:text-neutral-300">
        {sys ?? '—'} / {dia ?? '—'} mmHg
      </div>
    </div>
  )
}

function BloodPressureChart() {
  const { axisStroke } = usePanelChrome()
  const { data, isLoading, error } = useWithingsBloodPressure(90)

  const points = useMemo(() => {
    if (!data?.data) return []
    return data.data
      .toReversed()
      .map(r => ({
        day: formatDay(r.date, { day: 'numeric', month: 'short' }),
        systolic: r.systolic,
        diastolic: r.diastolic,
      }))
  }, [data])

  if (isLoading) return <CenterMsg>Loading…</CenterMsg>
  if (error)     return <CenterMsg className="text-red-500">Failed to load blood pressure</CenterMsg>
  if (points.length === 0) return <CenterMsg className="text-neutral-400">No data</CenterMsg>

  return (
    <ResponsiveContainer width="100%" height="100%">
      <ComposedChart data={points} margin={{ top: 5, right: 10, left: 0, bottom: 5 }}>
        <XAxis dataKey="day" tick={{ fontSize: 10 }} stroke={axisStroke} tickLine={false} axisLine={false}
               interval={points.length > 60 ? Math.floor(points.length / 10) : 'preserveStartEnd'} />
        <YAxis domain={[40, 160]} tick={{ fontSize: 11 }} stroke={axisStroke} tickLine={false} axisLine={false} width={35} />
        <Tooltip content={<BloodPressureTooltip />} />
        <ReferenceLine y={120} stroke={REFERENCE} strokeDasharray="2 2" />
        <ReferenceLine y={80}  stroke={REFERENCE} strokeDasharray="2 2" />
        <Line type="monotone" dataKey="systolic"  name="Systolic"  stroke={BAD} strokeWidth={2} dot={false} />
        <Line type="monotone" dataKey="diastolic" name="Diastolic" stroke={PALETTE[0]} strokeWidth={2} dot={false} />
      </ComposedChart>
    </ResponsiveContainer>
  )
}

function CenterMsg({ children, className = '' }: { children: React.ReactNode; className?: string }) {
  return (
    <div className={`flex items-center justify-center h-full text-xs ${className}`}>{children}</div>
  )
}
