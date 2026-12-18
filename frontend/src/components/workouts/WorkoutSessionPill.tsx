import { useNavigate } from 'react-router-dom'
import { ACTION_PILL_CLS } from '../common/controls'
import { SkeletonBlock } from '../common/ModuleSkeleton'

/** The green "Ongoing" pill: a live session is the one thing on these
 *  surfaces that is genuinely urgent, so it is worth a color. */
const ONGOING_PILL_CLS =
  'px-3 py-1.5 rounded-full text-[10px] uppercase tracking-[0.12em] font-medium ' +
  'transition-opacity shrink-0 bg-green-600 text-white hover:opacity-80'

/**
 * The workouts action: "New workout", or "Ongoing" while a session is in
 * progress. One component so /workouts and the dashboard card can't drift.
 *
 * `active` comes from the caller rather than a query in here: the dashboard
 * reads it from /api/workouts/home and must not make a second request for it.
 * "Ongoing" always opens the live session; "New workout" does whatever the
 * surface does for a new one (the log page, or the card's inline form).
 */
export function WorkoutSessionPill({
  active,
  loading = false,
  onNew,
}: {
  active: boolean
  loading?: boolean
  onNew: () => void
}) {
  const navigate = useNavigate()
  if (loading) {
    return <SkeletonBlock className="h-[27px] w-[108px] rounded-full shrink-0" />
  }
  if (!active) {
    return (
      <button
        type="button"
        onClick={onNew}
        className={`${ACTION_PILL_CLS} min-w-[108px] inline-flex items-center justify-center`}
      >
        New workout
      </button>
    )
  }
  return (
    <button
      type="button"
      onClick={() => navigate('/workouts/log')}
      className={`${ONGOING_PILL_CLS} min-w-[108px] inline-flex items-center justify-center gap-1.5`}
    >
      <span className="relative flex h-1.5 w-1.5">
        <span className="animate-ping absolute inline-flex h-full w-full rounded-full bg-white opacity-75" />
        <span className="relative inline-flex rounded-full h-1.5 w-1.5 bg-white" />
      </span>
      Ongoing
    </button>
  )
}
