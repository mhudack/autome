import { useMemo } from 'react'
import { ComposedChart, Line, ReferenceArea, ResponsiveContainer, Scatter, Tooltip, XAxis, YAxis } from 'recharts'
import { Band, PanelTooltip, REFERENCE, usePanelChrome } from '../charts/panelKit'
import type { Glp1Hba1c, Glp1Series } from '../../hooks/useGlp1'
import { labCharts, shortDate, type LabChart } from '../../lib/glp1'

/*
 * Labs against dose periods (HUD-150). Each lab is drawn with its own printed
 * reference range as a band and the dose periods as alternating shading. One
 * result is a point, not a line. Values are in the person's lab units (Settings), never scored
 * or colored. HbA1c reflects about three months, so it is
 * only ever shown as the latest result before and after the first dose.
 */

const MARGIN = { top: 8, right: 6, left: 6, bottom: 0 }

function periodSpans(markerDates: string[], from: string, to: string): { x1: string; x2: string }[] {
  const edges = [from, ...markerDates.filter(d => d > from && d <= to), to]
  const spans: { x1: string; x2: string }[] = []
  for (let i = 1; i < edges.length - 1; i += 2) spans.push({ x1: edges[i], x2: edges[i + 1] })
  return spans
}

/** The newest result's range as the lab wrote it: "<5.7", "≤40", "4–5.6". */
function rangeText(c: LabChart): string | null {
  if (c.low != null && c.high != null) return `${c.low}–${c.high}`
  if (c.high != null) return `${c.comparator === '<=' ? '≤' : '<'}${c.high}`
  if (c.low != null) return `${c.comparator === '>=' ? '≥' : '>'}${c.low}`
  return null
}

function Mini({ chart, spans, from, to }: { chart: LabChart; spans: { x1: string; x2: string }[]; from: string; to: string }) {
  const { cursorFill, ink, ink2, track } = usePanelChrome()
  const rows = chart.points.map(p => ({ t: Date.parse(`${p.date}T00:00:00Z`), date: p.date, value: p.value }))
  const t0 = Date.parse(`${from}T00:00:00Z`)
  const t1 = Date.parse(`${to}T00:00:00Z`)
  const toT = (d: string) => Date.parse(`${d}T00:00:00Z`)
  const values = chart.points.map(p => p.value)
  const lo = Math.min(...values, ...(chart.low != null ? [chart.low] : []))
  const hi = Math.max(...values, ...(chart.high != null ? [chart.high] : []))
  const pad = (hi - lo) * 0.15 || Math.abs(hi) * 0.1 || 1
  const range = chart.rangesDiffer ? null : rangeText(chart)
  const band = !chart.rangesDiffer && (chart.low != null || chart.high != null)
  return (
    <Band title={chart.name} meta={[chart.unit, range && `lab range ${range}`].filter(Boolean).join(' · ')}>
      <ResponsiveContainer width="100%" height="100%">
        <ComposedChart data={rows} margin={MARGIN}>
          <XAxis dataKey="t" type="number" scale="time" domain={[t0, t1]} hide />
          <YAxis hide domain={[lo - pad, hi + pad]} />
          {spans.map(s => (
            <ReferenceArea key={s.x1} x1={toT(s.x1)} x2={toT(s.x2)} fill={track} fillOpacity={0.6} ifOverflow="hidden" />
          ))}
          {band && (
            <ReferenceArea y1={chart.low ?? lo - pad} y2={chart.high ?? hi + pad} fill={REFERENCE} fillOpacity={0.18} ifOverflow="hidden" />
          )}
          <Tooltip cursor={{ fill: cursorFill }} content={<PanelTooltip rows={(r: { date: string; value: number }) => (
            <div className="text-neutral-700 dark:text-neutral-200">{r.value}{chart.unit ? ` ${chart.unit}` : ''} · {r.date}</div>
          )} />} />
          {rows.length > 1 && <Line type="linear" dataKey="value" stroke={ink2} strokeWidth={1} dot={false} activeDot={false} isAnimationActive={false} legendType="none" />}
          <Scatter dataKey="value" fill={ink} isAnimationActive={false} legendType="none" />
        </ComposedChart>
      </ResponsiveContainer>
      {(chart.rangesDiffer || chart.otherUnit > 0) && (
        <p className="mb-2 text-[10px] text-neutral-400 dark:text-neutral-500">
          {[chart.rangesDiffer && "Reference ranges differ between results; no band drawn.",
            chart.otherUnit > 0 && `${chart.otherUnit} earlier ${chart.otherUnit === 1 ? 'result' : 'results'} in another unit not shown.`]
            .filter(Boolean).join(' ')}
        </p>
      )}
    </Band>
  )
}

/** "After" with how long after the first dose, so a result a few weeks in
 *  isn't read as a change: HbA1c reflects about three months. */
export function afterLabel(data: Glp1Hba1c): string {
  if (!data.after) return 'After'
  const days = Math.round((Date.parse(`${data.after.date}T00:00:00Z`) - Date.parse(`${data.first_dose}T00:00:00Z`)) / 86400000)
  if (days < 14) return `After · ${days} ${days === 1 ? 'day' : 'days'} in`
  const weeks = Math.round(days / 7)
  return `After · ${weeks} weeks in`
}

export function Hba1cBeforeAfter({ data, today }: { data: Glp1Hba1c; today: string }) {
  const cell = (label: string, l: Glp1Hba1c['before']) => (
    <div className="flex items-baseline justify-between gap-3 text-sm">
      <span className="text-neutral-500 dark:text-neutral-400">{label}</span>
      <span className="tabular-nums text-neutral-900 dark:text-white">
        {l ? <>{l.value}{l.unit && <span className="ml-1 text-xs text-neutral-400">{l.unit}</span>}
          <span className="ml-3 text-[11px] text-neutral-500 dark:text-neutral-400">{shortDate(l.date, today)}</span></>
          : '--'}
      </span>
    </div>
  )
  if (!data.before && !data.after) return null
  return (
    <div className="space-y-1.5">
      <div className="text-[11px] font-semibold uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">HbA1c</div>
      {cell('Before first dose', data.before)}
      {cell(afterLabel(data), data.after)}
    </div>
  )
}

export function Glp1Labs({ series, today }: { series: Glp1Series; today: string }) {
  const charts = useMemo(() => labCharts(series.labs, series.from, series.to), [series.labs, series.from, series.to])
  const spans = useMemo(
    () => periodSpans(series.markers.map(m => m.date).sort(), series.from, series.to),
    [series.markers, series.from, series.to])
  const a1c = series.hba1c
  const showA1c = !!a1c && (!!a1c.before || !!a1c.after)
  if (!charts.length && !showA1c) return null
  return (
    <section className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-3 sm:p-4">
      <div className="mb-3 text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white">Labs</div>
      {showA1c && <div className="mb-3"><Hba1cBeforeAfter data={a1c!} today={today} /></div>}
      {charts.length > 0 && (
        <>
          <div className="divide-y divide-neutral-100 dark:divide-neutral-800">
            {charts.map(c => <Mini key={c.id} chart={c} spans={spans} from={series.from} to={series.to} />)}
          </div>
          <p className="mt-2 text-[10px] text-neutral-400 dark:text-neutral-500">
            Your lab units. Shaded band: the lab's printed reference range. Alternating columns: dose periods. Fasting status isn't recorded.
          </p>
        </>
      )}
    </section>
  )
}
