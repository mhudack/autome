import { useMemo } from 'react'
import {
  ComposedChart,
  Bar,
  Line,
  Cell,
  XAxis,
  YAxis,
  Tooltip,
  Legend,
  ReferenceLine,
  ResponsiveContainer,
} from 'recharts'
import type { CalorieBalanceDay } from '../../hooks/useFood'
import { formatDay } from '../../lib/datetime'
import {
  computeNutritionMovingAverage,
  sliceVisibleNutritionDays,
  trimEmptyChartEdges,
} from '../../lib/nutritionMovingAvg'
import { balanceToday, computeBalanceAverages } from '../../lib/balanceMath'
import { BAD, GOOD, PALETTE, REFERENCE, usePanelChrome } from './panelKit'

export { balanceToday }

// Deficit = under the reference (net < 0); surplus = over it (net > 0).
const DEFICIT_COLOR = GOOD // green — under burn
const SURPLUS_COLOR = BAD // red — over burn
const GOAL_COLOR = PALETTE[0] // identity hue — vs-goal line

function signed(n: number): string {
  const rounded = Math.round(n)
  return `${rounded > 0 ? '+' : rounded < 0 ? '−' : ''}${Math.abs(rounded).toLocaleString()}`
}

function signedBalance(n: number): string {
  const rounded = Math.round(n)
  if (rounded === 0) return '±0'
  return `${rounded > 0 ? '+' : '−'}${Math.abs(rounded).toLocaleString()}`
}

function balanceWord(net: number): string {
  return net < 0 ? 'Deficit' : 'Surplus'
}

// Period averages of each balance over the days that are actually tracked.
// The current day is excluded — it's still in progress, so counting its
// partial intake would drag the average toward a fake deficit (#55).
export function balanceAverages(data: CalorieBalanceDay[]): {
  avgBurn: number | null
  avgGoal: number | null
  days: number
} {
  const today = balanceToday()
  return computeBalanceAverages(data, today)
}

type BalanceChartRow = CalorieBalanceDay & {
  ma14: number | null
  ma14Basis: 'burn' | 'goal'
}

function BalanceTooltip({ active, payload }: any) {
  if (!active || !payload?.length) return null
  const d = payload[0].payload as BalanceChartRow
  const label = formatDay(d.date, {
    weekday: 'short',
    month: 'short',
    day: 'numeric',
  })
  return (
    <div className="rounded-xl border border-neutral-200 bg-white px-3 py-2 text-xs tabular-nums dark:border-neutral-800 dark:bg-black">
      <div className="mb-1 font-semibold text-neutral-900 dark:text-white">{label}</div>
      <div className="text-neutral-600 dark:text-neutral-300">Eaten: {d.consumed.toLocaleString()} cal</div>
      {d.burned != null && (
        <div className="text-neutral-600 dark:text-neutral-300">Burned: {d.burned.toLocaleString()} cal</div>
      )}
      <div className="text-neutral-600 dark:text-neutral-300">Goal: {d.goal.toLocaleString()} cal</div>
      {d.net_burn != null && (
        <div className={d.net_burn < 0 ? 'mt-1 font-semibold text-green-600 dark:text-green-400' : 'mt-1 font-semibold text-red-600 dark:text-red-400'}>
          vs burn — {balanceWord(d.net_burn)}: {Math.abs(d.net_burn).toLocaleString()} cal
        </div>
      )}
      {d.net_goal != null && (
        <div className="font-semibold" style={{ color: GOAL_COLOR }}>
          vs goal — {balanceWord(d.net_goal)}: {Math.abs(d.net_goal).toLocaleString()} cal
        </div>
      )}
      {d.ma14 != null && (
        <div className="mt-1 font-semibold text-neutral-900 dark:text-white">
          14-day avg ({d.ma14Basis === 'burn' ? 'vs burn' : 'vs goal'}): {signedBalance(d.ma14)} cal
        </div>
      )}
    </div>
  )
}

export function DeficitSurplusChart({
  data,
  displayDays,
  onSelectDay,
}: {
  data: CalorieBalanceDay[]
  /** Optional visible trailing day count; earlier rows in `data` warm up the
   *  14-day moving average before slicing to the visible display window. */
  displayDays?: number
  onSelectDay?: (date: string) => void
}) {
  const { ink, axisStroke, cursorFill } = usePanelChrome()
  const visibleData = useMemo(
    () => (displayDays != null ? sliceVisibleNutritionDays(data, displayDays) : data),
    [data, displayDays],
  )
  const useBurn = useMemo(() => visibleData.some((d) => d.net_burn != null), [visibleData])
  const chartData = useMemo<BalanceChartRow[]>(() => {
    const ma = computeNutritionMovingAverage(
      data,
      visibleData,
      (d) => (useBurn ? d.net_burn : d.net_goal),
      { excludeDate: balanceToday() },
    )
    return visibleData.map((d, i) => ({
      ...d,
      ma14: ma[i],
      ma14Basis: useBurn ? 'burn' : 'goal',
    }))
  }, [data, visibleData, useBurn])

  // Trim only empty leading/trailing days while retaining intervening null rows
  // so `connectNulls={false}` breaks across unlogged gaps on the categorical axis.
  const points = useMemo(
    () =>
      trimEmptyChartEdges(
        chartData,
        (d) => d.net_burn != null || d.net_goal != null || d.ma14 != null,
      ),
    [chartData],
  )
  const { avgBurn } = balanceAverages(visibleData)
  const handleDay = (payload: any) => {
    const date = payload?.date ?? payload?.payload?.date
    if (date && onSelectDay) onSelectDay(date)
  }
  return (
    <ResponsiveContainer width="100%" height="100%">
      <ComposedChart
        data={points}
        margin={{ top: 5, right: 10, left: 0, bottom: 5 }}
        onClick={(state: any) => {
          if (onSelectDay) handleDay(state?.activePayload?.[0]?.payload)
        }}
      >
        <XAxis
          dataKey="date"
          tick={{ fontSize: 10 }}
          stroke={axisStroke}
          tickLine={false}
          axisLine={false}
          tickFormatter={(v: string) =>
            formatDay(v, { month: 'short', day: 'numeric' })
          }
          interval={points.length > 60 ? Math.floor(points.length / 10) : 'preserveStartEnd'}
        />
        <YAxis
          tick={{ fontSize: 11 }}
          stroke={axisStroke}
          tickLine={false}
          axisLine={false}
          width={40}
          tickFormatter={(v: number) => signed(v)}
        />
        <Tooltip content={<BalanceTooltip />} cursor={{ fill: cursorFill }} />
        <Legend wrapperStyle={{ fontSize: 11 }} />
        <ReferenceLine y={0} stroke={REFERENCE} />
        {avgBurn != null && (
          <ReferenceLine
            y={avgBurn}
            stroke={avgBurn < 0 ? DEFICIT_COLOR : SURPLUS_COLOR}
            strokeDasharray="5 4"
            strokeWidth={1.5}
            label={{
              value: `avg ${signed(avgBurn)}`,
              position: 'insideTopRight',
              fontSize: 10,
              fill: avgBurn < 0 ? DEFICIT_COLOR : SURPLUS_COLOR,
            }}
          />
        )}
        <Bar
          dataKey="net_burn"
          name="vs burn"
          cursor={onSelectDay ? 'pointer' : undefined}
          onClick={(d: any) => handleDay(d)}
        >
          {points.map((d) => (
            <Cell
              key={d.date}
              fill={(d.net_burn ?? 0) < 0 ? DEFICIT_COLOR : SURPLUS_COLOR}
              fillOpacity={0.55}
            />
          ))}
        </Bar>
        <Line
          type="monotone"
          dataKey="net_goal"
          name="vs goal"
          stroke={GOAL_COLOR}
          strokeWidth={1.5}
          strokeOpacity={0.75}
          dot={false}
          connectNulls
          isAnimationActive={false}
        />
        <Line
          type="monotone"
          dataKey="ma14"
          name="14-day avg"
          stroke={ink}
          strokeWidth={2}
          dot={false}
          activeDot={{ r: 3.5 }}
          connectNulls={false}
          isAnimationActive={false}
        />
      </ComposedChart>
    </ResponsiveContainer>
  )
}
