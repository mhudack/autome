import { useState } from 'react'
import { Item, ItemHead, SMALL_BTN_CLS } from './SettingsKit'
import { inviteLink, useInvites, useRevokeInvite, type Invite } from '../../hooks/useInvites'
import { formatDay } from '../../lib/datetime'
import { track } from '../../lib/analytics'

/**
 * Settings → Account → Invite (HUD-18). Shown once the person has activated
 * — before that the server has issued them nothing, and an empty panel would
 * only say so. Unused codes have a link to copy and can be withdrawn; used
 * ones show who joined by first name only, never an email.
 */

const DAY = { month: 'short', day: 'numeric' } as const

export function InviteItem() {
  const { data } = useInvites()
  const revoke = useRevokeInvite()
  const [copied, setCopied] = useState<string | null>(null)
  const [armed, setArmed] = useState<string | null>(null)

  if (!data?.eligible) return null

  const unused = data.codes.filter(c => c.state === 'unused')
  const joined = data.codes.filter(c => c.state === 'joined')

  const copy = async (c: Invite) => {
    try {
      await navigator.clipboard.writeText(c.share_url || inviteLink(c.code))
      setCopied(c.code)
      setTimeout(() => setCopied(null), 1500)
      track('invite_shared', { method: 'copy' })
    } catch { /* no clipboard: the link is shown in full */ }
  }

  return (
    <Item>
      <ItemHead
        title="Invite"
        desc={`${data.remaining} of 3 invites left. Codes expire 30 days after they're made.`}
      />

      {unused.length > 0 && (
        <ul className="mt-3 divide-y divide-neutral-100 dark:divide-neutral-800 border-y border-neutral-100 dark:border-neutral-800">
          {unused.map(c => (
            <li key={c.code} className="py-2.5 flex flex-wrap items-center gap-x-3 gap-y-1.5">
              <code className="font-mono text-sm text-neutral-900 dark:text-white">{c.code}</code>
              {c.expires_at && (
                <span className="text-[11px] tabular-nums text-neutral-400 dark:text-neutral-500">
                  expires {formatDay(c.expires_at, DAY)}
                </span>
              )}
              <span className="ml-auto flex items-center gap-2">
                {armed === c.code ? (
                  <>
                    <span className="text-xs text-neutral-600 dark:text-neutral-300">Revoke {c.code}? It stops working immediately.</span>
                    <button type="button" disabled={revoke.isPending}
                      onClick={() => { revoke.mutate(c.code); setArmed(null) }}
                      className="px-2.5 py-1 rounded-full text-[10px] uppercase tracking-[0.12em] border border-red-500 text-red-600 dark:text-red-400 hover:bg-red-500 hover:text-white disabled:opacity-50">
                      Revoke
                    </button>
                    <button type="button" onClick={() => setArmed(null)} className={SMALL_BTN_CLS}>Keep it</button>
                  </>
                ) : (
                  <>
                    <button type="button" onClick={() => copy(c)} className={SMALL_BTN_CLS}>
                      {copied === c.code ? 'Copied' : 'Copy link'}
                    </button>
                    <button type="button" onClick={() => setArmed(c.code)}
                      className="text-[10px] uppercase tracking-[0.12em] text-neutral-400 dark:text-neutral-500 hover:text-red-600 dark:hover:text-red-400">
                      Revoke
                    </button>
                  </>
                )}
              </span>
            </li>
          ))}
        </ul>
      )}

      {joined.length > 0 && (
        <div className="mt-4">
          <div className="text-[10px] uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500">Joined from your invites</div>
          <ul className="mt-1.5 space-y-1">
            {joined.map(c => (
              <li key={c.code} className="text-sm text-neutral-700 dark:text-neutral-200">
                {c.joined_name ? `${c.joined_name} · ` : ''}
                <span className="font-mono text-xs text-neutral-400 dark:text-neutral-500">{c.code}</span>
                {c.redeemed_at && <span className="text-xs text-neutral-400 dark:text-neutral-500"> · joined {formatDay(c.redeemed_at, DAY)}</span>}
              </li>
            ))}
          </ul>
        </div>
      )}

      {revoke.isError && (
        <p className="mt-2 text-xs text-red-600 dark:text-red-400">{(revoke.error as Error).message}</p>
      )}
    </Item>
  )
}
