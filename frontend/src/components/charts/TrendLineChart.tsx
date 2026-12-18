import { useMemo } from 'react'
import { formatDay } from '../../lib/datetime'
import {
  ComposedChart,
  Line,
  XAxis,
  YAxis,
  Tooltip,
  ResponsiveContainer,
} from 'recharts'

export type TrendDatum = { day: string; rawDay: string; value: number | null }

export function withMovingAverage(data: TrendDatum[], window = 7) {
  return data.map((row, i) => {
    const slice = data.slice(Math.max(0, i - window + 1), i + 1)
    const valid = slice
      .map(s => s.value)
      .filter((v): v is number => typeof v === 'number')
    const valueMa = valid.length > 0
      ? Math.round((valid.reduce((a, b) => a + b, 0) / valid.length) * 10) / 10
      : null
    return { ...row, valueMa }
  })
}

function defaultTooltipLabel(_label: string, payload: any[]): string {
  if (payload?.[0]?.payload?.rawDay) {
    return formatDay(payload[0].payload.rawDay, {
      weekday: 'short',
      year: 'numeric',
      month: 'short',
      day: 'numeric',
    })
  }
  return _label
}

export function TrendLineChart({
  data,
  label,
  unit,
  color,
  maColor,
  yDomain = ['dataMin - 5', 'dataMax + 5'] as const,
}: {
  data: TrendDatum[]
  label: string
  unit: string
  color: string
  maColor: string
  yDomain?: readonly [number | string, number | string]
}) {
  const withMa = useMemo(() => withMovingAverage(data), [data])
  return (
    <ResponsiveContainer width="100%" height="100%" className="text-neutral-400 dark:text-neutral-600">
      <ComposedChart data={withMa} margin={{ top: 5, right: 10, left: 0, bottom: 5 }}>
        <XAxis
          dataKey="day"
          tick={{ fontSize: 10 }}
          stroke="currentColor" tickLine={false} axisLine={false}
          interval={data.length > 60 ? Math.floor(data.length / 10) : 'preserveStartEnd'}
        />
        <YAxis
          domain={yDomain as any}
          tick={{ fontSize: 10 }}
          stroke="currentColor" tickLine={false} axisLine={false}
          width={35}
        />
        <Tooltip
          contentStyle={{ fontSize: 12 }}
          formatter={(value: number, name: string) => [`${Math.round(value)} ${unit}`, name]}
          labelFormatter={defaultTooltipLabel}
        />
        <Line type="monotone" dataKey="value" name={label} stroke={color} strokeWidth={2} dot={false} />
        <Line type="monotone" dataKey="valueMa" name="7-day avg" stroke={maColor} strokeWidth={2} dot={false} />
      </ComposedChart>
    </ResponsiveContainer>
  )
}
