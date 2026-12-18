import { useMemo } from 'react'
import { Metric, MetricSlab } from '../../components/common/Metric'
import { WorkoutTrendBandsView } from '../../components/dashboard/WorkoutTrendBands'
import { useDemoProfile, useDemoUnits, useDemoWorkouts, type DemoWorkout } from '../api'
import { formatDistanceLong, formatLift, formatPace, toDistance, type Units } from '../../lib/units'
import { Card, Failed, Loading, PageHead, day } from '../kit'
import { DEMO_ZONE2_GOAL, buildDemoWorkoutTrends } from '../workoutTrends'

/** "5:32" (a pace per km, as the fixture writes it) to seconds. */
function paceSeconds(v: string | null): number | null {
  const m = v ? /^(\d+):(\d{2})$/.exec(v) : null
  return m ? Number(m[1]) * 60 + Number(m[2]) : null
}

function detail(w: DemoWorkout, u: Units): string {
  if (w.type === 'Strength') {
    return w.exercises.map(e => `${e.name} ${e.sets}×${e.reps} · ${formatLift(e.weight_kg, u.lifting)}`).join(' · ')
  }
  const pace = paceSeconds(w.pace_per_km)
  const parts = [w.distance_km != null ? formatDistanceLong(w.distance_km * 1000, u.distance) : null,
    w.elapsed ?? `${w.duration_min} min`,
    pace != null ? formatPace(pace, u.distance) : null,
    `${w.avg_hr} bpm avg`]
  return parts.filter(Boolean).join(' · ')
}

/** Workouts page: matches the real Workouts trend bands (Zone 2+ & Strength)
 *  and full session log across the synthetic year. */
export default function DemoTraining() {
  const workouts = useDemoWorkouts(365)
  const profile = useDemoProfile()
  const units = useDemoUnits()
  const du = units.distance

  const list = workouts.data?.workouts ?? []
  const anchorDay = profile.data?.last_day ?? list[0]?.date ?? ''
  const trends = useMemo(
    () => (anchorDay ? buildDemoWorkoutTrends(list, anchorDay) : null),
    [list, anchorDay],
  )

  if (workouts.isLoading) return <Loading />
  if (workouts.isError || !list.length) return <Failed />

  const runs = list.filter(w => w.type === 'Run')
  const strength = list.filter(w => w.type === 'Strength')
  const rides = list.filter(w => w.type === 'Ride')
  const totalKm = runs.reduce((a, w) => a + (w.distance_km ?? 0), 0)

  return (
    <div className="space-y-4 sm:space-y-6">
      <PageHead title="Workouts" state={`${list.length} workouts · last 365 days`} />

      <Card title="The year">
        <MetricSlab className="grid-cols-2 sm:grid-cols-5">
          <Metric label="Workouts" value={list.length} />
          <Metric label="Runs" value={runs.length} />
          <Metric label="Distance run" value={Math.round(toDistance(totalKm * 1000, du)).toLocaleString('en-US')} unit={du} />
          <Metric label="Rides" value={rides.length} />
          <Metric label="Strength" value={strength.length} />
        </MetricSlab>
      </Card>

      {trends && (
        <Card title="Last 12 weeks">
          <div className="px-3 sm:px-4 pb-3 sm:pb-4">
            <WorkoutTrendBandsView
              rows={trends.rows}
              zone2={DEMO_ZONE2_GOAL}
              lastStrengthDaysAgo={trends.lastStrengthDaysAgo}
              liftingUnit={units.lifting}
              zone2To={null}
              strengthTo={null}
            />
          </div>
        </Card>
      )}

      <Card title="Sessions" meta="Newest first">
        <ul className="divide-y divide-neutral-100 dark:divide-neutral-800">
          {list.map(w => (
            <li key={w.workout_no} className="px-4 py-2.5">
              <div className="flex items-baseline justify-between gap-3">
                <span className="text-sm font-medium">{w.title}</span>
                <span className="text-[10px] uppercase tracking-[0.14em] tabular-nums text-neutral-400 dark:text-neutral-500 shrink-0">
                  {day(w.date)}
                </span>
              </div>
              <div className="mt-0.5 text-[11px] tabular-nums text-neutral-500 dark:text-neutral-400">{detail(w, units)}</div>
            </li>
          ))}
        </ul>
      </Card>
    </div>
  )
}
