import { registerPlugin } from '@capacitor/core'
import { IS_NATIVE, API_ORIGIN } from './config'
import { getToken } from './mobileAuth'
import { api } from './api'

/** What the app should do with the location permission it ended up with.
 * 'always' is the one that matters: without it iOS delivers significant
 * location changes and visits only while the app is on screen, which is
 * exactly when we don't need them. */
export type LocationAuthorization =
  | 'notDetermined'
  | 'restricted'
  | 'denied'
  | 'whenInUse'
  | 'always'
  | 'unknown'

export interface LocationStatus {
  authorization: LocationAuthorization
  /** Monitoring flag persisted natively — survives app termination. */
  enabled: boolean
  /** Whether the native side holds a bearer token it can upload with. */
  hasSession: boolean
  queuedFixes: number
  queuedVisits: number
  /** ISO-8601 UTC, or null if nothing has ever been captured. */
  lastFixAt: string | null
}

export interface SyncResult {
  uploaded: number
  stored?: number
  duplicates?: number
  queued: number
  queuedVisits?: number
  status?: number
  /** Set when nothing was uploaded: 'no session' | 'busy' | 'empty' | 'failed'. */
  reason?: string
}

interface LocationCapturePlugin {
  isAvailable(): Promise<{ available: boolean; significantChange: boolean; visits: boolean }>
  getStatus(): Promise<LocationStatus>
  /** Runs the provisional While-Using → Always upgrade and resolves with
   * whatever the user granted. */
  requestPermissions(): Promise<{ authorization: LocationAuthorization; timedOut?: boolean }>
  start(): Promise<{ authorization: LocationAuthorization; monitoring: boolean }>
  stop(): Promise<void>
  setSession(options: { token: string; apiOrigin: string }): Promise<void>
  clearSession(): Promise<void>
  syncNow(options?: { force?: boolean }): Promise<SyncResult>
}

// Custom native plugin — ios/App/App/LocationPlugin.swift. There is no web
// implementation: the browser has no equivalent of significant-change or
// visit monitoring, and a foreground-only geolocation trickle would produce
// a worse record than none. Every call below is guarded by IS_NATIVE.
const LocationCapture = registerPlugin<LocationCapturePlugin>('LocationCapture')

const OFF: LocationStatus = {
  authorization: 'notDetermined',
  enabled: false,
  hasSession: false,
  queuedFixes: 0,
  queuedVisits: 0,
  lastFixAt: null,
}

export async function getLocationStatus(): Promise<LocationStatus> {
  if (!IS_NATIVE) return OFF
  try {
    return await LocationCapture.getStatus()
  } catch {
    // Web, or a native build predating the plugin.
    return OFF
  }
}

// In-process dedup so back-to-back boot calls (main.tsx + AuthContext) don't
// dispatch a redundant native setSession bridge call when unchanged.
let lastSyncedSession: { token: string; apiOrigin: string } | null = null
let lastEnforcedMikeOnly: boolean | null = null

/** Hand the native side the current bearer token so background wakes can
 * upload without the webview being alive. Call after login and on app start,
 * alongside syncWidgetSession. No-op on web. */
export async function syncLocationSession(): Promise<void> {
  if (!IS_NATIVE) return
  try {
    const token = await getToken()
    if (!token) return
    if (lastSyncedSession?.token === token && lastSyncedSession.apiOrigin === API_ORIGIN) return
    await LocationCapture.setSession({ token, apiOrigin: API_ORIGIN })
    lastSyncedSession = { token, apiOrigin: API_ORIGIN }
  } catch (e) {
    console.warn('LocationCapture.setSession failed', e)
  }
}

/** Begin passive capture: seed the session, ask for permission, start
 * monitoring. Returns the resulting status so the caller can tell an
 * outright denial from a grant. No-op on web.
 *
 * Safe to call on every launch — the native side persists its own enabled
 * flag and re-prompts nobody who has already answered. */
export async function startLocationCapture(): Promise<LocationStatus> {
  if (!IS_NATIVE) return OFF
  try {
    await syncLocationSession()
    await LocationCapture.requestPermissions()
    await LocationCapture.start()
    return await LocationCapture.getStatus()
  } catch (e) {
    console.warn('LocationCapture.start failed', e)
    return OFF
  }
}

/** Stop monitoring. Anything already queued stays queued and still uploads. */
export async function stopLocationCapture(): Promise<void> {
  if (!IS_NATIVE) return
  try {
    await LocationCapture.stop()
  } catch (e) {
    console.warn('LocationCapture.stop failed', e)
  }
}

/** Manual "sync now": take a fresh fix and push everything queued.
 *
 * `force` takes a fix even if the last one is under 15 minutes old, which is
 * what a button press should do; the automatic wakes leave it off so a busy
 * morning doesn't turn into a GPS poll. Retrying is free — the endpoint is
 * idempotent on (user, timestamp, position), so a batch that was stored but
 * whose response was lost comes back counted as duplicates, not stored twice. */
export async function syncLocationNow(force = true): Promise<SyncResult | null> {
  if (!IS_NATIVE) return null
  try {
    await syncLocationSession()
    return await LocationCapture.syncNow({ force })
  } catch (e) {
    console.warn('LocationCapture.syncNow failed', e)
    return null
  }
}

/** Logout: upload what's queued while the outgoing account is still signed
 * in, then drop the token, stop capture and delete the rest. The queue has no
 * owner, so whatever survives sign-out would go up as whoever signs in next. */
export async function clearLocationSession(): Promise<void> {
  if (!IS_NATIVE) return
  lastSyncedSession = null
  lastEnforcedMikeOnly = null
  try {
    await LocationCapture.syncNow({ force: false })
  } catch (e) {
    console.warn('LocationCapture.syncNow before logout failed', e)
  }
  try {
    await LocationCapture.clearSession()
  } catch (e) {
    console.warn('LocationCapture.clearSession failed', e)
  }
}

/** Location tracking is operator-gated, and the server refuses uploads to
 * everyone else. The native side restarts monitoring at launch from its own
 * saved flag, so someone who switched capture on before the flag existed
 * would keep recording with no switch left to turn it off. Stop it — but only
 * on a definite "off" from the server, never on an error or while signed out,
 * so a failed lookup can't stop location capture. No-op on web.
 *
 * When `mikeOnlyFlag` is passed (from the shared React Query `/api/me/features`
 * response), avoids firing a duplicate HTTP request at cold boot. */
export async function enforceLocationFlag(mikeOnlyFlag?: boolean): Promise<void> {
  if (!IS_NATIVE) return
  let mikeOnly: boolean
  if (typeof mikeOnlyFlag === 'boolean') {
    if (lastEnforcedMikeOnly === mikeOnlyFlag) return
    mikeOnly = mikeOnlyFlag
  } else {
    try {
      if (!(await getToken())) return
      mikeOnly = !!(await api.get<{ mike_only: boolean }>('/api/me/features')).mike_only
    } catch {
      return
    }
  }
  lastEnforcedMikeOnly = mikeOnly
  if (mikeOnly) return
  try {
    const status = await LocationCapture.getStatus()
    if (status.enabled) await LocationCapture.stop()
  } catch (e) {
    console.warn('LocationCapture flag check failed', e)
  }
}
