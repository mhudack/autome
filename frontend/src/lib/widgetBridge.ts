import { registerPlugin } from '@capacitor/core'
import { IS_NATIVE, API_ORIGIN } from './config'
import { getToken } from './mobileAuth'

interface WidgetBridgePlugin {
  /** Persist the bearer token + API origin into the shared App Group so the
   * home-screen widget extension can authenticate its own API calls. */
  setSession(options: { token: string; apiOrigin: string }): Promise<void>
  /** Wipe the shared session (on logout). */
  clearSession(): Promise<void>
  /** Ask WidgetKit to refresh all timelines now (e.g. after logging food). */
  reload(): Promise<void>
  /** A nonce stamped once per native process launch — lets the deep-link
   * handler tell a real launch from a webview reload (HUD-13). */
  getLaunchNonce(): Promise<{ nonce: string }>
}

// Custom native plugin — ios/App/App/WidgetBridgePlugin.swift. No web
// implementation; every call is guarded by IS_NATIVE below.
const WidgetBridge = registerPlugin<WidgetBridgePlugin>('WidgetBridge')

/** Push the current auth token + backend origin into the App Group the
 * widget reads from. Call after login and on app start. No-op on web. */
export async function syncWidgetSession(): Promise<void> {
  if (!IS_NATIVE) return
  try {
    const token = await getToken()
    if (!token) return
    await WidgetBridge.setSession({ token, apiOrigin: API_ORIGIN })
  } catch (e) {
    console.warn('WidgetBridge.setSession failed', e)
  }
}

/** Clear the shared session on logout. No-op on web. */
export async function clearWidgetSession(): Promise<void> {
  if (!IS_NATIVE) return
  try {
    await WidgetBridge.clearSession()
  } catch (e) {
    console.warn('WidgetBridge.clearSession failed', e)
  }
}

/** The native launch nonce (fresh per process launch). Returns null on web or
 * if the native plugin/method is unavailable (older build), in which case the
 * caller should fall back to handling the deep link unconditionally. */
export async function getLaunchNonce(): Promise<string | null> {
  if (!IS_NATIVE) return null
  try {
    const { nonce } = await WidgetBridge.getLaunchNonce()
    return nonce || null
  } catch {
    return null
  }
}

/** Nudge the widget to refresh immediately (e.g. right after a food log
 * change), so it updates without waiting for iOS's refresh budget. No-op on
 * web; failures are non-fatal. */
export async function reloadFoodWidget(): Promise<void> {
  if (!IS_NATIVE) return
  try {
    await WidgetBridge.reload()
  } catch {
    /* widget may not be installed — ignore */
  }
}
