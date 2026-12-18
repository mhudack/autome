import { useTides, type Tide, type TideCurvePoint } from '../hooks/useTides'
import { SCORE_COLORS } from './charts/colors'
import { usePanelChrome } from './charts/panelChrome'

/** Today's highs and lows, written onto the curve where they happen.
 *
 * Times are the station's own local time — a tide is a fact about a
 * shoreline, not about where the reader is standing — so they are printed as
 * given rather than converted into the browser's zone.
 */

/** "5:53 AM" from a station-local "YYYY-MM-DD HH:MM". */
function clockLabel(iso: string): string {
  // Parsing this into a Date would reinterpret it in the browser's zone,
  // which is the one thing not to do.
  const hhmm = iso.split(' ')[1] ?? iso
  const [h, m] = hhmm.split(':').map(Number)
  if (Number.isNaN(h) || Number.isNaN(m)) return hhmm
  const meridiem = h >= 12 ? 'PM' : 'AM'
  const hour = h % 12 === 0 ? 12 : h % 12
  return `${hour}:${String(m).padStart(2, '0')} ${meridiem}`
}

/** Where in the day a station-local timestamp falls, 0–1. */
function fracOfDay(iso: string): number | null {
  const hhmm = iso.split(' ')[1] ?? iso
  const [h, m] = hhmm.split(':').map(Number)
  if (Number.isNaN(h) || Number.isNaN(m)) return null
  return (h * 60 + m) / (24 * 60)
}

/** Centred on its own mark, except at the ends of the day — a 00:14 low
 *  centred on its line hangs off the left edge of the card. The two lines of
 *  a label are different lengths, so the text has to align the same way the
 *  block is shifted or the short line floats away from its own mark. */
function labelPlacement(frac: number): { transform: string; align: string } {
  if (frac <= 0.1) return { transform: 'translateX(0)', align: 'text-left' }
  if (frac >= 0.9) return { transform: 'translateX(-100%)', align: 'text-right' }
  return { transform: 'translateX(-50%)', align: 'text-center' }
}

/** The day's shape, each extreme marked where it falls and named there.
 *
 * Hand-drawn SVG rather than a chart library: it is 24 points and a few
 * lines, and every charting default (axes, gridlines, tooltips) would be
 * something to switch off. */
function TideCurve({ curve: rawCurve, tides: rawTides }: { curve: TideCurvePoint[]; tides: Tide[] }) {
  const chrome = usePanelChrome()
  // A row without a usable height is dropped, not drawn. When the API moved
  // from `feet` to `height`/`unit`, one missing field took the whole
  // dashboard down.
  const curve = rawCurve.filter((c) => Number.isFinite(c.height))
  const tides = rawTides.filter((t) => Number.isFinite(t.height))
  if (curve.length < 2) return null

  const W = 600
  // Lower than it was: the tide is context on a dashboard, not the subject of
  // the page, and at 96 it competed with the modules under it.
  const H = 64

  // Scaled across the curve AND the extremes. The true high is higher than
  // any hourly sample of it, so scaling to the curve alone would put its mark
  // above the top of the box.
  const heights = [...curve.map((c) => c.height), ...tides.map((t) => t.height)]
  const lo = Math.min(...heights)
  const hi = Math.max(...heights)
  const span = hi - lo || 1
  const x = (i: number) => (i / (curve.length - 1)) * W
  const y = (f: number) => H - ((f - lo) / span) * (H - 10) - 5

  const line = curve
    .map((c, i) => `${i === 0 ? 'M' : 'L'}${x(i).toFixed(1)},${y(c.height).toFixed(1)}`)
    .join(' ')

  const marks = tides
    .map((tide) => ({ tide, frac: fracOfDay(tide.time) }))
    .filter((m): m is { tide: Tide; frac: number } => m.frac !== null)

  // Now, as a fraction of the day. The curve is station-local and so is the
  // clock we compare it against; on a day where those differ the mark is
  // approximate, which is honest enough for "where in the tide are we".
  const now = new Date()
  const nowFrac = (now.getHours() * 60 + now.getMinutes()) / (24 * 60)

  // The same blue the sleep score uses. Imported rather than restated as a
  // hex — THEME.md's rule, because a copy in a page is how the palette drifts.
  const blue = SCORE_COLORS.sleep

  return (
    // The bands above and below hold the annotations. Highs are named above
    // the curve and lows below, which is also what keeps them legible: tides
    // alternate, so no two consecutive labels compete for the same row.
    <div className="relative pt-7 pb-7">
      <svg viewBox={`0 0 ${W} ${H}`} className="w-full h-16" preserveAspectRatio="none">
        {/* Leader lines only — no dots. preserveAspectRatio="none" stretches
            the box to the card's width, which turns a circle into an ellipse
            but leaves a vertical line vertical. */}
        {marks.map(({ tide, frac }) => (
          <line
            key={`rule-${tide.time}`}
            x1={frac * W}
            y1={tide.type === 'high' ? 0 : y(tide.height)}
            x2={frac * W}
            y2={tide.type === 'high' ? y(tide.height) : H}
            className="stroke-neutral-400 dark:stroke-neutral-500"
            strokeWidth={1.5}
            vectorEffect="non-scaling-stroke"
          />
        ))}
        <path d={line} stroke={blue} strokeWidth={2} fill="none" vectorEffect="non-scaling-stroke" />
        {/* Now, drawn last so it reads over the curve rather than under it.
            `rangeRule` is the theme's green pair — a single hex bright enough
            for black washes out on paper. */}
        <line
          x1={nowFrac * W}
          y1={0}
          x2={nowFrac * W}
          y2={H}
          stroke={chrome.rangeRule}
          strokeWidth={1.5}
          vectorEffect="non-scaling-stroke"
        />
      </svg>

      {/* Two lines, not one. On a phone the plot is about 280px, and four
          single-line labels overlap somewhere in the tide cycle at any font
          size worth reading — the height and the clock on separate lines is
          half the width, which clears at 10px with the card's own edges as
          the binding constraint rather than the neighbouring label. */}
      {marks.map(({ tide, frac }) => {
        const { transform, align } = labelPlacement(frac)
        return (
          <span
            key={`label-${tide.time}`}
            className={
              'absolute flex flex-col text-[10px] leading-tight tabular-nums ' +
              'whitespace-nowrap text-neutral-500 dark:text-neutral-400 ' +
              align + ' ' + (tide.type === 'high' ? 'top-0' : 'bottom-0')
            }
            style={{ left: `${frac * 100}%`, transform }}
          >
            <span>
              {tide.height.toFixed(1)}
              {tide.unit}
            </span>
            <span>{clockLabel(tide.time)}</span>
          </span>
        )
      })}
    </div>
  )
}

export function TidesModule() {
  const { data, isLoading } = useTides()

  if (isLoading || !data?.enabled || !data.station_id) return null

  return (
    <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-5 sm:p-6">
      <div className="flex items-baseline justify-between gap-3 mb-4">
        <h2 className="text-xs uppercase tracking-[0.18em] font-semibold text-neutral-900 dark:text-white">
          Tides
        </h2>
        <span className="text-[10px] uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500">
          {data.station_name}
        </span>
      </div>

      {data.curve && data.curve.length > 1 && (
        <TideCurve curve={data.curve} tides={data.tides} />
      )}

      {data.tides.length === 0 && (
        <p className="text-sm text-neutral-500 dark:text-neutral-400">
          No predictions for this station today.
        </p>
      )}
    </div>
  )
}
