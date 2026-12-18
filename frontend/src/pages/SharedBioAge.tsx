import { useEffect } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Link, useParams } from 'react-router-dom'
import { LineChart, Line, XAxis, YAxis, Tooltip, ResponsiveContainer } from 'recharts'
import { AppQueryProvider } from '../components/AppQueryProvider'
import { Metric, MetricSlab } from '../components/common/Metric'
import { ACTION_PILL_CLS } from '../components/common/controls'
import { LoadingSpinner } from '../components/common/LoadingSpinner'
import { Swatch, usePanelChrome } from '../components/charts/panelKit'
import { ApiRequestError, api } from '../lib/api'
import { track } from '../lib/analytics'

/**
 * A shared biological-age card (HUD-41), public at /s/<token>. The token is
 * the only credential; the page carries the age trend and nothing else, no
 * lab values. The Join link carries the owner's invite code when they chose
 * to include one.
 */
export interface SharedPoint { date: string; phenoage: number; chronological_age: number }
export interface SharedBioAgeCard {
  points: SharedPoint[]
  latest: { phenoage: number; chronological_age: number } | null
  headline: string | null
  single_point: boolean
  invite_code: string | null
  invite_url: string | null
  inviter_first_name: string | null
  created_at: string
}

/** Where Join goes: the invite when the card carries one, else the front door. */
export function joinHref(code: string | null | undefined): string {
  return code ? `/?invite=${encodeURIComponent(code)}` : '/'
}

/** "2023-03" (or a full date) as "Mar 2023", en-US. */
export function monthYear(d: string): string {
  const m = /^(\d{4})-(\d{2})/.exec(d)
  if (!m) return d
  return new Date(Date.UTC(+m[1], +m[2] - 1, 1)).toLocaleDateString('en-US', { month: 'short', year: 'numeric', timeZone: 'UTC' })
}

export function SharedBioAge() {
  const { token = '' } = useParams()
  const { axisStroke, ink, ink2 } = usePanelChrome()
  const q = useQuery({
    queryKey: ['shared-bio-age', token],
    queryFn: () => api.get<SharedBioAgeCard>(`/api/share/bio-age/${encodeURIComponent(token)}`),
    retry: false,
  })
  const notFound = q.error instanceof ApiRequestError && q.error.status === 404
  const card = q.data

  useEffect(() => {
    if (card) track('share_card_viewed', { kind: 'bio_age', has_invite: !!card.invite_code })
  }, [card])

  const points = card?.points ?? []
  const latest = card?.latest ?? null
  const single = card?.single_point === true || points.length < 2
  const delta = latest ? Math.round(latest.phenoage - latest.chronological_age) : null
  const showDelta = !single && delta != null && delta !== 0

  return (
    <div className="min-h-screen bg-white dark:bg-black text-neutral-900 dark:text-white">
      <div className="mx-auto max-w-xl px-4 py-8 sm:py-12 space-y-4 sm:space-y-6">
        {q.isLoading ? (
          <div className="flex justify-center py-16"><LoadingSpinner size="lg" /></div>
        ) : notFound ? (
          <div className="rounded-2xl border border-neutral-200 dark:border-neutral-800 p-6 space-y-3">
            <h1 className="text-xs font-semibold uppercase tracking-[0.18em]">Card not found</h1>
            <p className="text-sm text-neutral-600 dark:text-neutral-400">
              This link doesn't exist or was turned off by its owner.
            </p>
            <Link to="/" className={ACTION_PILL_CLS + ' inline-block'}>Autome</Link>
          </div>
        ) : q.isError || !card ? (
          <div className="rounded-2xl border border-neutral-200 dark:border-neutral-800 p-6 space-y-3">
            <p className="text-sm text-neutral-600 dark:text-neutral-400">That didn't load. Try again.</p>
            <button onClick={() => q.refetch()} className={ACTION_PILL_CLS}>Retry</button>
          </div>
        ) : (
          <>
            <div className="rounded-2xl border border-neutral-200 dark:border-neutral-800 p-3 sm:p-4 space-y-4">
              <div className="flex items-baseline justify-between gap-3 flex-wrap">
                <h1 className="text-xs font-semibold uppercase tracking-[0.18em]">Biological Age</h1>
                {card.inviter_first_name && (
                  <span className="text-[10px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
                    {card.inviter_first_name} invited you
                  </span>
                )}
              </div>

              {latest && (
                <MetricSlab className={showDelta ? 'grid-cols-3' : 'grid-cols-2'}>
                  <Metric label="Biological" value={latest.phenoage} unit="yrs" />
                  <Metric label="Chronological" value={latest.chronological_age} unit="yrs" />
                  {showDelta && (
                    <Metric label="Difference" value={`${Math.abs(delta!)} yrs ${delta! > 0 ? 'older' : 'younger'}`} />
                  )}
                </MetricSlab>
              )}
              {card.headline && (
                <p className="text-sm tabular-nums text-neutral-900 dark:text-white">{card.headline}</p>
              )}

              {!single && (
                <div className="border-t border-neutral-100 dark:border-neutral-800 pt-4">
                  <div className="mb-2 flex items-baseline justify-between gap-3 flex-wrap">
                    <h2 className="text-[11px] font-semibold uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
                      Trend
                    </h2>
                    <span className="inline-flex items-center gap-2 text-[10px] text-neutral-400 dark:text-neutral-500">
                      <Swatch color={ink} label="Biological" />
                      <Swatch color={ink2} label="Chronological" />
                    </span>
                  </div>
                  <div className="h-48">
                    <ResponsiveContainer width="100%" height="100%">
                      <LineChart data={points} margin={{ top: 5, right: 10, left: 0, bottom: 5 }}>
                        <XAxis dataKey="date" tickFormatter={monthYear} tick={{ fontSize: 10 }} stroke={axisStroke} tickLine={false} axisLine={false} minTickGap={20} />
                        <YAxis tick={{ fontSize: 10 }} stroke={axisStroke} tickLine={false} axisLine={false} width={32} domain={['auto', 'auto']} />
                        <Tooltip contentStyle={{ fontSize: 12 }} labelFormatter={monthYear} />
                        <Line type="monotone" dataKey="phenoage" name="Biological" stroke={ink} strokeWidth={2} dot={{ r: 2.5, fill: ink }} />
                        <Line type="monotone" dataKey="chronological_age" name="Chronological" stroke={ink2} strokeWidth={1.5} strokeDasharray="4 3" dot={false} />
                      </LineChart>
                    </ResponsiveContainer>
                  </div>
                </div>
              )}

              <p className="text-[10px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
                Estimated from routine blood tests (PhenoAge). Not a medical assessment.
              </p>
            </div>

            <div className="flex justify-center">
              <a href={joinHref(card.invite_code)} className={ACTION_PILL_CLS}
                 onClick={() => track('share_card_join_clicked', { has_invite: !!card.invite_code })}>
                Join Autome
              </a>
            </div>
          </>
        )}
      </div>
    </div>
  )
}

export default function SharedBioAgePage() {
  return (
    <AppQueryProvider>
      <SharedBioAge />
    </AppQueryProvider>
  )
}
