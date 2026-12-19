import { useState } from 'react'
import { usePelotonConnect } from '../../hooks/usePeloton'
import { ACTION_PILL_CLS, FIELD_CLS, SECONDARY_PILL_CLS, togglePillCls } from '../common/controls'
import { ModalDialog } from '../common/ModalDialog'

/**
 * Shared modal for connecting or reconnecting a Peloton account.
 * Used from Settings → Devices, Add Data → Connections, and the Workouts empty state.
 */
export function PelotonConnectModal({
  onClose,
  title = 'Connect Peloton',
}: {
  onClose: () => void
  title?: string
}) {
  const connect = usePelotonConnect()
  const [method, setMethod] = useState<'password' | 'token'>('password')
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [accessToken, setAccessToken] = useState('')
  const [refreshToken, setRefreshToken] = useState('')
  const [formError, setFormError] = useState<string | null>(null)

  const clearSecrets = () => {
    setPassword('')
    setAccessToken('')
    setRefreshToken('')
  }

  const handleClose = () => {
    if (connect.isPending) return
    clearSecrets()
    connect.reset()
    onClose()
  }

  const submit = async (e: React.FormEvent) => {
    e.preventDefault()
    setFormError(null)
    try {
      if (method === 'password') {
        if (!username.trim() || !password) {
          setFormError('Enter your Peloton email/username and password.')
          return
        }
        await connect.mutateAsync({ method: 'password', username: username.trim(), password })
      } else {
        if (!accessToken.trim() && !refreshToken.trim()) {
          setFormError('Paste a Peloton Bearer access token or refresh token.')
          return
        }
        await connect.mutateAsync({
          method: 'token',
          access_token: accessToken.trim() || undefined,
          refresh_token: refreshToken.trim() || undefined,
        })
      }
      clearSecrets()
      connect.reset()
      onClose()
    } catch (err) {
      clearSecrets()
      connect.reset()
      setFormError(err instanceof Error ? err.message : 'Could not connect to Peloton.')
    }
  }

  return (
    <ModalDialog
      mobileSheet
      onClose={handleClose}
      ariaLabel={title}
      className="w-full sm:w-[calc(100%-2rem)] max-w-md"
    >
      <div className="bg-white dark:bg-black rounded-t-2xl sm:rounded-2xl border border-neutral-200 dark:border-neutral-800 w-full overflow-hidden">
        <div className="p-4 border-b border-neutral-200 dark:border-neutral-800 flex items-center justify-between gap-3">
          <div>
            <h2 className="font-body text-base font-semibold text-neutral-900 dark:text-white">
              {title}
            </h2>
            <p className="text-xs text-neutral-500 dark:text-neutral-400 mt-0.5">
              Syncs rides, output, cadence, resistance, and matches Apple Health &amp; Oura.
            </p>
          </div>
          <button
            type="button"
            onClick={handleClose}
            disabled={connect.isPending}
            aria-label="Close"
            className="min-h-[44px] min-w-[44px] sm:min-h-0 sm:min-w-0 inline-flex items-center justify-center text-neutral-400 hover:text-neutral-700 dark:hover:text-neutral-200 text-2xl leading-none disabled:opacity-50"
          >
            &times;
          </button>
        </div>

        <form onSubmit={submit} className="p-4 space-y-4">
          <div className="flex gap-2 overflow-x-auto no-scrollbar">
            <button
              type="button"
              onClick={() => {
                setMethod('password')
                clearSecrets()
                setFormError(null)
              }}
              disabled={connect.isPending}
              className={`${togglePillCls(method === 'password')} min-h-[44px] sm:min-h-0 shrink-0`}
            >
              Email &amp; password
            </button>
            <button
              type="button"
              onClick={() => {
                setMethod('token')
                clearSecrets()
                setFormError(null)
              }}
              disabled={connect.isPending}
              className={`${togglePillCls(method === 'token')} min-h-[44px] sm:min-h-0 shrink-0`}
            >
              Bearer / refresh token
            </button>
          </div>

          {method === 'password' ? (
            <div className="space-y-3">
              <div>
                <label
                  htmlFor="peloton-username"
                  className="block text-[10px] font-semibold uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400 mb-1"
                >
                  Email or username
                </label>
                <input
                  id="peloton-username"
                  type="text"
                  autoComplete="username"
                  autoCapitalize="none"
                  spellCheck={false}
                  value={username}
                  onChange={(e) => setUsername(e.target.value)}
                  placeholder="Peloton email or username"
                  disabled={connect.isPending}
                  className={`${FIELD_CLS} w-full text-base sm:text-sm`}
                />
              </div>
              <div>
                <label
                  htmlFor="peloton-password"
                  className="block text-[10px] font-semibold uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400 mb-1"
                >
                  Password
                </label>
                <input
                  id="peloton-password"
                  type="password"
                  autoComplete="current-password"
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  placeholder="Peloton password"
                  disabled={connect.isPending}
                  className={`${FIELD_CLS} w-full text-base sm:text-sm`}
                />
              </div>
              <p className="text-[11px] leading-relaxed text-neutral-500 dark:text-neutral-400">
                Exchanged once with Peloton Auth0 for a session token. Your password is never stored.
                If your account uses MFA or SSO, switch to the Bearer / refresh token tab.
              </p>
            </div>
          ) : (
            <div className="space-y-3">
              <div>
                <label
                  htmlFor="peloton-access-token"
                  className="block text-[10px] font-semibold uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400 mb-1"
                >
                  Bearer access token (optional if refresh token provided)
                </label>
                <textarea
                  id="peloton-access-token"
                  rows={3}
                  autoComplete="off"
                  spellCheck={false}
                  value={accessToken}
                  onChange={(e) => setAccessToken(e.target.value)}
                  placeholder="eyJhbGciOi..."
                  disabled={connect.isPending}
                  className={`${FIELD_CLS} w-full text-base sm:text-xs font-mono`}
                />
              </div>
              <div>
                <label
                  htmlFor="peloton-refresh-token"
                  className="block text-[10px] font-semibold uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400 mb-1"
                >
                  Refresh token (recommended for automatic hourly sync)
                </label>
                <input
                  id="peloton-refresh-token"
                  type="password"
                  autoComplete="off"
                  spellCheck={false}
                  value={refreshToken}
                  onChange={(e) => setRefreshToken(e.target.value)}
                  placeholder="Auth0 refresh_token"
                  disabled={connect.isPending}
                  className={`${FIELD_CLS} w-full text-base sm:text-xs font-mono`}
                />
              </div>
              <p className="text-[11px] leading-relaxed text-neutral-500 dark:text-neutral-400">
                Copy from an active session on members.onepeloton.com (Network → auth.onepeloton.com/oauth/token).
              </p>
            </div>
          )}

          {formError && (
            <p className="text-xs text-red-600 dark:text-red-400 leading-relaxed">{formError}</p>
          )}

          <div className="flex items-center justify-end gap-2 pt-2 border-t border-neutral-100 dark:border-neutral-800">
            <button
              type="button"
              onClick={handleClose}
              disabled={connect.isPending}
              className={`${SECONDARY_PILL_CLS} flex-1 sm:flex-none min-h-[44px] sm:min-h-0`}
            >
              Cancel
            </button>
            <button
              type="submit"
              disabled={connect.isPending}
              className={`${ACTION_PILL_CLS} flex-1 sm:flex-none min-h-[44px] sm:min-h-0 disabled:opacity-50`}
            >
              {connect.isPending ? 'Connecting…' : 'Connect'}
            </button>
          </div>
        </form>
      </div>
    </ModalDialog>
  )
}
