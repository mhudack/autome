import { PushNotifications } from '@capacitor/push-notifications'
import { Preferences } from '@capacitor/preferences'
import { IS_NATIVE } from './config'
import { decodeToken, getToken } from './mobileAuth'
import { disableWebPush, enableWebPush, refreshWebPush, webPushPermission, type WebPushResult } from './webPush'

// Push registration: APNs in the app here, Web Push in a browser via
// lib/webPush.ts. The global fetch shim (nativeFetch.ts) rewrites
// the /api URLs to the backend and attaches the bearer token, so we just
// call relative paths here.
let initialized = false
let lastDeviceToken: string | null = null
const DEVICE_TOKEN_KEY = 'push_device_token'
/** A digest of the token and account the server last accepted, and when. */
const REGISTERED_KEY = 'push_registered'

/** True when the server answered 2xx; a network error or any other status
 * is false (a 409 "claimed" from HUD-410 included, so it isn't recorded as
 * registered). Callers that don't care just ignore it. */
async function postJson(path: string, body: unknown): Promise<boolean> {
  try {
    const res = await fetch(path, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    })
    return res.ok
  } catch {
    /* best-effort */
    return false
  }
}

/** The cache key for a registration: a SHA-256 of the bearer token's `sub`
 *  and the device token, so a registration for one account isn't taken as
 *  done for the next and the phone stores no account identifier in the
 *  clear (`sub` is the account's email in today's tokens). Null when there
 *  is no `sub` or no digest: then there is no cache and every registration
 *  posts. */
async function registrationMark(token: string): Promise<string | null> {
  try {
    const bearer = await getToken()
    const sub = (bearer ? decodeToken(bearer) as { sub?: unknown } | null : null)?.sub
    if (typeof sub !== 'string' || !sub || !globalThis.crypto?.subtle) return null
    const bytes = new TextEncoder().encode(`${sub}\n${token}`)
    const digest = await globalThis.crypto.subtle.digest('SHA-256', bytes)
    return Array.from(new Uint8Array(digest), (b) => b.toString(16).padStart(2, '0')).join('')
  } catch {
    return null
  }
}

/** Re-post an unchanged token after this long. The server deletes a token
 *  APNs rejects (services/push.py), and the phone can't see that, so an
 *  unchanged token is re-sent once a week rather than never. */
export const REREGISTER_AFTER_MS = 7 * 24 * 60 * 60_000

/** Tell the server this device's token, unless it already has it for this
 *  account and was told within the week (HUD-406). APNs hands the same token
 *  back on every launch, and every launch used to post it. Recorded only once
 *  the server accepts it, so a failed post is retried on the next launch. */
async function registerToken(token: string): Promise<void> {
  const mark = await registrationMark(token)
  if (mark) {
    try {
      const stored = (await Preferences.get({ key: REGISTERED_KEY })).value
      if (stored) {
        const last = JSON.parse(stored) as { mark?: string; at?: number }
        if (last.mark === mark && typeof last.at === 'number'
          && Date.now() - last.at < REREGISTER_AFTER_MS) return
      }
    } catch { /* no usable record: register */ }
  }
  if (await postJson('/api/push/register', { token, platform: 'ios' })) {
    if (mark) Preferences.set({ key: REGISTERED_KEY, value: JSON.stringify({ mark, at: Date.now() }) }).catch(() => {})
    else Preferences.remove({ key: REGISTERED_KEY }).catch(() => {})
  }
}

let pendingRegistration: Promise<void> = Promise.resolve()

/** The registration the last APNs callback started. Its digest and storage
 *  calls are async, so a test waits on this rather than on a timer. */
export function registrationSettled(): Promise<void> {
  return pendingRegistration
}

function initListeners(): void {
  if (initialized) return
  initialized = true
  PushNotifications.addListener('registration', (t) => {
    lastDeviceToken = t.value
    Preferences.set({ key: DEVICE_TOKEN_KEY, value: t.value }).catch(() => {})
    pendingRegistration = registerToken(t.value)
  })
  PushNotifications.addListener('registrationError', (err) => {
    console.error('Push registration error:', err)
  })
  PushNotifications.addListener('pushNotificationActionPerformed', (action) => {
    const data = action.notification?.data as Record<string, unknown> | undefined
    // Generic now that tasks are gone: whatever sends a push says where it
    // should land. Relative paths only — this navigates the app.
    const url = data?.url
    if (typeof url === 'string' && url.startsWith('/') && !url.startsWith('//')) {
      window.location.assign(url)
    }
  })
}

/** Ask for notification permission and register this device: APNs in the
 * app, Web Push in a browser. Only for the person's own action, such as
 * turning on the gratitude journal (HUD-320); never on load. A denial isn't
 * an error: the server falls back to email. */
export async function enableNotifications(): Promise<WebPushResult> {
  if (!IS_NATIVE) return enableWebPush()
  initListeners()
  try {
    const perm = await PushNotifications.requestPermissions()
    if (perm.receive !== 'granted') return perm.receive === 'denied' ? 'denied' : 'default'
    await PushNotifications.register()
    return 'subscribed'
  } catch (err) {
    console.error('Push permission/register failed:', err)
    return 'failed'
  }
}

/** True when notifications are refused for this app (iOS Settings) or this
 * browser. Never prompts; false when it can't tell. */
export async function notificationsDenied(): Promise<boolean> {
  if (!IS_NATIVE) return webPushPermission() === 'denied'
  try {
    return (await PushNotifications.checkPermissions()).receive === 'denied'
  } catch {
    return false
  }
}

/** On sign-in: re-register only if permission was already granted, so the
 * server has this device's current token or subscription. Never prompts. */
export async function refreshPushIfGranted(): Promise<void> {
  if (!IS_NATIVE) return refreshWebPush()
  initListeners()
  try {
    const perm = await PushNotifications.checkPermissions()
    if (perm.receive === 'granted') await PushNotifications.register()
  } catch (err) {
    console.error('Push register failed:', err)
  }
}

/** Drop this device's token on logout so it stops receiving pushes.
 *
 * The token used to live only in memory, set when APNs registration fired in
 * this launch — so after a relaunch there was nothing to unregister, the
 * server kept the device bound to the old account, and the next person to
 * sign in on the phone received the last one's notifications. On the web,
 * the browser's push subscription goes the same way (lib/webPush.ts). */
export async function unregisterPush(): Promise<void> {
  if (!IS_NATIVE) return disableWebPush()
  let token = lastDeviceToken
  if (!token) {
    try { token = (await Preferences.get({ key: DEVICE_TOKEN_KEY })).value } catch { token = null }
  }
  // Forget the registration record first, whatever happens next: at worst
  // the next sign-in posts once more, never skips a week of pushes because
  // an unregister's reply was lost (HUD-406 security review).
  try { await Preferences.remove({ key: REGISTERED_KEY }) } catch { /* nothing to remove */ }
  if (token) {
    // One retry for a blip. If it still fails, keep the stored token rather
    // than forgetting the only handle on what the server still holds for
    // this account (HUD-410). Sign-out clears the session right after this.
    const ok = (await postJson('/api/push/unregister', { token }))
      || (await postJson('/api/push/unregister', { token }))
    if (!ok) {
      console.error('Push unregister failed; keeping the stored token')
      return
    }
  }
  lastDeviceToken = null
  try { await Preferences.remove({ key: DEVICE_TOKEN_KEY }) } catch { /* nothing to remove */ }
}
