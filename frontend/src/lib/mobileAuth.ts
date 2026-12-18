import { App } from '@capacitor/app'
import { Browser } from '@capacitor/browser'
import type { PluginListenerHandle } from '@capacitor/core'
import { Preferences } from '@capacitor/preferences'
import { API_ORIGIN } from './config'
import { challengeFor, newVerifier } from './pkce'

// Bearer token for the native app. The web build never touches this (it
// uses the cookie session instead).
const TOKEN_KEY = 'fulldna_token'

/** Sent on window when the server has confirmed the stored token is dead and
 * it has been dropped (nativeFetch). AuthContext shows sign-in. */
export const SIGNED_OUT_EVENT = 'fulldna:signed-out'

// In-memory cache for the native bearer token. Without this, every /api/* and
// /wiki-images/* fetch awaits a Capacitor JS→Swift Preferences.get bridge hop.
// A monotonic generation counter guards against sign-out races (275b515e): if
// clearToken() or setToken() runs while a cold Preferences.get is still in
// flight, the stale cold read is discarded and never resurrects a dropped token.
let cachedToken: string | null | undefined = undefined
let tokenGeneration = 0
let inFlightTokenRead: Promise<string | null> | null = null

export async function getToken(): Promise<string | null> {
  if (cachedToken !== undefined) return cachedToken
  if (inFlightTokenRead) return inFlightTokenRead
  const gen = tokenGeneration
  const p = Preferences.get({ key: TOKEN_KEY }).then(({ value }) => {
    const token = value ?? null
    if (inFlightTokenRead === p) inFlightTokenRead = null
    if (gen === tokenGeneration) {
      cachedToken = token
      return token
    }
    return cachedToken ?? null
  }, (err) => {
    if (inFlightTokenRead === p) inFlightTokenRead = null
    throw err
  })
  inFlightTokenRead = p
  return p
}

export async function setToken(token: string): Promise<void> {
  tokenGeneration += 1
  cachedToken = token
  inFlightTokenRead = null
  await Preferences.set({ key: TOKEN_KEY, value: token })
}

export async function clearToken(): Promise<void> {
  tokenGeneration += 1
  cachedToken = null
  inFlightTokenRead = null
  await Preferences.remove({ key: TOKEN_KEY })
}

/** Decode a JWT payload (no verification — just for display of email/name
 * and an expiry check). */
export function decodeToken(token: string): { email?: string; name?: string; exp?: number } | null {
  try {
    const part = token.split('.')[1]
    const json = atob(part.replace(/-/g, '+').replace(/_/g, '/'))
    return JSON.parse(json)
  } catch {
    return null
  }
}

export interface NativeLoginOpts {
  invite?: string
  intent?: 'waitlist'
  /** Which "Join the waitlist" button: the landing page's or the waitlist page's. */
  entry?: 'landing' | 'waitlist'
}

/** Thrown when the person joined the waitlist in the system browser and
 *  tapped "Return to the app" (fulldna://auth?waitlisted=1): no token, and
 *  nothing went wrong. */
export class JoinedWaitlist extends Error {
  constructor() { super('Joined the waitlist') }
}

/** The server refused the sign-in that came back: a link from a sign-in
 *  this app didn't start, or one that expired (HUD-103). */
export class SignInRefused extends Error {
  constructor() { super('Sign-in refused') }
}

/** Where the system browser starts, and this sign-in's login nonce. The
 * server keeps the invite code and the intent in its sign-in state and
 * answers with Google's URL (HUD-56), so the code never travels in a URL.
 *
 * The nonce (HUD-106) comes only from this response, to this app, and is
 * shown again only at redeem. Someone who knows this sign-in's challenge can
 * start one of their own under it, but they are given a different nonce,
 * and their link can't be redeemed here. There is no fallback to the plain
 * `GET /mobile/login` redirect any more: it issues no nonce, so a sign-in
 * started that way could never be redeemed by this build. */
async function startNativeLogin(opts: NativeLoginOpts, challenge: string): Promise<{ url: string; nonce: string }> {
  const res = await fetch(`${API_ORIGIN}/api/auth/mobile/login/start`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ invite: opts.invite, intent: opts.intent, entry: opts.entry,
      code_challenge: challenge }),
  })
  if (!res.ok) throw new Error('Sign-in could not start')
  const { url, login_nonce: nonce } = await res.json() as { url?: string; login_nonce?: string }
  if (!url || !nonce) throw new Error('Sign-in could not start')
  return { url, nonce }
}

/** Trade the deep link's one-time code, with the verifier and the login
 *  nonce only this app holds, for the bearer token. */
async function redeem(code: string, verifier: string, nonce: string): Promise<string> {
  const res = await fetch(`${API_ORIGIN}/api/auth/mobile/redeem`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ code, code_verifier: verifier, login_nonce: nonce }),
  })
  if (!res.ok) throw new SignInRefused()
  const { access_token: token } = await res.json() as { access_token?: string }
  if (!token) throw new SignInRefused()
  return token
}

/** The query of a fulldna://auth link that belongs to the sign-in with this
 *  challenge, or null. The server sends the challenge back beside the code
 *  (HUD-105); a link from another sign-in, an old build's link or one typed
 *  by hand doesn't carry it, and is ignored rather than allowed to end the
 *  sign-in under way. The challenge is a hash, not a secret: this is
 *  matching, not proof. The verifier and the login nonce are the proof, and
 *  neither is ever read from a link (HUD-106). */
export function linkForSignIn(url: string, challenge: string): URLSearchParams | null {
  if (!url.startsWith('fulldna://auth')) return null
  let params: URLSearchParams
  try {
    params = new URL(url).searchParams
  } catch {
    return null
  }
  return params.get('cc') === challenge ? params : null
}

/** The sign-in under way, so a new one can retire it: two sign-ins listening
 *  at once both answered the same link, and the first spent the code with
 *  the wrong verifier. */
let pendingSignIn: { cancel: () => void } | null = null

/** Open Google login in the system browser and resolve once the backend
 * redirects back to fulldna://auth?code=…&cc=… and the code, with this sign-in's
 * verifier and login nonce, has bought a token. The token is stored before we
 * resolve. The verifier and the nonce live only in this closure: a link from any other sign-in, or one
 * that arrives when no sign-in is under way, can't be redeemed here, and a
 * link whose challenge isn't this sign-in's is ignored. `intent: 'waitlist'` is the app's "Join the waitlist": the same
 * sign-in, with Google's account chooser, and a refused account lands on the
 * survey as someone who chose to join. */
export async function loginNative(opts: NativeLoginOpts = {}): Promise<string> {
  pendingSignIn?.cancel()
  const verifier = newVerifier()
  const challenge = await challengeFor(verifier)
  // The nonce is taken from our own /start response and nowhere else: a
  // link can't hand this sign-in someone else's (HUD-106).
  const { url: startUrl, nonce } = await startNativeLogin(opts, challenge)
  return new Promise((resolve, reject) => {
    let done = false
    const handles: Promise<PluginListenerHandle>[] = []
    const settle = () => {
      done = true
      if (pendingSignIn === me) pendingSignIn = null
      for (const h of handles) void h.then(x => x.remove()).catch(() => { /* gone already */ })
    }
    const me = {
      cancel: () => {
        if (done) return
        settle()
        reject(new Error('Replaced by a newer sign-in'))
      },
    }
    pendingSignIn = me

    const onUrl = App.addListener('appUrlOpen', async ({ url }) => {
      if (done) return
      const params = linkForSignIn(url, challenge)
      if (!params) return
      settle()
      try {
        await Browser.close()
      } catch {
        /* browser may already be closed */
      }
      const code = params.get('code')
      if (code) {
        try {
          const token = await redeem(code, verifier, nonce)
          await setToken(token)
          resolve(token)
        } catch {
          reject(new SignInRefused())
        }
      } else if (params.get('waitlisted') === '1') {
        reject(new JoinedWaitlist())
      } else {
        reject(new SignInRefused())
      }
    })
    handles.push(onUrl)
    onUrl.catch(reject)

    // A Google account that isn't invited never comes back to the app: the
    // in-app browser lands on the waitlist (the server redirects a refused
    // sign-in to /waitlist#token=…), and they close it from there. Settle
    // the sign-in when that happens instead of leaving it pending forever.
    const onClose = Browser.addListener('browserFinished', () => {
      if (done) return
      settle()
      reject(new Error('Sign-in was closed before it finished'))
    })
    handles.push(onClose)
    onClose.catch(() => { /* listener unsupported: the sign-in just stays pending */ })

    Browser.open({ url: startUrl }).catch(reject)
  })
}

/** Sign out: revoke this token on the server, then forget it here.
 * Deleting it locally was all this did, so a copy of the token kept working
 * until it expired (tenancy audit, Oct 2026). Best effort — offline, the
 * local copy still goes. */
export async function logoutNative(): Promise<void> {
  const token = await getToken()
  if (token) {
    try {
      await fetch(`${API_ORIGIN}/api/auth/logout`, {
        method: 'POST',
        headers: { Authorization: `Bearer ${token}` },
      })
    } catch (err) {
      console.warn('Server logout failed; clearing the local token anyway', err)
    }
  }
  await clearToken()
}
