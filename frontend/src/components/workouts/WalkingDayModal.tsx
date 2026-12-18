import { useOuraWalkingDay } from '../../hooks/useWorkouts'
import { useUnits } from '../../hooks/useUnits'
import { LoadingSpinner } from '../common/LoadingSpinner'
import { Metric, MetricSlab } from '../common/Metric'
import { ModalDialog } from '../common/ModalDialog'
import { formatDay } from '../../lib/datetime'
import { formatDistanceLong, toDistance } from '../../lib/units'
import { formatDuration } from './WorkoutRow'

// One day's Oura walks, which the workout lists show as a single row. Moved
// out of pages/Workouts.tsx so the Food Log's Workouts section opens the same
// thing (HUD-476).

function formatDate(dateStr: string, tz?: string | null): string {
  // `tz` goes in the third argument, not merged into the options. A calendar
  // day has no zone, and formatDay drops it for a bare YYYY-MM-DD — spread
  // into the options it would slip past that and shift the date again.
  return formatDay(dateStr, {
    weekday: 'short',
    day: 'numeric',
    month: 'short',
    year: 'numeric',
  }, tz)
}

/** `tz` is the IANA zone the session was performed in. With one, the value
 *  is an absolute instant and gets rendered where it happened — so a workout
 *  done in New York still reads 07:00 after you fly home. Without one it's a
 *  naive wall-clock string from an imported source, shown verbatim. */
function formatTime(timeStr: string | null | undefined, tz?: string | null): string {
  if (!timeStr) return '--'
  try {
    return new Date(timeStr).toLocaleTimeString('en-US', {
      hour: '2-digit',
      minute: '2-digit',
      ...(tz ? { timeZone: tz } : {}),
    })
  } catch {
    return timeStr.split('T')[1]?.slice(0, 5) || '--'
  }
}

export function WalkingDayModal({ day, onClose }: { day: string; onClose: () => void }) {
  const { data, isLoading } = useOuraWalkingDay(day)
  const du = useUnits().distance
  return (
    <ModalDialog onClose={onClose} ariaLabel={`Walking — ${formatDate(day)}`} className="w-[calc(100%-2rem)] max-w-lg">
      <div className="bg-white dark:bg-black rounded-lg w-full max-h-[85vh] overflow-y-auto">
        <div className="p-4 border-b border-neutral-200 dark:border-neutral-800 flex items-start justify-between">
          <div>
            <h2 className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white">Walking — {formatDate(day)}</h2>
            {data && <p className="text-sm text-neutral-500 dark:text-neutral-400">{data.totals.sessions} sessions</p>}
          </div>
          <button type="button" aria-label="Close" onClick={onClose} className="text-neutral-400 hover:text-neutral-600 dark:hover:text-neutral-300 text-2xl leading-none">&times;</button>
        </div>
        {isLoading || !data ? (
          <div className="p-8 flex justify-center"><LoadingSpinner size="lg" /></div>
        ) : (
          <>
            <MetricSlab className="grid-cols-3">
              <Metric label="Total time" value={formatDuration(data.totals.duration_seconds)} />
              <Metric label="Calories" value={data.totals.calories ? `${Math.round(data.totals.calories)}` : null} unit="kcal" />
              <Metric label="Distance" value={data.totals.distance ? toDistance(data.totals.distance, du).toFixed(2) : null} unit={du} />
            </MetricSlab>
            <div className="divide-y divide-neutral-100 dark:divide-neutral-700">
              {data.sessions.map((s) => (
                <div key={s.id} className="px-4 py-3 flex items-center justify-between text-sm">
                  <div className="text-neutral-700 dark:text-neutral-300">{s.start_datetime ? formatTime(s.start_datetime) : '--'}</div>
                  <div className="flex gap-4 text-neutral-500 dark:text-neutral-400">
                    <span>{formatDuration(s.duration)}</span>
                    {s.distance != null && <span>{formatDistanceLong(s.distance, du)}</span>}
                    {s.calories != null && <span>{Math.round(s.calories)} kcal</span>}
                  </div>
                </div>
              ))}
            </div>
          </>
        )}
      </div>
    </ModalDialog>
  )
}
