import { Navigate } from 'react-router-dom'
import { ModuleSkeleton } from '../components/common/ModuleSkeleton'
import { GratitudeEditable, GratitudeToday } from '../components/gratitude/GratitudeCard'
import { useGratitudeEnabled, useGratitudeHistory } from '../hooks/useGratitude'
import { SMALL_BTN_CLS } from '../components/settings/SettingsKit'
import { formatDay } from '../lib/datetime'
import { shownItems } from '../lib/gratitude'

const CARD = 'bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-3 sm:p-4'

/** /gratitude (HUD-320): today's entry, then the history, newest first.
 *  No analytics: the path is dropped by lib/analytics. */
export default function Gratitude() {
  const enabled = useGratitudeEnabled()
  const history = useGratitudeHistory(enabled)

  if (enabled === undefined) {
    return (
      <div className="max-w-2xl mx-auto space-y-4">
        <h1 className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white">Gratitude</h1>
        <ModuleSkeleton minHeightClass="min-h-[160px]" lines={3} />
      </div>
    )
  }
  if (enabled === false) return <Navigate to="/" replace />

  const entries = (history.data?.pages ?? []).flatMap(p => p?.entries ?? [])
    .filter(e => shownItems(e.items).length > 0)
  return (
    <div className="max-w-2xl mx-auto space-y-4">
      <h1 className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white">Gratitude</h1>
      <GratitudeToday />
      {history.isPending && <ModuleSkeleton minHeightClass="min-h-[140px]" lines={2} />}
      {history.isError && <p className="text-xs text-red-600 dark:text-red-400">Couldn't load your gratitude history.</p>}
      {entries.map(e => (
        <div key={e.date} className={CARD}>
          <h3 className="mb-2 text-[10px] uppercase tracking-[0.12em] text-neutral-500 dark:text-neutral-400">
            {formatDay(e.date, { month: 'short', day: 'numeric', year: 'numeric' })}
          </h3>
          <GratitudeEditable date={e.date} items={e.items} />
        </div>
      ))}
      {history.hasNextPage && (
        <button type="button" className={SMALL_BTN_CLS} disabled={history.isFetchingNextPage}
          onClick={() => history.fetchNextPage()}>
          Load more
        </button>
      )}
    </div>
  )
}
