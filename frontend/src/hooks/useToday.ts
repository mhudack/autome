import { useQuery } from '@tanstack/react-query'

export interface Today {
  date: string
  tz: string
  local_time: string
  utc_date: string
}

/** Today's date in the user's current timezone.
 *
 * `new Date().toISOString().split('T')[0]` is the UTC date, which is a
 * different day from his for several hours of every evening spent west of
 * Greenwich. Every page that seeded a date that way sent it explicitly on
 * each request, so the backend's day-boundary resolution was never reached —
 * the timezone work was invisible until this hook existed.
 *
 * Falls back to `localDay()` while loading. It used to fall back to the UTC
 * date, described as "correct in London" — which is another way of saying
 * wrong everywhere else, for several hours of every evening. The browser
 * already knows its own date; there was never a reason to guess.
 */
export function useToday() {
  return useQuery<Today>({
    queryKey: ['location-today'],
    queryFn: async () => {
      const res = await fetch('/api/location/today', { credentials: 'include' })
      if (!res.ok) throw new Error('Failed to resolve today')
      return res.json()
    },
    // A day boundary moves at most once a day, but he can cross a timezone
    // mid-session, so this is not cached forever.
    staleTime: 10 * 60_000,
    refetchOnWindowFocus: true,
  })
}

/** Today (or any Date) as YYYY-MM-DD in the BROWSER's zone.
 *
 *  The one correct way to turn a Date into a day string on this side.
 *  `toISOString().split('T')[0]` is the UTC date, and for every evening spent
 *  west of Greenwich that is tomorrow — which is exactly how the habits page
 *  came to roll over at 8pm in New York. `frontend/test_local_dates.py` fails
 *  the build if that pattern comes back.
 *
 *  Synchronous and always right, which is why it is also the fallback for
 *  `useToday()` rather than something that is only correct in London.
 */
export function localDay(d: Date = new Date()): string {
  const p = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`
}

/** Move a YYYY-MM-DD string by whole days.
 *
 *  String in, string out, with no local zone anywhere in between — which is
 *  why it can use UTC internally and be exactly right. Parsing at UTC
 *  midnight, shifting in UTC and formatting in UTC is self-consistent; the
 *  danger was only ever in mixing a LOCAL `new Date()` with a UTC format.
 *
 *  It lives here rather than in the two pages that were doing it inline, so
 *  the rule those pages follow can be absolute: no page formats a date
 *  through UTC, and the file whose job is dates is the one place that may.
 */
export function shiftDay(day: string, delta: number): string {
  const d = new Date(`${day}T00:00:00Z`)
  d.setUTCDate(d.getUTCDate() + delta)
  return d.toISOString().slice(0, 10)
}

/** The UTC date. Almost never what a page wants — see `localDay`. Kept for
 *  the rare caller that genuinely means UTC, and named so that is obvious. */
export function utcToday(): string {
  return new Date().toISOString().split('T')[0]
}
