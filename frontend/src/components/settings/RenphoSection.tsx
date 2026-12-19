import { useState } from 'react'
import { Link } from 'react-router-dom'
import {
  useRenphoDisconnect,
  useRenphoStatus,
  useRenphoSync,
} from '../../hooks/useRenpho'
import { relativeTime } from '../../lib/datetime'
import { SMALL_BTN_CLS } from './SettingsKit'
import { ACTION_PILL_CLS } from '../common/controls'
import { RenphoConnectModal } from '../devices/RenphoConnectModal'

/**
 * The RENPHO Health cloud connection, alongside Oura, Withings, and Peloton
 * in Settings → Devices.
 *
 * Disconnect removes the stored session token and keeps previously imported
 * scale readings. Historical CSV import lives under Add Data → Sources.
 */
export function RenphoSection() {
  const { data: status, isLoading, isError, refetch } = useRenphoStatus()
  const sync = useRenphoSync()
  const disconnect = useRenphoDisconnect()

  const [modalOpen, setModalOpen] = useState(false)
  const [armed, setArmed] = useState(false)
  const [message, setMessage] = useState<string | null>(null)

  const connected = !!status?.connected
  const synced = relativeTime(status?.synced_at ?? null)

  const line = isLoading
    ? 'Checking…'
    : isError
      ? 'Could not check RENPHO connection.'
      : connected
        ? (synced ? `Connected · synced ${synced}` : 'Connected.')
        : 'Not connected.'

  const handleSync = async () => {
    setMessage(null)
    try {
      const res = await sync.mutateAsync()
      setMessage(`Synced ${res.count} readings. Added ${res.added} new.`)
    } catch (err) {
      setMessage(err instanceof Error ? err.message : 'Could not sync RENPHO.')
    }
  }

  const handleDisconnect = async () => {
    setMessage(null)
    try {
      await disconnect.mutateAsync()
      setArmed(false)
      setMessage('Disconnected. Imported readings were kept.')
    } catch (err) {
      setMessage(err instanceof Error ? err.message : 'Could not disconnect RENPHO.')
    }
  }

  return (
    <div>
      <div className="mb-1 flex items-center justify-between gap-3 flex-wrap">
        <h3 className="text-sm font-semibold text-neutral-900 dark:text-white">RENPHO</h3>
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

      {message && (
        <p role="status" className="mt-1 text-[11px] text-neutral-600 dark:text-neutral-300">
          {message}
        </p>
      )}

      <div className="mt-3 flex items-center gap-2 flex-wrap">
        {connected ? (
          <>
            <button
              type="button"
              onClick={() => void handleSync()}
              disabled={sync.isPending}
              className={`${SMALL_BTN_CLS} min-h-[44px] sm:min-h-0`}
            >
              {sync.isPending ? 'Syncing' : 'Sync now'}
            </button>
            <button
              type="button"
              onClick={() => {
                setMessage(null)
                setModalOpen(true)
              }}
              className={`${SMALL_BTN_CLS} min-h-[44px] sm:min-h-0`}
            >
              Sign in again
            </button>
          </>
        ) : (
          <button
            type="button"
            onClick={() => {
              setMessage(null)
              setModalOpen(true)
            }}
            disabled={isLoading}
            className={`${ACTION_PILL_CLS} min-h-[44px] sm:min-h-0`}
          >
            Connect RENPHO
          </button>
        )}
        {isError && (
          <button
            type="button"
            onClick={() => void refetch()}
            className={`${SMALL_BTN_CLS} min-h-[44px] sm:min-h-0`}
          >
            Retry
          </button>
        )}
        <Link
          to="/upload?import=renpho"
          className={`${SMALL_BTN_CLS} min-h-[44px] sm:min-h-0 inline-flex items-center`}
        >
          Import CSV
        </Link>
      </div>

      {connected && (
        <div className="mt-4 pt-3 border-t border-neutral-100 dark:border-neutral-800">
          {armed ? (
            <div className="flex items-center gap-2 flex-wrap">
              <span className="text-xs text-neutral-600 dark:text-neutral-300">
                Disconnects your RENPHO Health account. Previously imported scale readings stay in Autome.
              </span>
              <button
                type="button"
                onClick={() => void handleDisconnect()}
                disabled={disconnect.isPending}
                className="px-2.5 py-1 min-h-[44px] sm:min-h-0 rounded-full text-[10px] uppercase tracking-[0.12em] border border-red-500 text-red-600 dark:text-red-400 hover:bg-red-500 hover:text-white disabled:opacity-50"
              >
                {disconnect.isPending ? 'Disconnecting' : 'Disconnect'}
              </button>
              <button
                type="button"
                onClick={() => setArmed(false)}
                className={`${SMALL_BTN_CLS} min-h-[44px] sm:min-h-0`}
              >
                Cancel
              </button>
            </div>
          ) : (
            <button
              type="button"
              onClick={() => setArmed(true)}
              className="min-h-[44px] sm:min-h-0 inline-flex items-center text-[10px] uppercase tracking-[0.12em] text-neutral-400 dark:text-neutral-500 hover:text-red-600 dark:hover:text-red-400"
            >
              Disconnect RENPHO
            </button>
          )}
        </div>
      )}

      {modalOpen && (
        <RenphoConnectModal
          title={connected ? 'Sign in to RENPHO' : 'Connect RENPHO'}
          onClose={() => setModalOpen(false)}
          onSuccess={(res) => setMessage(`Synced ${res.count} readings. Added ${res.added} new.`)}
        />
      )}
    </div>
  )
}
