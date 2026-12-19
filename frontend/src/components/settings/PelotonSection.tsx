import { useState } from 'react'
import {
  usePelotonAuthStatus,
  usePelotonDisconnect,
  usePelotonSync,
  usePelotonSyncStatus,
} from '../../hooks/usePeloton'
import { relativeTime } from '../../lib/datetime'
import { SMALL_BTN_CLS } from './SettingsKit'
import { ACTION_PILL_CLS } from '../common/controls'
import { PelotonConnectModal } from '../devices/PelotonConnectModal'

/**
 * The Peloton connection, alongside Oura, Withings, and RENPHO in Settings → Devices (HUD-572).
 *
 * Connects via Peloton Auth0 password-grant exchange (password is never stored)
 * with a Bearer / refresh token paste fallback for accounts using MFA or SSO.
 * Disconnect deletes every stored Peloton workout and token, so it asks twice.
 */
export function PelotonSection() {
  const { data: status, isLoading } = usePelotonAuthStatus()
  const { data: syncStatus } = usePelotonSyncStatus()
  const disconnect = usePelotonDisconnect()
  const sync = usePelotonSync()

  const [modalOpen, setModalOpen] = useState(false)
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
              onClick={() => setModalOpen(true)}
              className={`${SMALL_BTN_CLS} min-h-[44px] sm:min-h-0`}
            >
              Reconnect
            </button>
          </>
        ) : (
          <button
            type="button"
            onClick={() => setModalOpen(true)}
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
        <PelotonConnectModal
          title={connected ? 'Reconnect Peloton' : 'Connect Peloton'}
          onClose={() => setModalOpen(false)}
        />
      )}
    </div>
  )
}
