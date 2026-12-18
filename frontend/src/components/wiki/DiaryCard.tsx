import { lazy, Suspense, useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { localDay } from '../../hooks/useToday'
import { useUpsertWikiPage, useWikiPage, useWikiToday } from '../../hooks/useWiki'
import { markError, markSaving, markSettled } from '../../lib/wikiDrafts'
import { LoadingSpinner } from '../common/LoadingSpinner'
import { MoodPicker } from './MoodPicker'
import { Outliner, SaveStatusBadge } from './Outliner'

const WikiDocEditor = lazy(() =>
  import('./WikiDocEditor').then((m) => ({ default: m.WikiDocEditor }))
)

const CARD = 'bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-3 sm:p-4'

/** Dashboard card (HUD-420): today's daily note, written in place. Optional:
 *  hidden until switched on in Settings → Dashboard → Cards, and while
 *  hidden it isn't mounted, so it sends nothing. Shown, loading it writes,
 *  the same as opening /wiki: /today creates the day's page, and the
 *  Outliner seeds one empty line into a note with none. Only the person's
 *  own writing; agent diaries and Claude's notes stay on the page. */
/** The browser's local day, moving on at midnight: one timeout to the next
 *  midnight, re-armed when it fires. A dashboard left open overnight (or a
 *  phone app resumed in the morning) otherwise keeps yesterday's note. */
function useLocalDay(): string {
  const [day, setDay] = useState(() => localDay())
  useEffect(() => {
    const now = new Date()
    const next = new Date(now.getFullYear(), now.getMonth(), now.getDate() + 1, 0, 0, 1)
    const id = window.setTimeout(() => setDay(localDay()), next.getTime() - now.getTime())
    return () => window.clearTimeout(id)
  }, [day])
  // A resumed phone app's timers were frozen: check again when it shows.
  useEffect(() => {
    const onShow = () => { if (document.visibilityState === 'visible') setDay(localDay()) }
    document.addEventListener('visibilitychange', onShow)
    return () => document.removeEventListener('visibilitychange', onShow)
  }, [])
  return day
}

export function DiaryCard() {
  const today = useWikiToday(useLocalDay())
  const title = today.data?.title
  // /today gives the title only: its answer carries no blocks, and an
  // Outliner handed none seeds a new empty line on every load. The page
  // query has them, and it's what the Outliner and the mood picker
  // invalidate after a write.
  const page = useWikiPage(title)
  const data = page.data
  const upsert = useUpsertWikiPage()

  // Title left, as the link to the note; mood at the right edge, where
  // other cards keep their "+". The dashboard header above has the date.
  const header = (
    <div className="flex items-center justify-between gap-3 mb-1">
      {title ? (
        <Link to={`/wiki/${encodeURIComponent(title)}`}
          className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white hover:opacity-60 transition-opacity">
          Diary
        </Link>
      ) : (
        <span className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white">Diary</span>
      )}
      <MoodPicker title={title ?? ''} current={data?.mood ?? null} align="right" disabled={!data} />
    </div>
  )

  if (today.isError || page.isError) {
    return (
      <div className={CARD}>
        {header}
        <p className="text-xs text-neutral-500 dark:text-neutral-400">
          Couldn't load today's note.{' '}
          <button type="button" onClick={() => { void today.refetch(); void page.refetch() }}
            className="underline underline-offset-2 hover:text-neutral-900 dark:hover:text-white">Retry</button>
        </p>
      </div>
    )
  }
  if (!data) {
    return <div className={CARD}>{header}<div className="h-12 flex items-center justify-center"><LoadingSpinner size="sm" /></div></div>
  }

  return (
    <div className={CARD}>
      {header}
      {data.mode === 'outline' ? (
        <Outliner
          title={data.title}
          blocks={data.blocks}
          placeholder="How did today go? Link people, places and ideas with [[ ]]."
          showTimes
          autoFocus={false}
        />
      ) : (
        <>
          {/* A note switched to markdown on its page: the same editor and
              save path the page uses. */}
          <SaveStatusBadge />
          <Suspense fallback={<div className="h-12 flex items-center justify-center"><LoadingSpinner size="sm" /></div>}>
            <WikiDocEditor key={data.title} initial={data.content} onSave={content => {
              markSaving()
              upsert.mutate({ title: data.title, content }, { onSuccess: () => markSettled(), onError: () => markError() })
            }} />
          </Suspense>
        </>
      )}
    </div>
  )
}
