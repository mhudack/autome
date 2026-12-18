import { LineChart, Line, XAxis, YAxis, Tooltip, ResponsiveContainer, ReferenceLine } from 'recharts'
import { formatResultValue, type BiomarkerTrend } from '../../hooks/useBloodTests'
import { usePanelChrome, BAD } from './panelKit'
import { biomarkerInfo } from '../../lib/biomarkerInfo'
import { labAxis, monthYear, ruleLabelPositions } from './labAxis'
import { deriveRange, formatRange } from './labRange'

export { deriveRange, formatRange }

/**
 * A line under the chart title saying what the marker is, linking on to
 * MedlinePlus. Markers with no entry render nothing rather than filler — a
 * subhead that says "no description available" is worse than no subhead.
 */
export function BiomarkerBlurb({ name }: { name: string }) {
  const info = biomarkerInfo(name)
  if (!info) return null
  return (
    <p className="mt-1 text-[11px] leading-relaxed text-neutral-500 dark:text-neutral-400">
      {info.blurb}
      {info.url && (
        <>
          {' '}
          <a
            href={info.url}
            target="_blank"
            rel="noopener noreferrer"
            className="underline decoration-dotted underline-offset-2 hover:decoration-solid whitespace-nowrap"
          >
            MedlinePlus
          </a>
        </>
      )}
    </p>
  )
}

/**
 * The reference range is drawn as two solid rules, not a filled band.
 *
 * A tinted infill behind the line was mud on black and washed the whole panel;
 * two bright rules read as the edges of the healthy corridor and leave the
 * plot area clean. The colour is `rangeRule` from usePanelChrome — a light and
 * dark pair, since one is invisible on white and the other vanishes on black.
 */
export function LabTrendChart({ trend }: { trend: BiomarkerTrend }) {
  const data = trend.data_points.map((dp) => ({
    date: monthYear(dp.date),
    value: dp.value,
    rangeLow: dp.range_low,
    rangeHigh: dp.range_high,
  }))

  const { low: lo, high: hi } = deriveRange(trend)
  const values = data.map((d) => d.value).filter((v): v is number => v != null)
  const rules = [lo, hi].filter((v): v is number => v != null)
  const { domain, ticks } = labAxis(values, rules)

  const labelAt = ruleLabelPositions(domain, lo, hi)

  const { axisStroke, ink, rangeRule: ruleColor } = usePanelChrome()

  /** Out of the lab's reference range — the one thing here worth a colour. */
  const outOfRange = (v: number | null) =>
    v != null && ((lo != null && v < lo) || (hi != null && v > hi))

  return (
    <div className="h-32">
      <ResponsiveContainer width="100%" height="100%">
        <LineChart data={data} margin={{ top: 5, right: 10, left: 0, bottom: 5 }}>
          <XAxis
            dataKey="date"
            tick={{ fontSize: 10 }}
            stroke={axisStroke}
            tickLine={false}
            axisLine={false}
            minTickGap={20}
          />
          <YAxis
            domain={domain}
            ticks={ticks}
            interval={0}
            tick={{ fontSize: 10 }}
            stroke={axisStroke}
            tickLine={false}
            axisLine={false}
            width={38}
          />
          <Tooltip
            contentStyle={{ fontSize: 12 }}
            formatter={(value: number) => [formatResultValue(value), trend.biomarker_name]}
          />
          {/* Solid rules, no infill — the edges of the healthy corridor,
              labelled so a lone visible rule can't be mistaken for a missing
              one when the other sits off the top of the plot. */}
          {lo != null && (
            <ReferenceLine
              y={lo}
              stroke={ruleColor}
              strokeWidth={1.5}
              label={{ value: `min ${formatResultValue(lo)}`, position: labelAt.low, fill: ruleColor, fontSize: 9 }}
            />
          )}
          {hi != null && (
            <ReferenceLine
              y={hi}
              stroke={ruleColor}
              strokeWidth={1.5}
              label={{ value: `max ${formatResultValue(hi)}`, position: labelAt.high, fill: ruleColor, fontSize: 9 }}
            />
          )}
          <Line
            type="monotone"
            dataKey="value"
            stroke={ink}
            strokeWidth={2}
            /* Dots stay: four draws in thirteen months is the sparse case the
               theme carves out, where the line is mostly interpolation and the
               dots mark what was actually measured. Red where it left range. */
            dot={(props: any) => {
              const { cx, cy, index, payload } = props
              if (cx == null || cy == null) return <g key={index} />
              return (
                <circle
                  key={index}
                  cx={cx}
                  cy={cy}
                  r={3}
                  fill={outOfRange(payload?.value) ? BAD : ink}
                />
              )
            }}
            activeDot={{ r: 4 }}
          />
        </LineChart>
      </ResponsiveContainer>
    </div>
  )
}
