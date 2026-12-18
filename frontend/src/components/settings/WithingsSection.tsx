import { useState } from 'react'
import {
  useWithingsAuthStatus,
  useWithingsConnect,
  useWithingsDisconnect,
  useWithingsSync,
  useWithingsSyncStatus,
} from '../../hooks/useWithings'
import { relativeTime } from '../../lib/datetime'
import { reportSyncRetry } from '../../lib/deviceConnect'
import { SMALL_BTN_CLS } from './SettingsKit'
import { ACTION_PILL_CLS } from '../common/controls'

/**
 * The Withings connection, alongside Oura's. Same shape, and the same rule:
 * Disconnect deletes every Withings reading stored here (weight, body
 * composition, blood pressure), so it sits apart from the other controls and
 * asks twice. On the Withings page it was a single click next to Sync.
 */
export function WithingsSection() {
  const { data: status, isLoading } = useWithingsAuthStatus()
  const { data: syncStatus } = useWithingsSyncStatus()
  const connect = useWithingsConnect()
  const disconnect = useWithingsDisconnect()
  const sync = useWithingsSync()
  const [armed, setArmed] = useState(false)

  const syncing = syncStatus?.running || sync.isPending
  const synced = relativeTime(status?.last_sync ?? syncStatus?.last_sync ?? null)
  const connected = !!status?.connected

  const line = isLoading
    ? 'Checking…'
    : connected
      ? (synced ? `Connected · synced ${synced}` : 'Connected.')
      : 'Not connected.'

  return (
    <div>
      <div className="mb-1 flex items-center justify-between gap-3 flex-wrap">
        <h3 className="text-sm font-semibold text-neutral-900 dark:text-white">Withings</h3>
        {/* Same semantic dot as Oura: connected or not. */}
        <span className={`inline-block h-2 w-2 rounded-full shrink-0 ${
          isLoading ? 'bg-neutral-300 dark:bg-neutral-700 animate-pulse'
            : connected ? 'bg-green-500' : 'bg-neutral-300 dark:bg-neutral-700'}`} />
      </div>
      <p className="text-xs text-neutral-600 dark:text-neutral-300">{line}</p>
      {syncStatus?.error && (
        <p className="mt-1 text-[10px] text-red-600 dark:text-red-400">{syncStatus.error}</p>
      )}

      <div className="mt-3 flex items-center gap-2 flex-wrap">
        {connected ? (
          <button onClick={() => { reportSyncRetry('withings', 'manual'); sync.mutate(undefined) }} disabled={syncing} className={SMALL_BTN_CLS}>
            {syncing ? syncStatus?.progress || 'Syncing' : 'Sync now'}
          </button>
        ) : (
          <button onClick={() => connect.mutate('settings')} disabled={connect.isPending || isLoading} className={ACTION_PILL_CLS}>
            {connect.isPending ? 'Opening Withings' : 'Connect Withings'}
          </button>
        )}
      </div>
      {connect.error && (
        <p className="mt-2 text-xs text-neutral-600 dark:text-neutral-300">{(connect.error as Error).message}</p>
      )}

      {connected && (
        <div className="mt-4 pt-3 border-t border-neutral-100 dark:border-neutral-800">
          {armed ? (
            <div className="flex items-center gap-2 flex-wrap">
              <span className="text-xs text-neutral-600 dark:text-neutral-300">
                This deletes every Withings reading stored here — weight, body
                composition and blood pressure — not just the connection.
              </span>
              <button
                onClick={() => { disconnect.mutate(); setArmed(false) }}
                disabled={disconnect.isPending}
                className="px-2.5 py-1 rounded-full text-[10px] uppercase tracking-[0.12em] border border-red-500 text-red-600 dark:text-red-400 hover:bg-red-500 hover:text-white disabled:opacity-50"
              >
                {disconnect.isPending ? 'Deleting' : 'Delete it all'}
              </button>
              <button onClick={() => setArmed(false)} className={SMALL_BTN_CLS}>Keep it</button>
            </div>
          ) : (
            <button
              onClick={() => setArmed(true)}
              className="text-[10px] uppercase tracking-[0.12em] text-neutral-400 dark:text-neutral-500 hover:text-red-600 dark:hover:text-red-400"
            >
              Disconnect and delete Withings data
            </button>
          )}
        </div>
      )}
    </div>
  )
}
