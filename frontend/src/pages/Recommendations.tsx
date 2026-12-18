import { useState } from 'react'
import { ModuleSkeleton } from '../components/common/ModuleSkeleton'
import { ModalDialog } from '../components/common/ModalDialog'
import { ACTION_PILL_CLS, FIELD_CLS, togglePillCls } from '../components/common/controls'
import { ApiRequestError } from '../lib/api'
import {
  useDeleteRecommendation, useRecommendations, useUpdateRecommendation,
} from '../hooks/useRecommendations'
import {
  MEDIA_TABS, RATINGS, RATING_LABEL, STATUS_LABEL, STATUS_ORDER,
  canRate, collapsedByDefault, creatorLine, groupByStatus, patchBody,
  type MediaType, type RecRating, type RecStatus, type Recommendation,
} from '../lib/recommendations'

const CARD = 'bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800'
const LABEL = 'text-[10px] uppercase tracking-[0.12em] text-neutral-500 dark:text-neutral-400'
const GHOST_BTN = 'px-3 py-1.5 text-sm text-neutral-600 dark:text-neutral-300 hover:text-neutral-900 dark:hover:text-white disabled:opacity-50'
const DANGER_BTN = 'px-3 py-1.5 rounded-full text-[10px] uppercase tracking-[0.12em] font-medium border border-neutral-200 dark:border-neutral-800 text-neutral-600 dark:text-neutral-300 hover:border-red-500 hover:text-red-600 dark:hover:text-red-400 transition-colors disabled:opacity-50'

const EMPTY: Record<MediaType, string> = { book: 'No books.', movie: 'No movies.', tv: 'No TV.' }

function errorText(e: unknown): string {
  return e instanceof ApiRequestError && e.detail ? e.detail : 'Something went wrong. Try again.'
}

/** /recommendations (HUD-392): books, movies and TV, grouped by status. */
export default function Recommendations() {
  const q = useRecommendations()
  const [tab, setTab] = useState<MediaType>('book')
  const [open, setOpen] = useState<Record<string, boolean>>({})
  const [editing, setEditing] = useState<Recommendation | null>(null)

  const groups = groupByStatus(q.data?.recommendations, tab)

  return (
    <div className="max-w-2xl mx-auto space-y-4">
      <h1 className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white">Recommendations</h1>
      <div className="flex gap-2 overflow-x-auto" role="tablist">
        {MEDIA_TABS.map(t => (
          <button key={t.type} type="button" role="tab" aria-selected={tab === t.type}
            id={`rec-tab-${t.type}`} aria-controls="rec-panel"
            className={togglePillCls(tab === t.type)} onClick={() => setTab(t.type)}>
            {t.label}
          </button>
        ))}
      </div>
      <div id="rec-panel" role="tabpanel" aria-labelledby={`rec-tab-${tab}`} className="space-y-4">
      {q.isPending && <ModuleSkeleton minHeightClass="min-h-[320px]" lines={5} />}
      {q.isError && <p className="text-xs text-red-600 dark:text-red-400">Couldn't load recommendations.</p>}
      {q.data && groups.length === 0 && (
        <p className="text-sm text-neutral-500 dark:text-neutral-400">
          {EMPTY[tab]}
        </p>
      )}
      {groups.map(g => {
        const key = `${tab}:${g.status}`
        const expanded = open[key] ?? !collapsedByDefault(g.status)
        return (
          <section key={key} className={CARD}>
            <button type="button" aria-expanded={expanded}
              className="w-full flex items-center justify-between p-3 sm:p-4 text-left"
              onClick={() => setOpen(o => ({ ...o, [key]: !expanded }))}>
              <h2 className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white">
                {STATUS_LABEL[g.status]}
              </h2>
              <span className={`${LABEL} tabular-nums`}>{g.items.length}</span>
            </button>
            {expanded && (
              <ul className="divide-y divide-neutral-200 dark:divide-neutral-800 border-t border-neutral-200 dark:border-neutral-800">
                {g.items.map(item => (
                  <li key={item.id}>
                    <button type="button" onClick={() => setEditing(item)}
                      className="w-full text-left p-3 sm:p-4 space-y-1 hover:bg-neutral-50 dark:hover:bg-neutral-900 transition-colors">
                      <div className="flex items-baseline justify-between gap-3">
                        <span className="text-sm font-medium text-neutral-900 dark:text-white break-words min-w-0">{item.title}</span>
                        {item.rating && (g.status === 'done' || g.status === 'dropped') && (
                          <span className={`${LABEL} shrink-0`}>{RATING_LABEL[item.rating]}</span>
                        )}
                      </div>
                      {creatorLine(item) && (
                        <div className="text-xs text-neutral-500 dark:text-neutral-400">{creatorLine(item)}</div>
                      )}
                      {item.why && <p className="text-sm text-neutral-700 dark:text-neutral-300">{item.why}</p>}
                      {item.where_to_watch && (
                        <div className="text-xs text-neutral-500 dark:text-neutral-400">{item.where_to_watch}</div>
                      )}
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </section>
        )
      })}
      </div>
      {editing && <EditSheet key={editing.id} item={editing} onClose={() => setEditing(null)} />}
    </div>
  )
}

function EditSheet({ item, onClose }: { item: Recommendation; onClose: () => void }) {
  const update = useUpdateRecommendation()
  const del = useDeleteRecommendation()
  const [status, setStatus] = useState<RecStatus>(item.status)
  const [rating, setRating] = useState<RecRating | null>(item.rating)
  const [notes, setNotes] = useState(item.notes ?? '')
  const [confirming, setConfirming] = useState(false)
  const busy = update.isPending || del.isPending
  const err = update.isError ? errorText(update.error) : del.isError ? errorText(del.error) : null

  const save = () => update.mutate({ id: item.id, ...patchBody(status, rating, notes) }, { onSuccess: onClose })
  const remove = () => del.mutate(item.id, { onSuccess: onClose })

  return (
    <ModalDialog
      onClose={onClose}
      ariaLabel={item.title}
      className="w-full sm:w-[calc(100%-2rem)] max-w-md mt-auto mb-0 sm:my-auto mx-auto"
    >
      <div className="bg-white dark:bg-black border border-neutral-200 dark:border-neutral-800 rounded-t-2xl sm:rounded-2xl w-full max-h-[90dvh] overflow-y-auto p-4 sm:p-5 pb-[max(1rem,env(safe-area-inset-bottom))] space-y-4">
        {confirming ? (
          <>
            <h2 className="text-lg font-semibold text-neutral-900 dark:text-white">Delete “{item.title}”?</h2>
            {err && <p className="text-sm text-red-600 dark:text-red-400">{err}</p>}
            <div className="flex justify-end gap-2">
              <button type="button" className={GHOST_BTN} disabled={busy} autoFocus onClick={() => setConfirming(false)}>Cancel</button>
              <button type="button" className={DANGER_BTN} disabled={busy} onClick={remove}>
                {del.isPending ? 'Deleting…' : 'Delete'}
              </button>
            </div>
          </>
        ) : (
          <>
            <div>
              <h2 className="text-base font-semibold text-neutral-900 dark:text-white break-words">{item.title}</h2>
              {creatorLine(item) && <div className="text-xs text-neutral-500 dark:text-neutral-400">{creatorLine(item)}</div>}
            </div>
            <div className="space-y-1.5">
              <div className={LABEL}>Status</div>
              <div className="flex flex-wrap gap-2">
                {STATUS_ORDER.map(s => (
                  <button key={s} type="button" className={togglePillCls(status === s)} onClick={() => setStatus(s)}>
                    {STATUS_LABEL[s]}
                  </button>
                ))}
              </div>
            </div>
            {canRate(status) && (
              <div className="space-y-1.5">
                <div className={LABEL}>Rating</div>
                <div className="flex flex-wrap gap-2">
                  {RATINGS.map(r => (
                    <button key={r} type="button" className={togglePillCls(rating === r)}
                      onClick={() => setRating(rating === r ? null : r)}>
                      {RATING_LABEL[r]}
                    </button>
                  ))}
                </div>
              </div>
            )}
            <div className="space-y-1.5">
              <label htmlFor="rec-notes" className={LABEL}>Notes</label>
              <textarea id="rec-notes" rows={4} value={notes} onChange={e => setNotes(e.target.value)}
                className={`${FIELD_CLS} w-full text-base`} />
            </div>
            {err && <p className="text-sm text-red-600 dark:text-red-400">{err}</p>}
            <div className="flex items-center justify-between gap-2">
              <button type="button" className={DANGER_BTN} disabled={busy} onClick={() => setConfirming(true)}>Delete</button>
              <div className="flex items-center gap-2">
                <button type="button" className={GHOST_BTN} disabled={busy} onClick={onClose}>Cancel</button>
                <button type="button" className={ACTION_PILL_CLS} disabled={busy} onClick={save}>
                  {update.isPending ? 'Saving…' : 'Save'}
                </button>
              </div>
            </div>
          </>
        )}
      </div>
    </ModalDialog>
  )
}
