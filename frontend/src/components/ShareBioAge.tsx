import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { ACTION_PILL_CLS, SECONDARY_PILL_CLS } from './common/controls'
import { ModalDialog } from './common/ModalDialog'
import { ApiRequestError, api } from '../lib/api'
import { track } from '../lib/analytics'
import { useInvites } from '../hooks/useInvites'

/**
 * Share a biological-age card (HUD-41). Sharing is deliberate: the confirm
 * step says exactly what leaves the account, and nothing is public until the
 * person presses Create link.
 */
interface ShareCard {
  token: string
  url: string
  image_url: string
  has_invite: boolean
  created_at: string
  latest?: { phenoage: number; chronological_age: number } | null
}

export const SHARE_DISCLOSURE =
  'Shows your biological and actual age in whole years, and the month and year of your blood tests. ' +
  'No lab values are shared. Anyone with the link can see it.'
export const SHARE_INVITE_DISCLOSURE = 'Your first name and an invite code will appear on the card.'
export const SHARE_REVOKE_NOTE =
  'The card stays visible until you revoke it. Revoking stops our copy; previews already fetched by other apps may persist.'

const KEY = ['share-bio-age']

export function ShareBioAge() {
  const qc = useQueryClient()
  const cards = useQuery({
    queryKey: KEY,
    queryFn: () => api.get<{ cards: ShareCard[] }>('/api/share/bio-age'),
  })
  const invites = useInvites()
  const hasInvite = (invites.data?.codes ?? []).some(c => c.state === 'unused')
  const [open, setOpen] = useState(false)
  const [includeInvite, setIncludeInvite] = useState(true)
  const [created, setCreated] = useState<ShareCard | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [copiedToken, setCopiedToken] = useState<string | null>(null)

  const create = useMutation({
    mutationFn: () => api.post<ShareCard>('/api/share/bio-age', { include_invite: hasInvite && includeInvite }),
    onSuccess: (c) => {
      setCreated(c); setError(null)
      track('share_card_created', { kind: 'bio_age', has_invite: c.has_invite })
      qc.invalidateQueries({ queryKey: KEY })
      qc.invalidateQueries({ queryKey: ['invites'] })
    },
    onError: (e) => setError(
      e instanceof ApiRequestError && e.status === 409
        ? (e.detail ?? 'You have 5 active links. Turn one off first.')
        : "That didn't go through. Try again."),
  })
  const revoke = useMutation({
    mutationFn: (token: string) => api.delete(`/api/share/bio-age/${encodeURIComponent(token)}`),
    onSuccess: (_d, token) => {
      if (created?.token === token) setCreated(null)
      qc.invalidateQueries({ queryKey: KEY })
    },
    onError: () => setError("That didn't go through. Try again."),
  })

  const existing = cards.data?.cards ?? []

  return (
    <>
      <button
        type="button"
        onClick={() => { setOpen(true); setCreated(null); setError(null) }}
        className={SECONDARY_PILL_CLS}
      >
        {existing.length > 0 ? `Share · ${existing.length}` : 'Share'}
      </button>

      {open && (
        <ModalDialog
          onClose={() => { setOpen(false); setCreated(null) }}
          ariaLabel="Share Biological Age card"
          className="w-[calc(100%-2rem)] max-w-md backdrop:bg-black/60"
        >
          <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 overflow-hidden w-full max-h-[calc(100dvh-2rem-env(safe-area-inset-top,0px)-env(safe-area-inset-bottom,0px))] flex flex-col">
            <div className="px-4 sm:px-5 py-3 border-b border-neutral-100 dark:border-neutral-800 flex items-center justify-between gap-3 shrink-0">
              <h2 className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white">
                Share Biological Age
              </h2>
              <button
                type="button"
                autoFocus
                onClick={() => { setOpen(false); setCreated(null) }}
                aria-label="Close"
                className="shrink-0 inline-flex items-center justify-center min-h-[36px] sm:min-h-0 rounded-full border border-neutral-200 dark:border-neutral-800 px-3 py-1 text-[10px] uppercase tracking-[0.14em] text-neutral-700 dark:text-neutral-200 hover:border-neutral-900 dark:hover:border-white transition-colors"
              >
                Close ✕
              </button>
            </div>

            <div className="p-4 sm:p-5 space-y-4 overflow-y-auto">
              {!created ? (
                <div className="space-y-3">
                  <p className="text-[15px] prose-body text-neutral-700 dark:text-neutral-300">{SHARE_DISCLOSURE}</p>
                  {hasInvite && includeInvite && (
                    <p className="text-[15px] prose-body text-neutral-700 dark:text-neutral-300">{SHARE_INVITE_DISCLOSURE}</p>
                  )}
                  <p className="text-xs text-neutral-500 dark:text-neutral-400 leading-relaxed">{SHARE_REVOKE_NOTE}</p>
                  {hasInvite && (
                    <label className="flex items-center gap-2 text-sm text-neutral-900 dark:text-white">
                      <input type="checkbox" checked={includeInvite} onChange={e => setIncludeInvite(e.target.checked)} />
                      Include my invite
                    </label>
                  )}
                  <div className="flex gap-2 pt-1">
                    <button
                      type="button"
                      onClick={() => create.mutate()}
                      disabled={create.isPending}
                      className={ACTION_PILL_CLS + ' disabled:opacity-50'}
                    >
                      {create.isPending ? 'Creating' : 'Create link'}
                    </button>
                    <button type="button" onClick={() => setOpen(false)} className={SECONDARY_PILL_CLS}>
                      Cancel
                    </button>
                  </div>
                </div>
              ) : (
                <CreatedCard card={created} onDone={() => { setCreated(null); setOpen(false) }} />
              )}

              {error && <p role="alert" className="text-sm text-red-600 dark:text-red-400">{error}</p>}

              {existing.length > 0 && (
                <div className="pt-3 border-t border-neutral-100 dark:border-neutral-800 space-y-2">
                  <div className="text-[10px] font-semibold uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
                    Active links ({existing.length})
                  </div>
                  <ul className="divide-y divide-neutral-100 dark:divide-neutral-800">
                    {existing.map(c => (
                      <li key={c.token} className="py-2 flex items-center justify-between gap-3 flex-wrap">
                        <div className="min-w-0 text-sm text-neutral-900 dark:text-white">
                          <span className="tabular-nums">
                            {c.latest ? `${c.latest.phenoage} · ${c.latest.chronological_age} yrs` : 'Biological Age'}
                          </span>
                          <span className="ml-2 text-[10px] uppercase tracking-[0.14em] tabular-nums text-neutral-500 dark:text-neutral-400">
                            {c.created_at.slice(0, 10)}{c.has_invite ? ' · invite' : ''}
                          </span>
                        </div>
                        <div className="flex gap-2">
                          <button
                            type="button"
                            onClick={async () => {
                              if (await copy(c.url)) {
                                setCopiedToken(c.token)
                                setTimeout(() => setCopiedToken(null), 2000)
                              }
                            }}
                            className={SECONDARY_PILL_CLS}
                          >
                            {copiedToken === c.token ? 'Copied' : 'Copy'}
                          </button>
                          <button
                            type="button"
                            onClick={() => revoke.mutate(c.token)}
                            disabled={revoke.isPending}
                            className={SECONDARY_PILL_CLS + ' disabled:opacity-50'}
                          >
                            Revoke
                          </button>
                        </div>
                      </li>
                    ))}
                  </ul>
                </div>
              )}
            </div>
          </div>
        </ModalDialog>
      )}
    </>
  )
}

async function copy(text: string): Promise<boolean> {
  try { await navigator.clipboard.writeText(text); return true } catch { return false }
}

function CreatedCard({ card, onDone }: { card: ShareCard; onDone: () => void }) {
  const [copied, setCopied] = useState(false)
  const canShare = typeof navigator !== 'undefined' && typeof navigator.share === 'function'
  return (
    <div className="space-y-3">
      <img src={card.image_url} alt="Biological age card" className="w-full rounded-xl border border-neutral-200 dark:border-neutral-800" />
      <input readOnly value={card.url} onFocus={e => e.currentTarget.select()}
             className="w-full bg-transparent border border-neutral-200 dark:border-neutral-800 rounded-lg px-2 py-1.5 text-xs tabular-nums text-neutral-900 dark:text-white" />
      <div className="flex gap-2 flex-wrap">
        <button className={ACTION_PILL_CLS}
                onClick={async () => { if (await copy(card.url)) { setCopied(true); setTimeout(() => setCopied(false), 2000) } }}>
          {copied ? 'Copied' : 'Copy link'}
        </button>
        {canShare && (
          <button className={SECONDARY_PILL_CLS}
                  onClick={() => { navigator.share({ url: card.url, title: 'Biological Age' }).catch(() => { /* cancelled */ }) }}>
            Share
          </button>
        )}
        <button className={SECONDARY_PILL_CLS} onClick={onDone}>Done</button>
      </div>
    </div>
  )
}

export default ShareBioAge
