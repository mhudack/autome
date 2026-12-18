import { useMemo } from 'react'
import {
  Bar,
  ComposedChart,
  Line,
  ReferenceLine,
  ResponsiveContainer,
  Scatter,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts'
import { Band, PanelTooltip, REFERENCE, panelAxis, usePanelChrome } from '../charts/panelKit'
import type { Glp1Lab, Glp1Period, Glp1Series } from '../../hooks/useGlp1'
import { useUnits } from '../../hooks/useUnits'
import { chartBodyWeight, chartBodyWeightToKg, formatBodyWeight, formatBodyWeightDelta } from '../../lib/units'
import {
  SEVERITY_LABELS,
  SEVERITY_OPACITY,
  floorCaption,
  formatGPerKg,
  formatMg,
  gap,
  headlineSource,
  hrvSourceLabel,
  markerLabels,
  periodHeadline,
  placeMarkers,
  weeklyMeans,
  regimenTitle,
  shortDate,
  symptomBands,
  type Glp1Drug,
  type Glp1Regimen,
  type PlacedMarker,
} from '../../lib/glp1'

/*
 * The GLP-1 page's charts (HUD-140). One date axis, the person's own data,
 * and two kinds of mark on every band: where a regimen started ("0.5 → 1 mg"),
 * and a tick on each injection day for weekly and every-N regimens.
 *
 * Everything is ink. No green for a low-intake day and no color for a falling
 * weight: these charts show what happened, and coloring it would be a verdict
 * on a medicine (spec, criterion 14). A day with no data is a gap — an empty
 * track slot or a break in the line — and never a 0.
 */

interface Row {
  date: string
  calories: number | null
  protein: number | null
  drinks: number | null
  weight: number | null
  fat: number | null
  ffm: number | null
  /** The mean of the week that starts on this day; null on the others. */
  ffmWeek: number | null
  rhr: number | null
  hrv: number | null
  /** That day's protein floor in grams (1.2 g/kg of that day's 7-day mean
   *  weight); null without a weight, so the line breaks there. */
  floor: number | null
  /** 0 on an injection day, so the tick sits on the baseline; null otherwise. */
  inj: number | null
}

const MARGIN = { top: 16, right: 6, left: 6, bottom: 0 }

/** A short ink stroke rising from the baseline. */
function InjectionTick(props: { cx?: number; cy?: number; stroke?: string }) {
  const { cx, cy, stroke } = props
  if (cx == null || cy == null) return null
  return <line x1={cx} x2={cx} y1={cy} y2={cy - 6} stroke={stroke} strokeWidth={1.5} strokeLinecap="round" />
}

/** The same tick hanging from the top, for the side-effect bands, where the
 *  baseline belongs to the severity bars. */
function HangingTick(props: { cx?: number; cy?: number; stroke?: string }) {
  const { cx, cy, stroke } = props
  if (cx == null || cy == null) return null
  return <line x1={cx} x2={cx} y1={cy} y2={cy + 5} stroke={stroke} strokeWidth={1.5} strokeLinecap="round" />
}

/** A side-effect day: an ink bar whose opacity is the severity. A logged
 *  "None" (0) is a 2px baseline mark in the second ink, so it reads apart
 *  from a day with no entry, which draws nothing at all. */
function SeverityBar(props: { x?: number; y?: number; width?: number; height?: number; payload?: SymptomRow; ink: string; ink2: string }) {
  const { x, y, width, height, payload, ink, ink2 } = props
  const sev = payload?.sev
  if (x == null || y == null || width == null || height == null || sev == null) return null
  if (sev === 0) return <rect x={x} y={y + height - 2} width={width} height={2} rx={1} fill={ink2} />
  return <rect x={x} y={y} width={width} height={height} rx={2} fill={ink} fillOpacity={SEVERITY_OPACITY[sev] ?? 1} />
}

/** The severity key: None's base mark, then the three ink steps. */
function SeverityKey({ ink, ink2 }: { ink: string; ink2: string }) {
  return (
    <span className="inline-flex items-center gap-2 flex-wrap justify-end text-[10px] sm:text-xs text-neutral-400 dark:text-neutral-500">
      {SEVERITY_LABELS.map((label, sev) => (
        <span key={label} className="inline-flex items-center gap-1">
          <svg width="8" height="10" aria-hidden="true">
            {sev === 0
              ? <rect x="0" y="8" width="8" height="2" rx="1" fill={ink2} />
              : <rect x="0" y="0" width="8" height="10" rx="2" fill={ink} fillOpacity={SEVERITY_OPACITY[sev]} />}
          </svg>
          {label}
        </span>
      ))}
    </span>
  )
}

interface SymptomRow {
  date: string
  sev: number | null
  /** 1 on a day with an entry (the bar's extent), null otherwise. */
  bar: number | null
  /** The plot's top on an injection day, for the hanging tick. */
  injTop: number | null
}

// Bar extent 1 inside a 0–1.35 domain leaves the top strip for the ticks.
const SYMPTOM_TOP = 1.35
// Plot heights, label room and axis included (literal for Tailwind).
const SYMPTOM_H: Record<string, string> = {
  'first-last': 'h-[52px]', first: 'h-[36px]', last: 'h-[38px]', middle: 'h-[22px]',
}

function markerLines(markers: PlacedMarker[], color: string, labeled: boolean, yAxisId?: string) {
  return markers.map(m => (
    <ReferenceLine
      key={`${m.date}-${m.label}`}
      x={m.date}
      {...(yAxisId ? { yAxisId } : {})}
      stroke={REFERENCE}
      strokeDasharray="3 3"
      label={labeled && m.labeled
        ? { value: m.label, position: m.side === 'left' ? 'insideTopRight' : 'insideTopLeft', fontSize: 10, fill: color, offset: 4 }
        : undefined}
    />
  ))
}

function Legend({ items }: { items: { color: string; label: string; dash?: boolean }[] }) {
  return (
    <span className="inline-flex items-center gap-2 flex-wrap justify-end">
      {items.map(i => (
        <span key={i.label} className="inline-flex items-center gap-1">
          <svg width="12" height="4" aria-hidden="true">
            <line x1="0" x2="12" y1="2" y2="2" stroke={i.color} strokeWidth="1.5" strokeDasharray={i.dash ? '3 2' : undefined} />
          </svg>
          {i.label}
        </span>
      ))}
    </span>
  )
}

export function Glp1Charts({
  series,
  regimens,
  drugs,
  today,
}: {
  series: Glp1Series
  regimens: Glp1Regimen[]
  drugs: Glp1Drug[] | undefined
  today: string
}) {
  const { track, axisStroke, cursorFill, ink, ink2 } = usePanelChrome()
  const wu = useUnits().body_weight
  // Masses plotted in the person's unit (pounds for stone); tooltips format
  // them back through lib/units.
  const mass = (kg: number | null) => (kg == null ? null : chartBodyWeight(kg, wu))
  const massText = (v: number) => formatBodyWeight(chartBodyWeightToKg(v, wu), wu)

  // The server's: taken or late doses of weekly and every-N regimens only.
  const injected = useMemo(() => new Set(series.injection_days.map(d => d.date)), [series.injection_days])
  const rows: Row[] = useMemo(() => {
    const weekly = weeklyMeans(series.days.map(d => d.date), series.days.map(d => gap(d.fat_free_mass_day_kg)))
    return series.days.map((d, i) => ({
    date: d.date,
    calories: gap(d.calories),
    protein: gap(d.protein_g),
    drinks: gap(d.alcohol_drinks),
    weight: mass(gap(d.weight_kg)),
    fat: mass(gap(d.fat_mass_kg)),
    ffm: mass(gap(d.fat_free_mass_kg)),
    ffmWeek: mass(weekly[i]),
    rhr: gap(d.resting_hr),
    hrv: gap(d.hrv_ms),
    floor: gap(d.floor_g),
    inj: injected.has(d.date) ? 0 : null,
  }))
  }, [series.days, injected, wu])

  // Only on a day the axis has (a category axis can't place anything else),
  // with labels kept apart; a dropped label is still in the tooltip.
  const markers = useMemo(
    () => placeMarkers(markerLabels(series.markers, regimens, drugs), series.days.map(d => d.date)),
    [series.markers, series.days, regimens, drugs])
  const markerOn = useMemo(() => new Map(markers.map(m => [m.date, m.label])), [markers])
  const floorText = floorCaption(series.floor, today, kg => formatBodyWeight(kg, wu))
  const has = (k: keyof Row) => rows.some(r => r[k] != null)
  const hasBody = has('weight') || has('fat') || has('ffm')
  const hasRhr = has('rhr')
  const hasHrv = has('hrv')
  const hrvFrom = hrvSourceLabel(series.hrvSource)
  const bands = useMemo(() => symptomBands(series.symptoms, series.days.map(d => d.date)), [series.symptoms, series.days])

  if (!rows.length) return null

  const axis = () => panelAxis(axisStroke)
  const ticks = <Scatter dataKey="inj" shape={<InjectionTick stroke={ink} />} isAnimationActive={false} legendType="none" />

  const tooltip = (render: (r: Row) => JSX.Element) => (
    <Tooltip cursor={{ fill: cursorFill }} content={<PanelTooltip rows={(r: Row) => (
      <>
        {render(r)}
        {r.inj != null && <div className="text-neutral-500 dark:text-neutral-400">Injection</div>}
        {markerOn.has(r.date) && <div className="text-neutral-500 dark:text-neutral-400">{markerOn.get(r.date)}</div>}
      </>
    )} />} />
  )
  const none = <div className="text-neutral-400">Not logged</div>

  return (
    <div className="space-y-4 sm:space-y-6">
      <section className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-3 sm:p-4">
        <div className="mb-3 text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white">Food</div>
        <div className="divide-y divide-neutral-100 dark:divide-neutral-800">
          <Band title="Calories" meta={markers.length ? <Legend items={[{ color: REFERENCE, label: 'dose', dash: true }]} /> : undefined}>
            <ResponsiveContainer width="100%" height="100%">
              <ComposedChart data={rows} margin={MARGIN}>
                {axis()}
                <YAxis hide domain={[0, 'dataMax + 200']} />
                {tooltip(r => r.calories == null ? none : <div className="text-neutral-700 dark:text-neutral-200">{r.calories.toLocaleString('en-US')} kcal</div>)}
                <Bar dataKey="calories" fill={ink} radius={[3, 3, 3, 3]} background={{ fill: track, radius: 3 } as any} maxBarSize={14} isAnimationActive={false} />
                {markerLines(markers, ink2, true)}
                {ticks}
              </ComposedChart>
            </ResponsiveContainer>
          </Band>

          {/* The 1.2 g/kg floor is drawn here and nowhere else: the stored
              protein goal, the dashboard and its cap don't change for a
              medicine. A neutral dashed line, as every threshold is, and it
              moves day by day with that day's 7-day mean weight. */}
          <Band title="Protein" meta={floorText
            ? <Legend items={[{ color: REFERENCE, label: floorText, dash: true }]} />
            : undefined}>
            <ResponsiveContainer width="100%" height="100%">
              <ComposedChart data={rows} margin={MARGIN}>
                {axis()}
                <YAxis hide domain={[0, (max: number) => max + 20]} />
                {tooltip(r => r.protein == null ? none : (
                  <div className="text-neutral-700 dark:text-neutral-200">
                    {Math.round(r.protein)} g protein
                    {r.floor != null && <span className="ml-1 text-neutral-500 dark:text-neutral-400">(goal {Math.round(r.floor)} g)</span>}
                  </div>
                ))}
                <Bar dataKey="protein" fill={ink} radius={[3, 3, 3, 3]} background={{ fill: track, radius: 3 } as any} maxBarSize={14} isAnimationActive={false} />
                <Line type="linear" dataKey="floor" stroke={REFERENCE} strokeDasharray="4 3" strokeWidth={1.5} dot={false} activeDot={false} connectNulls={false} isAnimationActive={false} legendType="none" />
                {markerLines(markers, ink2, false)}
                {ticks}
              </ComposedChart>
            </ResponsiveContainer>
          </Band>

          <Band title="Alcoholic drinks" height="h-20">
            <ResponsiveContainer width="100%" height="100%">
              <ComposedChart data={rows} margin={MARGIN}>
                {axis()}
                {/* Fit to the window's peak, never below 2, so one drink isn't
                    a full-height bar (THEME.md, Charts). */}
                <YAxis hide domain={[0, (max: number) => Math.max(2, max)]} />
                {tooltip(r => r.drinks == null ? none : <div className="text-neutral-700 dark:text-neutral-200">{r.drinks} {r.drinks === 1 ? 'drink' : 'drinks'}</div>)}
                <Bar dataKey="drinks" fill={ink} radius={[3, 3, 3, 3]} background={{ fill: track, radius: 3 } as any} maxBarSize={14} isAnimationActive={false} />
                {markerLines(markers, ink2, false)}
                {ticks}
              </ComposedChart>
            </ResponsiveContainer>
          </Band>
        </div>
      </section>

      {/* One band per symptom with any entry in range. Severity is ink
          opacity, never a color; a day with no entry is blank, never 0. */}
      {bands.length > 0 && (
        <section className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-3 sm:p-4">
          <div className="mb-3 flex items-baseline justify-between gap-3 flex-wrap">
            <span className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white">Side effects</span>
            <SeverityKey ink={ink} ink2={ink2} />
          </div>
          <div className="divide-y divide-neutral-100 dark:divide-neutral-800">
            {bands.map((b, bi) => {
              const first = bi === 0
              const last = bi === bands.length - 1
              const data: SymptomRow[] = rows.map((r, i) => ({
                date: r.date,
                sev: b.values[i],
                bar: b.values[i] != null ? 1 : null,
                injTop: r.inj != null ? SYMPTOM_TOP : null,
              }))
              return (
                <div key={b.id} className="pt-2 first:pt-0">
                  <div className="text-[11px] font-semibold uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">{b.label}</div>
                  <div className={SYMPTOM_H[first && last ? 'first-last' : first ? 'first' : last ? 'last' : 'middle']}>
                    <ResponsiveContainer width="100%" height="100%">
                      <ComposedChart data={data} margin={{ ...MARGIN, top: first ? MARGIN.top : 2 }}>
                        {last ? panelAxis(axisStroke, 16) : <XAxis dataKey="date" hide />}
                        <YAxis hide domain={[0, SYMPTOM_TOP]} />
                        <Tooltip cursor={{ fill: cursorFill }} content={<PanelTooltip rows={(r: SymptomRow) => (
                          <>
                            {r.sev == null ? none : <div className="text-neutral-700 dark:text-neutral-200">{b.label}: {SEVERITY_LABELS[r.sev]}</div>}
                            {r.injTop != null && <div className="text-neutral-500 dark:text-neutral-400">Injection</div>}
                            {markerOn.has(r.date) && <div className="text-neutral-500 dark:text-neutral-400">{markerOn.get(r.date)}</div>}
                          </>
                        )} />} />
                        <Bar dataKey="bar" shape={<SeverityBar ink={ink} ink2={ink2} />} maxBarSize={14} isAnimationActive={false} />
                        {markerLines(markers, ink2, first)}
                        <Scatter dataKey="injTop" shape={<HangingTick stroke={ink} />} isAnimationActive={false} legendType="none" />
                      </ComposedChart>
                    </ResponsiveContainer>
                  </div>
                </div>
              )
            })}
          </div>
        </section>
      )}

      {hasBody && (
        <section className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-3 sm:p-4">
          <div className="mb-3 text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white">Body</div>
          <div className="divide-y divide-neutral-100 dark:divide-neutral-800">
            <Band title="Weight" meta={wu}>
              <ResponsiveContainer width="100%" height="100%">
                <ComposedChart data={rows} margin={MARGIN}>
                  {axis()}
                  <YAxis hide domain={[`dataMin - ${mass(0.6)}`, `dataMax + ${mass(0.6)}`]} />
                  {tooltip(r => r.weight == null ? <div className="text-neutral-400">No weigh-in in the prior 7 days</div> : <div className="text-neutral-700 dark:text-neutral-200">{massText(r.weight)}</div>)}
                  <Line type="monotone" dataKey="weight" stroke={ink} strokeWidth={1.5} dot={false} activeDot={{ r: 3 }} connectNulls={false} isAnimationActive={false} />
                  {markerLines(markers, ink2, true)}
                </ComposedChart>
              </ResponsiveContainer>
            </Band>
            {/* Fat mass and fat-free mass each get their own band and scale:
                fat-free mass is several times fat mass, so on one axis the
                smaller series flattens into a line. */}
            <Band title="Fat mass" meta={wu}>
              <ResponsiveContainer width="100%" height="100%">
                <ComposedChart data={rows} margin={MARGIN}>
                  {axis()}
                  <YAxis hide domain={[`dataMin - ${mass(0.5)}`, `dataMax + ${mass(0.5)}`]} />
                  {tooltip(r => r.fat == null ? <div className="text-neutral-400">No body-fat reading in the prior 7 days</div> : <div className="text-neutral-700 dark:text-neutral-200">{massText(r.fat)}</div>)}
                  <Line type="monotone" dataKey="fat" stroke={ink} strokeWidth={1.5} dot={false} activeDot={{ r: 3 }} connectNulls={false} isAnimationActive={false} />
                  {markerLines(markers, ink2, false)}
                </ComposedChart>
              </ResponsiveContainer>
            </Band>
            <Band title="Fat-free mass" meta={wu}>
              <ResponsiveContainer width="100%" height="100%">
                <ComposedChart data={rows} margin={MARGIN}>
                  {axis()}
                  <YAxis hide domain={[`dataMin - ${mass(0.5)}`, `dataMax + ${mass(0.5)}`]} />
                  {tooltip(r => r.ffm == null ? <div className="text-neutral-400">No body-fat reading in the prior 7 days</div> : <div className="text-neutral-700 dark:text-neutral-200">{massText(r.ffm)}</div>)}
                  <Line type="monotone" dataKey="ffm" stroke={ink} strokeWidth={1.5} dot={false} activeDot={{ r: 3 }} connectNulls={false} isAnimationActive={false} />
                  {markerLines(markers, ink2, false)}
                </ComposedChart>
              </ResponsiveContainer>
            </Band>
          </div>
          {/* Weekly means across titrations: the dose markers show where each
              step began. A week with no reading is a gap; no score. */}
          {has('ffmWeek') && (
            <div className="divide-y divide-neutral-100 dark:divide-neutral-800">
              <Band title="Fat-free mass by week" meta={wu}>
                <ResponsiveContainer width="100%" height="100%">
                  <ComposedChart data={rows} margin={MARGIN}>
                    {axis()}
                    <YAxis hide domain={[`dataMin - ${mass(0.5)}`, `dataMax + ${mass(0.5)}`]} />
                    {tooltip(r => r.ffmWeek == null ? none : <div className="text-neutral-700 dark:text-neutral-200">{massText(r.ffmWeek)} · week mean</div>)}
                    <Line type="linear" dataKey="ffmWeek" stroke={ink} strokeWidth={1.5} dot={{ r: 2.5, fill: ink, stroke: ink }} activeDot={{ r: 3 }} connectNulls isAnimationActive={false} />
                    {markerLines(markers, ink2, true)}
                  </ComposedChart>
                </ResponsiveContainer>
              </Band>
            </div>
          )}
          <p className="mt-2 text-[10px] text-neutral-400 dark:text-neutral-500">Withings smart-scale bioimpedance (BIA), 7-day mean; weekly points are the mean of the days weighed in each seven days from the first day shown, three or more. Readings shift a few tenths of a kg with hydration and meal timing. Fat mass = weight × body fat %.</p>
        </section>
      )}

      {(hasRhr || hasHrv) && (
        <section className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-3 sm:p-4">
          <div className="mb-3 text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white">Heart</div>
          <div className="divide-y divide-neutral-100 dark:divide-neutral-800">
            {hasRhr && (
              <Band title="Resting heart rate" meta="bpm · Oura">
                <ResponsiveContainer width="100%" height="100%">
                  <ComposedChart data={rows} margin={MARGIN}>
                    {axis()}
                    <YAxis hide domain={['dataMin - 3', 'dataMax + 3']} />
                    {tooltip(r => r.rhr == null ? none : <div className="text-neutral-700 dark:text-neutral-200">{Math.round(r.rhr)} bpm</div>)}
                    <Line type="monotone" dataKey="rhr" stroke={ink} strokeWidth={1.5} dot={false} activeDot={{ r: 3 }} connectNulls={false} isAnimationActive={false} />
                    {markerLines(markers, ink2, true)}
                  </ComposedChart>
                </ResponsiveContainer>
              </Band>
            )}
            {/* HRV is drawn, not summarized: one source for the whole range
                (the server's hrv_source), gaps left as gaps. */}
            {hasHrv && (
              <Band title="HRV" meta={hrvFrom ? `ms · ${hrvFrom}` : 'ms'}>
                <ResponsiveContainer width="100%" height="100%">
                  <ComposedChart data={rows} margin={MARGIN}>
                    {axis()}
                    <YAxis hide domain={['dataMin - 5', 'dataMax + 5']} />
                    {tooltip(r => r.hrv == null ? none : <div className="text-neutral-700 dark:text-neutral-200">{Math.round(r.hrv)} ms</div>)}
                    <Line type="monotone" dataKey="hrv" stroke={ink} strokeWidth={1.5} dot={false} activeDot={{ r: 3 }} connectNulls={false} isAnimationActive={false} />
                    {markerLines(markers, ink2, !hasRhr)}
                  </ComposedChart>
                </ResponsiveContainer>
              </Band>
            )}
          </div>
        </section>
      )}
    </div>
  )
}

/** Per regimen: its dates, how many days had food logged, average protein
 *  per kg over the days with both food and a weight ("over N days"), and
 *  days under the floor. Days without food or
 *  without a recent weigh-in are counted, not averaged in. Stacked rows, not
 *  a table: five columns don't fit a phone. */
export function PeriodTable({
  periods,
  regimens,
  drugs,
  today,
}: {
  periods: Glp1Period[]
  regimens: Glp1Regimen[]
  drugs: Glp1Drug[] | undefined
  today: string
}) {
  const wu = useUnits().body_weight
  const change = (kg: number) => formatBodyWeightDelta(kg, wu)
  if (!periods.length) return null
  const byId = new Map(regimens.map(r => [r.id, r]))
  const sources = [...new Set(periods.filter(p => periodHeadline(p, change)).map(p => headlineSource(p.body_source)).filter(Boolean))]
  const n = (v: number | null | undefined) => (v == null ? '--' : v.toLocaleString('en-US'))
  return (
    <>
    <ul className="divide-y divide-neutral-100 dark:divide-neutral-800">
      {periods.toSorted((a, b) => b.started_on.localeCompare(a.started_on)).map(p => {
        const reg = byId.get(p.regimen_id)
        const gaps = [
          p.days_no_food ? `${n(p.days_no_food)} without food logged` : null,
          p.days_no_weight ? `${n(p.days_no_weight)} without a weigh-in` : null,
        ].filter(Boolean).join(' · ')
        const headline = periodHeadline(p, change)
        return (
          <li key={p.regimen_id} className="py-3 first:pt-0 last:pb-0">
            <div className="flex items-baseline justify-between gap-3 flex-wrap">
              <span className="text-sm font-semibold text-neutral-900 dark:text-white tabular-nums">
                {reg ? regimenTitle(reg, drugs) : p.label ? `${p.label}${p.dose_mg != null ? ` ${formatMg(p.dose_mg)} mg` : ''}` : '--'}
              </span>
              <span className="text-[11px] text-neutral-500 dark:text-neutral-400 tabular-nums">
                {shortDate(p.started_on, today)} – {p.ended_on ? shortDate(p.ended_on, today) : 'now'}
              </span>
            </div>
            {headline && <p className="mt-1 text-sm font-semibold text-neutral-900 dark:text-white tabular-nums">{headline}</p>}
            <dl className="mt-1.5 grid grid-cols-3 gap-2 text-xs tabular-nums">
              <div>
                <dt className="text-[10px] uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500">Days logged</dt>
                <dd className="text-neutral-900 dark:text-white">{n(p.days_logged)}{p.days != null && <span className="text-neutral-400"> / {n(p.days)}</span>}</dd>
              </div>
              <div>
                <dt className="text-[10px] uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500">Protein</dt>
                <dd className="text-neutral-900 dark:text-white">{formatGPerKg(p.avg_protein_g_per_kg)}{p.avg_protein_g_per_kg != null && <span className="text-neutral-400"> g/kg</span>}</dd>
                {p.days_averaged != null && (
                  <dd className="text-[10px] text-neutral-400 dark:text-neutral-500">over {n(p.days_averaged)} {p.days_averaged === 1 ? 'day' : 'days'}</dd>
                )}
              </div>
              <div>
                <dt className="text-[10px] uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500">Under goal</dt>
                <dd className="text-neutral-900 dark:text-white">{n(p.days_under_floor)}</dd>
              </div>
            </dl>
            {gaps && <p className="mt-1 text-[10px] text-neutral-400 dark:text-neutral-500 tabular-nums">{gaps}</p>}
          </li>
        )
      })}
    </ul>
    {sources.length > 0 && <p className="mt-2 text-[10px] text-neutral-400 dark:text-neutral-500">{sources.join('; ')}</p>}
    </>
  )
}

export function LabList({ labs, today }: { labs: Glp1Lab[]; today: string }) {
  if (!labs.length) return null
  return (
    <ul className="divide-y divide-neutral-100 dark:divide-neutral-800">
      {labs.toSorted((a, b) => b.date.localeCompare(a.date)).map((l, i) => (
        <li key={`${l.date}-${l.name}-${i}`} className="py-2 first:pt-0 last:pb-0 flex items-baseline justify-between gap-3 text-sm">
          <span className="text-neutral-900 dark:text-white">{l.name}</span>
          <span className="tabular-nums text-neutral-900 dark:text-white">
            {l.value ?? '--'}{l.unit && <span className="ml-1 text-xs text-neutral-400">{l.unit}</span>}
            <span className="ml-3 text-[11px] text-neutral-500 dark:text-neutral-400">{shortDate(l.date, today)}</span>
          </span>
        </li>
      ))}
    </ul>
  )
}
