import {
  ComposedChart,
  Bar,
  Cell,
  ReferenceLine,
  YAxis,
  Tooltip,
  ResponsiveContainer,
} from 'recharts'
import {
  Band,
  PanelTooltip,
  panelAxis,
  usePanelChrome,
  GOOD,
  MUTED,
  REFERENCE,
} from './panelKit'

export interface Zone2Day {
  date: string
  minutes: number
}

export interface Zone2Week {
  week_start: string
  minutes: number
  goal: number
  pct: number
}

export interface Zone2Data {
  zone2: { min_bpm: number; max_bpm: number }
  weekly_goal_minutes: number
  daily: Zone2Day[]
  weekly: Zone2Week[]
  this_week: { minutes: number; goal: number; pct: number }
}

/**
 * Time in zone 2, one bar per week against the weekly target.
 *
 * Weekly rather than daily because the goal is weekly: a daily bar had to be
 * judged against a seventh of the target, which is a division the reader
 * shouldn't have to do, and it made a heavy Saturday look like a failure. Each
 * bar now answers the actual question — did that week hit 180 minutes.
 *
 * Built like the calorie band: bars on a faint track so a blank week reads as
 * an empty slot rather than absent, and the dashed line is the goal itself.
 * Colour is earned — a week turns green only once it clears the target.
 */
export function Zone2Panel({
  data,
  height = 'h-28',
}: {
  data: Zone2Data
  height?: string
}) {
  const { track, axisStroke, cursorFill, ink } = usePanelChrome()
  const goal = data.weekly_goal_minutes
  const week = data.this_week

  // The chart's x-axis reads dates, so give each week its Monday as `date`.
  const rows = data.weekly.map((w) => ({ ...w, date: w.week_start }))

  return (
    <Band
      title="Zone 2+"
      height={height}
      meta={
        <>
          <span className={week.pct >= 100 ? 'text-green-600 dark:text-green-400 font-medium' : undefined}>
            {week.minutes} / {data.weekly_goal_minutes} min this week
          </span>
          <span> · {data.zone2.min_bpm}+ bpm</span>
          <span> · -- {goal} goal</span>
        </>
      }
    >
      <ResponsiveContainer width="100%" height="100%">
        <ComposedChart data={rows} margin={{ top: 4, right: 6, left: 6, bottom: 0 }}>
          {panelAxis(axisStroke)}
          <YAxis hide domain={[0, (max: number) => Math.max(max, goal * 1.15)]} />
          <Tooltip
            cursor={{ fill: cursorFill }}
            content={
              <PanelTooltip
                rows={(d: Zone2Week) => (
                  <>
                    <div style={{ color: d.minutes >= goal ? GOOD : ink }}>
                      {d.minutes} min in zone 2+
                    </div>
                    <div className="text-neutral-500 dark:text-neutral-400">
                      {d.pct}% of {goal} · week of
                    </div>
                  </>
                )}
              />
            }
          />
          <ReferenceLine y={goal} stroke={REFERENCE} strokeDasharray="4 3" strokeWidth={1} />
          <Bar
            dataKey="minutes"
            name="Zone 2+"
            radius={[3, 3, 3, 3]}
            background={{ fill: track, radius: 3 } as any}
            maxBarSize={14}
          >
            {rows.map((d) => (
              <Cell
                key={d.date}
                fill={d.minutes === 0 ? MUTED : d.minutes >= goal ? GOOD : ink}
                fillOpacity={d.minutes === 0 ? 0.45 : 1}
              />
            ))}
          </Bar>
        </ComposedChart>
      </ResponsiveContainer>
    </Band>
  )
}
