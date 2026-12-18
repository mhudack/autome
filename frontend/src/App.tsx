import { lazy, Suspense, useEffect, useRef } from 'react'
import { Routes, Route, Navigate, useLocation } from 'react-router-dom'
import { LoadingSpinner } from './components/common/LoadingSpinner'
import { useAuth } from './contexts/AuthContext'
import { identify, resetAnalytics, trackPageview } from './lib/analytics'
import { api } from './lib/api'
import { IS_NATIVE } from './lib/config'
import { hadSession, SESSION_HINT } from './lib/earlyAuth'

// Lazy-loaded so returning signed-in users (hadSession() === true) never pay
// for the landing page (~89 kB src) in the entry bundle. Native iOS builds
// (VITE_NATIVE_BUILD=1) tree-shake the web marketing landing page and bundle
// only the slim NativeLogin screen.
const Login = lazy(() =>
  import.meta.env.VITE_NATIVE_BUILD === '1'
    ? import('./pages/NativeLogin')
    : import('./pages/Login'),
)

// Native deep links only run on Capacitor iOS; keep them (and deviceConnect)
// out of the web entry bundle.
const NativeDeepLinks = lazy(() =>
  import('./components/NativeDeepLinks').then(m => ({ default: m.NativeDeepLinks })),
)

// Everything but the landing page is a separate chunk (see AppRoutes): the
// signed-out home is the first thing a stranger sees, and it shouldn't wait
// on every chart, editor and genome browser in the app before showing a word.
const AppRoutes = lazy(() => import('./AppRoutes'))
// Public and signed-out like the landing page, but its own chunk: only
// someone who asks for the waitlist downloads the form. Native iOS builds open
// the waitlist in the system browser, so tree-shake this chunk out of the IPA.
const Waitlist = import.meta.env.VITE_NATIVE_BUILD === '1'
  ? null
  : lazy(() => import('./pages/Waitlist'))
// A shared biological-age card (HUD-41): public, the token is the credential.
const SharedBioAge = lazy(() => import('./pages/SharedBioAge'))
// Public legal pages: lightweight standalone chunks so signed-out visitors and
// platform reviewers don't download the authenticated app bundle.
const PrivacyPolicy = lazy(() => import('./pages/PrivacyPolicy').then(m => ({ default: m.PrivacyPolicy })))
const TermsOfService = lazy(() => import('./pages/TermsOfService').then(m => ({ default: m.TermsOfService })))

function Spinner() {
  return <div className="min-h-screen flex items-center justify-center"><LoadingSpinner size="lg" /></div>
}

function App() {
  const { isAuthenticated, isLoading, user } = useAuth()
  const { pathname } = useLocation()

  // One pageview per route, by its shape (lib/analytics scrubs the rest).
  useEffect(() => { trackPageview(pathname) }, [pathname])

  // Tie events to the account once we know it, by its analytics id (never
  // the email or name, HUD-125); forget it on sign-out — only then, so an
  // anonymous visitor keeps one id across visits. Keyed on the email only
  // to notice a different person signing in; the email isn't sent.
  const identified = useRef<string | null>(null)
  useEffect(() => {
    if (isLoading) return
    if (user?.email) {
      if (identified.current !== user.email) {
        const email = user.email
        let cancelled = false
        const run = () => {
          if (cancelled || identified.current === email) return
          identified.current = email
          api.get<{ analytics_id?: string | null }>('/api/me/analytics-id')
            .then(r => { if (!cancelled) identify(r?.analytics_id) })
            .catch(() => { /* stays anonymous */ })
        }
        const w = window as Window & {
          requestIdleCallback?: (cb: () => void, opts?: { timeout: number }) => number
          cancelIdleCallback?: (id: number) => void
        }
        if (typeof w.requestIdleCallback === 'function') {
          const id = w.requestIdleCallback(run, { timeout: 2500 })
          return () => { cancelled = true; w.cancelIdleCallback?.(id) }
        }
        const t = window.setTimeout(run, 1500)
        return () => { cancelled = true; window.clearTimeout(t) }
      }
    } else if (identified.current) {
      resetAnalytics()
      identified.current = null
    }
  }, [isLoading, user?.email])

  useEffect(() => {
    if (isLoading) return
    try {
      if (isAuthenticated) localStorage.setItem(SESSION_HINT, '1')
      else localStorage.removeItem(SESSION_HINT)
    } catch { /* private mode: the hint just isn't kept */ }
  }, [isAuthenticated, isLoading])

  // The landing page lives at `/` for anyone signed out, not only /login.
  const landingAtRoot = pathname === '/' && !isAuthenticated && (!isLoading || !hadSession())

  return (
    <>
      {IS_NATIVE && <Suspense fallback={null}><NativeDeepLinks /></Suspense>}
      <Routes>
        <Route path="/login" element={<Suspense fallback={<Spinner />}><Login /></Suspense>} />
        <Route
          path="/waitlist"
          element={
            Waitlist
              ? <Suspense fallback={<Spinner />}><Waitlist /></Suspense>
              : <Navigate to="/login" replace />
          }
        />
        <Route path="/privacy" element={<Suspense fallback={<Spinner />}><PrivacyPolicy /></Suspense>} />
        <Route path="/privacy/:version" element={<Navigate to="/privacy" replace />} />
        <Route path="/terms" element={<Suspense fallback={<Spinner />}><TermsOfService /></Suspense>} />
        <Route path="/terms/:version" element={<Navigate to="/terms" replace />} />
        <Route path="/s/:token" element={<Suspense fallback={<Spinner />}><SharedBioAge /></Suspense>} />
        <Route
          path="*"
          element={
            landingAtRoot
              ? <Suspense fallback={<Spinner />}><Login /></Suspense>
              : <Suspense fallback={<Spinner />}><AppRoutes /></Suspense>
          }
        />
      </Routes>
    </>
  )
}

export default App
