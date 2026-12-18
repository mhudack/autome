/**
 * Tell the server which zone this device is in.
 *
 * The server runs with `TZ = "Europe/London"` (fly.toml), so `date.today()`
 * in Python is London's date, not the reader's. On an East Coast evening
 * that is already tomorrow: at 19:24 in New York it is 00:24 in London, and
 * clicking into the Wiki opened a daily note dated the next day.
 *
 * The backend already knows how to answer "what day is it where he is" from
 * phone location fixes (`backend/utils/day.py`), but that is the phone's
 * account of things. On a laptop it can be hours stale, and on the first day
 * of a trip it has not been written at all. The browser knows the answer
 * exactly and for free, so it says so on every request and the backend
 * prefers it.
 *
 * The value is a hint, never a credential — it is validated server-side and
 * ignored if it is not a real IANA zone name. Nothing is authorized by it.
 */

/** This device's IANA zone, e.g. "America/New_York". */
export function browserTimeZone(): string | null {
  try {
    const tz = Intl.DateTimeFormat().resolvedOptions().timeZone
    return tz ? tz : null
  } catch {
    // Ancient or locked-down engine. The server falls back to what it did
    // before this header existed, which is the behavior we are improving on.
    return null
  }
}

export const TIME_ZONE_HEADER = 'X-Time-Zone'

/** Paths that are ours to add a header to. Anything else — a third-party
 *  tile server, a CDN — is left exactly as the caller built it. */
function isOurs(url: string): boolean {
  return url.startsWith('/api')
    || url.startsWith('/wiki-images')
}

/**
 * Patch `window.fetch` once so every API call carries the zone.
 *
 * Deliberately here rather than in `lib/api.ts`: the api client is the main
 * road but not the only one — `AuthedImage` calls `fetch` directly, so do
 * the auth flows and a handful of one-off loaders. A wrapper at the bottom
 * cannot be forgotten by the next call site somebody writes.
 *
 * Install this AFTER `installNativeFetch()`. That one rewrites the URL and
 * attaches the bearer token; wrapping it from the outside means this sees
 * the relative URL the app asked for (which `isOurs` is written against)
 * and native still gets its rewrite underneath.
 */
export function installTimeZoneHeader(): void {
  const tz = browserTimeZone()
  if (!tz) return

  const inner = window.fetch.bind(window)

  window.fetch = (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
    const url = typeof input === 'string' ? input
      : input instanceof URL ? input.toString()
      : input instanceof Request ? input.url
      : String(input)

    if (!isOurs(url)) return inner(input as any, init)

    const headers = new Headers(
      init?.headers || (input instanceof Request ? input.headers : undefined),
    )
    // An explicit header from the caller wins — a test or a deliberate
    // backfill may be asking about a zone that is not this one.
    if (!headers.has(TIME_ZONE_HEADER)) headers.set(TIME_ZONE_HEADER, tz)

    return inner(input as any, { ...init, headers })
  }
}
