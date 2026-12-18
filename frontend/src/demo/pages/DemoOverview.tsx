import { lazy, Suspense, useMemo } from 'react'
import { Link } from 'react-router-dom'
import { Metric, MetricSlab } from '../../components/common/Metric'
import { CalorieMeter } from '../../components/common/CalorieMeter'
import { MacroBars } from '../../components/common/MacroBars'
import type { BiometricDay } from '../../components/charts/BiometricsPanel'
import { balanceAverages } from '../../lib/balanceMath'
import type { WeightFatPoint } from '../../components/charts/WeightBodyFatChart'
import { formatResultValue } from '../../hooks/useBloodTests'
import type { CalorieBalanceDay } from '../../hooks/useFood'
import { nutritionFetchDays, sliceVisibleNutritionDays } from '../../lib/nutritionMovingAvg'
import { bodyWeightParts, formatBodyWeightDelta } from '../../lib/units'
import {
  useDemoAnswers,
  useDemoDaily,
  useDemoPgx,
  useDemoProfile,
  useDemoReports,
  useDemoUnits,
  useDemoWorkouts,
} from '../api'
import { Failed, Loading, SHORT_DAY, day, hm, mean } from '../kit'
import { buildDemoWorkoutTrends } from '../workoutTrends'

// Lazy-loaded so /demo's initial paint doesn't wait on Recharts (vendor-charts).
const DemoOverviewCharts = lazy(() => import('./DemoOverviewCharts'))

const PANEL_DAYS = 30
const PROTEIN_GOAL = 110
const CARBS_GOAL = 240
const FAT_GOAL = 70
const FIBER_GOAL = 28
const DEFICIT_TARGET = 250

const CARD_CLS = 'bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-3 sm:p-4'
const TITLE_CLS = 'text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white'

/** Same Optimal / Good / Pay attention bands as DailyHealthSection.tsx. */
function getScoreColor(score: number | null): string {
  if (score === null) return 'text-neutral-400 dark:text-neutral-500'
  if (score >= 85) return 'text-green-600 dark:text-green-400'
  if (score >= 70) return 'text-neutral-900 dark:text-neutral-100'
  return 'text-red-600 dark:text-red-400'
}

const signed = (n: number) =>
  `${n < 0 ? '\u2212' : n > 0 ? '+' : ''}${Math.abs(Math.round(n)).toLocaleString()}`

/** Demo Dashboard: uses the same cards and stacked panels as the live app
 *  (Daily, Food Log, Workouts, Biometrics, DNA, Nutrition, Labs, AI answers)
 *  backed strictly by the synthetic /api/demo/* fixtures. */
export default function DemoOverview() {
  const profile = useDemoProfile()
  const units = useDemoUnits()
  // 90-day windows are cached by the server and cover 4w deltas + 12-week workout bands.
  const daily = useDemoDaily(90)
  const workouts = useDemoWorkouts(90)
  const reports = useDemoReports()
  const pgx = useDemoPgx()
  const answers = useDemoAnswers()

  const rows = daily.data?.rows ?? []
  const workoutList = workouts.data?.workouts ?? []

  const last30 = useMemo(() => rows.slice(-PANEL_DAYS), [rows])
  const nutritionWindowRows = useMemo(
    () => rows.slice(-nutritionFetchDays(PANEL_DAYS)),
    [rows],
  )

  const workoutKcalByDate = useMemo(() => {
    const map = new Map<string, number>()
    for (const w of workoutList) {
      map.set(w.date, (map.get(w.date) ?? 0) + w.kcal)
    }
    return map
  }, [workoutList])

  const nutritionHistoryDays = useMemo<CalorieBalanceDay[]>(() => {
    return nutritionWindowRows.map((r) => {
      const burned = Math.round(1650 + r.steps * 0.045 + (workoutKcalByDate.get(r.date) ?? 0))
      const goal = burned - DEFICIT_TARGET
      return {
        date: r.date,
        consumed: r.calories,
        burned,
        goal,
        net_burn: r.calories - burned,
        net_goal: r.calories - goal,
        protein: r.protein_g,
        carbs: r.carbs_g,
        fat: r.fat_g,
        fiber: r.fiber_g,
      }
    })
  }, [nutritionWindowRows, workoutKcalByDate])

  const nutritionDays = useMemo(
    () => sliceVisibleNutritionDays(nutritionHistoryDays, PANEL_DAYS),
    [nutritionHistoryDays],
  )

  const biometricDays = useMemo<BiometricDay[]>(
    () =>
      last30.map((r) => ({
        date: r.date,
        sleep: r.sleep_score,
        readiness: r.readiness,
        activity: null,
        rhr: r.resting_hr,
        hrv: r.hrv_ms,
      })),
    [last30],
  )

  const bodyPoints = useMemo<WeightFatPoint[]>(
    () => last30.map((r) => ({ date: r.date, weight: r.weight_kg, weightDelta: null, fat: null })),
    [last30],
  )

  const anchorDay = rows.length ? rows[rows.length - 1].date : ''
  const workoutTrends = useMemo(
    () => (anchorDay ? buildDemoWorkoutTrends(workoutList, anchorDay) : null),
    [workoutList, anchorDay],
  )

  if (daily.isLoading || profile.isLoading || workouts.isLoading) return <Loading />
  if (daily.isError || !rows.length) return <Failed />

  const today = rows[rows.length - 1]
  const todayNutrition = nutritionDays[nutritionDays.length - 1]
  const lastWeight = rows.findLast((r) => r.weight_kg != null)
  const fourWeeksAgoWeight = rows.slice(0, Math.max(0, rows.length - 28)).findLast((r) => r.weight_kg != null)
  const weightDelta4w =
    lastWeight?.weight_kg != null && fourWeeksAgoWeight?.weight_kg != null
      ? lastWeight.weight_kg - fourWeeksAgoWeight.weight_kg
      : null

  const avgSteps = mean(last30.map((r) => r.steps))
  const avgRhr = mean(last30.map((r) => r.resting_hr))
  const { avgBurn: avgBurn30, days: trackedDays30 } = balanceAverages(nutritionDays)
  const { avgBurn: avgBurn7 } = balanceAverages(nutritionDays.slice(-8, -1))

  const latestReport = reports.data?.reports[0]
  const outside = latestReport?.results.filter((r) => Boolean(r.flag)) ?? []

  const genes = pgx.data?.genes ?? []
  const actionableGenes = genes.filter(
    (g) => g.phenotype !== 'Normal metabolizer' && g.phenotype !== 'Normal function',
  )
  const firstAnswer = answers.data?.answers[0]

  const deficitAside = [
    `Target ${signed(-DEFICIT_TARGET)} kcal`,
    avgBurn7 != null ? `7-day avg ${signed(avgBurn7)}` : null,
  ]
    .filter(Boolean)
    .join(' · ')

  const dnaSection =
    genes.length > 0 ? (
      <section className="rounded-2xl border border-neutral-200 dark:border-neutral-800 bg-white dark:bg-black p-4 sm:p-5 space-y-3">
        <Link to="/demo/genome" className="flex items-center justify-between gap-3 group">
          <h2 className={TITLE_CLS}>DNA</h2>
          <span className="text-sm text-neutral-500 dark:text-neutral-400 group-hover:text-neutral-900 dark:group-hover:text-white transition-colors">
            {genes.length} CPIC genes · {actionableGenes.length} actionable →
          </span>
        </Link>
        <p className="text-sm text-neutral-500 dark:text-neutral-400">
          Medication genetics · {pgx.data?.statins.length ?? 0} statin guidelines
        </p>
        {actionableGenes.slice(0, 2).map((g) => (
          <Link
            key={g.gene}
            to="/demo/genome"
            className="block text-[15px] prose-body text-neutral-700 dark:text-neutral-300 hover:text-neutral-900 dark:hover:text-white"
          >
            <span className="font-medium">{g.gene} {g.diplotype}</span> · {g.phenotype}
          </Link>
        ))}
      </section>
    ) : null

  return (
    <div className="space-y-4 sm:space-y-6">
      {/* ── DAILY (matches DailyHealthSection) ────────────────────────── */}
      <section className={CARD_CLS}>
        <div className="mb-3 sm:mb-4 flex items-baseline justify-between gap-2 flex-wrap">
          <h1 className={TITLE_CLS}>Daily</h1>
          <span className="text-[10px] uppercase tracking-[0.14em] tabular-nums text-neutral-500 dark:text-neutral-400">
            {day(today.date)}
          </span>
        </div>

        <MetricSlab className="grid-cols-3 lg:grid-cols-6">
          <Metric
            label="Sleep"
            value={today.sleep_score}
            valueClass={getScoreColor(today.sleep_score)}
            sub={hm(today.sleep_hours)}
          />
          <Metric
            label="Readiness"
            value={today.readiness}
            valueClass={getScoreColor(today.readiness)}
            sub={`${today.hrv_ms} ms HRV`}
          />
          <Metric
            label="Steps"
            value={today.steps.toLocaleString('en-US')}
            sub={avgSteps != null ? `avg ${Math.round(avgSteps).toLocaleString('en-US')}` : undefined}
          />
          <Metric
            label="Weight"
            value={lastWeight?.weight_kg != null ? bodyWeightParts(lastWeight.weight_kg, units.body_weight).value : null}
            unit={bodyWeightParts(lastWeight?.weight_kg, units.body_weight).unit}
            sub={
              weightDelta4w != null && lastWeight
                ? `${formatBodyWeightDelta(weightDelta4w, units.body_weight)} 4w · ${day(lastWeight.date, SHORT_DAY)}`
                : lastWeight
                  ? day(lastWeight.date, SHORT_DAY)
                  : undefined
            }
          />
          <Metric
            label="Resting HR"
            value={today.resting_hr}
            unit="bpm"
            sub={avgRhr != null ? `avg ${Math.round(avgRhr)} bpm` : undefined}
          />
          <Metric
            to="/demo/labs"
            label="Labs"
            value={latestReport ? outside.length : null}
            unit={latestReport ? 'flagged' : undefined}
            valueClass={
              latestReport
                ? outside.length > 0
                  ? 'text-red-600 dark:text-red-400'
                  : 'text-green-600 dark:text-green-400'
                : undefined
            }
            sub={latestReport ? `${latestReport.biomarker_count} markers · ${day(latestReport.test_date, SHORT_DAY)}` : undefined}
          />
        </MetricSlab>

        {(firstAnswer || (latestReport && outside.length > 0)) && (
          <div className="mt-3 flex items-baseline gap-4 border-t border-neutral-100 dark:border-neutral-800 pt-3">
            {firstAnswer && (
              <Link
                to={`/demo/answers#${firstAnswer.slug}`}
                className="min-w-0 flex-1 truncate text-sm text-neutral-500 dark:text-neutral-400 hover:text-neutral-900 dark:hover:text-white transition-colors"
              >
                {firstAnswer.question} →
              </Link>
            )}
            {latestReport && outside.length > 0 && (
              <Link
                to="/demo/labs"
                className="shrink-0 text-xs uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400 hover:text-neutral-900 dark:hover:text-white transition-colors"
              >
                {outside.length} flagged labs →
              </Link>
            )}
          </div>
        )}
      </section>

      {/* ── FOOD LOG (matches Dashboard FoodLogSection) ───────────────── */}
      {todayNutrition && (
        <section className={CARD_CLS}>
          <div className="mb-3 flex items-baseline justify-between gap-2 flex-wrap">
            <h2 className={TITLE_CLS}>Food Log</h2>
            <span className="text-xs text-neutral-500 dark:text-neutral-400 tabular-nums">
              {day(today.date, SHORT_DAY)}
            </span>
          </div>
          <CalorieMeter
            calories={todayNutrition.consumed}
            goal={todayNutrition.goal}
            burn={todayNutrition.burned}
            aside={deficitAside}
          />
          <MacroBars
            className="mt-3"
            protein={today.protein_g}
            carbs={today.carbs_g}
            fat={today.fat_g}
            fiber={today.fiber_g}
            proteinGoal={PROTEIN_GOAL}
            carbsGoal={CARBS_GOAL}
            fatGoal={FAT_GOAL}
            fiberGoal={FIBER_GOAL}
          />
        </section>
      )}

      {/* ── WORKOUTS, BIOMETRICS, DNA, NUTRITION (lazy Recharts chunk) ── */}
      <Suspense fallback={<div className="space-y-4 sm:space-y-6">{dnaSection}<div className="h-[36rem]" aria-hidden="true" /></div>}>
        <DemoOverviewCharts
          panelDays={PANEL_DAYS}
          proteinGoal={PROTEIN_GOAL}
          fiberGoal={FIBER_GOAL}
          todayGoal={todayNutrition?.goal ?? null}
          avgBurn30={avgBurn30}
          trackedDays30={trackedDays30}
          nutritionDays={nutritionDays}
          nutritionHistoryDays={nutritionHistoryDays}
          biometricDays={biometricDays}
          bodyPoints={bodyPoints}
          weightUnit={units.body_weight}
          liftingUnit={units.lifting}
          workoutsError={workouts.isError}
          workoutTrends={workoutTrends}
          dnaSection={dnaSection}
        />
      </Suspense>

      {/* ── LABS & AI ANSWERS ─────────────────────────────────────────── */}
      <div className="grid gap-4 sm:gap-6 lg:grid-cols-2 items-start">
        <section className={CARD_CLS}>
          <div className="mb-3 flex items-baseline justify-between gap-2 flex-wrap">
            <Link to="/demo/labs" className={`${TITLE_CLS} hover:opacity-60 transition-opacity`}>
              Labs
            </Link>
            {latestReport && (
              <span className="text-[10px] uppercase tracking-[0.14em] tabular-nums text-neutral-500 dark:text-neutral-400">
                latest {day(latestReport.test_date)}
              </span>
            )}
          </div>
          {reports.isLoading ? (
            <Loading />
          ) : !latestReport ? (
            <Failed />
          ) : (
            <div className="space-y-3">
              <div className="text-[10px] uppercase tracking-[0.14em] tabular-nums text-neutral-500 dark:text-neutral-400">
                {latestReport.biomarker_count} markers · {outside.length} outside the lab's range
              </div>
              <ul className="divide-y divide-neutral-100 dark:divide-neutral-800">
                {outside.map((r) => (
                  <li key={r.canonical_id} className="py-2 flex items-baseline justify-between gap-3 text-sm">
                    <span>{r.name}</span>
                    <span className="tabular-nums">
                      <span className="font-semibold text-red-600 dark:text-red-400">{formatResultValue(r.value)}</span>
                      <span className="ml-1 text-xs text-neutral-500">{r.unit}</span>
                    </span>
                  </li>
                ))}
              </ul>
              <Link to="/demo/labs" className="inline-block text-xs underline decoration-dotted underline-offset-2 hover:decoration-solid">
                All {reports.data?.total} panels
              </Link>
            </div>
          )}
        </section>

        <section className={CARD_CLS}>
          <div className="mb-3 flex items-baseline justify-between gap-2 flex-wrap">
            <Link to="/demo/answers" className={`${TITLE_CLS} hover:opacity-60 transition-opacity`}>
              AI answers
            </Link>
            {answers.data && (
              <span className="text-[10px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
                Written ahead of time by {answers.data.model_name}
              </span>
            )}
          </div>
          {answers.isLoading ? (
            <Loading />
          ) : answers.isError ? (
            <Failed />
          ) : (
            <ul className="divide-y divide-neutral-100 dark:divide-neutral-800">
              {(answers.data?.answers ?? []).map((a) => (
                <li key={a.slug}>
                  <Link
                    to={`/demo/answers#${a.slug}`}
                    className="block py-2.5 text-sm text-neutral-700 dark:text-neutral-300 hover:text-neutral-900 dark:hover:text-white transition-colors"
                  >
                    {a.question}
                  </Link>
                </li>
              ))}
            </ul>
          )}
        </section>
      </div>
    </div>
  )
}
