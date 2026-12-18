import { useState } from 'react'
import {
  useOuraAuthStatus,
  useOuraConnect,
  useOuraDisconnect,
  useOuraSync,
  useOuraSyncStatus,
} from '../../hooks/useOura'
import { relativeTime } from '../../lib/datetime'
import { reportSyncRetry } from '../../lib/deviceConnect'

/**
 * The Oura connection, and the way back into it.
 *
 * The ring stopped syncing on Sep 12 2026 when its refresh token was refused,
 * and nothing said so: `connected` meant "a row exists in oauth_tokens", so
 * the dot stayed green and no Connect button appeared. The only control that
 * led back to an authorisation flow was Disconnect — which deletes every Oura
 * row in the database, 1,452 days of sleep and 335,000 heart-rate samples, to
 * fix an expired token.
 *
 * So: re-authorising is its own button, available whether or not the
 * connection currently works, and it keeps the data. Disconnect is in the
 * footer, says what it destroys, and asks twice.
 */
export function OuraSection() {
  const { data: status, isLoading, refetch } = useOuraAuthStatus()
  const { data: syncStatus } = useOuraSyncStatus()
  const connect = useOuraConnect()
  const disconnect = useOuraDisconnect()
  const sync = useOuraSync()
  const [armed, setArmed] = useState(false)

  const syncing = syncStatus?.running || sync.isPending
  const synced = relativeTime(status?.last_sync)

  const pill =
    'px-2.5 py-1 rounded-full text-[10px] uppercase tracking-[0.12em] transition-colors disabled:opacity-50'
  const outline = `${pill} border border-neutral-200 dark:border-neutral-800 text-neutral-700 dark:text-neutral-200 hover:border-neutral-900 dark:hover:border-white`
  const filled = `${pill} bg-neutral-900 dark:bg-white text-white dark:text-black hover:opacity-80`

  const state = (() => {
    if (isLoading) return { dot: 'animate', line: 'Checking…' }
    if (!status?.has_credentials)
      return { dot: 'off', line: "Oura connections aren't available right now." }
    if (!status.has_token) return { dot: 'off', line: 'Not connected.' }
    if (status.needs_reauth)
      return {
        dot: 'bad',
        line: 'Oura stopped accepting this connection. Re-authorize to resume syncing; your history is kept.',
      }
    return {
      dot: 'good',
      line: synced ? `Connected · synced ${synced}` : 'Connected.',
    }
  })()

  return (
    <div>
      <div className="mb-1 flex items-center justify-between gap-3 flex-wrap">
        <h3 className="text-sm font-semibold text-neutral-900 dark:text-white">Oura Ring</h3>
        <span className="inline-flex items-center gap-2">
          {/* Semantic: connected or not is exactly the hit/miss the theme
              spends colour on. The middle state — expired but renewable — is
              not worth a hue, because nothing is wrong. */}
          <span
            className={`inline-block h-2 w-2 rounded-full shrink-0 ${
              state.dot === 'animate'
                ? 'bg-neutral-300 dark:bg-neutral-700 animate-pulse'
                : state.dot === 'good'
                  ? 'bg-green-500'
                  : state.dot === 'bad'
                    ? 'bg-red-500'
                    : 'bg-neutral-300 dark:bg-neutral-700'
            }`}
          />
        </span>
      </div>

      <p className="text-xs text-neutral-600 dark:text-neutral-300">{state.line}</p>

      {status?.auth_error && (
        <p className="mt-1 text-[10px] tabular-nums text-neutral-400 dark:text-neutral-500 break-words">
          {status.auth_error}
        </p>
      )}

      {status?.has_token && !status.needs_reauth && status.last_token_update && (
        <p className="mt-1 text-[10px] uppercase tracking-[0.14em] tabular-nums text-neutral-400 dark:text-neutral-500">
          Token renewed {relativeTime(status.last_token_update)}
        </p>
      )}

      {syncStatus?.error && (
        <p className="mt-1 text-[10px] text-red-600 dark:text-red-400">{syncStatus.error}</p>
      )}

      <div className="mt-3 flex items-center gap-2 flex-wrap">
        <button
          onClick={() => connect.mutate('settings')}
          disabled={connect.isPending || !status?.has_credentials}
          className={status?.needs_reauth || !status?.has_token ? filled : outline}
        >
          {connect.isPending
            ? 'Opening Oura'
            : status?.has_token
              ? 'Re-authorize'
              : 'Connect Oura'}
        </button>
        {status?.has_token && !status.needs_reauth && (
          <button
            onClick={() => { reportSyncRetry('oura', 'manual'); sync.mutate(undefined) }}
            disabled={syncing}
            className={outline}
          >
            {syncing ? syncStatus?.progress || 'Syncing' : 'Sync now'}
          </button>
        )}
        <button onClick={() => void refetch()} className={outline}>
          Check connection
        </button>
      </div>
      {connect.error && (
        <p className="mt-2 text-xs text-neutral-600 dark:text-neutral-300">{(connect.error as Error).message}</p>
      )}

      {status?.has_token && (
        <div className="mt-4 pt-3 border-t border-neutral-100 dark:border-neutral-800">
          {/* Away from the controls above, because it is not a stronger
              version of Re-authorize — it is the one button here that throws
              away data, and the two were a click apart. */}
          {armed ? (
            <div className="flex items-center gap-2 flex-wrap">
              <span className="text-xs text-neutral-600 dark:text-neutral-300">
                This deletes every Oura reading stored here — sleep, readiness,
                activity, workouts and heart rate — not just the connection.
              </span>
              <button
                onClick={() => { disconnect.mutate(); setArmed(false) }}
                disabled={disconnect.isPending}
                className={`${pill} border border-red-500 text-red-600 dark:text-red-400 hover:bg-red-500 hover:text-white`}
              >
                {disconnect.isPending ? 'Deleting' : 'Delete it all'}
              </button>
              <button onClick={() => setArmed(false)} className={outline}>
                Keep it
              </button>
            </div>
          ) : (
            <button
              onClick={() => setArmed(true)}
              className="text-[10px] uppercase tracking-[0.12em] text-neutral-400 dark:text-neutral-500 hover:text-red-600 dark:hover:text-red-400"
            >
              Disconnect and delete Oura data
            </button>
          )}
        </div>
      )}
    </div>
  )
}
