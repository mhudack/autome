import { useMemo } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { useOuraAuthStatus, useOuraConnect, useOuraScores, useOuraSpo2, useOuraTrend, useOuraVo2Max } from '../../hooks/useOura'
import {
  useWithingsAuthStatus,
  useBodyTrendHeadlines,
  useWithingsConnect,
} from '../../hooks/useWithings'
import { useCalorieBalance, useFoodGoals } from '../../hooks/useFood'
import { balanceAverages } from '../../lib/balanceMath'
import { mergeWeightFat } from '../charts/WeightBodyFatChart'
import { CaltrackPanel } from '../charts/CaltrackPanel'
import { BiometricsPanel, mergeBiometrics } from '../charts/BiometricsPanel'
import { DashboardCardEmpty, type DashboardEmptyAction } from './DashboardCardEmpty'
import { isVo2OutOfDate } from '../../lib/vo2Max'
import { nutritionFetchDays, sliceVisibleNutritionDays } from '../../lib/nutritionMovingAvg'

// Sleep, readiness, activity, resting HR, HRV, and body composition on one
// 30-day date axis, styled to match the Nutrition panel so the two read as one
// dashboard rather than two chart vocabularies.
const BIOMETRIC_DAYS = 30

export function BiometricsSection() {
  const navigate = useNavigate()
  const { data: scores } = useOuraScores(BIOMETRIC_DAYS)
  const { data: rhr } = useOuraTrend('resting_hr', BIOMETRIC_DAYS)
  const { data: hrv } = useOuraTrend('avg_hrv', BIOMETRIC_DAYS)
  const { data: spo2 } = useOuraSpo2(BIOMETRIC_DAYS)
  const { data: vo2 } = useOuraVo2Max(365)
  // Reuse the full-history weight & fat-ratio series already cached by
  // useBodyTrendHeadlines() (shared with DailyHealthSection & /scales) instead
  // of firing two duplicate ?days=30 requests. mergeWeightFat already slices to
  // the last BIOMETRIC_DAYS window.
  const bodyTrend = useBodyTrendHeadlines()
  const { data: ouraAuth } = useOuraAuthStatus()
  const { data: withingsAuth } = useWithingsAuthStatus()
  const ouraConnect = useOuraConnect()
  const withingsConnect = useWithingsConnect()

  const rows = useMemo(
    () => mergeBiometrics(scores?.data, rhr?.data, hrv?.data, BIOMETRIC_DAYS, spo2?.data),
    [scores, rhr, hrv, spo2],
  )
  const body = useMemo(
    () => mergeWeightFat(bodyTrend.weightSeries, bodyTrend.fatSeries, BIOMETRIC_DAYS),
    [bodyTrend.weightSeries, bodyTrend.fatSeries],
  )
  const hasOura = rows.some(
    (r) =>
      r.sleep != null ||
      r.readiness != null ||
      r.activity != null ||
      r.rhr != null ||
      r.hrv != null ||
      r.spo2 != null ||
      r.bdi != null,
  )
  // Dashboard Biometrics is a live recent panel: omit stale (>90d) VO2 max
  // readings so old measurements are not charted alongside 30-day biometrics.
  const hasVo2 = Boolean(vo2?.latest && !isVo2OutOfDate(vo2))
  const hasBody = body.some((p) => p.weight != null || p.fat != null)
  const hasData = hasOura || hasVo2 || hasBody
  const sources = [
    hasOura && 'Oura',
    hasVo2 && vo2?.source === 'apple_health' && 'Apple Health',
    hasBody && 'Withings',
  ].filter(Boolean)

  const ouraConnected = Boolean(ouraAuth?.connected)
  const withingsConnected = Boolean(withingsAuth?.connected)
  const connectActions: DashboardEmptyAction[] = [
    ...(!ouraConnected
      ? [
          {
            label: 'Connect Oura',
            onClick: () => ouraConnect.mutate({ entry: 'empty_state', returnTo: '/' }),
            outline: true,
            disabled: ouraConnect.isPending,
          },
        ]
      : []),
    ...(!withingsConnected
      ? [
          {
            label: 'Connect Withings',
            onClick: () => withingsConnect.mutate({ entry: 'food_body', returnTo: '/' }),
            outline: true,
            disabled: withingsConnect.isPending,
          },
        ]
      : []),
  ]
  const emptyBody =
    !ouraConnected && !withingsConnected
      ? 'Connect Oura or a Withings scale to track 30-day trends in sleep, readiness, resting heart rate, HRV, weight, and body composition on one timeline.'
      : ouraConnected && !withingsConnected
        ? 'Oura is connected — sleep, readiness, resting heart rate, and HRV will appear here as readings sync. Connect a Withings scale to add weight and body composition.'
        : !ouraConnected && withingsConnected
          ? 'Withings is connected — weight and body composition will appear here after your next weigh-in. Connect Oura to add sleep, readiness, resting heart rate, and HRV.'
          : 'Oura and Withings are connected — your sleep, readiness, HRV, and body composition trends will chart here as recent readings sync.'
  const connectError = ouraConnect.error?.message || withingsConnect.error?.message

  return (
    <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 px-2.5 py-3 sm:p-4">
      <div className="mb-3 flex items-start justify-between gap-2 flex-wrap">
        <Link to="/oura" className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white hover:opacity-60 transition-opacity">
          Biometrics
        </Link>
        <div className="text-xs text-neutral-500 dark:text-neutral-400 text-right">
          last {BIOMETRIC_DAYS} days{sources.length > 0 ? ` · ${sources.join(' · ')}` : ''}
        </div>
      </div>
      {hasData ? (
        <BiometricsPanel
          data={rows}
          body={body}
          vo2={hasVo2 ? vo2 : null}
          fatNow={bodyTrend.pct.value}
          onSelectDay={(date) => navigate(`/oura?date=${date}`)}
        />
      ) : (
        <DashboardCardEmpty
          body={emptyBody}
          actions={connectActions}
          note={
            connectError ? (
              <p className="text-xs text-red-600 dark:text-red-400">{connectError}</p>
            ) : undefined
          }
        />
      )}
    </div>
  )
}


// Nutrition in one stacked panel: calories, protein, fiber, and macros sharing
// a single 30-day date axis.
export const BODY_TREND_DAYS = 30

export function CaltrackSection() {
  const navigate = useNavigate()
  // Fetch BODY_TREND_DAYS + 13 lookback days so the 14-day trailing moving
  // average has a full window starting on Day 1 of the visible 30-day chart.
  const { data: balance } = useCalorieBalance(nutritionFetchDays(BODY_TREND_DAYS))

  const allDays = balance?.daily ?? []
  const days = useMemo(() => sliceVisibleNutritionDays(allDays, BODY_TREND_DAYS), [allDays])
  const hasFood = days.some((d) => d.net_burn != null || d.net_goal != null)
  const { avgBurn, days: trackedDays } = balanceAverages(days)
  const proteinGoal = balance?.protein_goal ?? 150
  const fiberGoal = balance?.fiber_goal ?? 30
  const todayGoal = days.length ? days[days.length - 1].goal : null
  const { data: goals } = useFoodGoals()
  const goalsUnset = !!goals && !goals.is_set

  return (
    <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 px-2.5 py-3 sm:p-4">
      <div className="mb-3 flex items-start justify-between gap-2 flex-wrap">
        <Link to="/food" className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white hover:opacity-60 transition-opacity">
          Nutrition
        </Link>
        <div className="text-xs text-neutral-500 dark:text-neutral-400 text-left sm:text-right">
          {/* One row at 390px (HUD-498): the protein goal lives on the Protein
              chart below. With goals unset, a phone shows the link and not the
              default target, so the row still fits. No nowrap: at 320px the
              line is wider than the card and has to wrap. */}
          {todayGoal != null && (
            <span className={goalsUnset ? 'hidden sm:inline' : undefined}>
              <span className="font-medium text-neutral-700 dark:text-neutral-300">{todayGoal.toLocaleString()}</span> kcal target
            </span>
          )}
          {goalsUnset && (
            <>
              {todayGoal != null && <span className="hidden sm:inline">{' · '}</span>}
              <Link to="/settings#goals" className="underline decoration-dotted underline-offset-2 hover:decoration-solid">set your goals</Link>
            </>
          )}
          {avgBurn != null && (
            <>
              {(todayGoal != null || goalsUnset) && ' · '}
              <span className={avgBurn < 0 ? 'font-medium text-green-600 dark:text-green-400' : 'font-medium text-red-600 dark:text-red-400'}>
                avg {avgBurn < 0 ? '\u2212' : '+'}{Math.abs(avgBurn).toLocaleString()} kcal
              </span>
              <span className="ml-1">({trackedDays}d)</span>
            </>
          )}
        </div>
      </div>
      {hasFood ? (
        <CaltrackPanel
          days={days}
          historyDays={allDays}
          proteinGoal={proteinGoal}
          fiberGoal={fiberGoal}
          onSelectDay={(date) => navigate(`/food?date=${date}`)}
        />
      ) : (
        // Empty, it says what fills it and offers each action — food logged
        // here, and goals to measure it against.
        <DashboardCardEmpty
          body="Log your meals to track 30-day calorie balance, protein, fiber, and macro trends against your daily goals."
          actions={[
            { label: 'Log food', to: '/food?add=1' },
            { label: goals?.is_set ? 'Food goals' : 'Set food goals', to: '/settings#goals', outline: true },
          ]}
        />
      )}
    </div>
  )
}
