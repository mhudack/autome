/**
 * The demo's network guard (HUD-30, D-09).
 *
 * On a page loaded at /demo, main.tsx installs this instead of the native
 * fetch patch and the time-zone header, before anything renders. From then on
 * every request the page makes goes through `routeDemoRequest`:
 *
 *   - A GET for one of the demo's resources goes to /api/demo/<resource>,
 *     with no cookies (`credentials: 'omit'`) and no Authorization header.
 *     The two real paths the shared lab code asks for are rewritten to their
 *     demo twins, so a reused hook can't reach a real endpoint.
 *   - Analytics (/ingest, first-party, see lib/analytics) and the app's own
 *     /assets pass, also without cookies.
 *   - Everything else is refused here, without touching the network: any
 *     write, any upload, /api/auth, /api/chat, /api/mcp, /wiki-images, every
 *     other /api route, and anything cross-origin.
 *
 * window.fetch, XMLHttpRequest and navigator.sendBeacon are all patched,
 * because 64 files call fetch directly and the upload paths use XHR. The
 * demo makes no XHR at all, so every XHR is refused outright. Fetch can be
 * told to omit cookies; sendBeacon can't (a same-origin beacon always sends
 * them), so it is allowed only for /ingest, where Caddy drops the Cookie
 * header before proxying to PostHog.
 *
 * Demo mode is decided by the path at load, never by stored state, and
 * entering or leaving the demo is a full page load (links out are plain
 * anchors). So the real app's QueryClient never holds demo data and this
 * guard is never installed under the real app.
 *
 * Pure apart from `installDemoFetch`; frontend/test_demo_fetch.py runs the
 * real module under node.
 */

/** Resources the demo API serves, by their path under /api/demo/. */
export const DEMO_RESOURCES = [
  'profile', 'daily', 'workouts', 'blood/trends', 'blood/reports', 'pgx', 'journal', 'answers',
] as const

/** Real API paths the shared code may ask for, and the demo resource that
 *  answers instead. */
const ALIASES: Record<string, string> = {
  '/api/blood/trends': 'blood/trends',
  '/api/blood/reports': 'blood/reports',
}

/** The query keys a demo resource accepts; anything else is dropped. */
const ALLOWED_QUERY = new Set(['days'])

export function isDemoPath(pathname: string): boolean {
  return pathname === '/demo' || pathname.startsWith('/demo/')
}

export type DemoRoute =
  | { action: 'demo'; url: string }
  | { action: 'pass'; url: string }
  | { action: 'refuse'; reason: string }

/** What the demo does with one request. `origin` is the page's origin. */
export function routeDemoRequest(method: string, rawUrl: string, origin: string): DemoRoute {
  const m = (method || 'GET').toUpperCase()
  let u: URL
  try {
    u = new URL(rawUrl, origin)
  } catch {
    return { action: 'refuse', reason: 'bad url' }
  }
  if (u.origin !== origin) return { action: 'refuse', reason: 'cross-origin' }
  const path = u.pathname

  // First-party analytics. PostHog posts its batches here.
  if (path.startsWith('/ingest/')) return { action: 'pass', url: u.href }

  if (m !== 'GET' && m !== 'HEAD') return { action: 'refuse', reason: 'write' }

  // Built assets (Vite's preload helper may fetch these).
  if (path.startsWith('/assets/')) return { action: 'pass', url: u.href }

  let resource: string | null = null
  if (path.startsWith('/api/demo/')) {
    const r = path.slice('/api/demo/'.length)
    if ((DEMO_RESOURCES as readonly string[]).includes(r)) resource = r
  } else if (ALIASES[path]) {
    resource = ALIASES[path]
  }
  if (!resource) return { action: 'refuse', reason: 'not in the demo' }

  const q = new URLSearchParams()
  u.searchParams.forEach((v, k) => { if (ALLOWED_QUERY.has(k)) q.set(k, v) })
  const qs = q.toString()
  return { action: 'demo', url: `/api/demo/${resource}${qs ? `?${qs}` : ''}` }
}

const REFUSED_BODY = JSON.stringify({ detail: 'Not available in the demo.', code: 'demo_refused' })

function refusedResponse(): Response {
  return new Response(REFUSED_BODY, { status: 403, headers: { 'Content-Type': 'application/json' } })
}

function urlOf(input: RequestInfo | URL): string {
  if (typeof input === 'string') return input
  if (input instanceof URL) return input.toString()
  return (input as Request).url
}

let installed = false

/** Patch fetch, XHR and sendBeacon for the life of this page. */
export function installDemoFetch(win: Window & typeof globalThis = window): void {
  if (installed) return
  installed = true
  const origin = win.location.origin
  const original = win.fetch.bind(win)

  win.fetch = (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
    const method = init?.method ?? (typeof input === 'object' && 'method' in input ? (input as Request).method : 'GET')
    const route = routeDemoRequest(method, urlOf(input), origin)
    if (route.action === 'refuse') return Promise.resolve(refusedResponse())
    const headers = new Headers(init?.headers ?? (typeof input === 'object' && 'headers' in input ? (input as Request).headers : undefined))
    headers.delete('Authorization')
    if (route.action === 'demo') {
      // A fresh request: only the method survives from the caller.
      return original(route.url, { method, headers, credentials: 'omit', cache: 'default' })
    }
    return original(route.url, { ...init, method, headers, credentials: 'omit' })
  }

  // No XHR on a demo page, for any URL: opened (so a caller's
  // setRequestHeader doesn't throw), never sent, and failed with an error
  // event as a network failure would.
  const XHR = win.XMLHttpRequest
  const proto = XHR.prototype
  const originalOpen = proto.open as (this: XMLHttpRequest, ...args: any[]) => void
  proto.open = function (this: XMLHttpRequest, method: string, _url: string | URL, ...rest: any[]) {
    return originalOpen.call(this, method, '/api/demo/refused', ...rest)
  } as typeof proto.open
  proto.setRequestHeader = function () { /* nothing will be sent */ }
  proto.send = function (this: XMLHttpRequest) {
    const xhr = this
    setTimeout(() => {
      xhr.dispatchEvent(new Event('error'))
      xhr.dispatchEvent(new Event('loadend'))
    }, 0)
  } as typeof proto.send

  const nav = win.navigator as Navigator & { sendBeacon?: (url: string | URL, data?: BodyInit | null) => boolean }
  if (typeof nav.sendBeacon === 'function') {
    const originalBeacon = nav.sendBeacon.bind(nav)
    nav.sendBeacon = (url: string | URL, data?: BodyInit | null) => {
      const route = routeDemoRequest('POST', typeof url === 'string' ? url : url.toString(), origin)
      return route.action === 'pass' ? originalBeacon(route.url, data) : false
    }
  }
}
