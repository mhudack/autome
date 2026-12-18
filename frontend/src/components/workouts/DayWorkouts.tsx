import { useState } from 'react'
import { Link } from 'react-router-dom'
import { useWorkouts } from '../../hooks/useWorkouts'
import { WorkoutDetailSheet, type SelectedWorkout } from '../WorkoutDetailSheet'
import { WorkoutRow } from './WorkoutRow'
import { WalkingDayModal } from './WalkingDayModal'
import { daySessions, sessionTarget, openTarget } from './daySessions'

/**
 * The Food Log's Workouts section (HUD-476): the sessions of the day the page
 * is showing, in the meal sections' shell, as the rows /workouts lists. A row
 * opens the same detail sheet as there.
 *
 * The calories are not added to anything: Oura's active burn already holds
 * them, and the header says so wherever a session is listed.
 */
export function DayWorkouts({ date }: { date: string }) {
  const { data } = useWorkouts(50, 0, 'all', date, date)
  const [selected, setSelected] = useState<SelectedWorkout>(null)
  const [walkingDay, setWalkingDay] = useState<string | null>(null)

  // Nothing until there is a list, loading or failed: an empty day is a
  // claim, and this would be making it without knowing. A refresh that
  // fails keeps the list it already had.
  if (!data) return null

  const sessions = daySessions(data, date)

  return (
    <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800">
      <div className="flex items-baseline justify-between gap-3 p-4 border-b border-neutral-200 dark:border-neutral-800">
        <Link
          to="/workouts"
          className="text-[11px] font-semibold uppercase tracking-[0.14em] text-neutral-900 dark:text-white hover:opacity-60"
        >
          Workouts
        </Link>
        {sessions.length > 0 && (
          <span className="text-[10px] uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500 text-right">
            Included in active burn
          </span>
        )}
      </div>

      {sessions.length === 0 ? (
        <div className="p-4 text-center text-neutral-500 dark:text-neutral-400 text-sm">
          No workouts logged
        </div>
      ) : (
        <div className="px-2 py-1">
          {sessions.map((w) => {
            const target = sessionTarget(w)
            return (
              <WorkoutRow
                key={`${w.source}-${w.id}`}
                workout={w}
                name={target.kind === 'walking-day' ? w.name : undefined}
                hideDate
                onClick={() => openTarget(target, { walkingDay: setWalkingDay, session: setSelected })}
              />
            )
          })}
        </div>
      )}

      <WorkoutDetailSheet selectedWorkout={selected} onClose={() => setSelected(null)} />
      {walkingDay && <WalkingDayModal day={walkingDay} onClose={() => setWalkingDay(null)} />}
    </div>
  )
}
