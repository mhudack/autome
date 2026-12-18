/**
 * Where to go back to after signing in (HUD-40, review M5).
 *
 * A signed-out visit to a protected page — the doctor summary opened from
 * the iOS app's "Open in browser", a support draft — is sent to /login, and
 * Google's callback always lands on the root. So the page asked for is kept
 * in sessionStorage (this tab only; it survives the round trip through
 * Google) and ProtectedRoute goes back to it once, after sign-in.
 *
 * Only a same-origin relative path is ever stored or followed: no scheme,
 * no host, no `//` or `/\` (both read as protocol-relative), nothing that
 * resolves to another origin, and nothing older than RETURN_TTL_MS. The
 * server's OAuth flow is untouched.
 */

const KEY = 'fulldna.returnPath'
const RETURN_TTL_MS = 15 * 60 * 1000
const BASE = 'https://return-path.invalid'

/** The path itself when it is a same-origin relative path, else null. */
export function safeReturnPath(p: unknown): string | null {
  if (typeof p !== 'string' || p.length === 0 || p.length > 512) return null
  if (!p.startsWith('/') || p.startsWith('//') || p.startsWith('/\\')) return null
  // Control characters and backslashes anywhere: browsers normalize them in
  // ways that can change the origin.
  if (/[\u0000-\u001f\u007f\\]/.test(p)) return null
  let u: URL
  try {
    u = new URL(p, BASE)
  } catch {
    return null
  }
  if (u.origin !== BASE) return null
  if (u.pathname === '/' || u.pathname === '/login') return null
  // Dot segments can resolve to a protocol-relative path: "/..//evil.com"
  // becomes "//evil.com". Check what would be followed, not what was given.
  const out = u.pathname + u.search + u.hash
  if (out.startsWith('//') || out.startsWith('/\\')) return null
  return out
}

export function rememberReturnPath(path: string): void {
  const safe = safeReturnPath(path)
  if (!safe) return
  try {
    sessionStorage.setItem(KEY, JSON.stringify({ path: safe, at: Date.now() }))
  } catch {
    // Storage blocked: the person lands on the dashboard, as before.
  }
}

/** The remembered path, once: reading it clears it. */
export function takeReturnPath(now: number = Date.now()): string | null {
  let raw: string | null = null
  try {
    raw = sessionStorage.getItem(KEY)
    sessionStorage.removeItem(KEY)
  } catch {
    return null
  }
  if (!raw) return null
  try {
    const v = JSON.parse(raw) as { path?: unknown; at?: unknown }
    if (typeof v.at !== 'number' || now - v.at > RETURN_TTL_MS || now < v.at) return null
    return safeReturnPath(v.path)
  } catch {
    return null
  }
}
