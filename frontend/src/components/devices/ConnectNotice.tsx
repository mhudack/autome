import { useEffect, useState } from 'react'
import { Link, useLocation, useSearchParams } from 'react-router-dom'
import { SMALL_BTN_CLS } from '../settings/SettingsKit'
import {
  captureConnectReturn, clearConnectLanding, connectLanding, connectReturnPath,
  DEVICE_NAME, DEVICE_PAGE, placeName, reportFirstDataSeen, reportSyncRetry,
  type ConnectLanding, type Device,
} from '../../lib/deviceConnect'

/** What both sync-status endpoints return. `state` and `first_sync_complete`
 *  are the durable fields (they survive a server reload, where the in-memory
 *  `running`/`progress` don't); older responses won't have them. */
interface SyncStatus {
  running: boolean
  progress: string
  error: string | null
  last_sync?: string | null
  state?: 'running' | 'complete' | 'interrupted' | 'failed' | 'idle' | null
  first_sync?: boolean
  history_complete?: boolean
}

type Outcome = 'running' | 'complete' | 'stopped'

/** Where this connect's first import stands. A sync can finish before the
 *  page first asks (a small account), so "stopped running with a result"
 *  counts as finished even if it was never seen running. */
function outcomeOf(sync: SyncStatus | undefined): Outcome {
  if (!sync) return 'running'
  if (sync.state === 'interrupted' || sync.state === 'failed') return 'stopped'
  if (sync.state === 'complete') return 'complete'
  if (sync.state === 'running' || sync.running) return 'running'
  if (sync.error) return 'stopped'
  if (sync.progress === 'Complete' || sync.last_sync) return 'complete'
  return 'running'
}

/** Why a connection didn't happen. Only the codes the server sends get their
 *  own sentence; anything else in the URL gets the generic one, never echoed. */
function errorText(device: Device, code: string | undefined): string {
  const name = DEVICE_NAME[device]
  const known: Record<string, string> = {
    already_linked: `This ${name} account is connected to another Autome account. A ${name} account can connect to one Autome account.`,
    access_denied: `Access wasn't allowed in ${name}. Nothing was connected.`,
    provider_error: `${name} had a problem completing the sign-in. Try connecting again.`,
    token_exchange_failed: `${name} didn't complete the sign-in. Try connecting again.`,
    no_code: `${name} didn't complete the sign-in. Try connecting again.`,
    unknown_user: `${name} didn't complete the sign-in. Try connecting again.`,
    invalid_state: 'The sign-in expired or was finished in a different browser. Try connecting again.',
    confirm_failed: "Connecting didn't finish in the app. Try connecting again.",
  }
  return (code && known[code]) || "Sign-in didn't complete. Try connecting again."
}

/** "(3 of 9)" → 3: how far the first sync has got. */
function stepOf(progress: string | undefined): number | null {
  const m = progress?.match(/\((\d+) of \d+\)/)
  return m ? Number(m[1]) : null
}

/**
 * Back from a device's sign-in. Shown on the device's page, and on the
 * dashboard for a connect started from the setup checklist.
 *
 * On arrival it takes the server's `connected`/`error` params out of the URL
 * (reporting device_connect_returned once) and keeps what they said for this
 * session. Connected: the first sync is already running — it says so and
 * shows where it is (unless `progressElsewhere`, where the checklist shows
 * it), then that it's done, with the way back to where the person started.
 * Refused: it says why. People used to come back to a page where nothing
 * appeared to have happened.
 */
export function ConnectNotice({ device, sync, onSyncNow, progressElsewhere = false }: {
  device: Device
  sync: SyncStatus | undefined
  onSyncNow?: () => void
  progressElsewhere?: boolean
}) {
  const [params, setParams] = useSearchParams()
  const { pathname } = useLocation()
  const [landing, setLanding] = useState<ConnectLanding | null>(() => connectLanding(device))

  useEffect(() => {
    const cleaned = captureConnectReturn(device, params, pathname === DEVICE_PAGE[device])
    if (cleaned) {
      setLanding(connectLanding(device))
      setParams(cleaned, { replace: true })
    }
  }, [device, params, pathname, setParams])

  const outcome = outcomeOf(sync)
  const finished = outcome !== 'running'
  useEffect(() => {
    if (landing?.outcome !== 'connected' || !sync) return
    // Sleep (or the first collection) is saved once the sync moves past step 1.
    const step = stepOf(sync.progress)
    if ((step !== null && step >= 2) || outcomeOf(sync) === 'complete') reportFirstDataSeen(device)
  }, [landing, sync, device])

  if (!landing) return null

  const back = connectReturnPath(device)
  const dismiss = () => { clearConnectLanding(device); setLanding(null) }
  const name = DEVICE_NAME[device]
  const isError = landing.outcome === 'error'
  const failed = outcome === 'stopped'

  const title = isError ? `${name} wasn't connected`
    : !finished ? `${name} connected.`
    : failed ? `${name} connected. Import stopped.`
    : `${name} connected. Import complete.`
  const progress = sync?.progress && sync.progress !== 'Complete' && sync.progress !== 'Failed'
    ? sync.progress : `Connecting to ${name}…`
  const body = isError ? errorText(device, landing.error)
    : !finished && !progressElsewhere ? progress
    : null

  return (
    <section className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-4 sm:p-5 flex items-start justify-between gap-4 flex-wrap">
      <div className="min-w-0">
        <div className="flex items-center gap-2">
          {!isError && !finished && (
            <span className="inline-block h-2 w-2 rounded-full bg-neutral-900 dark:bg-white animate-pulse shrink-0" />
          )}
          <h2 className="text-sm font-semibold text-neutral-900 dark:text-white">{title}</h2>
        </div>
        {body && <p className="mt-1 text-sm text-neutral-600 dark:text-neutral-300">{body}</p>}
      </div>
      <div className="shrink-0 flex items-center gap-3">
        {failed && onSyncNow && (
          <button type="button" className={SMALL_BTN_CLS}
            onClick={() => { reportSyncRetry(device, 'failed'); onSyncNow() }}>
            Sync now
          </button>
        )}
        {back && (finished || isError) && (
          <Link to={back} className={SMALL_BTN_CLS}>Back to {placeName(back)}</Link>
        )}
        {(finished || isError) && (
          <button type="button" onClick={dismiss}
            className="text-[10px] uppercase tracking-[0.12em] text-neutral-400 hover:text-neutral-900 dark:hover:text-white">
            Dismiss
          </button>
        )}
      </div>
    </section>
  )
}

/** True while this session is showing a just-connected device's first
 *  import, so the page's own empty state doesn't repeat the progress line. */
export function isJustConnected(device: Device, sync: SyncStatus | undefined): boolean {
  const landing = connectLanding(device)
  return landing?.outcome === 'connected' && !!sync?.running
}
