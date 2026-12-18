import { useMemo } from 'react'
import { Area, ComposedChart, Line, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'
import { Band, PanelTooltip, REFERENCE, usePanelChrome } from '../charts/panelKit'
import {
  levelCaption,
  levelRows,
  levelTag,
  stripPhase,
  type LevelCurve,
  type LevelStrip,
} from '../../lib/glp1'

/*
 * The modeled level curve (HUD-147): percent of steady state, estimated from
 * the label's half-life and never measured. A dashed ink line with a faint
 * ±30% band, ending at now: no projection, no next-dose overlay, no
 * threshold. A missed dose is a tick on the baseline's gap; the label's
 * missed-dose rule is text under the chart. One curve per drug.
 */

const DAY_FMT = new Intl.DateTimeFormat('en-US', { month: 'short', day: 'numeric' })

/** A modeled level is shown to the nearest 5, so the figure doesn't claim more than ±30% allows. */
function near5(n: number): number {
  return Math.round(n / 5) * 5
}

function dayLabel(ms: number): string {
  return DAY_FMT.format(ms)
}

function Tags({ tag }: { tag: string | null }) {
  return tag ? <span className="ml-2 normal-case tracking-normal">{tag}</span> : null
}

export function LevelCurveBand({ curve, compact = false }: { curve: LevelCurve; compact?: boolean }) {
  const { axisStroke, cursorFill, ink } = usePanelChrome()
  const rows = useMemo(() => levelRows(curve.points), [curve.points])
  const missedMs = useMemo(() => curve.missed_days.map(d => Date.parse(`${d}T12:00:00`)), [curve.missed_days])
  if (!rows.some(r => r.pct != null)) return null
  const first = rows[0].ms
  const last = rows[rows.length - 1].ms
  return (
    <div>
      <Band
        title={compact ? 'Estimated level' : curve.label}
        meta={<>% of steady state<Tags tag={levelTag(curve)} /></>}
        height={compact ? 'h-[4.5rem]' : 'h-40'}
      >
        <ResponsiveContainer width="100%" height="100%">
          <ComposedChart data={rows} margin={{ top: 4, right: 6, left: 6, bottom: 0 }}>
            <XAxis dataKey="ms" type="number" scale="time" domain={[first, last]} tick={{ fontSize: 10 }}
              stroke={axisStroke} tickLine={false} axisLine={false} tickFormatter={dayLabel}
              interval="preserveStartEnd" minTickGap={24} height={compact ? 16 : undefined} />
            <YAxis hide domain={[0, (max: number) => Math.max(120, Math.ceil(max / 10) * 10)]} />
            <Tooltip cursor={{ fill: cursorFill }} content={<PanelTooltip heading={(t: string) => dayLabel(Date.parse(t))}
              rows={(r: { pct: number | null; band: [number, number] | null }) =>
                r.pct == null
                  ? <div className="text-neutral-400">Below 1% of steady state</div>
                  : <div className="text-neutral-700 dark:text-neutral-200">
                      about {near5(r.pct)}% ({near5(r.band![0])}–{near5(r.band![1])}%)
                    </div>} />} />
            {missedMs.map(m => (
              <ReferenceLine key={m} x={m} stroke={REFERENCE} strokeDasharray="1 3" />
            ))}
            <Area dataKey="band" stroke="none" fill={ink} fillOpacity={0.08} isAnimationActive={false}
              connectNulls={false} activeDot={false} />
            <Line dataKey="pct" stroke={ink} strokeWidth={1.5} strokeDasharray="4 3" dot={false}
              activeDot={{ r: 3 }} connectNulls={false} isAnimationActive={false} />
          </ComposedChart>
        </ResponsiveContainer>
      </Band>
      <p className="mt-1 text-[11px] text-neutral-500 dark:text-neutral-400">
        {levelCaption(curve)}
        {missedMs.length > 0 && ` · ${missedMs.length} missed ${missedMs.length === 1 ? 'dose' : 'doses'} marked`}
      </p>
      {!compact && curve.missed_dose && (
        <p className="mt-1 text-[11px] text-neutral-500 dark:text-neutral-400">If you miss a dose: {curve.missed_dose}</p>
      )}
    </div>
  )
}

/** A drug with no label half-life here (liraglutide, orforglipron) or a
 *  route with no model: days since the last dose, drawn as a week of cells. */
export function LevelStripBand({ strip }: { strip: LevelStrip }) {
  const at = Math.min(strip.days_since, 6)
  return (
    <div>
      <div className="mb-1 flex items-baseline justify-between gap-3 flex-wrap">
        <span className="text-[11px] font-semibold uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">{strip.label}</span>
        <span className="text-[10px] sm:text-xs text-neutral-400 dark:text-neutral-500"><Tags tag={levelTag(strip)} /></span>
      </div>
      <div className="flex gap-1" role="img" aria-label={stripPhase(strip)}>
        {Array.from({ length: 7 }, (_, i) => (
          <div key={i} className={`h-2 flex-1 rounded-full ${i === at ? 'bg-neutral-900 dark:bg-white' : i < at ? 'bg-neutral-300 dark:bg-neutral-700' : 'bg-neutral-100 dark:bg-neutral-900'}`} />
        ))}
      </div>
      <p className="mt-1 text-[11px] text-neutral-500 dark:text-neutral-400">
        {stripPhase(strip)}{strip.days_since > 6 ? ' · past a week' : ''}
      </p>
      {strip.missed_dose && (
        <p className="mt-1 text-[11px] text-neutral-500 dark:text-neutral-400">If you miss a dose: {strip.missed_dose}</p>
      )}
    </div>
  )
}
