import { useEffect } from 'react'
import { Link } from 'react-router-dom'
import { Browser } from '@capacitor/browser'
import {
  useGenomeConnect, useImportGenome, useRequestGenomePermissions, useStartGenomeOrder,
  type GenomeConnection,
} from '../../hooks/useGenomeConnect'
import { useFeatures } from '../../hooks/useFeatures'
import { IS_NATIVE } from '../../lib/config'
import { formatDay } from '../../lib/datetime'
import { ACTION_PILL_CLS } from '../common/controls'
import { useQueryClient } from '@tanstack/react-query'

export const GENOME_COMPUTER_URL = 'https://genome.computer'

/** Quiet recommendation for people without 30x whole-genome sequencing yet,
 *  shown when the hosted "Order a genome" checkout flow is feature-flagged off. */
export function GenomeComputerRecommendation({ bordered = false }: { bordered?: boolean }) {
  return (
    <p
      className={
        'prose-body !max-w-none text-[13px] text-neutral-600 dark:text-neutral-300' +
        (bordered ? ' rounded-xl border border-neutral-200 dark:border-neutral-800 px-3.5 py-2.5' : '')
      }
    >
      Don&apos;t have full genome sequencing yet? We recommend{' '}
      <a
        href={GENOME_COMPUTER_URL}
        target="_blank"
        rel="noreferrer"
        className="text-neutral-900 dark:text-white underline decoration-dotted underline-offset-2 hover:decoration-solid"
      >
        genome.computer
      </a>{' '}
      for 30x whole-genome sequencing — upload the <code className="text-xs">.genome</code> or{' '}
      <code className="text-xs">.vcf.gz</code> file here once it&apos;s ready.
    </p>
  )
}

/**
 * Order a genome through Genome Computer, and follow it until it's imported.
 *
 * Shown only when there's something to say: the offer, for someone with no
 * genome; the tracker, while one is on its way; an action, when one is
 * needed. Otherwise it renders nothing.
 *
 * The hosted flow is Genome Computer's: checkout, kit, lab. We hand the
 * person to it and take them back. Its URL is a short-lived secret for this
 * person, used once here and never kept.
 */

const LABEL = 'text-[11px] uppercase tracking-[0.14em] font-semibold text-neutral-500 dark:text-neutral-400'
const CARD = 'rounded-2xl border border-neutral-200 dark:border-neutral-800 bg-white dark:bg-black p-5 sm:p-6'

/** Off to Genome Computer. On iOS, an in-app browser: the return address
 *  has to be HTTPS, so it can't be the app's own link scheme. */
async function openHosted(url: string) {
  if (IS_NATIVE) await Browser.open({ url })
  else window.location.assign(url)
}

/** Start the hosted order flow and go there — for an order button outside
 *  the card (the no-genome empty state). */
export function useOrderGenome() {
  const start = useStartGenomeOrder()
  useRefreshOnReturn()
  return {
    order: () => start.mutate(undefined, { onSuccess: r => { void openHosted(r.customer_url) } }),
    isPending: start.isPending,
    error: start.error as Error | null,
  }
}

function useRefreshOnReturn() {
  const qc = useQueryClient()
  useEffect(() => {
    if (!IS_NATIVE) return
    const sub = Browser.addListener('browserFinished', () => {
      qc.invalidateQueries({ queryKey: ['genome-connect'] })
    })
    return () => { void sub.then(h => h.remove()) }
  }, [qc])
}

export function GenomeOrderCard({ showWhenDone = false }: { showWhenDone?: boolean }) {
  const { data } = useGenomeConnect()
  const { data: features } = useFeatures()
  const start = useStartGenomeOrder()
  const permissions = useRequestGenomePermissions()
  const reimport = useImportGenome()
  useRefreshOnReturn()

  if (!data?.available) return null
  const c = data.connection
  const staging = data.environment === 'staging'
  const go = (m: typeof start) => m.mutate(undefined, { onSuccess: r => { void openHosted(r.customer_url) } })
  const error = (start.error || permissions.error || reimport.error) as Error | null

  // Imported: nothing to show, unless GC has reprocessed it.
  if (c?.connected && c.imported_at) {
    if (c.newer_bundle) {
      return (
        <div className={CARD}>
          <div className={LABEL}>Genome Computer</div>
          <p className="mt-2 text-sm text-neutral-700 dark:text-neutral-200">
            An updated version of your genome is available. Importing it replaces the one you have now.
          </p>
          <button className={`${ACTION_PILL_CLS} mt-4`} disabled={reimport.isPending} onClick={() => reimport.mutate()}>
            Import the update
          </button>
          {error && <p className="mt-3 text-xs text-neutral-500">{error.message}</p>}
        </div>
      )
    }
    return showWhenDone ? <Tracker c={c} /> : null
  }

  // On its way, or needs something.
  if (c?.connected && c.status !== 'expired') {
    return (
      <div className="space-y-3">
        <Tracker c={c} staging={staging} />
        {c.revoked && (
          <p className="text-sm text-neutral-600 dark:text-neutral-300">
            Access was turned off at Genome Computer, so Autome can't retrieve this genome.
          </p>
        )}
        {c.stage === 'ready' && !c.revoked && !c.downloads_allowed && (
          <div className={CARD}>
            <p className="text-sm text-neutral-700 dark:text-neutral-200">
              Your genome is ready, but downloads weren't allowed, so Autome can't analyze it.
            </p>
            <button className={`${ACTION_PILL_CLS} mt-4`} disabled={permissions.isPending} onClick={() => go(permissions)}>
              Allow downloads
            </button>
          </div>
        )}
        {c.last_error && <p className="text-xs text-neutral-500">Last problem: {c.last_error}</p>}
        {error && <p className="text-xs text-neutral-500">{error.message}</p>}
      </div>
    )
  }

  if (!features?.order_genome || !data.can_order) return null

  // The offer.
  return (
    <div className={CARD}>
      <div className="flex items-baseline justify-between gap-3">
        <div className={LABEL}>No genome yet?</div>
        {staging && <span className="text-[10px] uppercase tracking-[0.14em] text-neutral-400">Test mode — orders aren't real</span>}
      </div>
      <h3 className="mt-2 text-lg font-bold">Order whole-genome sequencing</h3>
      <p className="mt-2 text-sm leading-relaxed text-neutral-600 dark:text-neutral-300 max-w-xl">
        Genome Computer sends you a kit, sequences your whole genome and sends it here. You pay them directly
        at checkout. Already sequenced with them? Connect that genome the same way.
      </p>
      <button className={`${ACTION_PILL_CLS} mt-4`} disabled={start.isPending} onClick={() => go(start)}>
        {start.isPending ? 'Opening…' : 'Order a genome'}
      </button>
      {error && <p className="mt-3 text-xs text-neutral-500">{error.message}</p>}
    </div>
  )
}

/** The order's stages as a ledger: done in ink, the current one in
 *  semibold, the rest muted. No ETA — none is known. */
function Tracker({ c, staging }: { c: GenomeConnection; staging?: boolean }) {
  const at = c.stage_index ?? -1
  const importing = c.stage === 'ready' && c.downloads_allowed && !c.imported_at && !c.revoked
  return (
    <div className={CARD}>
      <div className="flex items-baseline justify-between gap-3">
        <div className={LABEL}>{c.journey === 'existing_genome' ? 'Connecting your genome' : 'Your genome order'}</div>
        <span className="text-[11px] text-neutral-400 tabular-nums">
          {staging ? 'Test mode · ' : ''}{c.stage_updated_at ? `Updated ${formatDay(c.stage_updated_at, { month: 'short', day: 'numeric' })}` : ''}
        </span>
      </div>
      <h3 className="mt-2 text-lg font-bold">
        {importing ? 'Importing your genome…' : c.stage_text || 'Waiting for Genome Computer'}
      </h3>
      <ol className="mt-4 divide-y divide-neutral-100 dark:divide-neutral-900">
        {(c.stages ?? []).map((s, i) => (
          <li key={s.stage} className="py-2 flex items-center gap-3 text-sm">
            <span className={`w-2 h-2 rounded-full shrink-0 ${i <= at ? 'bg-neutral-900 dark:bg-white' : 'border border-neutral-300 dark:border-neutral-700'}`} />
            <span className={i === at ? 'font-semibold text-neutral-900 dark:text-white'
              : i < at ? 'text-neutral-700 dark:text-neutral-300' : 'text-neutral-400 dark:text-neutral-600'}>
              {s.text}
            </span>
          </li>
        ))}
      </ol>
      {importing && (
        <p className="mt-3 text-xs text-neutral-500">
          Downloading and analyzing it now — this takes a while for a whole genome. Progress is on{' '}
          <Link to="/upload?type=genome&from=other" className="underline decoration-dotted underline-offset-2 hover:decoration-solid">Add data</Link>.
        </p>
      )}
    </div>
  )
}

/** Where Genome Computer sends people back to. */
export function GenomeConnectReturn() {
  return (
    <div className="max-w-2xl space-y-4">
      <h1 className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white">Genome Computer</h1>
      <GenomeOrderCard showWhenDone />
      <Link to="/dna" className="inline-block text-sm underline decoration-dotted underline-offset-2 hover:decoration-solid">
        Go to DNA
      </Link>
    </div>
  )
}
