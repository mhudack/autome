import { useEffect, useState, type ReactNode } from 'react'
import { useOuraAuthStatus, useOuraConnect } from '../../hooks/useOura'
import { useWithingsAuthStatus, useWithingsConnect } from '../../hooks/useWithings'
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

/**
 * Add data's second card (HUD-78 §1.3): what connects rather than uploads.
 * Connect goes through `startConnect` with `entry: 'add_data'` and comes back
 * here; ConnectNotice on the page says what happened. An order under way is
 * GenomeOrderCard, unchanged, under the card.
 */

/** Fixed copy for a connect that didn't start; the error's own text is never
 *  shown. On iOS the one way it fails is no sign-in link from the server. */
function connectFailed(name: string, err: unknown): string | null {
  if (!err) return null
  return IS_NATIVE
    ? `Connecting ${name} isn't available in the iPhone app. Connect it in the web app.`
    : `Connecting ${name} didn't start. Try again.`
}

const ROW = 'px-4 py-3 flex items-center justify-between gap-3 min-h-[52px]'
const TITLE = 'text-sm font-semibold text-neutral-900 dark:text-white'

function Connected({ last }: { last: string | null | undefined }) {
  const ago = relativeTime(last)
  return (
    <span className="flex items-center gap-2 text-xs text-neutral-500 dark:text-neutral-400 tabular-nums text-right">
      <span aria-hidden className="h-1.5 w-1.5 rounded-full bg-neutral-900 dark:bg-white shrink-0" />
      Connected{ago ? ` · synced ${ago}` : ''}
    </span>
  )
}

function Row({ title, children, note }: { title: string; children: ReactNode; note?: string | null }) {
  return (
    <div>
      <div className={ROW}>
        <span className={TITLE}>{title}</span>
        {children}
      </div>
      {note && <p className="px-4 pb-3 -mt-1 text-xs text-neutral-600 dark:text-neutral-300">{note}</p>}
    </div>
  )
}

export function Connections() {
  const oura = useOuraAuthStatus()
  const withings = useWithingsAuthStatus()
  const ouraConnect = useOuraConnect()
  const withingsConnect = useWithingsConnect()
  const genome = useGenomeConnect()
  const genomeSource = useGenomeSource()
  const { data: features, isLoading: featuresLoading } = useFeatures()
  const ordering = useOrderGenome()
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

  return (
    <section className="space-y-2">
      <h2 className="text-[10px] uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500">Connections</h2>
      <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 divide-y divide-neutral-100 dark:divide-neutral-900">
        <Row title="Oura" note={connectFailed('Oura', ouraConnect.error)}>
          {oura.data?.connected ? <Connected last={oura.data.last_sync} /> : (
            <button type="button" className={SECONDARY_PILL_CLS} disabled={oura.isLoading || ouraConnect.isPending}
              onClick={() => ouraConnect.mutate(go)}>Connect</button>
          )}
        </Row>
        <Row title="Withings" note={connectFailed('Withings', withingsConnect.error)}>
          {withings.data?.connected ? <Connected last={withings.data.last_sync} /> : (
            <button type="button" className={SECONDARY_PILL_CLS} disabled={withings.isLoading || withingsConnect.isPending}
              onClick={() => withingsConnect.mutate(go)}>Connect</button>
          )}
        </Row>
        <Row title="Apple Health" note={appleNote}>
          {appleStatus.data?.connected && (!IS_NATIVE || appleHealth) ? (
            <Connected last={appleStatus.data.last_sync} />
          ) : !IS_NATIVE ? (
            <span className="text-xs text-neutral-500 dark:text-neutral-400 text-right">Open Autome on your iPhone to connect.</span>
          ) : appleHealth ? <Connected last={null} /> : (
            <button type="button" className={SECONDARY_PILL_CLS} disabled={appleBusy || appleHealth === null}
              onClick={() => void connectAppleHealth()}>{appleBusy ? 'Connecting…' : 'Connect'}</button>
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
    </section>
  )
}
