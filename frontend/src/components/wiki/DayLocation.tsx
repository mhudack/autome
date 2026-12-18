import { useDayLocation, type DayVisit } from '../../hooks/useWiki'
import { useUnits } from '../../hooks/useUnits'
import { tempLabel, toTemp } from '../../lib/units'

const DAILY_RE = /^\d{4}-\d{2}-\d{2}$/

// What the viewer's clock reads. Only used to decide whether a visit needs
// its zone spelled out — never to format a time.
const BROWSER_TZ = Intl.DateTimeFormat().resolvedOptions().timeZone

/** Format in `tz`, falling back to UTC rather than to the browser's zone.
 *  A bad zone string throws in Intl, and silently dropping the `timeZone`
 *  option would re-introduce exactly the bug this page exists to avoid:
 *  a New York evening rendered as a London night. */
function inZone(iso: string, tz: string, opts: Intl.DateTimeFormatOptions): string {
  try {
    return new Intl.DateTimeFormat('en-US', { ...opts, timeZone: tz }).format(new Date(iso))
  } catch {
    return new Intl.DateTimeFormat('en-US', { ...opts, timeZone: 'UTC' }).format(new Date(iso))
  }
}

function zoneAbbr(iso: string, tz: string): string {
  try {
    const parts = new Intl.DateTimeFormat('en-US', { timeZone: tz, timeZoneName: 'short' })
      .formatToParts(new Date(iso))
    return parts.find((p) => p.type === 'timeZoneName')?.value ?? ''
  } catch {
    return 'UTC'
  }
}

/** ISO calendar date of an instant, in the visit's own zone. en-CA is used
 *  only because it formats as YYYY-MM-DD, which is what `day` is compared
 *  against — nothing here is ever shown to the reader in a non-US format. */
function localDay(iso: string, tz: string): string {
  try {
    return new Intl.DateTimeFormat('en-CA', { timeZone: tz }).format(new Date(iso))
  } catch {
    return iso.slice(0, 10)
  }
}

/** A visit boundary. Carries the date only when it falls outside the page's
 *  own day — a dwell that ran past midnight reads as an hour on this page
 *  otherwise, and "11:40 PM" for yesterday is a wrong number, not a terse one. */
function boundary(iso: string, tz: string, day: string): string {
  const time = inZone(iso, tz, { hour: 'numeric', minute: '2-digit' })
  if (localDay(iso, tz) === day) return time
  return `${inZone(iso, tz, { month: 'short', day: 'numeric' })}, ${time}`
}

/** The sky in one glyph, beside the words it belongs to. It lived in
 *  WeatherLine, two components away from the "Mainly clear" it illustrates. */
function skyIcon(cloudPct: number | null | undefined, rainMm: number | null | undefined): string {
  if (rainMm != null && rainMm >= 1) return '🌧'
  if (cloudPct == null) return '🌤'
  if (cloudPct >= 75) return '☁️'
  if (cloudPct >= 30) return '⛅'
  return '☀️'
}

function visitLabel(v: DayVisit): string {
  // No reverse geocode yet: the coordinate is what is actually known, and a
  // visit line with a time and no place is not worth a row.
  return v.place ?? `${v.lat.toFixed(3)}, ${v.lon.toFixed(3)}`
}

/** Location and weather for a daily note: where the day was spent, the
 *  forecast that went with it, and each dwell with its times in the zone the
 *  dwell happened in.
 *
 *  Renders nothing until the phone has really reported for this day —
 *  `has_fixes` false leaves the legacy `daily_locations` label on the
 *  WeatherLine as the display path. Deleting that fallback is the cutover. */
export function DayLocation({ title }: { title: string }) {
  const enabled = DAILY_RE.test(title)
  const { data } = useDayLocation(enabled ? title : undefined)
  const tu = useUnits().temperature

  if (!enabled || !data || !data.has_fixes) return null

  const w = data.weather
  // The person's temperature unit (HUD-425). Both scales are stored; the
  // other one is converted only when the chosen one is missing.
  const pickTemp = (c: number | null | undefined, f: number | null | undefined): number | null => {
    if (tu === 'f') return f ?? (c != null ? toTemp(c, 'f') : null)
    return c ?? (f != null ? (f - 32) / 1.8 : null)
  }
  const high = pickTemp(w?.temp_max_c, w?.temp_max_f)
  const low = pickTemp(w?.temp_min_c, w?.temp_min_f)
  const temps =
    high != null || low != null
      ? `${high != null ? Math.round(high) : '—'}°/${low != null ? Math.round(low) : '—'}${tempLabel(tu)}`
      : null

  const hasHeader = !!(data.place || w?.conditions || temps)
  if (!hasHeader && data.visits.length === 0) return null

  return (
    <div className="mt-1">
      {hasHeader && (
        <div className="flex items-baseline gap-x-3 gap-y-1 flex-wrap text-[10px] leading-none">
          {data.place && (
            <span className="text-[11px] text-neutral-700 dark:text-neutral-300">{data.place}</span>
          )}
          {w?.conditions && (
            <span className="text-neutral-500 dark:text-neutral-400 inline-flex items-baseline gap-1">
              <span className="font-emoji leading-none">{skyIcon(w.cloud_cover_pct, w.precipitation_mm)}</span>
              {w.conditions}
            </span>
          )}
          {temps && (
            <span className="tabular-nums text-neutral-700 dark:text-neutral-300">{temps}</span>
          )}
        </div>
      )}

      {data.visits.length > 0 && (
        <ul className="mt-1.5 space-y-1 text-[10px] leading-none">
          {data.visits.map((v) => {
            const abbr = v.tz === BROWSER_TZ ? '' : zoneAbbr(v.arrival_utc, v.tz)
            const from = boundary(v.arrival_utc, v.tz, data.day)
            const to = v.departure_utc ? boundary(v.departure_utc, v.tz, data.day) : ''
            return (
              <li key={`${v.arrival_utc}-${v.lat}-${v.lon}`} className="flex items-baseline gap-2">
                {/* A dwell with no departure yet is still open, and the
                    trailing dash is what says so. */}
                <span className="tabular-nums whitespace-nowrap text-neutral-400 dark:text-neutral-600">
                  {to ? `${from} – ${to}` : `${from} –`}
                  {abbr && <span className="ml-1">{abbr}</span>}
                </span>
                <span className="min-w-0 truncate text-neutral-700 dark:text-neutral-300">
                  {visitLabel(v)}
                </span>
              </li>
            )
          })}
        </ul>
      )}
    </div>
  )
}
