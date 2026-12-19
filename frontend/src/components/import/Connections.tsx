import { useEffect, useState, type ReactNode } from 'react'
import { Link } from 'react-router-dom'
import { useOuraAuthStatus, useOuraConnect } from '../../hooks/useOura'
import { useWithingsAuthStatus, useWithingsConnect } from '../../hooks/useWithings'
import { useRenphoStatus } from '../../hooks/useRenpho'
import { usePelotonAuthStatus } from '../../hooks/usePeloton'
import { useGenomeConnect } from '../../hooks/useGenomeConnect'
import { useGenomeSource } from '../../hooks/useGenomeSource'
import { useFeatures } from '../../hooks/useFeatures'
import { GENOME_COMPUTER_URL, GenomeOrderCard, useOrderGenome } from '../genome/GenomeOrder'
import { IS_NATIVE } from '../../lib/config'
import { isAppleHealthConnected, setVitalsEnabled } from '../../lib/healthVitals'
import { useAppleHealthStatus } from '../../hooks/useAppleHealth'
import { useQueryClient } from '@tanstack/react-query'
import { relativeTime } from '../../lib/datetime'
import { SECONDARY_PILL_CLS } from '../common/EmptyState'
import { PelotonConnectModal } from '../devices/PelotonConnectModal'
import { RenphoConnectModal } from '../devices/RenphoConnectModal'

/**
 * Add data's live connections card (HUD-78 §1.3): mirrors the exact canonical
 * set of integrations in Settings → Devices (Oura, Withings, RENPHO, Peloton,
 * Apple Health).
 *
 * Unconnected integrations can be connected right here; connected ones show
 * sync status and link straight to Settings → Devices for sync, reconnect, or
 * disconnect so management controls never diverge across two pages.
 */

/** Fixed copy for a connect that didn't start; the error's own text is never
 *  shown. On iOS the one way it fails is no sign-in link from the server. */
function connectFailed(name: string, err: unknown): string | null {
  if (!err) return null
  return IS_NATIVE
    ? `Connecting ${name} isn't available in the iPhone app. Connect it on the web.`
    : `Connecting ${name} didn't start. Try again.`
}

const ROW = 'px-4 py-3 flex items-center justify-between gap-3 min-h-[52px]'
const TITLE = 'text-sm font-semibold text-neutral-900 dark:text-white'

function ConnectedStatus({
  last,
  needsReauth = false,
}: {
  last: string | null | undefined
  needsReauth?: boolean
}) {
  const ago = relativeTime(last)
  return (
    <span className="inline-flex items-center gap-1.5 text-xs text-neutral-500 dark:text-neutral-400 tabular-nums">
      <span
        aria-hidden
        className={`h-1.5 w-1.5 rounded-full shrink-0 ${
          needsReauth ? 'bg-red-500' : 'bg-green-500'
        }`}
      />
      {needsReauth
        ? 'Reconnect needed'
        : `Connected${ago ? ` · synced ${ago}` : ''}`}
    </span>
  )
}

function Row({
  title,
  status,
  children,
  note,
}: {
  title: string
  status?: ReactNode
  children: ReactNode
  note?: string | null
}) {
  return (
    <div>
      <div className={ROW}>
        <div className="min-w-0">
          <div className={TITLE}>{title}</div>
          {status && <div className="mt-0.5">{status}</div>}
        </div>
        <div className="shrink-0">{children}</div>
      </div>
      {note && <p className="px-4 pb-3 -mt-1 text-xs text-neutral-600 dark:text-neutral-300">{note}</p>}
    </div>
  )
}

export function Connections() {
  const oura = useOuraAuthStatus()
  const withings = useWithingsAuthStatus()
  const renpho = useRenphoStatus()
  const peloton = usePelotonAuthStatus()
  const ouraConnect = useOuraConnect()
  const withingsConnect = useWithingsConnect()
  const genome = useGenomeConnect()
  const genomeSource = useGenomeSource()
  const { data: features, isLoading: featuresLoading } = useFeatures()
  const ordering = useOrderGenome()

  const [renphoModalOpen, setRenphoModalOpen] = useState(false)
  const [pelotonModalOpen, setPelotonModalOpen] = useState(false)
  const [appleHealth, setAppleHealth] = useState<boolean | null>(IS_NATIVE ? null : false)
  const [appleBusy, setAppleBusy] = useState(false)
  const [appleNote, setAppleNote] = useState<string | null>(null)
  const appleStatus = useAppleHealthStatus()
  const queryClient = useQueryClient()

  useEffect(() => {
    if (!IS_NATIVE) return
    void isAppleHealthConnected().then(setAppleHealth).catch(() => setAppleHealth(false))
  }, [])

  // Connecting is the moment the permission sheet appears: read-only, the
  // eight types, then a 90-day backfill. An empty result is said as such —
  // HealthKit doesn't tell a refused read from no data.
  const connectAppleHealth = async () => {
    setAppleBusy(true)
    setAppleNote(null)
    try {
      const r = await setVitalsEnabled(true)
      setAppleHealth(true)
      if (r && (!r.ok || r.found === 0)) setAppleNote(r.detail)
      void queryClient.invalidateQueries({ queryKey: ['apple-health-status'] })
      void queryClient.invalidateQueries({ queryKey: ['vitals-summary'] })
    } finally {
      setAppleBusy(false)
    }
  }

  const g = genome.data
  const c = g?.connection
  const orderUnderWay = !!(g?.available && c?.connected && !c.imported_at && c.status !== 'expired')
  const canOrder = !!features?.order_genome && !!(g?.available && g.can_order && !g.has_genome && !orderUnderWay)
  const recommendWgs = (
    !canOrder
    && !orderUnderWay
    && !genomeSource.isLoading && !!genomeSource.data && !genomeSource.hasWgs
    && !genome.isLoading && !featuresLoading
  )
  const go = { entry: 'add_data' as const, returnTo: '/upload' }

  const appleConnected = Boolean((appleStatus.data?.connected && (!IS_NATIVE || appleHealth)) || (IS_NATIVE && appleHealth))

  return (
    <section id="connections" className="space-y-2 scroll-mt-24">
      <div className="flex items-baseline justify-between gap-2">
        <h2 className="text-[10px] uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500">
          Connections
        </h2>
        <Link
          to="/settings#devices"
          className="text-[10px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400 hover:text-neutral-900 dark:hover:text-white transition-colors"
        >
          Manage in Settings →
        </Link>
      </div>
      <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 divide-y divide-neutral-100 dark:divide-neutral-900">
        <Row
          title="Oura Ring"
          status={
            oura.data?.connected || oura.data?.needs_reauth ? (
              <ConnectedStatus
                last={oura.data.last_sync}
                needsReauth={Boolean(oura.data.needs_reauth)}
              />
            ) : undefined
          }
          note={connectFailed('Oura', ouraConnect.error)}
        >
          {oura.data?.connected || oura.data?.needs_reauth ? (
            <Link to="/settings#device-oura" className={SECONDARY_PILL_CLS}>
              Manage
            </Link>
          ) : (
            <button
              type="button"
              className={SECONDARY_PILL_CLS}
              disabled={oura.isLoading || ouraConnect.isPending}
              onClick={() => ouraConnect.mutate(go)}
            >
              Connect
            </button>
          )}
        </Row>

        <Row
          title="Withings"
          status={withings.data?.connected ? <ConnectedStatus last={withings.data.last_sync} /> : undefined}
          note={connectFailed('Withings', withingsConnect.error)}
        >
          {withings.data?.connected ? (
            <Link to="/settings#device-withings" className={SECONDARY_PILL_CLS}>
              Manage
            </Link>
          ) : (
            <button
              type="button"
              className={SECONDARY_PILL_CLS}
              disabled={withings.isLoading || withingsConnect.isPending}
              onClick={() => withingsConnect.mutate(go)}
            >
              Connect
            </button>
          )}
        </Row>

        <Row
          title="RENPHO"
          status={renpho.data?.connected ? <ConnectedStatus last={renpho.data.synced_at} /> : undefined}
        >
          {renpho.data?.connected ? (
            <Link to="/settings#device-renpho" className={SECONDARY_PILL_CLS}>
              Manage
            </Link>
          ) : (
            <button
              type="button"
              className={SECONDARY_PILL_CLS}
              disabled={renpho.isLoading}
              onClick={() => setRenphoModalOpen(true)}
            >
              Connect
            </button>
          )}
        </Row>

        <Row
          title="Peloton"
          status={peloton.data?.connected ? <ConnectedStatus last={peloton.data.last_sync} /> : undefined}
        >
          {peloton.data?.connected ? (
            <Link to="/settings#device-peloton" className={SECONDARY_PILL_CLS}>
              Manage
            </Link>
          ) : (
            <button
              type="button"
              className={SECONDARY_PILL_CLS}
              disabled={peloton.isLoading}
              onClick={() => setPelotonModalOpen(true)}
            >
              Connect
            </button>
          )}
        </Row>

        <Row
          title="Apple Health"
          status={appleConnected ? <ConnectedStatus last={appleStatus.data?.last_sync ?? null} /> : undefined}
          note={appleNote}
        >
          {appleConnected ? (
            <Link to="/settings#device-apple-health" className={SECONDARY_PILL_CLS}>
              Manage
            </Link>
          ) : !IS_NATIVE ? (
            <span className="text-xs text-neutral-500 dark:text-neutral-400 text-right">
              Open Autome on your iPhone to connect.
            </span>
          ) : (
            <button
              type="button"
              className={SECONDARY_PILL_CLS}
              disabled={appleBusy || appleHealth === null}
              onClick={() => void connectAppleHealth()}
            >
              {appleBusy ? 'Connecting…' : 'Connect'}
            </button>
          )}
        </Row>

        {canOrder && (
          <Row title="Order a genome" note={ordering.error ? "The order page couldn't be opened. Try again." : null}>
            <button type="button" className={SECONDARY_PILL_CLS} disabled={ordering.isPending} onClick={ordering.order}>
              {ordering.isPending ? 'Opening…' : 'Order'}
            </button>
          </Row>
        )}
        {recommendWgs && (
          <Row
            title="Whole-genome sequencing"
            note="Don't have full genome sequencing yet? We recommend genome.computer for 30x sequencing."
          >
            <a
              href={GENOME_COMPUTER_URL}
              target="_blank"
              rel="noreferrer"
              className={SECONDARY_PILL_CLS}
            >
              genome.computer ↗
            </a>
          </Row>
        )}
      </div>
      {g?.available && c?.connected && c.status !== 'expired' && <GenomeOrderCard />}

      {renphoModalOpen && <RenphoConnectModal onClose={() => setRenphoModalOpen(false)} />}
      {pelotonModalOpen && <PelotonConnectModal onClose={() => setPelotonModalOpen(false)} />}
    </section>
  )
}
