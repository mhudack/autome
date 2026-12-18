// Zone-aware time formatting for workouts.
//
// The API sends manual-workout timestamps as absolute instants (ISO-8601
// UTC) alongside the IANA zone the session was performed in. Rendering the
// instant in the *device's* zone is wrong the moment you travel: a 07:00
// session in New York would read as 12:00 once you land back in London. So
// format in the workout's own zone, and flag it when that differs from
// where the reader is now.

export const DEFAULT_TZ = 'Europe/London'

/** The IANA zone this device is in right now, e.g. "America/New_York". */
export function deviceTimeZone(): string {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || DEFAULT_TZ
  } catch {
    return DEFAULT_TZ
  }
}

function parse(iso: string | null | undefined): Date | null {
  if (!iso) return null
  const d = new Date(iso)
  return isNaN(d.getTime()) ? null : d
}

/** Time of day where the workout happened, e.g. "06:30". */
export function formatTimeInZone(iso: string | null | undefined, tz?: string | null): string {
  const d = parse(iso)
  if (!d) return '--'
  return d.toLocaleTimeString('en-US', {
    hour: '2-digit',
    minute: '2-digit',
    timeZone: tz || DEFAULT_TZ,
  })
}

/** Calendar date where the workout happened, e.g. "30 Jul 2026". */
export function formatDateInZone(iso: string | null | undefined, tz?: string | null): string {
  const d = parse(iso)
  if (!d) return '--'
  return d.toLocaleDateString('en-US', {
    weekday: 'short',
    day: 'numeric',
    month: 'short',
    year: 'numeric',
    timeZone: tz || DEFAULT_TZ,
  })
}

/** Short zone label for a badge, e.g. "EDT" — only worth showing when the
 * workout's zone isn't the one the reader is currently in. */
export function zoneAbbreviation(iso: string | null | undefined, tz: string | null | undefined): string {
  const zone = tz || DEFAULT_TZ
  const d = parse(iso) || new Date()
  try {
    const parts = new Intl.DateTimeFormat('en-US', {
      timeZone: zone,
      timeZoneName: 'short',
    }).formatToParts(d)
    return parts.find((p) => p.type === 'timeZoneName')?.value || zone
  } catch {
    return zone
  }
}

/** True when this workout was performed somewhere other than where the
 * reader is now — the cue for showing a zone badge next to its time. */
export function isForeignZone(tz: string | null | undefined): boolean {
  if (!tz) return false
  return tz !== deviceTimeZone()
}

/** The offset of `tz` from UTC at `instant`, in milliseconds. */
function zoneOffsetMs(instant: number, tz: string): number {
  const parts = new Intl.DateTimeFormat('en-US', {
    timeZone: tz,
    hour12: false,
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
  }).formatToParts(new Date(instant))
  const get = (t: string) => Number(parts.find((p) => p.type === t)?.value)
  // Intl renders midnight as hour 24 in some engines; normalise it.
  const asUTC = Date.UTC(get('year'), get('month') - 1, get('day'), get('hour') % 24, get('minute'), get('second'))
  return asUTC - instant
}

/** An instant, rendered as the "YYYY-MM-DDTHH:MM" an
 * <input type="datetime-local"> expects — in the workout's zone, so the
 * field shows the time the session was actually performed at. */
export function toDatetimeLocalInZone(iso: string | null | undefined, tz?: string | null): string {
  const d = parse(iso)
  if (!d) return ''
  const zone = tz || DEFAULT_TZ
  const shifted = new Date(d.getTime() + zoneOffsetMs(d.getTime(), zone))
  return shifted.toISOString().slice(0, 16)
}

/** The inverse: a wall-clock "YYYY-MM-DDTHH:MM" typed into a datetime-local
 * field, read in `tz`, as an absolute ISO instant.
 *
 * We can't ask the engine to build a Date in an arbitrary zone, so guess UTC
 * and correct by the zone's offset. Twice, because the offset itself depends
 * on the instant — one pass lands in the right day, the second settles the
 * DST boundary cases. */
export function fromDatetimeLocalInZone(local: string, tz?: string | null): string | null {
  const m = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})/.exec(local)
  if (!m) return null
  const zone = tz || DEFAULT_TZ
  const wall = Date.UTC(+m[1], +m[2] - 1, +m[3], +m[4], +m[5])
  let ts = wall
  for (let i = 0; i < 2; i++) ts = wall - zoneOffsetMs(ts, zone)
  const d = new Date(ts)
  return isNaN(d.getTime()) ? null : d.toISOString()
}

// ─── Calendar days ────────────────────────────────────────────────────────
//
// Everything above deals in INSTANTS: a moment that happened, which needs a
// zone to be read in. A calendar day is a different thing. "2026-08-24" is not
// a moment — it has no zone, and asking what zone it is in is a category
// error.
//
// JavaScript disagrees. `new Date("2026-08-24")` is defined to parse as UTC
// midnight, so anywhere west of Greenwich it renders as the day BEFORE:
//
//     new Date('2026-08-24').toLocaleDateString()  // "Sun, Aug 23" in EDT
//
// That is how a Monday's workouts came to be filed under Sunday, and why a
// day of walking looked missing — it was there, on the wrong date, four rows
// further down than anyone would look.
//
// It is the mirror of the `toISOString().split('T')[0]` bug: that one formats
// local → UTC, this one parses UTC → local. Same seam, opposite directions,
// and both silently correct in London.

/** A day string or instant as a Date, without the UTC-midnight trap.
 *
 *  A bare `YYYY-MM-DD` is built as LOCAL midnight, because a calendar day
 *  belongs to whoever is reading it. Anything else — a full ISO timestamp —
 *  is a real instant and parses normally.
 */
export function parseDay(value: string | Date): Date {
  if (value instanceof Date) return value
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(value.trim())
  if (m) return new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3]))
  return new Date(value)
}

/** Format a calendar day, or the day part of an instant.
 *
 *  Use this instead of `new Date(x).toLocaleDateString(...)`, which is wrong
 *  for every day-shaped string and right only by accident in London.
 *
 *  `tz` is deliberately ignored for a bare day. A calendar day has no zone to
 *  be converted between, and applying one is how "Aug 24" became "Aug 23"
 *  even where a zone was being passed in to be careful.
 */
export function formatDay(
  value: string | Date | null | undefined,
  opts: Intl.DateTimeFormatOptions = { weekday: 'short', day: 'numeric', month: 'short', year: 'numeric' },
  tz?: string | null,
): string {
  if (!value) return '--'
  const bare = typeof value === 'string' && /^\d{4}-\d{2}-\d{2}$/.test(value.trim())
  try {
    return parseDay(value).toLocaleDateString('en-US', {
      ...opts,
      ...(tz && !bare ? { timeZone: tz } : {}),
    })
  } catch {
    return String(value)
  }
}

/** "3h ago" — a timestamp you have to parse is worse than none.
 *
 *  Lived in Oura.tsx and, identically, in Withings.tsx. The Oura connection
 *  card in Settings wanted it too, and a third copy is where the three start
 *  rounding differently.
 */
export function relativeTime(iso: string | null | undefined): string | null {
  if (!iso) return null
  const then = new Date(iso).getTime()
  if (Number.isNaN(then)) return null
  const mins = Math.round((Date.now() - then) / 60000)
  if (mins < 1) return 'just now'
  if (mins < 60) return `${mins}m ago`
  const hrs = Math.round(mins / 60)
  if (hrs < 24) return `${hrs}h ago`
  return `${Math.round(hrs / 24)}d ago`
}
