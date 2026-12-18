import { useEffect } from 'react'
import { Link, useNavigate, useSearchParams } from 'react-router-dom'
import { useAuth } from '../contexts/AuthContext'
import { track } from '../lib/analytics'
import { AutomeWordmark } from '../components/common/AutomeMark'

const ERROR_MESSAGES: Record<string, string> = {
  unauthorized_email: "That Google account doesn't have access.",
  access_denied: 'Google sign-in was canceled.',
  invalid_state: "That sign-in didn't finish. Sign in again.",
  app_update_required: 'Update the app in TestFlight to sign in.',
  missing_params: 'Sign-in failed. Please try again.',
  auth_failed: 'Sign-in failed. Please try again.',
}

/**
 * Slim native iOS sign-in screen bundled when VITE_NATIVE_BUILD=1.
 * Avoids shipping the 54 KB web marketing landing page, demo story fixtures,
 * and comparison table inside the Capacitor IPA while keeping every OAuth,
 * waitlist, and error flow intact.
 */
export default function NativeLogin() {
  const { isAuthenticated, isLoading, login } = useAuth()
  const navigate = useNavigate()
  const [searchParams] = useSearchParams()
  const error = searchParams.get('error')
  const waitlisted = searchParams.get('waitlisted') === '1'
  const knownError = error && Object.hasOwn(ERROR_MESSAGES, error) ? error : null

  useEffect(() => {
    if (!waitlisted) return
    try { history.replaceState(history.state, '', window.location.pathname) } catch { /* ignore */ }
  }, [waitlisted])

  useEffect(() => {
    if (!isLoading && isAuthenticated) {
      navigate('/', { replace: true })
    }
  }, [isAuthenticated, isLoading, navigate])

  useEffect(() => {
    if (error) track('landing_sign_in_refused', { reason: knownError ?? 'unknown' })
  }, [error, knownError])

  return (
    <div
      className="min-h-screen bg-neutral-50 dark:bg-neutral-950 text-neutral-900 dark:text-neutral-50 flex flex-col justify-between px-6 py-10"
      style={{
        paddingTop: 'calc(env(safe-area-inset-top, 0px) + 2.5rem)',
        paddingBottom: 'calc(env(safe-area-inset-bottom, 0px) + 2.5rem)',
      }}
    >
      <header className="flex items-center justify-center">
        <AutomeWordmark />
      </header>

      <main className="w-full max-w-sm mx-auto space-y-6">
        <div className="space-y-3 text-center">
          <h1 className="text-xl font-semibold tracking-tight">
            Your genome, blood labs, and daily health in one place.
          </h1>
          <p className="prose-body text-[15px] text-neutral-600 dark:text-neutral-400 mx-auto">
            Sign in with Google to sync Apple Health, review your labs and genetics, and log daily metrics.
          </p>
        </div>

        {waitlisted && (
          <div className="border border-neutral-200 dark:border-neutral-800 rounded-lg px-4 py-3 text-xs text-neutral-700 dark:text-neutral-300 bg-white dark:bg-black">
            You&apos;re on the waitlist. We&apos;ll email you when your account is ready.
          </div>
        )}

        {error && (
          <div className="border border-red-300 dark:border-red-800 rounded-lg px-4 py-3 text-xs text-red-700 dark:text-red-300 bg-white dark:bg-black">
            {knownError ? ERROR_MESSAGES[knownError] : 'Sign-in failed. Please try again.'}
          </div>
        )}

        <div className="space-y-3">
          <button
            type="button"
            onClick={() => {
              track('landing_sign_in_clicked', { placement: 'native_login' }, { beacon: true })
              login()
            }}
            className="w-full px-4 py-3 rounded-lg bg-pine hover:bg-pine-700 text-neutral-50 text-xs uppercase tracking-[0.14em] font-semibold transition-colors"
          >
            Continue with Google
          </button>
          <button
            type="button"
            onClick={() => login({ intent: 'waitlist' })}
            className="w-full px-4 py-2.5 rounded-lg border border-neutral-300 dark:border-neutral-700 text-neutral-700 dark:text-neutral-300 text-xs uppercase tracking-[0.14em] font-medium hover:bg-neutral-100 dark:hover:bg-neutral-900 transition-colors"
          >
            Join the waitlist
          </button>
        </div>
      </main>

      <footer className="flex items-center justify-center gap-6 text-[11px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
        <Link to="/privacy" className="hover:text-neutral-900 dark:hover:text-neutral-100">Privacy</Link>
        <Link to="/terms" className="hover:text-neutral-900 dark:hover:text-neutral-100">Terms</Link>
      </footer>
    </div>
  )
}
