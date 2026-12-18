import { IS_NATIVE } from './config'

/**
 * Web Push for the browser (HUD-320). The native app uses APNs (lib/push.ts);
 * nothing here runs there.
 *
 * Permission is asked for only by `enableWebPush`, which runs when the person
 * turns on something that sends notifications (the gratitude journal). On
 * sign-in, `refreshWebPush` re-sends an existing subscription if permission is
 * already granted, and never prompts. A denied permission is not an error:
 * the server falls back to email.
 *
 * /sw.js does nothing but show the notification and open its path: no cache.
 */

export type WebPushResult = 'subscribed' | 'denied' | 'default' | 'unsupported' | 'unconfigured' | 'failed'

const SW_URL = '/sw.js'

export function webPushSupported(): boolean {
  return !IS_NATIVE
    && typeof window !== 'undefined'
    && 'serviceWorker' in navigator
    && 'PushManager' in window
    && 'Notification' in window
}

/** The browser's permission, or null where web push isn't available. */
export function webPushPermission(): NotificationPermission | null {
  return webPushSupported() ? Notification.permission : null
}

/** base64url (the VAPID public key) to bytes. */
export function urlBase64ToUint8Array(b64url: string): Uint8Array<ArrayBuffer> {
  const pad = '='.repeat((4 - (b64url.length % 4)) % 4)
  const raw = atob((b64url + pad).replace(/-/g, '+').replace(/_/g, '/'))
  const out = new Uint8Array(new ArrayBuffer(raw.length))
  for (let i = 0; i < raw.length; i++) out[i] = raw.charCodeAt(i)
  return out
}

function sameKey(a: ArrayBuffer | null | undefined, b: Uint8Array): boolean {
  if (!a) return false
  const x = new Uint8Array(a)
  if (x.length !== b.length) return false
  for (let i = 0; i < x.length; i++) if (x[i] !== b[i]) return false
  return true
}

let configPromise: Promise<string | null> | null = null

/** The server's VAPID public key; null when web push isn't configured, or
 *  the config couldn't be read (retried on the next call). */
export function webPushPublicKey(): Promise<string | null> {
  if (!configPromise) {
    configPromise = fetch('/api/push/web/config', { credentials: 'include' })
      .then(async r => {
        if (!r.ok) throw new Error(`config ${r.status}`)
        const data = await r.json() as { public_key?: unknown }
        return typeof data?.public_key === 'string' && data.public_key ? data.public_key : null
      })
      .catch(() => {
        configPromise = null
        return null
      })
  }
  return configPromise
}

/** The response status, or 0 when the request didn't complete. */
async function post(path: string, body: unknown): Promise<number> {
  try {
    const r = await fetch(path, {
      method: 'POST',
      credentials: 'include',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    })
    return r.status
  } catch {
    return 0
  }
}

const ok = (status: number) => status >= 200 && status < 300

/** Subscribe this browser with `key` (replacing a subscription made with a
 *  different key) and send it to the server. Permission must be granted. */
async function subscribe(key: string): Promise<WebPushResult> {
  const reg = await navigator.serviceWorker.register(SW_URL, { scope: '/' })
  await navigator.serviceWorker.ready
  const serverKey = urlBase64ToUint8Array(key)
  let sub = await reg.pushManager.getSubscription()
  if (sub && !sameKey(sub.options.applicationServerKey, serverKey)) {
    await sub.unsubscribe().catch(() => false)
    sub = null
  }
  const fresh = () => reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: serverKey })
  if (!sub) sub = await fresh()
  let status = await post('/api/push/web/subscribe', sub.toJSON())
  if (status === 409) {
    // The endpoint is still bound to someone else: their session expired
    // here instead of signing out. Drop it and post a fresh endpoint, once.
    await sub.unsubscribe().catch(() => false)
    sub = await fresh()
    status = await post('/api/push/web/subscribe', sub.toJSON())
  }
  return ok(status) ? 'subscribed' : 'failed'
}

/** Ask for permission and subscribe. Call from the person's own action (the
 *  toggle's change handler), so the browser shows its prompt. The prompt is
 *  requested before anything is awaited: Safari only shows it while the
 *  click is still the current gesture, and a fetch first would lose it. */
export function enableWebPush(): Promise<WebPushResult> {
  if (!webPushSupported()) return Promise.resolve('unsupported')
  let asked: Promise<NotificationPermission>
  try {
    asked = Notification.permission === 'default'
      ? Notification.requestPermission()
      : Promise.resolve(Notification.permission)
  } catch (err) {
    console.error('Notification permission request failed:', err)
    return Promise.resolve('failed')
  }
  return (async (): Promise<WebPushResult> => {
    try {
      const perm = await asked
      if (perm !== 'granted') return perm
      const key = await webPushPublicKey()
      if (!key) return 'unconfigured'
      return await subscribe(key)
    } catch (err) {
      console.error('Web push subscribe failed:', err)
      return 'failed'
    }
  })()
}

/** On sign-in: if permission is already granted, make sure the server has
 *  this browser's subscription. Never prompts. */
export async function refreshWebPush(): Promise<void> {
  if (!webPushSupported() || Notification.permission !== 'granted') return
  try {
    const key = await webPushPublicKey()
    if (!key) return
    await subscribe(key)
  } catch (err) {
    console.error('Web push refresh failed:', err)
  }
}

/** On sign-out: tell the server to forget this browser's subscription (while
 *  the session is still valid), then drop it here, so whoever signs in next
 *  on a shared browser doesn't get the last person's notifications. */
export async function disableWebPush(): Promise<void> {
  if (!webPushSupported()) return
  try {
    const reg = await navigator.serviceWorker.getRegistration('/')
    const sub = await reg?.pushManager.getSubscription()
    if (!sub) return
    await post('/api/push/web/unsubscribe', { endpoint: sub.endpoint })
    await sub.unsubscribe()
  } catch (err) {
    console.error('Web push unsubscribe failed:', err)
  }
}
