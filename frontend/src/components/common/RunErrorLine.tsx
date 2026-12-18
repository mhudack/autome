import { Link } from 'react-router-dom'

/**
 * Why an insights run (DNA or life) failed, as a fixed sentence keyed on the
 * server's code (backend/services/insight_run_errors.py). The server never
 * sends its error text, which is exception text for the operator.
 *
 * A cancel is not a failure and shows nothing. A code this build doesn't
 * know reads as `failed`.
 */

export type RunErrorCode = 'cancelled' | 'claude_signin_expired' | 'failed'

export const RUN_ERROR_COPY = {
  signinExpired: 'Your Claude sign-in expired. Reconnect Claude in',
  settings: 'Settings',
  failed: "Generation didn't finish.",
} as const

/** The Claude section of Settings (Settings.tsx scrolls to #claude). */
export const CLAUDE_SETTINGS_PATH = '/settings#claude'

export function RunErrorLine({ code, className = '' }: { code: string | null | undefined; className?: string }) {
  if (!code || code === 'cancelled') return null
  const cls = `text-xs text-red-600 dark:text-red-400 ${className}`
  if (code === 'claude_signin_expired') {
    return (
      <p className={cls}>
        {RUN_ERROR_COPY.signinExpired}{' '}
        <Link to={CLAUDE_SETTINGS_PATH} className="underline decoration-dotted underline-offset-2 hover:decoration-solid">
          {RUN_ERROR_COPY.settings}
        </Link>
        .
      </p>
    )
  }
  return <p className={cls}>{RUN_ERROR_COPY.failed}</p>
}
