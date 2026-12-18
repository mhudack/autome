import { useEffect, useState, type RefObject } from 'react'

/**
 * Measure a chart container's CSS pixel width via ResizeObserver so native SVG
 * charts draw at exact 1:1 pixel fidelity (no shrunk or stretched axis fonts
 * on 375px phones vs. 1440px desktops).
 */
export function useMeasuredWidth(ref: RefObject<HTMLDivElement | null>, fallback = 720): number {
  const [width, setWidth] = useState<number>(fallback)
  useEffect(() => {
    const el = ref.current
    if (!el) return
    const update = () => {
      const w = Math.round(el.getBoundingClientRect().width)
      if (w >= 160) setWidth(w)
    }
    update()
    if (typeof ResizeObserver === 'undefined') return
    const ro = new ResizeObserver(update)
    ro.observe(el)
    return () => ro.disconnect()
  }, [ref])
  return width
}

/**
 * Pick 3–5 evenly spaced tick indices along a date array so the first and last
 * dates always sit cleanly at the edges without colliding on mobile widths.
 */
export function dateTickIndices(count: number, width: number): number[] {
  if (count <= 0) return []
  if (count === 1) return [0]
  const maxTicks = width < 420 ? 3 : width < 640 ? 4 : 5
  const ticks = Math.min(maxTicks, count)
  if (ticks <= 2) return [0, count - 1]
  const out: number[] = []
  for (let i = 0; i < ticks; i++) {
    const idx = Math.round((i * (count - 1)) / (ticks - 1))
    if (out[out.length - 1] !== idx) out.push(idx)
  }
  return out
}

/** Convert pointer clientX over an SVG into the nearest day index [0, count - 1]. */
export function scrubDayIndex(
  clientX: number,
  rect: DOMRect,
  padL: number,
  padR: number,
  width: number,
  count: number,
  barMode = false,
): number | null {
  if (count <= 0 || rect.width <= 0 || width <= 0) return null
  const x = ((clientX - rect.left) / rect.width) * width
  const plotW = Math.max(1, width - padL - padR)
  const rel = Math.max(0, Math.min(1, (x - padL) / plotW))
  if (barMode) {
    return Math.min(count - 1, Math.max(0, Math.floor(rel * count)))
  }
  if (count === 1) return 0
  return Math.round(rel * (count - 1))
}

/** Build an SVG path connecting non-null points (skipping gaps smoothly). */
export function buildLinePath(
  values: (number | null | undefined)[],
  toX: (i: number) => number,
  toY: (v: number) => number,
): string {
  const parts: string[] = []
  let started = false
  for (let i = 0; i < values.length; i++) {
    const v = values[i]
    if (v == null || !Number.isFinite(v)) continue
    const x = toX(i)
    const y = toY(v)
    if (!Number.isFinite(x) || !Number.isFinite(y)) continue
    parts.push(`${started ? 'L' : 'M'}${x.toFixed(1)},${y.toFixed(1)}`)
    started = true
  }
  return parts.join(' ')
}

/**
 * Date-aware exponential moving average (half-life in days, default 5d to
 * match bodyTrend.ts). Returns null before the first reading and stays finite
 * across sparse gaps.
 */
export function ewmaSeries(
  values: (number | null | undefined)[],
  halfLifeDays = 5,
): (number | null)[] {
  const out: (number | null)[] = new Array(values.length).fill(null)
  let prev: number | null = null
  let prevIdx = -1
  for (let i = 0; i < values.length; i++) {
    const v = values[i]
    if (v == null || !Number.isFinite(v)) continue
    if (prev == null) {
      prev = v
    } else {
      const dt = Math.max(1, i - prevIdx)
      const alpha = 1 - Math.pow(0.5, dt / halfLifeDays)
      prev = prev + alpha * (v - prev)
    }
    prevIdx = i
    out[i] = Math.round(prev * 100) / 100
  }
  return out
}
