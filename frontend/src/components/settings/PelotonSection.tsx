import { useState } from 'react'
import {
  usePelotonAuthStatus,
  usePelotonConnect,
  usePelotonDisconnect,
  usePelotonSync,
  usePelotonSyncStatus,
} from '../../hooks/usePeloton'
import { relativeTime } from '../../lib/datetime'
import { SMALL_BTN_CLS } from './SettingsKit'
import { ACTION_PILL_CLS, FIELD_CLS, SECONDARY_PILL_CLS, togglePillCls } from '../common/controls'
import { ModalDialog } from '../common/ModalDialog'

/**
 * The Peloton connection, alongside Oura and Withings in Settings → Devices (HUD-572).
 *
 * Connects via Peloton Auth0 password-grant exchange (password is never stored)
 * with a Bearer / refresh token paste fallback for accounts using MFA or SSO.
 * Disconnect deletes every stored Peloton workout and token, so it asks twice.
 */
export function PelotonSection() {
  const { data: status, isLoading } = usePelotonAuthStatus()
  const { data: syncStatus } = usePelotonSyncStatus()
  const connect = usePelotonConnect()
  const disconnect = usePelotonDisconnect()
  const sync = usePelotonSync()

  const [modalOpen, setModalOpen] = useState(false)
  const [method, setMethod] = useState<'password' | 'token'>('password')
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [accessToken, setAccessToken] = useState('')
  const [refreshToken, setRefreshToken] = useState('')
  const [formError, setFormError] = useState<string | null>(null)
  const [armed, setArmed] = useState(false)

  const syncing = !!syncStatus?.running || sync.isPending
  const synced = relativeTime(status?.last_sync ?? syncStatus?.last_sync ?? null)
  const connected = !!status?.connected

  const parts: string[] = []
  if (connected) {
    parts.push(status?.username ? `Connected (@${status.username})` : 'Connected')
    if (status?.workout_count) {
      parts.push(`${status.workout_count.toLocaleString('en-US')} workout${status.workout_count === 1 ? '' : 's'}`)
    }
    if (synced) parts.push(`synced ${synced}`)
  }
  const line = isLoading ? 'Checking…' : connected ? parts.join(' · ') : 'Not connected.'

  const resetModal = () => {
    setPassword('')
    setAccessToken('')
    setRefreshToken('')
    setFormError(null)
    setModalOpen(false)
  }

  const submitConnect = async (e: React.FormEvent) => {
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
      resetModal()
    } catch (err) {
      setFormError(err instanceof Error ? err.message : 'Could not connect to Peloton.')
    }
  }

  return (
    <div>
      <div className="mb-1 flex items-center justify-between gap-3 flex-wrap">
        <h3 className="text-sm font-semibold text-neutral-900 dark:text-white">Peloton</h3>
        <span
          className={`inline-block h-2 w-2 rounded-full shrink-0 ${
            isLoading
              ? 'bg-neutral-300 dark:bg-neutral-700 animate-pulse'
              : connected
                ? 'bg-green-500'
                : 'bg-neutral-300 dark:bg-neutral-700'
          }`}
        />
      </div>
      <p className="text-xs text-neutral-600 dark:text-neutral-300">{line}</p>
      {connected && !status?.has_refresh_token && (
        <p className="mt-1 text-[11px] text-neutral-500 dark:text-neutral-400">
          Connected with an access token only — reconnect with a refresh token when it expires.
        </p>
      )}
      {syncStatus?.error && (
        <p className="mt-1 text-[11px] text-red-600 dark:text-red-400">{syncStatus.error}</p>
      )}

      <div className="mt-3 flex items-center gap-2 flex-wrap">
        {connected ? (
          <>
            <button
              type="button"
              onClick={() => sync.mutate(undefined)}
              disabled={syncing}
              className={`${SMALL_BTN_CLS} min-h-[44px] sm:min-h-0`}
            >
              {syncing ? syncStatus?.progress || 'Syncing' : 'Sync now'}
            </button>
            <button
              type="button"
              onClick={() => {
                setFormError(null)
                setModalOpen(true)
              }}
              className={`${SMALL_BTN_CLS} min-h-[44px] sm:min-h-0`}
            >
              Reconnect
            </button>
          </>
        ) : (
          <button
            type="button"
            onClick={() => {
              setFormError(null)
              setModalOpen(true)
            }}
            disabled={isLoading}
            className={`${ACTION_PILL_CLS} min-h-[44px] sm:min-h-0`}
          >
            Connect Peloton
          </button>
        )}
      </div>

      {connected && (
        <div className="mt-4 pt-3 border-t border-neutral-100 dark:border-neutral-800">
          {armed ? (
            <div className="flex items-center gap-2 flex-wrap">
              <span className="text-xs text-neutral-600 dark:text-neutral-300">
                This deletes every Peloton workout and performance graph stored here — not just the connection.
              </span>
              <button
                type="button"
                onClick={() => {
                  disconnect.mutate()
                  setArmed(false)
                }}
                disabled={disconnect.isPending}
                className="px-2.5 py-1 min-h-[44px] sm:min-h-0 rounded-full text-[10px] uppercase tracking-[0.12em] border border-red-500 text-red-600 dark:text-red-400 hover:bg-red-500 hover:text-white disabled:opacity-50"
              >
                {disconnect.isPending ? 'Deleting' : 'Delete it all'}
              </button>
              <button
                type="button"
                onClick={() => setArmed(false)}
                className={`${SMALL_BTN_CLS} min-h-[44px] sm:min-h-0`}
              >
                Keep it
              </button>
            </div>
          ) : (
            <button
              type="button"
              onClick={() => setArmed(true)}
              className="min-h-[44px] sm:min-h-0 inline-flex items-center text-[10px] uppercase tracking-[0.12em] text-neutral-400 dark:text-neutral-500 hover:text-red-600 dark:hover:text-red-400"
            >
              Disconnect and delete Peloton data
            </button>
          )}
        </div>
      )}

      {modalOpen && (
        <ModalDialog
          mobileSheet
          onClose={resetModal}
          ariaLabel="Connect Peloton"
          className="w-full sm:w-[calc(100%-2rem)] max-w-md"
        >
          <div className="bg-white dark:bg-black rounded-t-2xl sm:rounded-2xl border border-neutral-200 dark:border-neutral-800 w-full overflow-hidden">
            <div className="p-4 border-b border-neutral-200 dark:border-neutral-800 flex items-center justify-between gap-3">
              <div>
                <h2 className="font-body text-base font-semibold text-neutral-900 dark:text-white">
                  Connect Peloton
                </h2>
                <p className="text-xs text-neutral-500 dark:text-neutral-400 mt-0.5">
                  Syncs rides, output, cadence, resistance, and matches Apple Health &amp; Oura.
                </p>
              </div>
              <button
                type="button"
                onClick={resetModal}
                aria-label="Close"
                className="min-h-[44px] min-w-[44px] sm:min-h-0 sm:min-w-0 inline-flex items-center justify-center text-neutral-400 hover:text-neutral-700 dark:hover:text-neutral-200 text-2xl leading-none"
              >
                &times;
              </button>
            </div>

            <form onSubmit={submitConnect} className="p-4 space-y-4">
              <div className="flex gap-2 overflow-x-auto no-scrollbar">
                <button
                  type="button"
                  onClick={() => {
                    setMethod('password')
                    setFormError(null)
                  }}
                  className={`${togglePillCls(method === 'password')} min-h-[44px] sm:min-h-0 shrink-0`}
                >
                  Email &amp; password
                </button>
                <button
                  type="button"
                  onClick={() => {
                    setMethod('token')
                    setFormError(null)
                  }}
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
                      spellCheck={false}
                      value={accessToken}
                      onChange={(e) => setAccessToken(e.target.value)}
                      placeholder="eyJhbGciOi..."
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
                  onClick={resetModal}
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
      )}
    </div>
  )
}
