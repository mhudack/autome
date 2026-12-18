import type { ReactNode } from 'react'
import { XAxis } from 'recharts'
import { Link } from 'react-router-dom'
import {
  ALERT,
  BAD,
  GOOD,
  MACRO_COLORS,
  MUTED,
  OK,
  PALETTE,
  RANGE_RULE,
  REFERENCE,
  SCORE_COLORS,
  fitScoreDomain,
  fmtDay,
  fullDay,
  goalTone,
  median,
  movingAverage,
  weekOf,
} from './colors'
import { usePanelChrome } from './panelChrome'

export {
  ALERT,
  BAD,
  GOOD,
  MACRO_COLORS,
  MUTED,
  OK,
  PALETTE,
  RANGE_RULE,
  REFERENCE,
  SCORE_COLORS,
  fitScoreDomain,
  fmtDay,
  fullDay,
  goalTone,
  median,
  movingAverage,
  usePanelChrome,
  weekOf,
}

/** The shared date axis. `height` overrides Recharts' 30px reservation, for
 *  a short band whose plot would otherwise lose half its height to it. */
export function panelAxis(axisStroke: string, height?: number) {
  return (
    <XAxis
      dataKey="date"
      height={height}
      tick={{ fontSize: 10 }}
      stroke={axisStroke}
      tickLine={false}
      axisLine={false}
      tickFormatter={fmtDay}
      interval="preserveStartEnd"
      minTickGap={24}
    />
  )
}

export { longTicks, longTickLabel, EDGE_PX, edgeAwareAnchor } from './dateTicks'
import { longTicks, longTickLabel, edgeAwareAnchor } from './dateTicks'

type EdgeTickProps = { x?: number; y?: number; payload?: { value: string }; index?: number; fill?: string }

function EdgeTick(props: EdgeTickProps & { formatter: (v: string, i: number) => string }) {
  const { x = 0, y = 0, payload, index = 0, fill, formatter } = props
  return (
    <text x={x} y={y} dy="0.71em" fontSize={10} fill={fill ?? 'currentColor'} textAnchor={edgeAwareAnchor(x)}>
      {formatter(payload?.value ?? '', index)}
    </text>
  )
}

/** `panelAxis` for a long range: the shared chrome, with `longTicks`. */
export function longAxis(axisStroke: string, dates: string[], dataKey = 'date', max = 5) {
  const { ticks, years } = longTicks(dates, max)
  return (
    <XAxis
      dataKey={dataKey}
      tick={(p: EdgeTickProps) => (
        <EdgeTick {...p} fill={axisStroke} formatter={(v, i) => longTickLabel(v, i, years)} />
      )}
      stroke={axisStroke}
      tickLine={false}
      axisLine={false}
      ticks={ticks}
      interval={0}
    />
  )
}

/** One labelled band: small-caps title left, legend/meta right, chart below. */
export function Band({
  title,
  meta,
  height = 'h-28',
  to,
  children,
}: {
  title: string
  meta?: ReactNode
  height?: string
  /** Makes the title a link to this route (a real anchor: keyboard and screen reader). */
  to?: string
  children: ReactNode
}) {
  return (
    <div className="pt-4 first:pt-0">
      {/* A band with no title is a bare row — used where the parent section
          header already says what it is, and a subhead would just repeat it. */}
      {(title || meta) && (
      <div className="mb-1 flex items-baseline justify-between gap-3 flex-wrap">
        {to ? (
          <Link
            to={to}
            className="text-[11px] font-semibold uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400 hover:text-neutral-900 dark:hover:text-neutral-100 hover:underline focus-visible:underline active:opacity-60 py-1.5 -my-1.5"
          >
            {title}
          </Link>
        ) : (
          <span className="text-[11px] font-semibold uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
            {title}
          </span>
        )}
        {meta && (
          <span className="text-[10px] sm:text-xs text-neutral-400 dark:text-neutral-500 text-left sm:text-right">
            {meta}
          </span>
        )}
      </div>
      )}
      <div className={height}>{children}</div>
    </div>
  )
}

export function Swatch({ color, label }: { color: string; label: string }) {
  return (
    <span className="inline-flex items-center gap-1">
      <span className="inline-block h-2 w-2 rounded-full" style={{ backgroundColor: color }} />
      {label}
    </span>
  )
}

/** Tooltip shell — `rows` renders the body from the hovered datum. The
 *  heading is the day; `heading` replaces it (`weekOf` for weekly bars). */
export function PanelTooltip({ active, payload, rows, heading }: any) {
  if (!active || !payload?.length) return null
  const d = payload[0]?.payload
  if (!d) return null
  return (
    <div className="rounded-xl border border-neutral-200 bg-white px-3 py-2 text-xs dark:border-neutral-800 dark:bg-black">
      <div className="mb-1 font-semibold text-neutral-900 dark:text-white">{(heading ?? fullDay)(d.date)}</div>
      {rows(d)}
    </div>
  )
}
