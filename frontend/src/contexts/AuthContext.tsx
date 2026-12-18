import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, ReactNode } from 'react'
import { resetAnalytics } from '../lib/analytics'
import { IS_NATIVE } from '../lib/config'
import { isSafeMode } from '../lib/safeMode'
import { forgetInviteCode, peekWaitlistEntry, pendingInviteCode, takeWaitlistEntry } from '../lib/channel'
import { consumeEarlyAuthStatus, consumeEarlyNativeToken } from '../lib/earlyAuth'

// Matches SIGNED_OUT_EVENT in lib/mobileAuth.ts; kept literal here so web
// entry bundles don't eagerly pull in native OAuth / Capacitor modules.
const SIGNED_OUT_EVENT = 'fulldna:signed-out'

interface User {
  email: string
  name: string
  picture: string
}

interface AuthContextType {
  user: User | null
  isAuthenticated: boolean
  isLoading: boolean
  /** `invite` is spent at sign-in if the account isn't already allowed in;
   *  `resume` continues an AI connector's authorization afterwards. */
  login: (opts?: { invite?: string; resume?: string; intent?: 'waitlist' }) => void
  logout: () => Promise<void>
}

const AuthContext = createContext<AuthContextType | undefined>(undefined)

/** Begin the web sign-in: the server keeps the invite and intent in its
 *  sign-in state and answers with Google's URL. If that fails, the plain
 *  redirect still signs in — without the code, which must not go in a URL.
 *
 *  `app`: this page is the iOS app's waitlist, open in the system browser
 *  over the app (HUD-56). Its sign-ins go through the app's flow, so they
 *  end by handing the app its sign-in code instead of signing in this
 *  browser. `codeChallenge` is the app's PKCE challenge (HUD-103), passed
 *  to this page in its #fragment, so the code goes to the app that can
 *  redeem it.
 *
 *  This page isn't the app and never holds the app's login nonce (HUD-106),
 *  so it asks for `app_resume`: the server carries the first sign-in's
 *  binding forward from the HttpOnly cookie its refused callback left in
 *  this browser. If that fails, there is no plain redirect to fall back on
 *  (it would mint a code the app can't redeem): this resolves false, and
 *  the page offers a link back to the app, whose sign-in then ends as
 *  refused, to start again there. A link the person taps, not a navigation
 *  from here: after an awaited fetch it is no longer their gesture, and the
 *  browser sheet may block or question a jump to fulldna://. */
export async function startWebLogin(invite: string | undefined, intent: 'waitlist' | undefined,
  app = false, entry?: 'landing' | 'waitlist', codeChallenge?: string): Promise<boolean> {
  const path = app ? '/api/auth/mobile/login' : '/api/auth/login'
  try {
    const res = await fetch(`${path}/start`, {
      method: 'POST',
      credentials: 'include',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(app
        ? { invite, intent, entry, code_challenge: codeChallenge, app_resume: true }
        : { invite, intent }),
    })
    if (res.ok) {
      const { url } = await res.json() as { url?: string }
      if (url) { window.location.assign(url); return true }
    }
  } catch { /* fall through */ }
  if (app) return false
  const q = new URLSearchParams()
  if (intent) q.set('intent', intent)
  window.location.href = `${path}${q.toString() ? `?${q}` : ''}`
  return true
}

/** Everything this device holds for an account whose token the server has
 *  refused, dropped as logout() drops it, then a reload (HUD-433). */
export async function forgetSignedOutAccount(): Promise<void> {
  const [{ clearLocationSession }, { clearWidgetSession }, { forgetAccountState }] = await Promise.all([
    import('../lib/locationCapture'),
    import('../lib/widgetBridge'),
    import('../lib/signOut'),
  ])
  resetAnalytics()
  await clearLocationSession()
  await clearWidgetSession()
  await forgetAccountState()
  window.location.replace('/')
}

export function AuthProvider({ children }: { children: ReactNode }) {
  const [user, setUser] = useState<User | null>(null)
  const [isLoading, setIsLoading] = useState(true)

  // Check authentication status on mount
  useEffect(() => {
    checkAuthStatus()
  }, [])

  // The server confirmed the token is dead (lib/nativeFetch): the local half
  // of logout(), then sign-in. Not just setUser(null): the query cache, the
  // Apple Health cursors, the widget and location still hold this account,
  // and native sign-in doesn't reload, so the next person to sign in here
  // would see them. The server half is moot; the token is already dead.
  useEffect(() => {
    if (!IS_NATIVE) return
    const onSignedOut = () => { void forgetSignedOutAccount() }
    window.addEventListener(SIGNED_OUT_EVENT, onSignedOut)
    return () => window.removeEventListener(SIGNED_OUT_EVENT, onSignedOut)
  }, [])

  // Native, signed in, on screen: push, the widget and Apple Health.
  function startForegroundWork() {
    void Promise.all([
      import('../lib/push'),
      import('../lib/widgetBridge'),
    ]).then(([
      { refreshPushIfGranted },
      { syncWidgetSession },
    ]) => {
      // Re-register only if notifications are already allowed. Asking
      // happens when the person turns on something that sends them
      // (the gratitude journal, HUD-320), never on load.
      void refreshPushIfGranted()
      syncWidgetSession()  // hand the token to the home-screen widget
    })

    // Everything below talks to HealthKit, and none of it is needed to
    // draw a screen. Defer both the module imports and the work behind the
    // 3s launch timer so cold render never parses 5 HealthKit chunks.
    // Two rules, both learned the hard way:
    //
    //   Not in safe mode. If the last launch died before the UI
    //   appeared, repeating the same work is how an app becomes
    //   impossible to open — and Settings, where this can be switched
    //   off, is behind that screen.
    //
    //   Not on the launch path. Deferred, so a fault in a sync is a
    //   fault in a sync rather than a failure to start.
    if (isSafeMode()) return
    setTimeout(() => {
      void Promise.all([
        import('../lib/healthForeground'),
        import('../lib/healthSync'),
        import('../lib/healthNutrition'),
        import('../lib/healthMood'),
        import('../lib/healthVitals'),
      ]).then(([
        { markHealthSynced },
        { syncWorkoutsBothWays, startWorkoutForegroundSync },
        { pushNutrition, startNutritionImportSync },
        { syncMood },
        { syncVitals, startVitalsForegroundSync, connectVitalsForWorkoutSync },
      ]) => {
        // These are the launch syncs; the foreground batch waits its gap
        // from here (lib/healthForeground).
        markHealthSynced()
        syncWorkoutsBothWays()  // push ours to Apple Health, pull everyone else's back
        startWorkoutForegroundSync()  // and again on returns to the foreground
        pushNutrition() // push the food log to Apple Health if enabled
        startNutritionImportSync() // and read other apps' nutrition back, if enabled
        // Both directions. This was importMood(), which is why
        // assessments written by FullDNA only ever reached Health at the
        // moment the toggle was flipped — the same bug nutrition had.
        syncMood()
        // Steps, sleep, heart rate and the rest (HUD-25): what changed
        // since the last anchor, then again on returns to the foreground,
        // so a night's sleep is here by the time the app is opened in the
        // morning.
        void connectVitalsForWorkoutSync().then(() => {
          syncVitals()
          startVitalsForegroundSync()
        })
      })
    }, 3000)
  }

  async function checkAuthStatus() {
    // Native app: auth is a stored bearer token, not a cookie session.
    if (IS_NATIVE) {
      try {
        const [{ getToken, clearToken, decodeToken }, { syncLocationSession }, { whenAppActive }] = await Promise.all([
          import('../lib/mobileAuth'),
          import('../lib/locationCapture'),
          import('../lib/appActive'),
        ])
        const token = await (consumeEarlyNativeToken() ?? getToken())
        const payload = token ? decodeToken(token) : null
        if (payload && (!payload.exp || payload.exp * 1000 > Date.now())) {
          setUser({ email: payload.email || '', name: payload.name || '', picture: '' })
          // And to background location. This ran only at app boot, so after
          // a sign-out and a different sign-in without a relaunch, location
          // kept uploading with the previous person's token.
          syncLocationSession()
          // The rest is for a person looking at the app. main.tsx already
          // holds the whole launch until the app is in the foreground; this
          // keeps it so if this ever runs earlier (HUD-406).
          void whenAppActive().then(startForegroundWork)
        } else {
          if (token) await clearToken()
          setUser(null)
        }
      } catch (error) {
        console.error('Native auth check failed:', error)
        setUser(null)
      } finally {
        setIsLoading(false)
      }
      return
    }

    try {
      const response = await (consumeEarlyAuthStatus() ?? fetch('/api/auth/status', {
        credentials: 'include',
      }))
      if (response.ok) {
        const data = await response.json()
        if (data.authenticated && data.user) {
          setUser(data.user)
          forgetInviteCode()
          void import('../lib/push').then(({ refreshPushIfGranted }) => refreshPushIfGranted())  // never prompts; see the native branch
        } else {
          setUser(null)
        }
      } else {
        setUser(null)
      }
    } catch (error) {
      console.error('Failed to check auth status:', error)
      setUser(null)
    } finally {
      setIsLoading(false)
    }
  }

  function login(opts: { invite?: string; resume?: string; intent?: 'waitlist' } = {}) {
    // An invite code this browser arrived with goes along (the server
    // ignores it for anyone already allowed in) — in a POST body, never a
    // URL, so it stays out of access logs and history (HUD-56).
    const invite = opts.invite ?? pendingInviteCode()
    if (IS_NATIVE) {
      // System-browser Google OAuth → fulldna://auth?code=… deep link,
      // redeemed with this sign-in's PKCE verifier (HUD-103).
      // "Join the waitlist" goes along too: a refused sign-in then lands on
      // the survey as a choice, with Google's account chooser.
      const entry = opts.intent ? peekWaitlistEntry() ?? undefined : undefined
      if (entry) takeWaitlistEntry()
      void import('../lib/mobileAuth').then(({ loginNative, JoinedWaitlist, SignInRefused }) =>
        loginNative({ invite, intent: opts.intent, entry })
          .then(() => checkAuthStatus())
          .catch((error) => {
            // Joined in the system browser and came back: say so on the
            // landing page rather than leave it looking like nothing happened.
            if (error instanceof JoinedWaitlist) window.location.replace('/?waitlisted=1')
            else if (error instanceof SignInRefused) window.location.replace('/login?error=invalid_state')
            else console.error('Native login failed:', error)
          }),
      )
      return
    }
    // Joining the waitlist is a Google sign-in too (HUD-54): an admitted
    // account just signs in; anyone else comes back to /waitlist#token=….
    void startWebLogin(invite, opts.intent)
  }

  async function logout() {
    resetAnalytics()
    if (IS_NATIVE) {
      const [{ unregisterPush }, { clearLocationSession }, { clearWidgetSession }, { logoutNative }, { forgetAccountState }] = await Promise.all([
        import('../lib/push'),
        import('../lib/locationCapture'),
        import('../lib/widgetBridge'),
        import('../lib/mobileAuth'),
        import('../lib/signOut'),
      ])
      // Queued uploads go up under this account first, while its token is
      // still here; then everything the device holds for it is dropped.
      await unregisterPush()
      await clearLocationSession()
      await clearWidgetSession()
      await logoutNative()
      await forgetAccountState()
      setUser(null)
      // Reload, as the web does: the query cache is in memory and keyed by
      // nothing but the endpoint, so whoever signed in next on this phone
      // was shown the last person's dashboard until each query refetched.
      window.location.replace('/')
      return
    }
    try {
      const [{ unregisterPush }, { forgetAccountState }] = await Promise.all([
        import('../lib/push'),
        import('../lib/signOut'),
      ])
      // While the session is still valid: the server forgets this browser's
      // push subscription, so the next person here doesn't get them.
      await unregisterPush()
      await fetch('/api/auth/logout', {
        method: 'POST',
        credentials: 'include',
      })
      setUser(null)
      await forgetAccountState()
      // Redirect to login page
      window.location.href = '/login'
    } catch (error) {
      console.error('Logout failed:', error)
    }
  }

  const loginRef = useRef(login)
  loginRef.current = login
  const logoutRef = useRef(logout)
  logoutRef.current = logout
  const stableLogin = useCallback(
    (opts?: { invite?: string; resume?: string; intent?: 'waitlist' }) => loginRef.current(opts),
    [],
  )
  const stableLogout = useCallback(() => logoutRef.current(), [])

  const value = useMemo<AuthContextType>(() => ({
    user,
    isAuthenticated: !!user,
    isLoading,
    login: stableLogin,
    logout: stableLogout,
  }), [user, isLoading, stableLogin, stableLogout])

  return (
    <AuthContext.Provider value={value}>
      {children}
    </AuthContext.Provider>
  )
}

export function useAuth() {
  const context = useContext(AuthContext)
  if (!context) {
    throw new Error('useAuth must be used within an AuthProvider')
  }
  return context
}
