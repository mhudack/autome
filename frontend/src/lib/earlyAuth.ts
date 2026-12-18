/**
 * Early `/api/auth/status` bootstrap + session hint (HUD-525).
 * Kept free of route/page imports so AuthContext and App stay decoupled from
 * route chunks (and node/esbuild unit tests importing AuthContext stay clean).
 */

export const SESSION_HINT = 'hh.had-session'

export function hadSession(): boolean {
  try {
    return localStorage.getItem(SESSION_HINT) === '1'
  } catch {
    return false
  }
}

let earlyAuthPromise: Promise<Response> | null = null

export function startEarlyAuthStatus(): void {
  if (earlyAuthPromise) return
  earlyAuthPromise = fetch('/api/auth/status', { credentials: 'include' })
  // Suppress transient unhandledrejection if offline before AuthProvider mounts;
  // consumeEarlyAuthStatus() still returns the original promise so AuthContext
  // handles errors normally.
  void earlyAuthPromise.catch(() => {})
}

export function consumeEarlyAuthStatus(): Promise<Response> | null {
  const p = earlyAuthPromise
  earlyAuthPromise = null
  return p
}

let earlyNativeTokenPromise: Promise<string | null> | null = null

/**
 * Overlap native Capacitor Preferences token read with `nativeFetch` and route
 * chunk loading during foreground launch (`IS_NATIVE`), so AuthContext doesn't
 * wait sequentially after React mounts.
 */
export function startEarlyNativeToken(): void {
  if (earlyNativeTokenPromise) return
  earlyNativeTokenPromise = import('./mobileAuth')
    .then(({ getToken }) => getToken())
    .catch(() => null)
}

export function consumeEarlyNativeToken(): Promise<string | null> | null {
  const p = earlyNativeTokenPromise
  earlyNativeTokenPromise = null
  return p
}
