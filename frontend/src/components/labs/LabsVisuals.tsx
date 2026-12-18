import { formatResultValue } from '../../hooks/useBloodTests'
import { formatRange } from '../charts/labRange'
import { monthYear } from '../charts/labAxis'
import { formatDay } from '../../lib/datetime'
import { isPointOutOfRange, type EnrichedBiomarker } from '../../lib/labsBrief'

/**
 * Feather-light monochrome inline sparkline over a borderless reference-range
 * tint (multi-point), or a matching hairline range track + dot (single-point).
 * Zero box borders, zero extra colors — muted red ONLY on active out-of-range flags.
 */
export function InlineRangeSpark({
  item,
  width = 88,
  height = 22,
  responsive = false,
}: {
  item: EnrichedBiomarker
  width?: number
  height?: number
  responsive?: boolean
}) {
  const pts = item.trend.data_points.filter((p) => p.value != null && Number.isFinite(p.value))
  const latestVal = item.latest.value
  const dotCls = item.isActiveFlag
    ? 'fill-red-600 dark:fill-red-400'
    : 'fill-neutral-700 dark:fill-neutral-300'

  if (latestVal == null || !Number.isFinite(latestVal)) return null

  const svgClass = responsive ? 'w-full h-auto block' : 'block shrink-0'

  if (pts.length < 2) {
    const vals = [latestVal]
    if (item.range.low != null && Number.isFinite(item.range.low)) vals.push(item.range.low)
    if (item.range.high != null && Number.isFinite(item.range.high)) vals.push(item.range.high)
    const lo0 = Math.min(...vals)
    const hi0 = Math.max(...vals)
    const span = hi0 - lo0 || Math.abs(latestVal) * 0.5 || 1
    const minX = lo0 >= 0 ? Math.max(0, lo0 - span * 0.25) : lo0 - span * 0.25
    const maxX = hi0 + span * 0.25
    const toX = (v: number) => 4 + ((v - minX) / (maxX - minX || 1)) * (width - 8)

    const cL = item.range.low != null ? toX(item.range.low) : 4
    const cR = item.range.high != null ? toX(item.range.high) : width - 4
    const cx = toX(latestVal)
    const cy = height / 2

    return (
      <svg
        width={responsive ? undefined : width}
        height={responsive ? undefined : height}
        viewBox={`0 0 ${width} ${height}`}
        aria-hidden="true"
        className={svgClass}
      >
        <line
          x1={4}
          x2={width - 4}
          y1={cy}
          y2={cy}
          className="stroke-neutral-200 dark:stroke-neutral-800"
          strokeWidth={1}
          strokeLinecap="round"
        />
        {(item.range.low != null || item.range.high != null) && (
          <rect
            x={cL}
            y={cy - 3}
            width={Math.max(4, cR - cL)}
            height={6}
            rx={3}
            className="fill-neutral-900/[0.05] dark:fill-neutral-50/[0.08]"
          />
        )}
        <circle cx={cx} cy={cy} r={2.3} className={dotCls} />
      </svg>
    )
  }

  const vals = pts.map((p) => p.value as number)
  const bounds = [...vals]
  if (item.range.low != null && Number.isFinite(item.range.low)) bounds.push(item.range.low)
  if (item.range.high != null && Number.isFinite(item.range.high)) bounds.push(item.range.high)
  const rawMin = Math.min(...bounds)
  const rawMax = Math.max(...bounds)
  const pad = (rawMax - rawMin) * 0.2 || Math.abs(rawMax) * 0.15 || 1
  const yMin = rawMin >= 0 ? Math.max(0, rawMin - pad) : rawMin - pad
  const yMax = rawMax + pad

  const padX = 4
  const padY = 3.5
  const toX = (i: number) => padX + (i / (pts.length - 1)) * (width - padX * 2)
  const toY = (v: number) => padY + ((yMax - v) / (yMax - yMin || 1)) * (height - padY * 2)

  const corrTop = toY(item.range.high != null ? Math.min(yMax, item.range.high) : yMax)
  const corrBot = toY(item.range.low != null ? Math.max(yMin, item.range.low) : yMin)
  const corrH = Math.max(2, corrBot - corrTop)

  const coords = pts.map((p, i) => ({ x: toX(i), y: toY(p.value as number) }))
  const pathD = coords.map((c, i) => `${i === 0 ? 'M' : 'L'}${c.x.toFixed(1)},${c.y.toFixed(1)}`).join(' ')
  const last = coords[coords.length - 1]
  const hasRange = item.range.low != null || item.range.high != null

  return (
    <svg
      width={responsive ? undefined : width}
      height={responsive ? undefined : height}
      viewBox={`0 0 ${width} ${height}`}
      aria-hidden="true"
      className={svgClass}
    >
      {hasRange && (
        <rect
          x={2}
          y={corrTop}
          width={width - 4}
          height={corrH}
          rx={2}
          className="fill-neutral-900/[0.045] dark:fill-neutral-50/[0.06]"
        />
      )}
      <path
        d={pathD}
        fill="none"
        className="stroke-neutral-500 dark:stroke-neutral-400"
        strokeWidth={1.1}
        strokeLinecap="round"
        strokeLinejoin="round"
      />
      <circle cx={last.x} cy={last.y} r={2.1} className={dotCls} />
    </svg>
  )
}

/**
 * Calm monochrome SVG trend graph used inside the detail drawer and in the
 * 2-column Charts grid. Subtle neutral reference corridor + dashed min/max
 * bounds + collision-free endpoint labels + red dot only on active flags.
 */
export function CalmTrendChart({
  item,
  compact = false,
}: {
  item: EnrichedBiomarker
  compact?: boolean
}) {
  const pts = item.trend.data_points.filter((p) => p.value != null && Number.isFinite(p.value))
  const refLabel = formatRange(item.range.low, item.range.high, item.range.comparator)

  if (pts.length < 2) {
    const only = pts[0] ?? item.latest
    const onlyRef = formatRange(only.range_low, only.range_high, only.range_comparator)
    const displayRef = onlyRef !== '—' ? onlyRef : refLabel
    return (
      <div
        className={`rounded-xl border border-neutral-200/70 dark:border-neutral-800/80 bg-neutral-100/50 dark:bg-neutral-950 ${
          compact ? 'px-3 py-2.5' : 'px-4 py-3.5 mt-5'
        }`}
      >
        <div className="flex items-center justify-between gap-3 text-[11px] text-neutral-500 dark:text-neutral-400 mb-2">
          <span>
            Single reading · {formatDay(only.date, { month: 'short', day: 'numeric', year: 'numeric' })}
          </span>
          {displayRef !== '—' && (
            <span>
              Ref {displayRef}
              {item.unitDisplay ? ` ${item.unitDisplay}` : ''}
            </span>
          )}
        </div>
        <InlineRangeSpark item={item} width={compact ? 260 : 420} height={22} responsive />
      </div>
    )
  }

  const W = compact ? 380 : 520
  const H = compact ? 120 : 168
  const mL = compact ? 36 : 44
  const mR = 14
  const mT = compact ? 18 : 22
  const mB = compact ? 22 : 28
  const plotW = W - mL - mR
  const plotH = H - mT - mB
  const padX = compact ? 18 : 24

  const vals = pts.map((p) => p.value as number)
  const bounds = [...vals]
  if (item.range.low != null && Number.isFinite(item.range.low)) bounds.push(item.range.low)
  if (item.range.high != null && Number.isFinite(item.range.high)) bounds.push(item.range.high)
  const rawMin = Math.min(...bounds)
  const rawMax = Math.max(...bounds)
  const pad = (rawMax - rawMin) * 0.22 || Math.abs(rawMax) * 0.2 || 1
  const yMin = rawMin >= 0 ? Math.max(0, rawMin - pad) : rawMin - pad
  const yMax = rawMax + pad

  const toX = (i: number) => mL + padX + (i / (pts.length - 1)) * (plotW - padX * 2)
  const toY = (v: number) => mT + ((yMax - v) / (yMax - yMin || 1)) * plotH

  const corrTop = toY(item.range.high != null ? Math.min(yMax, item.range.high) : yMax)
  const corrBot = toY(item.range.low != null ? Math.max(yMin, item.range.low) : yMin)
  const corrH = Math.max(0, corrBot - corrTop)
  const hasRange = item.range.low != null || item.range.high != null

  const coords = pts.map((p, i) => ({
    ...p,
    val: p.value as number,
    x: toX(i),
    y: toY(p.value as number),
  }))
  const pathD = coords.map((c, i) => `${i === 0 ? 'M' : 'L'}${c.x.toFixed(1)},${c.y.toFixed(1)}`).join(' ')

  const first = coords[0]
  const last = coords[coords.length - 1]
  const highNearLast = item.range.high != null && Math.abs(toY(item.range.high) - last.y) < 18
  const highNearFirst = item.range.high != null && Math.abs(toY(item.range.high) - first.y) < 18
  const lowNearLast = item.range.low != null && Math.abs(toY(item.range.low) - last.y) < 18
  const lowNearFirst = item.range.low != null && Math.abs(toY(item.range.low) - first.y) < 18

  const highX = highNearLast && highNearFirst ? mL + plotW / 2 : highNearLast ? mL + 4 : W - mR - 2
  const highAnchor = highNearLast && highNearFirst ? 'middle' : highNearLast ? 'start' : 'end'
  const lowX = lowNearLast && lowNearFirst ? mL + plotW / 2 : lowNearLast ? mL + 4 : W - mR - 2
  const lowAnchor = lowNearLast && lowNearFirst ? 'middle' : lowNearLast ? 'start' : 'end'

  const yTicks = [yMin, yMax]

  return (
    <div
      className={`rounded-xl border border-neutral-200/70 dark:border-neutral-800/80 bg-neutral-100/50 dark:bg-neutral-950 ${
        compact ? 'px-2.5 pt-2.5 pb-1.5' : 'px-4 pt-4 pb-2.5 mt-5'
      }`}
    >
      <svg
        viewBox={`0 0 ${W} ${H}`}
        role="img"
        aria-label={`${item.trend.biomarker_name} trend across ${pts.length} draws`}
        className="w-full h-auto block overflow-visible"
      >
        {hasRange && (
          <rect
            x={mL}
            y={corrTop}
            width={plotW}
            height={corrH}
            rx={3}
            className="fill-neutral-900/[0.045] dark:fill-neutral-50/[0.06]"
          />
        )}

        {yTicks.map((tv, i) => (
          <text
            key={i}
            x={mL - 7}
            y={toY(tv) + 3.5}
            textAnchor="end"
            fontSize={compact ? 9 : 10}
            className="fill-neutral-400 dark:fill-neutral-500"
          >
            {formatResultValue(tv)}
          </text>
        ))}

        {item.range.high != null && (
          <>
            <line
              x1={mL}
              x2={W - mR}
              y1={toY(item.range.high)}
              y2={toY(item.range.high)}
              strokeWidth={1}
              strokeDasharray="3 3"
              className="stroke-neutral-400/70 dark:stroke-neutral-600"
            />
            <text
              x={highX}
              y={toY(item.range.high) + (highNearLast && highNearFirst ? 11 : -4)}
              textAnchor={highAnchor}
              fontSize={9}
              className="fill-neutral-500 dark:fill-neutral-400"
            >
              max {formatResultValue(item.range.high)}
            </text>
          </>
        )}

        {item.range.low != null && (
          <>
            <line
              x1={mL}
              x2={W - mR}
              y1={toY(item.range.low)}
              y2={toY(item.range.low)}
              strokeWidth={1}
              strokeDasharray="3 3"
              className="stroke-neutral-400/70 dark:stroke-neutral-600"
            />
            <text
              x={lowX}
              y={toY(item.range.low) + 11}
              textAnchor={lowAnchor}
              fontSize={9}
              className="fill-neutral-500 dark:fill-neutral-400"
            >
              min {formatResultValue(item.range.low)}
            </text>
          </>
        )}

        <path
          d={pathD}
          fill="none"
          strokeWidth={compact ? 1.6 : 1.8}
          strokeLinecap="round"
          strokeLinejoin="round"
          className="stroke-neutral-900 dark:stroke-neutral-100"
        />

        {coords.map((c, idx) => {
          const isLast = idx === coords.length - 1
          const ownOut = isPointOutOfRange(c).out
          // Evaluate each historical draw against its OWN lab flag & range; never suppress critical flags.
          const ptOut =
            Boolean(c.critical) ||
            (isLast ? item.isActiveFlag : ownOut && (item.priority !== 'explained' || c.flag === 'L' || c.flag === 'A'))
          const showDate = !compact || idx === 0 || isLast || coords.length <= 4
          const showVal = !compact || isLast || idx === 0
          const labelY = c.y < mT + 15 ? c.y + 15 : c.y - 9
          return (
            <g key={`${c.date}-${idx}`}>
              <circle
                cx={c.x}
                cy={c.y}
                r={isLast ? (compact ? 3.5 : 4.2) : compact ? 2.4 : 3}
                strokeWidth={1.3}
                className={`${
                  ptOut
                    ? 'fill-red-600 dark:fill-red-400'
                    : 'fill-neutral-900 dark:fill-neutral-100'
                } stroke-neutral-100 dark:stroke-neutral-950`}
              >
                <title>
                  {formatDay(c.date, { month: 'short', day: 'numeric', year: 'numeric' })}:{' '}
                  {formatResultValue(c.val)}
                  {item.unitDisplay ? ` ${item.unitDisplay}` : ''}
                </title>
              </circle>
              {showVal && (
                <text
                  x={c.x}
                  y={labelY}
                  textAnchor="middle"
                  fontSize={isLast ? (compact ? 10 : 11) : 9.5}
                  fontWeight={isLast ? 600 : 400}
                  className={
                    ptOut
                      ? 'fill-red-600 dark:fill-red-400'
                      : 'fill-neutral-900 dark:fill-neutral-100'
                  }
                >
                  {formatResultValue(c.val)}
                </text>
              )}
              {showDate && (
                <text
                  x={c.x}
                  y={H - 5}
                  textAnchor="middle"
                  fontSize={compact ? 9 : 10}
                  className="fill-neutral-500 dark:fill-neutral-400"
                >
                  {monthYear(c.date)}
                </text>
              )}
            </g>
          )
        })}
      </svg>
    </div>
  )
}
