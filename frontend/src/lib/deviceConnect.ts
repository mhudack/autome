/**
 * Connecting a device (Oura, Withings) — one way, from every button, with the
 * funnel measured end to end.
 *
 * Every "Connect" used to do its own thing: some started the sign-in, some
 * linked to the device page where another button did, and you always came
 * back to the device page with no way back to where you'd been. Now every
 * entry point calls `startConnect(device, { entry, returnTo })`.
 *
 * Web: a top-level navigation to /api/<device>/auth/connect[?return_to=…];
 * the server binds the flow to this browser with a cookie, sends you to the
 * provider, starts the first sync and redirects back (to return_to, or the
 * device page) with `connected=<device|true>` or `error=<code>[&device=…]`.
 *
 * iOS (Capacitor): a navigation can't work in the app's webview — a relative
 * URL resolves against capacitor://localhost, and it can't carry the app's
 * bearer token. So the app asks the server for a sign-in link
 * (POST /api/<device>/auth/connect-url, bearer-authenticated) and opens it in
 * the in-app browser; the server brings the person back with a fulldna://
 * deep link carrying the same params (NativeDeepLinks routes it and closes
 * the browser).
 *
 * Funnel (PostHog; `device` is exactly 'oura' | 'withings' on both sides):
 *   setup_step_clicked → device_connect_started → device_connected (server)
 *   → device_first_sync_completed (server) → device_first_data_seen
 * plus device_connect_returned and device_sync_retry_clicked. No event
 * carries a health value.
 */
import { Browser } from '@capacitor/browser'
import { IS_NATIVE } from './config'
import { api } from './api'
import { track } from './analytics'

export type Device = 'oura' | 'withings'
export type ConnectEntry = 'setup_checklist' | 'empty_state' | 'settings' | 'device_page' | 'food_body' | 'onboarding' | 'add_data'

export const DEVICE_PAGE: Record<Device, string> = { oura: '/oura', withings: '/scales' }
export const DEVICE_NAME: Record<Device, string> = { oura: 'Oura', withings: 'Withings' }

// Paths the server will send someone back to (it keeps its own whitelist —
// the dashboard, '/', is on it for the setup module).
const RETURNABLE = new Set(['/', '/oura', '/scales', '/settings', '/upload'])

function store(kind: 'session' | 'local', key: string, value: unknown | null) {
  try {
    const s = kind === 'session' ? sessionStorage : localStorage
    if (value === null) s.removeItem(key)
    else s.setItem(key, JSON.stringify(value))
  } catch { /* private mode: the convenience is lost, nothing else */ }
}

function read<T>(kind: 'session' | 'local', key: string): T | null {
  try {
    const raw = (kind === 'session' ? sessionStorage : localStorage).getItem(key)
    return raw ? (JSON.parse(raw) as T) : null
  } catch {
    return null
  }
}

const startedKey = (d: Device) => `hh.connect-started.${d}`   // { at, from }
const landedKey = (d: Device) => `hh.connect-landed.${d}`     // ConnectLanding
const seenKey = (d: Device) => `hh.connect-data-seen.${d}`    // true once reported

interface Started { at: number; from: string }

/** Start connecting `device`. Throws (iOS) if the server can't hand out a link. */
export async function startConnect(device: Device, opts: { entry: ConnectEntry; returnTo?: string }): Promise<void> {
  const from = window.location.pathname + window.location.search
  store('session', startedKey(device), { at: Date.now(), from } satisfies Started)
  store('session', seenKey(device), null)
  const returnTo = opts.returnTo && RETURNABLE.has(opts.returnTo) ? opts.returnTo : undefined
  // Beacon, before leaving: an ordinary request is cancelled by the navigation.
  track('device_connect_started', { device, entry: opts.entry }, { beacon: true })

  if (!IS_NATIVE) {
    const q = returnTo ? `?return_to=${encodeURIComponent(returnTo)}` : ''
    window.location.href = `/api/${device}/auth/connect${q}`
    return
  }
  let url: string | undefined
  try {
    const r = await api.post<{ authorize_url?: string }>(
      `/api/${device}/auth/connect-url`, returnTo ? { return_to: returnTo } : {})
    url = r.authorize_url
  } catch {
    url = undefined
  }
  if (!url) {
    throw new Error(`Connecting ${DEVICE_NAME[device]} isn't available in the iPhone app yet. Connect it in the web app, and it will show up here.`)
  }
  await Browser.open({ url })
}

export function isDevice(v: string | null): v is Device {
  return v === 'oura' || v === 'withings'
}

/**
 * iOS: the sign-in came back as fulldna://<page>?device=…&confirm=… (or
 * &error=…). Confirm it with the server — the code proves it was this app's
 * own sign-in — and return the query string to land on, in the same shape the
 * web gets (connected=<device> or error=<code>&device=<device>), so the
 * notice and the checklist handle both alike.
 */
export async function finishNativeConnect(device: Device, params: URLSearchParams): Promise<string> {
  const error = params.get('error')
  const confirm = params.get('confirm')
  const fail = (code: string) => new URLSearchParams({ error: code, device }).toString()
  if (error || !confirm) return fail(error || 'confirm_failed')
  try {
    // fetch rather than api.post: the status decides the code (409 → the
    // account is someone else's; anything else → confirm_failed). On iOS the
    // installed fetch adds the origin and the bearer token.
    const res = await fetch(`/api/${device}/auth/confirm`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      credentials: 'include', body: JSON.stringify({ confirm }),
    })
    if (res.ok) return new URLSearchParams({ connected: device }).toString()
    return fail(res.status === 409 ? 'already_linked' : 'confirm_failed')
  } catch {
    return fail('confirm_failed')
  }
}

/** Run `onClosed` when the in-app browser closes (iOS); a no-op on the web. */
export function onConnectBrowserClosed(onClosed: () => void): () => void {
  if (!IS_NATIVE) return () => {}
  const sub = Browser.addListener('browserFinished', onClosed)
  return () => { void sub.then(h => h.remove()) }
}

// ─── Coming back ──────────────────────────────────────────────────────

// The codes the server's callback sends. The URL is attacker-editable, so
// anything else is shown and reported as 'unknown' — never echoed.
export const CONNECT_ERROR_CODES = new Set([
  'access_denied', 'provider_error', 'token_exchange_failed', 'invalid_state',
  'already_linked', 'no_code', 'unknown_user', 'confirm_failed',
])

export interface ConnectLanding { outcome: 'connected' | 'error'; error?: string; at: number }

/**
 * If the URL says we just came back from `device`'s sign-in, record that
 * (once), send device_connect_returned, and return the cleaned search string
 * — the caller replaces the URL with it so a reload doesn't count twice.
 * Returns null when the URL says nothing about this device.
 *
 * Understands both `connected=true` (sent to the device's own page) and
 * `connected=<device>`, and `error=<code>` with or without `device=`.
 */
export function captureConnectReturn(device: Device, search: URLSearchParams, onDevicePage: boolean): URLSearchParams | null {
  const connected = search.get('connected')
  const error = search.get('error')
  const named = search.get('device')
  const mine =
    connected === device || (connected === 'true' && onDevicePage)
    || (!!error && (named === device || (!named && onDevicePage)))
  if (!mine) return null
  const landing: ConnectLanding = error
    ? { outcome: 'error', error: CONNECT_ERROR_CODES.has(error) ? error : 'unknown', at: Date.now() }
    : { outcome: 'connected', at: Date.now() }
  // Once per return: a second capture of the same params (React re-running
  // the effect before the URL is cleaned) mustn't count twice.
  const prior = read<ConnectLanding>('session', landedKey(device))
  const repeat = !!prior && prior.outcome === landing.outcome && prior.error === landing.error
    && landing.at - prior.at < 5000
  store('session', landedKey(device), landing)
  if (!repeat) track('device_connect_returned', {
    device, outcome: landing.outcome, ...(landing.error ? { error_code: landing.error } : {}),
  })
  const next = new URLSearchParams(search)
  next.delete('connected'); next.delete('error'); next.delete('device')
  return next
}

export function connectLanding(device: Device): ConnectLanding | null {
  const l = read<ConnectLanding>('session', landedKey(device))
  // A landing older than an hour is history, not news.
  return l && Date.now() - l.at < 60 * 60_000 ? l : null
}

export function clearConnectLanding(device: Device) {
  store('session', landedKey(device), null)
}

/** Where to offer to go back to after connecting `device`, if anywhere. */
export function connectReturnPath(device: Device): string | null {
  const s = read<Started>('session', startedKey(device))
  if (!s || Date.now() - s.at > 60 * 60_000) return null
  const path = s.from.split('?')[0]
  return path === DEVICE_PAGE[device] || path === window.location.pathname ? null : s.from
}

/** device_first_data_seen, once per connect: the first moment this person
 *  can see data from the device they just connected. */
export function reportFirstDataSeen(device: Device) {
  if (read<boolean>('session', seenKey(device))) return
  const s = read<Started>('session', startedKey(device))
  if (!s) return
  store('session', seenKey(device), true)
  track('device_first_data_seen', { device, seconds_since_connect: Math.round((Date.now() - s.at) / 1000) })
}

/** device_sync_retry_clicked — someone pressing Sync themselves. */
export function reportSyncRetry(device: Device, state: 'no_data' | 'failed' | 'manual') {
  track('device_sync_retry_clicked', { device, state })
}

/** A human name for a path in the app, for "Back to …". */
export function placeName(path: string): string {
  const p = path.split('?')[0]
  if (p === '/') return 'the dashboard'
  if (p.startsWith('/settings')) return 'Settings'
  const named: Record<string, string> = {
    '/workouts': 'Workouts', '/food': 'Food', '/goals': 'Goals', '/oura': 'Biometrics',
    '/scales': 'Body Comp', '/mood': 'Mood', '/habits': 'Habits', '/upload': 'Add data',
  }
  return named[p] ?? 'where you were'
}
