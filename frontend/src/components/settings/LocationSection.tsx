import { useEffect, useState } from 'react'
import {
  getLocationStatus, startLocationCapture, stopLocationCapture,
  syncLocationNow, type LocationStatus,
} from '../../lib/locationCapture'
import { IS_NATIVE } from '../../lib/config'
import { Switch } from '../common/Switch'
import { ACTION_PILL_CLS } from '../common/controls'

/** Passive location capture.
 *
 * This screen is the reason the feature does anything: the native plugin has
 * shipped since build 202608161228 and captured nothing, because nothing ever
 * called start(). iOS will not hand out Always authorization without a user
 * action, so there has to be somewhere to take it.
 */
export function LocationSection() {
  const [status, setStatus] = useState<LocationStatus | null>(null)
  const [busy, setBusy] = useState(false)
  const [note, setNote] = useState<string | null>(null)

  const refresh = () => getLocationStatus().then(setStatus)
  useEffect(() => { if (IS_NATIVE) refresh() }, [])

  if (!IS_NATIVE) return null

  const on = !!status?.enabled
  const auth = status?.authorization ?? 'notDetermined'

  const toggle = async (next: boolean) => {
    setBusy(true); setNote(null)
    try {
      if (next) {
        const s = await startLocationCapture()
        setStatus(s)
        if (s.authorization !== 'always') {
          setNote(
            s.authorization === 'denied' || s.authorization === 'restricted'
              ? 'Location is denied for Autome. Turn it on in iOS Settings → Privacy → Location Services.'
              : 'Granted for “While Using” only. iOS delivers background location and visits solely with “Always”, so choose Always when it asks again.',
          )
        }
      } else {
        await stopLocationCapture()
        await refresh()
      }
    } finally { setBusy(false) }
  }

  const syncNow = async () => {
    setBusy(true); setNote(null)
    try {
      const r = await syncLocationNow(true)
      setNote(r ? `Uploaded ${r.uploaded}${r.queued ? `, ${r.queued} still queued` : ''}.` : 'Nothing to send.')
      await refresh()
    } finally { setBusy(false) }
  }

  return (
    <div className="divide-y divide-neutral-100 dark:divide-neutral-800">
      <div className="p-4 sm:p-5 flex items-start justify-between gap-4">
        <div className="min-w-0">
          <div className="text-sm font-semibold text-neutral-900 dark:text-white">Passive location</div>
          <div className="text-xs text-neutral-500 dark:text-neutral-400 mt-0.5">
            Records where you are so day boundaries, the diary and weather follow
            you when you travel. Significant changes and arrivals only — no
            continuous tracking.
          </div>
        </div>
        <Switch checked={on} onChange={toggle} disabled={busy} label="Passive location" />
      </div>

      {on && (
        <div className="p-4 sm:p-5 flex items-center justify-between gap-4">
          <div className="text-xs text-neutral-500 dark:text-neutral-400 space-y-0.5">
            <div>Permission: {auth}</div>
            <div>
              Last fix: {status?.lastFixAt ? new Date(status.lastFixAt).toLocaleString('en-US') : 'none yet'}
            </div>
            {(status?.queuedFixes ?? 0) + (status?.queuedVisits ?? 0) > 0 && (
              <div>Queued: {status?.queuedFixes} fixes, {status?.queuedVisits} visits</div>
            )}
          </div>
          <button onClick={syncNow} disabled={busy} className={`${ACTION_PILL_CLS} shrink-0`}>
            Sync now
          </button>
        </div>
      )}

      {note && (
        <p className="px-4 sm:px-5 py-3 text-xs text-neutral-500 dark:text-neutral-400">{note}</p>
      )}
    </div>
  )
}
