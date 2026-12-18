/**
 * Product analytics (PostHog).
 *
 * What goes out is about how the app is used, never what's in it. This is a
 * health record: wiki titles, gene names and search terms appear in URLs, and
 * clicked text can be a lab value. So:
 *
 *  - no autocapture and no session recording — every event is named here or
 *    at a call site, with properties chosen on purpose;
 *  - every URL is reduced to its route shape before it leaves
 *    (/wiki/PageTitle → /wiki/:page, query strings dropped), in `before_send`,
 *    so nothing can slip past by being captured somewhere new;
 *  - a signed-in person is identified by their analytics id (HUD-125): a
 *    random value the server keeps on their account, never their email or
 *    name, and no person properties are set at all.
 *
 * It loads after the page has drawn and in its own chunk, so the landing page
 * keeps its weight. Calls made before then are queued.
 *
 * Traffic goes to /ingest on our own origin (Caddy proxies it to PostHog's US
 * region): the Content-Security-Policy allows only same-origin connections,
 * and ad blockers don't drop a first-party path.
 */
import type { PostHog, CaptureResult } from 'posthog-js'
import { IS_NATIVE } from './config'
import { isDemoPath } from '../demo/demoFetch'
import { isUnrecordedPath } from './unrecordedPaths'

const KEY = (import.meta.env.VITE_POSTHOG_KEY as string | undefined) ?? ''
const API_HOST = IS_NATIVE ? `${((import.meta.env.VITE_API_ORIGIN as string | undefined) || 'https://example.com').replace(/\/+$/, '')}/ingest` : '/ingest'

let ph: PostHog | null = null
let loading: Promise<PostHog | null> | null = null
let scheduled = false
let lifecycleBound = false
const queue: Array<(p: PostHog) => void> = []

// Second path segments that are part of a route's shape, not data. Anything
// else after the first segment is a page title, an id, an rsID or a gene.
const STATIC_SEGMENTS = new Set([
  'graph', 'log', 'connect', 'return', 'exercise', 'gene', 'add', 'new', 'drafts', 'support', 'doctor',
])

// The demo's screens (HUD-30). Kept apart from STATIC_SEGMENTS so a wiki page
// titled "journal" still reduces to :page.
const DEMO_SCREENS = new Set(['labs', 'genome', 'answers', 'training', 'journal'])

/** /wiki/Example%20Page → /wiki/:page; /dna/gene/BRCA2 → /dna/gene/:id. */
export function routeShape(pathname: string): string {
  const parts = pathname.split('/').filter(Boolean)
  if (!parts.length) return '/'
  if (parts[0] === 'demo') {
    // /demo/labs stays; anything after a screen, or an unknown screen, is :id.
    const out = ['demo']
    if (parts[1]) out.push(DEMO_SCREENS.has(parts[1]) ? parts[1] : ':id')
    parts.slice(2).forEach(() => out.push(':id'))
    return '/' + out.join('/')
  }
  const out = [parts[0]]
  for (const seg of parts.slice(1)) {
    out.push(STATIC_SEGMENTS.has(seg) ? seg : (parts[0] === 'wiki' ? ':page' : ':id'))
  }
  return '/' + out.join('/')
}

// The public pages a campaign link points at. Their utm_* tags (and only
// those) survive the scrub, so PostHog's campaign attribution works; every
// other query parameter — a waitlist sign-in token, a search — is still
// dropped, and app pages keep no query string at all.
const CAMPAIGN_PAGES = new Set(['/', '/waitlist'])

function scrubUrl(url: unknown): unknown {
  if (typeof url !== 'string') return url
  try {
    const u = new URL(url, window.location.origin)
    const shape = routeShape(u.pathname)
    let query = ''
    if (CAMPAIGN_PAGES.has(shape)) {
      const keep = new URLSearchParams()
      u.searchParams.forEach((v, k) => { if (k.startsWith('utm_')) keep.append(k, v.slice(0, 120)) })
      const q = keep.toString()
      if (q) query = `?${q}`
    }
    return `${u.origin}${shape}${query}`
  } catch {
    return undefined
  }
}

// The ids an event carries that name who it's about. Before HUD-125 the
// browser identified by email, so a browser signed in then still holds the
// address as its distinct id until reset; an event carrying one is dropped.
const ID_PROPERTIES = ['distinct_id', '$anon_distinct_id', '$user_id', '$device_id']

function carriesAnAddress(event: CaptureResult): boolean {
  const p = event.properties ?? {}
  return ID_PROPERTIES.some(k => typeof p[k] === 'string' && (p[k] as string).includes('@'))
}

/** PostHog's stored distinct id is an address: a browser identified before
 *  HUD-125. Start it over as a fresh anonymous visitor. */
function forgetAnAddress(p: PostHog) {
  let current: unknown
  try { current = p.get_distinct_id() } catch { current = null }
  if (typeof current === 'string' && current.includes('@')) p.reset()
}

export function scrub(event: CaptureResult | null): CaptureResult | null {
  if (!event) return event
  if (carriesAnAddress(event)) return null
  const p = event.properties ?? {}
  // A page that is never recorded (lib/unrecordedPaths): nothing that
  // happens on it is sent at all — a pageleave included — and it is never
  // named as where the next page came from.
  if (isUnrecordedPath(p.$current_url) || isUnrecordedPath(p.$pathname)
      || isUnrecordedPath(typeof window !== 'undefined' ? window.location.pathname : null)) {
    return null
  }
  for (const k of ['$referrer', '$initial_referrer', '$prev_pageview_url', '$prev_pageview_pathname', '$initial_current_url']) {
    if (isUnrecordedPath(p[k])) delete p[k]
  }
  for (const bag of [p, event.$set, event.$set_once]) {
    if (!bag) continue
    for (const k of Object.keys(bag)) {
      if (typeof bag[k] === 'string' && isUnrecordedPath(bag[k])) delete bag[k]
    }
  }
  for (const k of ['$current_url', '$referrer', '$initial_current_url', '$initial_referrer', '$prev_pageview_url']) {
    if (k in p) {
      // Same-origin referrers get the same treatment; an external one keeps
      // only its host (where a visitor came from, not what they searched).
      const v = p[k]
      if (typeof v === 'string' && v.startsWith('http') && !v.startsWith(window.location.origin)) {
        try { p[k] = new URL(v).origin } catch { delete p[k] }
      } else {
        p[k] = scrubUrl(v)
      }
    }
  }
  for (const k of ['$pathname', '$prev_pageview_pathname']) {
    if (typeof p[k] === 'string') p[k] = routeShape(p[k] as string)
  }
  delete p.$search_engine_keyword
  event.properties = p
  if (event.$set) delete event.$set.$current_url
  return event
}

/** 'memory' on a demo page (web only), PostHog's default everywhere else. */
export function demoPersistence(): 'memory' | 'localStorage+cookie' {
  return !IS_NATIVE && isDemoPath(window.location.pathname) ? 'memory' : 'localStorage+cookie'
}

function load(): Promise<PostHog | null> {
  if (!KEY) return Promise.resolve(null)
  if (ph) return Promise.resolve(ph)
  if (loading) return loading
  loading = import('posthog-js')
    .then(({ default: posthog }) => {
      posthog.init(KEY, {
        api_host: API_HOST,
        ui_host: 'https://us.posthog.com',
        person_profiles: 'identified_only',
        // The public demo (HUD-30) stores nothing in the browser: PostHog keeps
        // its ids in memory for the page's life there, so a demo visit leaves
        // no cookie and no localStorage entry behind.
        persistence: demoPersistence(),
        autocapture: false,
        capture_pageview: false,   // sent by trackPageview with the route shape
        capture_pageleave: true,
        disable_session_recording: true,
        disable_surveys: true,
        // Everything optional PostHog would fetch from its CDN; the CSP
        // allows scripts from our origin only.
        disable_external_dependency_loading: true,
        advanced_disable_flags: true, // flags are evaluated server-side (/api/me/features)
        before_send: scrub,
      })
      // Before anything queued is sent, so nothing goes out under an
      // address while /api/me/analytics-id is still answering.
      forgetAnAddress(posthog)
      ph = posthog
      for (const fn of queue.splice(0)) fn(posthog)
      return posthog
    })
    .catch(() => null)
  return loading
}

function scheduleLoad() {
  if (!KEY) return
  if (ph || loading || scheduled) return
  if (typeof window === 'undefined') return
  scheduled = true
  const start = () => { void load() }
  const deferToIdle = () => {
    const w = window as Window & {
      requestIdleCallback?: (cb: () => void, opts?: { timeout: number }) => number
    }
    if (typeof w.requestIdleCallback === 'function') {
      w.requestIdleCallback(start, { timeout: 3500 })
    } else {
      setTimeout(start, 2000)
    }
  }
  if (typeof document !== 'undefined' && document.readyState !== 'complete' && typeof window.addEventListener === 'function') {
    window.addEventListener('load', () => { setTimeout(deferToIdle, 0) }, { once: true })
  } else if (typeof requestAnimationFrame === 'function') {
    requestAnimationFrame(() => { setTimeout(deferToIdle, 0) })
  } else {
    deferToIdle()
  }
  // If the visitor backgrounds or leaves the tab before idle fires, flush
  // queued events promptly so early pageviews aren't lost.
  if (!lifecycleBound && typeof window.addEventListener === 'function') {
    lifecycleBound = true
    const flushNow = () => {
      if (!ph && !loading && queue.length > 0) void load()
    }
    window.addEventListener('pagehide', flushNow, { once: true })
    if (typeof document !== 'undefined' && typeof document.addEventListener === 'function') {
      document.addEventListener('visibilitychange', () => {
        if (document.visibilityState === 'hidden') flushNow()
      })
    }
  }
}

function withPh(fn: (p: PostHog) => void, urgent = false) {
  if (ph) return fn(ph)
  queue.push(fn)
  if (urgent) void load()
  else scheduleLoad()
}

/** Start loading after the page has loaded and gone idle. Safe to call more than once. */
export function initAnalytics() {
  scheduleLoad()
}

export function trackPageview(pathname: string, props?: Record<string, string | number | boolean>) {
  if (isUnrecordedPath(pathname)) return
  withPh(p => p.capture('$pageview', { ...props, $pathname: routeShape(pathname) }))
}

/** A named event. Properties are counts, kinds and choices — never content. */
export function track(
  event: string,
  properties?: Record<string, string | number | boolean | null | undefined>,
  opts: { beacon?: boolean } = {},
) {
  // `beacon` for a click that leaves the page (sign-in): load immediately so
  // sendBeacon can outlive the navigation.
  withPh(p => p.capture(event, properties, opts.beacon ? { transport: 'sendBeacon' } : undefined), Boolean(opts.beacon))
}

/** Whether `id` can be sent as a distinct id: an analytics id, never
 *  anything that could be an address. */
export function isAnalyticsId(id: unknown): id is string {
  return typeof id === 'string' && id.trim() !== '' && !id.includes('@')
}

/** Tie this browser's events to the person's analytics id, from
 *  /api/me/analytics-id or the waitlist's answer. The id only: no
 *  person properties. */
export function identify(analyticsId: string | null | undefined) {
  if (!isAnalyticsId(analyticsId)) return
  withPh(p => {
    forgetAnAddress(p)   // never alias the new id to an old address
    p.identify(analyticsId)
  })
}

export function resetAnalytics() {
  withPh(p => p.reset())
}
