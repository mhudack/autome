/**
 * The lab chart's axes, kept apart from LabTrendChart so they can be run
 * under node without React or recharts (frontend/test_lab_axis.py).
 */

/** "Nov ’25". A lab draw is a month on a multi-year axis, and "Nov 25" read
 *  as the 25th of November. */
export function monthYear(iso: string): string {
  const m = /^(\d{4})-(\d{2})/.exec(iso)
  if (!m) return iso
  const month = new Date(Date.UTC(Number(m[1]), Number(m[2]) - 1, 1))
    .toLocaleDateString('en-US', { month: 'short', timeZone: 'UTC' })
  return `${month} ’${m[1].slice(2)}`
}

/** A round step near `span / (count - 1)`: 1, 2, 2.5 or 5 times a power of 10. */
function niceStep(span: number, count: number): number {
  const raw = span / Math.max(1, count - 1)
  const mag = Math.pow(10, Math.floor(Math.log10(raw)))
  const f = raw / mag
  const unit = f <= 1 ? 1 : f <= 2 ? 2 : f <= 2.5 ? 2.5 : f <= 5 ? 5 : 10
  return unit * mag
}

/** Trim the float noise a step multiplication leaves (0.30000000000000004). */
function clean(v: number): number {
  return Number(v.toPrecision(12))
}

export interface LabAxis {
  domain: [number, number]
  ticks: number[]
}

/**
 * A y axis fitted to the values and the range's rules, on evenly spaced round
 * ticks. Recharts' own ticks divide whatever domain it is given into equal
 * parts, so a domain of [0, 7] came out 0, 1.75, 3.5, 5.25, 7.
 *
 * A tick within a few percent of a drawn rule is dropped: the rule is
 * labelled with its value, and a tick beside it is the same number twice,
 * close enough to collide.
 */
export function labAxis(values: number[], rules: number[], target = 4): LabAxis {
  const all = [...values, ...rules].filter(Number.isFinite)
  if (!all.length) return { domain: [0, 1], ticks: [0, 1] }
  let lo = Math.min(...all)
  let hi = Math.max(...all)
  const pad = (hi - lo) * 0.05 || Math.abs(hi) * 0.1 || 1
  lo -= pad
  hi += pad
  // A concentration can't be negative, so padding never takes the axis there.
  if (all.every((v) => v >= 0)) lo = Math.max(0, lo)

  const step = niceStep(hi - lo, target)
  const min = clean(Math.floor(lo / step) * step)
  const max = clean(Math.ceil(hi / step) * step)
  const near = (max - min) * 0.05
  const ticks: number[] = []
  const n = Math.round((max - min) / step)
  for (let i = 0; i <= n; i++) {
    const v = clean(min + i * step)
    if (!rules.some((r) => Math.abs(r - v) < near)) ticks.push(v)
  }
  return { domain: [min, max], ticks }
}

export type RuleLabelPosition = 'insideTopLeft' | 'insideBottomLeft' | 'insideTopRight' | 'insideBottomRight'

/**
 * Where each range rule's label goes. Vertically, on the side of its rule
 * with more room, so a rule near the floor doesn't push its label down into
 * the month ticks ("insideTop" draws the text under the line). Horizontally,
 * the floor's label at the left and the ceiling's at the right: two rules in
 * the same half of the plot put both labels on the same side of their
 * lines, and at the same end they could land on each other.
 */
export function ruleLabelPositions(
  domain: [number, number],
  low: number | null,
  high: number | null,
): { low?: RuleLabelPosition; high?: RuleLabelPosition } {
  const mid = (domain[0] + domain[1]) / 2
  const side = (y: number) => (y > mid ? 'insideTop' : 'insideBottom')
  const out: { low?: RuleLabelPosition; high?: RuleLabelPosition } = {}
  if (low != null) out.low = `${side(low)}Left`
  if (high != null) out.high = `${side(high)}${low != null ? 'Right' : 'Left'}`
  return out
}
