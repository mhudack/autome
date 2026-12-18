import { formatDay } from '../../lib/datetime'

/**
 * Chart and chrome colors + Recharts-free formatting/math helpers, kept out of
 * panelKit.tsx so non-chart components (MacroBars, CalorieMeter, WorkoutsVisuals,
 * AgentDiary, WikiGraph, etc.) never pull in Recharts (vendor-charts, ~446 kB).
 * panelKit.tsx re-exports all of these.
 */
export const ALERT = '#d71921' // Nothing red — used for chrome-level emphasis

/** The edge of a healthy range: harmonized botanical green pair calibrated for
 *  both light Alabaster panels and pure-black dark panels (THEME.md). */
export const RANGE_RULE = { light: '#2B6B54', dark: '#5FA88A' } as const

export const GOOD = '#3A916E'
export const OK = '#C88A2E'
export const BAD = '#CC5243'

/** Desaturated identity palette for multi-series charts (THEME.md). */
export const PALETTE = ['#7c8cf8', '#4fb3c4', '#d9a441', '#c9789b', '#9b8bc4'] as const

/** The three macros, one colour each, everywhere they appear together. */
export const MACRO_COLORS = { protein: PALETTE[0], carbs: PALETTE[2], fat: PALETTE[1] } as const

/** One metric, one colour, everywhere it appears. */
export const SCORE_COLORS = {
  sleep: PALETTE[0],
  readiness: PALETTE[1],
  activity: PALETTE[2],
} as const

export const MUTED = '#8a8a8e'
export const REFERENCE = '#8a8a8e'

export function goalTone(value: number, goal: number): string {
  const v = Math.round(value)
  if (v >= goal) return GOOD
  return v >= goal * 0.9 ? OK : BAD
}

export function fitScoreDomain(
  rows: any[],
  keys: string[],
  { include = [], minSpan = 0 }: { include?: number[]; minSpan?: number } = {},
): [number, number] {
  const vals = rows
    .flatMap((r) => keys.map((k) => r?.[k]))
    .filter((v): v is number => typeof v === 'number')
  if (!vals.length) return [0, 100]
  vals.push(...include)
  let lo = Math.max(0, Math.floor((Math.min(...vals) - 5) / 5) * 5)
  let hi = Math.min(100, Math.ceil((Math.max(...vals) + 5) / 5) * 5)
  const short = minSpan - (hi - lo)
  if (short > 0) {
    lo = Math.max(0, lo - Math.ceil(short / 10) * 5)
    hi = Math.min(100, lo + Math.max(minSpan, hi - lo))
  }
  return [lo, hi]
}

export function median(values: number[]): number | null {
  if (!values.length) return null
  const s = values.toSorted((a, b) => a - b)
  const mid = Math.floor(s.length / 2)
  return s.length % 2 ? s[mid] : (s[mid - 1] + s[mid]) / 2
}

export function movingAverage<T>(
  rows: T[],
  get: (row: T) => number | null | undefined,
  window = 7,
  minValues = 1,
): (number | null)[] {
  return rows.map((_, i) => {
    const slice = rows.slice(Math.max(0, i - window + 1), i + 1)
    const vals = slice.map(get).filter((v): v is number => v != null)
    if (!vals.length || vals.length < minValues) return null
    return Math.round((vals.reduce((a, b) => a + b, 0) / vals.length) * 10) / 10
  })
}

export function fmtDay(v: string): string {
  return formatDay(v, { day: 'numeric', month: 'short' })
}

export function fullDay(v: string): string {
  return formatDay(v, {
    weekday: 'short',
    day: 'numeric',
    month: 'short',
  })
}

/** A weekly bar's tooltip heading: "Week of Oct 6", from its Monday. */
export function weekOf(v: string): string {
  return `Week of ${fmtDay(v)}`
}
