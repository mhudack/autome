import type { ReactNode } from 'react'
import { Link } from 'react-router-dom'
import { BiometricsPanelView, type BiometricDay } from '../../components/charts/BiometricsPanel'
import { CaltrackPanel } from '../../components/charts/CaltrackPanel'
import type { WeightFatPoint } from '../../components/charts/WeightBodyFatChart'
import { WorkoutTrendBandsView } from '../../components/dashboard/WorkoutTrendBands'
import type { TrendRow } from '../../components/dashboard/workoutsCardState'
import type { CalorieBalanceDay } from '../../hooks/useFood'
import type { BodyWeightUnit, LiftingUnit } from '../../lib/units'
import { Failed } from '../kit'
import { DEMO_ZONE2_GOAL } from '../workoutTrends'

const CARD_CLS = 'bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-3 sm:p-4'
const TITLE_CLS = 'text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white'

/** Lazy-loaded chart sections for the demo Dashboard (Workouts, Biometrics,
 *  Nutrition). Split out of DemoOverview so /demo's initial paint doesn't wait
 *  for Recharts (vendor-charts) to download. */
export default function DemoOverviewCharts({
  panelDays,
  proteinGoal,
  fiberGoal,
  todayGoal,
  avgBurn30,
  trackedDays30,
  nutritionDays,
  nutritionHistoryDays,
  biometricDays,
  bodyPoints,
  weightUnit,
  liftingUnit,
  workoutsError,
  workoutTrends,
  dnaSection,
}: {
  panelDays: number
  proteinGoal: number
  fiberGoal: number
  todayGoal: number | null
  avgBurn30: number | null
  trackedDays30: number
  nutritionDays: CalorieBalanceDay[]
  nutritionHistoryDays?: CalorieBalanceDay[]
  biometricDays: BiometricDay[]
  bodyPoints: WeightFatPoint[]
  weightUnit: BodyWeightUnit
  liftingUnit: LiftingUnit
  workoutsError: boolean
  workoutTrends: {
    rows: TrendRow[]
    lastStrengthDaysAgo: number | null
    last7Count: number
    last7Minutes: number
  } | null
  dnaSection?: ReactNode
}) {
  return (
    <>
      {/* ── WORKOUTS (matches WorkoutsCard) ───────────────────────────── */}
      <section className={CARD_CLS}>
        <div className="flex items-baseline justify-between gap-2 flex-wrap">
          <Link to="/demo/training" className={`${TITLE_CLS} hover:opacity-60 transition-opacity`}>
            Workouts
          </Link>
          {!workoutsError && workoutTrends && (
            <Link
              to="/demo/training"
              className="text-xs tabular-nums text-neutral-500 dark:text-neutral-400 hover:text-neutral-900 dark:hover:text-white transition-colors"
            >
              {workoutTrends.last7Count} {workoutTrends.last7Count === 1 ? 'workout' : 'workouts'} · {workoutTrends.last7Minutes} min · last 7 days →
            </Link>
          )}
        </div>
        {workoutsError ? (
          <Failed />
        ) : (
          workoutTrends && (
            <WorkoutTrendBandsView
              rows={workoutTrends.rows}
              zone2={DEMO_ZONE2_GOAL}
              lastStrengthDaysAgo={workoutTrends.lastStrengthDaysAgo}
              liftingUnit={liftingUnit}
              zone2To={null}
              strengthTo={null}
            />
          )
        )}
      </section>

      {/* ── BIOMETRICS (matches BiometricsSection + BiometricsPanel) ──── */}
      <section className={CARD_CLS}>
        <div className="mb-3 flex items-start justify-between gap-2 flex-wrap">
          <h2 className={TITLE_CLS}>Biometrics</h2>
          <div className="text-xs text-neutral-500 dark:text-neutral-400 text-right">
            last {panelDays} days · Oura · Withings
          </div>
        </div>
        <BiometricsPanelView
          data={biometricDays}
          body={bodyPoints}
          weightUnit={weightUnit}
          scoresTo={null}
          rhrTo={null}
          hrvTo={null}
          bodyCompositionTo={null}
        />
      </section>

      {dnaSection}

      {/* ── NUTRITION (matches CaltrackSection + CaltrackPanel) ───────── */}
      <section className={CARD_CLS}>
        <div className="mb-3 flex items-start justify-between gap-2 flex-wrap">
          <h2 className={TITLE_CLS}>Nutrition</h2>
          <div className="text-xs text-neutral-500 dark:text-neutral-400 text-left sm:text-right">
            {todayGoal != null && (
              <>
                <span className="font-medium text-neutral-700 dark:text-neutral-300">
                  {todayGoal.toLocaleString()}
                </span>{' '}
                kcal target
              </>
            )}
            {avgBurn30 != null && (
              <>
                {todayGoal != null && ' · '}
                <span
                  className={
                    avgBurn30 < 0
                      ? 'font-medium text-green-600 dark:text-green-400'
                      : 'font-medium text-red-600 dark:text-red-400'
                  }
                >
                  avg {avgBurn30 < 0 ? '\u2212' : '+'}
                  {Math.abs(avgBurn30).toLocaleString()} kcal
                </span>
                <span className="ml-1">({trackedDays30}d)</span>
              </>
            )}
          </div>
        </div>
        <CaltrackPanel
          days={nutritionDays}
          historyDays={nutritionHistoryDays}
          proteinGoal={proteinGoal}
          fiberGoal={fiberGoal}
          bandTo={null}
        />
      </section>
    </>
  )
}
